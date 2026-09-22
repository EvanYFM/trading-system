# -*- coding: utf-8 -*-
"""繁微 Fiona 会员席位持仓 → 网站席位数据（2026-09-22 迁移，替代 akshare + 东财妙想链路）。

数据源：`futures_market_data` MCP（streamable HTTP，公开免鉴权，无需 API Key）
    https://track.finoview.com.cn/fiona/mcp/futures_market_data
技能：fiona-positions-brokerseats（会员席位持仓分析）

为什么换到这个源：
- akshare 需 3 次调用（SHFE/CZCE/GFEX），且**不覆盖大商所**（大商所要额外 6 次东财妙想调用，前10口径）；
- tdx 逐品种需 120+ 次/天，必然触 quota，且整市场查询被截断为 80 行；
- Fiona 单源覆盖四所（上期/郑商/大商/广期），一次调用可批量 12 个合约（12×40=480 行 ≤ limit 500），
  全程约 **6-7 次调用/天**，且是交易所前 20 完整口径（含增减）。

调用构成：
1. `get_futures_snapshot_quotes`（无参，1 次）→ 87 品种的活跃合约 + 行情快照，用于确定主力合约清单；
2. `get_futures_member_positions`（按合约批量，约 6 次）→ 合约×会员×多空持仓及增减（单位：手）。

输出（schema 与 fetch_akshare_seat_rankings.py 完全一致，下游零改动）：
    data/fiona_main_position_rows_<date>.csv
    data/seat_flow_amount_<date>.json

用法：
    REPORT_DATE=20260921 python scripts/fetch_fiona_seat_rankings.py
    REPORT_DATE=20260921 python scripts/fetch_fiona_seat_rankings.py --verify   # 打印锚点校验
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
RUN_DATE = os.environ.get("REPORT_DATE", "").strip()
OUT_DIR = Path(os.environ["FIONA_OUT_DIR"]) if os.environ.get("FIONA_OUT_DIR") else ROOT / "data"
MARGIN_REF = ROOT / "data" / "margin_reference.csv"

MCP_URL = os.environ.get(
    "FIONA_MCP_URL",
    "https://track.finoview.com.cn/fiona/mcp/futures_market_data",
)
CONTRACTS_PER_CALL = 12  # 12 合约 × 40 行（前20多+前20空）= 480 ≤ limit 500
ROW_LIMIT = 500

# 席位统计关注名单（与 fetch_seat_flow.py / tdx 转换器一致）
SEAT_FLOW_FOREIGN = ["高盛期货", "瑞银期货", "摩根大通"]
SEAT_FLOW_DOMESTIC = ["国泰君安", "东证期货", "永安期货", "中财期货", "东吴期货"]
SEAT_FLOW_BROKERS = SEAT_FLOW_FOREIGN + SEAT_FLOW_DOMESTIC

# 金融期货不入商品席位统计；与行情转换器 EXCLUDED_SYMBOLS 对齐
FINANCE_SYMBOLS = {"IH", "IF", "IC", "IM", "T", "TF", "TS", "TL"}
EXCLUDED_SYMBOLS = {
    "CS", "AD", "PL", "RR", "CY", "OP", "RS", "PF", "PR", "BC",
    "SC", "EC", "PD", "PT",
}
# 交易所已停止公布席位或网站不纳入的品种（BB/FB 胶合板纤维板、JR/PM/RI/WH 稻麦、
# WR 线材、ZC 动力煤为死品种；LG 原木不在网站宇宙）
DEAD_SYMBOLS = {"BB", "FB", "JR", "PM", "RI", "WH", "WR", "ZC", "LG"}
SKIP_SYMBOLS = FINANCE_SYMBOLS | EXCLUDED_SYMBOLS | DEAD_SYMBOLS

POSITION_CSV_COLUMNS = [
    "symbol", "contract", "broker", "long_pos", "long_chg", "short_pos", "short_chg",
    "net_pos", "flow_score", "add_long", "reduce_long", "add_short", "reduce_short", "date",
]

VARIETY_NAMES: dict[str, str] = {}


# ---------------------------------------------------------------- MCP 传输

def mcp_call(tool: str, arguments: dict, *, retries: int = 3) -> dict:
    """调用 Fiona MCP（streamable HTTP + JSON-RPC，SSE 响应）。返回 structuredContent。"""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": arguments}}
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            request = urllib.request.Request(
                MCP_URL, data=json.dumps(body).encode(), method="POST",
                headers={"Content-Type": "application/json",
                         "Accept": "application/json, text/event-stream"},
            )
            with urllib.request.urlopen(request, timeout=120) as response:
                raw = response.read().decode("utf-8", "replace")
            payload = None
            for line in raw.splitlines():
                if line.startswith("data: "):
                    try:
                        payload = json.loads(line[6:])
                    except json.JSONDecodeError:
                        continue
            if payload is None:
                raise RuntimeError(f"{tool} 响应无法解析（无 data 行）")
            if "error" in payload:
                raise RuntimeError(f"{tool} 返回错误: {str(payload['error'])[:200]}")
            result = payload.get("result", {})
            if "structuredContent" not in result:
                raise RuntimeError(f"{tool} 缺少 structuredContent: {str(result)[:200]}")
            return result["structuredContent"]
        except (urllib.error.URLError, TimeoutError, RuntimeError) as exc:
            last_error = exc
            if attempt < retries - 1:
                continue
    raise RuntimeError(f"{tool} 调用失败（{retries} 次重试）: {last_error}")


def rows_as_dicts(block: dict) -> list[dict]:
    """把 {columns, rows} 表格结构转为 dict 列表。"""
    columns = block.get("columns") or []
    return [dict(zip(columns, row)) for row in (block.get("rows") or [])]


# ---------------------------------------------------------------- 工具函数

def to_float(value: object) -> float | None:
    text = str(value).replace(",", "").replace("%", "").strip()
    if text in ("", "-", "--", "None", "nan", "null", "\t"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def clean_broker(raw: object) -> str:
    """Fiona 已返回标准简称，此处仅兜底去除交易所后缀（'国泰君安（代客）' → '国泰君安'）。"""
    name = re.sub(r"[（(].*?[）)]", "", str(raw)).strip()
    for broker in SEAT_FLOW_BROKERS:
        if name == broker or name == f"{broker}期货" or name.startswith(broker):
            return broker
    return name


def parse_contract(code: str) -> tuple[str, str] | None:
    match = re.fullmatch(r"([A-Za-z]{1,3})(\d{3,4})", str(code).strip())
    if not match:
        return None
    return match.group(1).upper(), match.group(0).upper()


def derive_flow(row: dict) -> dict:
    """派生净持仓与资金流字段（口径与机构报告 add_flow_columns 一致）。"""
    long_chg = float(row.get("long_chg") or 0.0)
    short_chg = float(row.get("short_chg") or 0.0)
    add_long = max(long_chg, 0.0)
    reduce_long = max(-long_chg, 0.0)
    add_short = max(short_chg, 0.0)
    reduce_short = max(-short_chg, 0.0)
    row["net_pos"] = float(row.get("long_pos") or 0.0) - float(row.get("short_pos") or 0.0)
    row["add_long"] = add_long
    row["reduce_long"] = reduce_long
    row["add_short"] = add_short
    row["reduce_short"] = reduce_short
    row["flow_score"] = (add_long + reduce_short) - (reduce_long + add_short)
    return row


def load_nominal_value_per_lot() -> dict[str, float]:
    mapping: dict[str, float] = {}
    if MARGIN_REF.is_file():
        with MARGIN_REF.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                symbol = row.get("symbol", "").strip().upper()
                try:
                    margin = float(row.get("margin_per_lot", ""))
                    rate = float(str(row.get("margin_rate", "")).replace("%", "")) / 100
                except (TypeError, ValueError):
                    continue
                if symbol and margin > 0 and rate > 0 and symbol not in mapping:
                    mapping[symbol] = margin / rate
                    VARIETY_NAMES.setdefault(symbol, row.get("variety", "").strip())
    return mapping


def fetch_active_contracts() -> dict[str, str]:
    """品种 → 活跃合约（Fiona 口径：成交量最大的活跃合约），一次快照调用覆盖全部品种。"""
    block = mcp_call("get_futures_snapshot_quotes", {})
    mapping: dict[str, str] = {}
    for item in rows_as_dicts(block):
        symbol = str(item.get("品种代码", "")).strip().upper()
        contract = str(item.get("合约代码", "")).strip().upper()
        if not symbol or not contract:
            continue
        if symbol in SKIP_SYMBOLS:
            continue
        mapping.setdefault(symbol, contract)
    return mapping


def fetch_positions(contracts: list[str]) -> tuple[list[dict], list[str]]:
    """按合约批量抓席位持仓（多空各前 20）。返回 (原始行, 失败合约)。"""
    rows: list[dict] = []
    failed: list[str] = []
    batches = [contracts[i:i + CONTRACTS_PER_CALL] for i in range(0, len(contracts), CONTRACTS_PER_CALL)]
    for index, batch in enumerate(batches, 1):
        try:
            block = mcp_call("get_futures_member_positions", {
                "start_date": RUN_DATE,
                "end_date": RUN_DATE,
                "contract": ",".join(batch),
                "position_type": "2,3",
                "limit": ROW_LIMIT,
            })
        except RuntimeError as exc:
            print(f"  [warn] 批次 {index}/{len(batches)} 失败: {str(exc)[:120]}")
            failed.extend(batch)
            continue
        if block.get("truncated"):
            print(f"  [warn] 批次 {index} 被截断（total={block.get('total')}），缩小批量重试")
            contract_rows, batch_failed = fetch_positions(batch[:max(1, len(batch) // 2)])  # 递归减半
            rows.extend(contract_rows)
            failed.extend(batch_failed)
            continue
        batch_rows = rows_as_dicts(block)
        rows.extend(batch_rows)
        got = {str(r.get("合约代码", "")).upper() for r in batch_rows}
        for contract in batch:
            if contract.upper() not in got:
                failed.append(contract)
        print(f"  批次 {index}/{len(batches)}: {len(batch)} 合约 → {len(batch_rows)} 行")
    return rows, failed


def fetch_symbol_positions(symbol: str) -> list[dict]:
    """品种级回退：不指定合约，拿到该品种全部挂牌合约的席位行。

    用于快照活跃合约与目标日期错位的情况（如换月期：快照给 L2610，但当日只有 L2701 有席位）。
    """
    try:
        block = mcp_call("get_futures_member_positions", {
            "start_date": RUN_DATE,
            "end_date": RUN_DATE,
            "symbol": symbol,
            "position_type": "2,3",
            "limit": ROW_LIMIT,
        })
    except RuntimeError as exc:
        print(f"  [warn] {symbol} 品种级回退失败: {str(exc)[:100]}")
        return []
    if block.get("truncated"):
        print(f"  [warn] {symbol} 品种级返回被截断（total={block.get('total')}），仅取前 {ROW_LIMIT} 行")
    return rows_as_dicts(block)


# ---------------------------------------------------------------- 主流程

def main() -> None:
    if not RUN_DATE:
        print("[error] 需指定 REPORT_DATE=YYYYMMDD")
        sys.exit(2)

    iso_date = f"{RUN_DATE[:4]}-{RUN_DATE[4:6]}-{RUN_DATE[6:]}"
    print(f"[info] Fiona 席位抓取 date={RUN_DATE} url={MCP_URL}")

    active = fetch_active_contracts()
    if not active:
        print("[error] 未取到活跃合约清单")
        sys.exit(2)
    print(f"[info] 活跃合约 {len(active)} 个品种（Fiona 口径）")

    contracts = sorted({c for c in active.values()})
    raw_rows, failed = fetch_positions(contracts)

    # 品种级回退：活跃合约在目标日无席位（换月错位）时，按品种取前20多单合计最大的合约
    got_symbols = set()
    for row in raw_rows:
        parsed = parse_contract(str(row.get("合约代码", "")))
        if parsed:
            got_symbols.add(parsed[0])
    for symbol in sorted(set(active) - got_symbols):
        extra = fetch_symbol_positions(symbol)
        if not extra:
            continue
        totals: dict[str, float] = {}
        for row in extra:
            parsed = parse_contract(str(row.get("合约代码", "")))
            if not parsed:
                continue
            totals.setdefault(parsed[1], 0.0)
            if "多头" in str(row.get("持仓类型", "")):
                totals[parsed[1]] += to_float(row.get("成交/持仓量(手)")) or 0.0
        if not totals:
            continue
        best = max(totals, key=lambda code: totals[code])
        print(f"  [info] {symbol} 活跃合约 {active[symbol]} 无当日数据 → 回退 {best}（前20多单合计 {totals[best]:,.0f}）")
        raw_rows.extend(row for row in extra if str(row.get("合约代码", "")).upper() == best)

    merged: dict[tuple[str, str], dict] = {}
    for row in raw_rows:
        parsed = parse_contract(str(row.get("合约代码", "")))
        if not parsed:
            continue
        symbol, contract = parsed
        if symbol in FINANCE_SYMBOLS:
            continue
        broker = clean_broker(row.get("会员简称", ""))
        position_type = str(row.get("持仓类型", ""))
        pos = to_float(row.get("成交/持仓量(手)"))
        chg = to_float(row.get("成交/持仓量变化(手)")) or 0.0
        if not broker or pos is None:
            continue
        slot = merged.setdefault((symbol, broker), {"contract": contract, "long": None, "short": None})
        if "多头" in position_type and slot["long"] is None:
            slot["long"] = (pos, chg)
        elif "空头" in position_type and slot["short"] is None:
            slot["short"] = (pos, chg)

    if not merged:
        print("[error] 未解析出任何持仓行")
        sys.exit(2)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    position_rows = []
    for (symbol, broker), slot in sorted(merged.items()):
        long_pair = slot["long"] or (0.0, 0.0)
        short_pair = slot["short"] or (0.0, 0.0)
        position_rows.append(derive_flow({
            "symbol": symbol, "contract": slot["contract"], "broker": broker,
            "long_pos": long_pair[0], "long_chg": long_pair[1],
            "short_pos": short_pair[0], "short_chg": short_pair[1],
            "date": iso_date,
        }))

    out_positions = OUT_DIR / f"fiona_main_position_rows_{RUN_DATE}.csv"
    with out_positions.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=POSITION_CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(position_rows)

    # seat_flow 金额聚合
    nominal = load_nominal_value_per_lot()
    brokers_out: dict[str, list[dict]] = {}
    for broker in SEAT_FLOW_BROKERS:
        rows_out = []
        for (symbol, name), slot in merged.items():
            if name != broker:
                continue
            net_chg = (slot["long"][1] if slot["long"] else 0.0) - (slot["short"][1] if slot["short"] else 0.0)
            if net_chg == 0:
                continue
            value_per_lot = nominal.get(symbol)
            if not value_per_lot:
                continue
            rows_out.append({
                "variety": VARIETY_NAMES.get(symbol, symbol),
                "symbol": symbol,
                "netValueChange": round(net_chg * value_per_lot),
            })
        if rows_out:
            rows_out.sort(key=lambda r: r["netValueChange"], reverse=True)
            brokers_out[broker] = rows_out

    missing = [b for b in SEAT_FLOW_BROKERS if b not in brokers_out]
    payload = {
        "date": iso_date,
        "fetchedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": "繁微 Fiona futures_market_data（交易所前20席位）× 东方财富保证金表名义价值",
        "brokers": brokers_out,
    }
    if missing:
        payload["failures"] = [f"{b}: 未进入交易所前20排行" for b in missing]
    out_flow = OUT_DIR / f"seat_flow_amount_{RUN_DATE}.json"
    out_flow.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    symbols_covered = sorted({r["symbol"] for r in position_rows})
    print(f"out={out_positions} | 持仓行 {len(position_rows)}（品种 {len(symbols_covered)} × 经纪商 {len({r['broker'] for r in position_rows})}）")
    print(f"out={out_flow} | 席位 {len(brokers_out)}/8")
    print(f"[info] 覆盖品种: {','.join(symbols_covered)}")
    if failed:
        print(f"[warn] 未返回数据的合约 {len(failed)}: {','.join(sorted(set(failed)))}")

    if "--verify" in sys.argv:
        print("\n=== 锚点校验 ===")
        for symbol, broker in (("CU", "国泰君安"), ("CU", "中信期货"), ("MA", "国泰君安"), ("I", "中信期货")):
            for row in position_rows:
                if row["symbol"] == symbol and row["broker"] == broker:
                    print(f"  {symbol} {row['contract']} {broker}: 多{row['long_pos']:g}/{row['long_chg']:+g} "
                          f"空{row['short_pos']:g}/{row['short_chg']:+g} net={row['net_pos']:g} flow={row['flow_score']:g}")


if __name__ == "__main__":
    main()
