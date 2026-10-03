# -*- coding: utf-8 -*-
"""akshare 席位持仓排行 → 网站席位数据（2026-09-21 迁移：替代 tdx_futures_deep_info，零 MCP quota）。

背景：tdx-connector 逐品种查持仓排行需要每天 ~63 次 MCP 调用（外加行情 60 次），
日更场景下必然触发 quota 上限。本脚本改用 akshare 直连三所官方数据，本地无限次调用。

覆盖与接口：
    上期所  ak.get_shfe_rank_table(date)            -> {合约: DataFrame}
    郑商所  ak.get_rank_table_czce(date)            -> {品种/合约: DataFrame}
    广期所  ak.futures_gfex_position_rank(date)     -> {合约: DataFrame}
    大商所  ❌ 不可用：akshare 两条路径失效（futures_dce_position_rank 需本地 zip、
            get_dce_rank_table 已废弃），DCE 官网 memberDealPosi/batchDownload 被
            WAF 拦截（HTTP 412 + JS 挑战，requests/curl_cffi 均无法绕过），
            新浪 futures_hold_pos_sina 不覆盖大商所（返回空模板）。
            替代方案见 docs/daily-data-update-handoff.md「大商所缺口」小节。

每所返回的列名一致：long_party_name / long_open_interest / long_open_interest_chg /
short_party_name / short_open_interest / short_open_interest_chg / vol / vol_chg /
rank / symbol / variety。经纪商名带“（代客）”等后缀，需清洗后与 SEAT_FLOW_BROKERS 对齐。

输出（schema 与 fetch_tdx_seat_rankings.py 完全一致，下游零改动）：
    data/akshare_main_position_rows_<date>.csv   symbol,contract,broker,long_pos,long_chg,short_pos,short_chg,date
    data/seat_flow_amount_<date>.json            8 家经纪商净流动金额

用法：
    REPORT_DATE=20260921 python scripts/fetch_akshare_seat_rankings.py
    验证（不落盘到 data/）：REPORT_DATE=20260921 AKSEAT_OUT_DIR=tmp/akshare_seat python scripts/fetch_akshare_seat_rankings.py
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
RUN_DATE = os.environ.get("REPORT_DATE", "").strip()
OUT_DIR = Path(os.environ["AKSEAT_OUT_DIR"]) if os.environ.get("AKSEAT_OUT_DIR") else ROOT / "data"
MARGIN_REF = ROOT / "data" / "margin_reference.csv"
MX_RAW_DIR = ROOT / "data" / "mx_raw"

# 主力合约覆盖：SYM:CONTRACT 逗号分隔，CONTRACT 按 4 位写法（如 MA2611）。
# 用途：本脚本按「前20持仓合计最大」选主力，而权威主力合约来自行情源（按成交量），
# 换月期两者会分歧（2026-09-24 实测 MA/RM/SM 分歧）。当本脚本作为回退源补
# 现役源的缺口时，必须显式覆盖成行情源的主力合约，否则 build 的席位证据复核
# 会因合约不匹配而失败。
CONTRACT_OVERRIDE_RAW = os.environ.get("AKSEAT_CONTRACT_OVERRIDE", "").strip()


def parse_contract_override(text: str) -> dict[str, str]:
    """'MA:MA2611,RM:RM2611' → {'MA': 'MA611', 'RM': 'RM611'}（转为郑商所 3 位写法）。"""
    overrides: dict[str, str] = {}
    for item in text.split(","):
        item = item.strip()
        if not item or ":" not in item:
            continue
        symbol, contract = (part.strip() for part in item.split(":", 1))
        match = re.fullmatch(r"([A-Za-z]+)2(\d{3})", contract)
        overrides[symbol.upper()] = f"{match.group(1)}{match.group(2)}" if match else contract
    return overrides

# 席位/品种口径唯一来源：config/seat_universe.yaml
import ts_config  # noqa: E402

# 与 fetch_tdx_seat_rankings.py / fetch_seat_flow.py 保持同一份经纪商名单
SEAT_FLOW_FOREIGN = ts_config.seat_flow_foreign()
SEAT_FLOW_DOMESTIC = ts_config.seat_flow_domestic()
SEAT_FLOW_BROKERS = SEAT_FLOW_FOREIGN + SEAT_FLOW_DOMESTIC

# 金融期货不入商品席位统计（与 build 层 SEAT_FLOW_EXCLUDED_SYMBOLS 一致）
FINANCE_SYMBOLS = ts_config.finance_symbols()

VARIETY_NAMES: dict[str, str] = {}


# 输出列与 qhkch 时代 CSV 完全一致（下游 build 的 netLong/netShort 与 flow_score 派生零改动）
POSITION_CSV_COLUMNS = [
    "symbol", "contract", "broker", "long_pos", "long_chg", "short_pos", "short_chg",
    "net_pos", "flow_score", "add_long", "reduce_long", "add_short", "reduce_short", "date",
]


def derive_flow(row: dict) -> dict:
    """派生净持仓与资金流字段（口径与 fetch_seat_flow / 机构报告 add_flow_columns 一致）。

    add_long = max(多单增减, 0)，reduce_long = max(-多单增减, 0)，空单同理；
    bull_flow = add_long + reduce_short，bear_flow = reduce_long + add_short；
    flow_score = bull_flow - bear_flow。
    """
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


def norm_key(key: str) -> str:
    return re.sub(r"[_\s]", "", str(key)).upper()


def to_float(value: object) -> float | None:
    text = str(value).replace(",", "").replace("%", "").strip()
    if text in ("", "-", "--", "None", "nan", "\t"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def clean_broker(raw: object) -> str:
    """'国泰君安（代客）' → '国泰君安'；'国泰君安期货' → '国泰君安'（对齐 SEAT_FLOW_BROKERS）。"""
    name = re.sub(r"[（(].*?[）)]", "", str(raw)).strip()
    for broker in SEAT_FLOW_BROKERS:
        if name == broker or name == f"{broker}期货" or name.startswith(broker):
            return broker
    return name


def parse_contract(code: str) -> tuple[str, str] | None:
    """'cu2701' → ('CU', 'CU2701')；品种级代码（'AP'）返回 None。"""
    match = re.fullmatch(r"([A-Za-z]{1,3})(\d{3,4})", str(code).strip())
    if not match:
        return None
    return match.group(1).upper(), match.group(0).upper()


def contract_ym(code: str) -> tuple[int, int] | None:
    """'CU2611' → (2026, 11)；郑商所 3 位 'MA701' → (2027, 1)。"""
    match = re.fullmatch(r"[A-Za-z]{1,3}(\d{3,4})", str(code).strip())
    if not match:
        return None
    digits = match.group(1)
    if len(digits) == 4:
        return 2000 + int(digits[:2]), int(digits[2:])
    return 2020 + int(digits[0]), int(digits[1:])


def load_nominal_value_per_lot() -> dict[str, float]:
    """symbol → 名义价值每手（margin_per_lot / margin_rate）。"""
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


def pick_main_by_rank(
    oi_sums: dict[tuple[str, str], float],
    now_ym: tuple[int, int],
) -> dict[str, str]:
    """主力合约 = 前20多空持仓合计最大者（排除交割月）。

    交易所排行自带官方持仓口径，跨所自洽，不依赖行情源的合约判定
    （新浪主力与交易所 OI 口径偶有分歧，如 CU2610 vs CU2611）。
    """
    best: dict[str, tuple[float, str]] = {}
    for (symbol, contract), total in oi_sums.items():
        if symbol in FINANCE_SYMBOLS:
            continue
        ym = contract_ym(contract)
        if ym and ym <= now_ym:
            continue
        current = best.get(symbol)
        if current is None or total > current[0]:
            best[symbol] = (total, contract)
    return {symbol: contract for symbol, (_, contract) in best.items()}


def iter_frames(block: object) -> list[tuple[str, object]]:
    """akshare 各接口统一返回 {代码: DataFrame}。"""
    if isinstance(block, dict):
        return [(str(k), v) for k, v in block.items() if hasattr(v, "columns")]
    return []


def harvest(
    block: object,
    rows: list[dict],
    exchange: str,
    oi_sums: dict[tuple[str, str], float],
) -> None:
    """把一所的 {合约: DataFrame} 归一化为持仓行；并累计各合约前20持仓合计（用于选主力）。"""
    for key, frame in iter_frames(block):
        if len(frame) == 0:
            continue
        sample = frame.iloc[0].to_dict()
        code = str(sample.get("symbol") or key).strip().upper()
        parsed = parse_contract(code)
        if not parsed:
            continue  # 品种级汇总行（郑商所 'MA'），非具体合约
        symbol, contract = parsed
        if symbol in FINANCE_SYMBOLS:
            continue
        total = 0.0
        for _, record in frame.iterrows():
            item = record.to_dict()
            long_name = clean_broker(item.get("long_party_name") or "")
            short_name = clean_broker(item.get("short_party_name") or "")
            long_pos = to_float(item.get("long_open_interest"))
            short_pos = to_float(item.get("short_open_interest"))
            total += (long_pos or 0.0) + (short_pos or 0.0)
            for name, pos, chg_key in (
                ("long", long_pos, "long_open_interest_chg"),
                ("short", short_pos, "short_open_interest_chg"),
            ):
                row_name = long_name if name == "long" else short_name
                if not row_name or pos is None:
                    continue
                rows.append({
                    "exchange": exchange,
                    "symbol": symbol,
                    "contract": contract,
                    "broker": row_name,
                    "rank_type": name,
                    "pos": pos,
                    "chg": to_float(item.get(chg_key)) or 0.0,
                })
        if total > 0:
            oi_sums[(symbol, contract)] = oi_sums.get((symbol, contract), 0.0) + total


def harvest_dce_raw(rows: list[dict], oi_sums: dict[tuple[str, str], float], status: dict[str, str]) -> None:
    """东财妙想原始返回（Agent 会话内落盘）→ 大商所持仓行。

    DCE 无本地可用源（官网 WAF 412、akshare 两条路径失效、新浪不覆盖），
    改走 mx-ds-mcp（东财妙想，金融机构数据连接器）：每合约多单前10 + 空单前10。
    原始文件由 Agent 落盘为 data/mx_raw/dce_seat_rankings_<date>.json：
        {"date": "20260921", "contracts": [
            {"contract": "I2701",
             "long":  [{"broker": "中信期货（代客）", "pos": "43206", "chg": "143"}, ...],
             "short": [{"broker": "国泰君安（代客）", "pos": "59274", "chg": "-4513"}, ...]}, ...]}
    """
    path = MX_RAW_DIR / f"dce_seat_rankings_{RUN_DATE}.json"
    if not path.is_file():
        status["DCE"] = f"无原始文件（{path.name} 未落盘，需 Agent 调东财妙想）"
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        status["DCE"] = f"原始文件解析失败（{type(exc).__name__}）"
        return

    added = 0
    contracts = payload.get("contracts", [])
    for item in contracts if isinstance(contracts, list) else []:
        parsed = parse_contract(str(item.get("contract", "")))
        if not parsed:
            continue
        symbol, contract = parsed
        if symbol in FINANCE_SYMBOLS:
            continue
        total = 0.0
        for rank_type in ("long", "short"):
            entries = item.get(rank_type) or []
            for entry in entries if isinstance(entries, list) else []:
                broker = clean_broker(entry.get("broker", ""))
                pos = to_float(entry.get("pos"))
                if not broker or pos is None:
                    continue
                rows.append({
                    "exchange": "DCE",
                    "symbol": symbol,
                    "contract": contract,
                    "broker": broker,
                    "rank_type": rank_type,
                    "pos": pos,
                    "chg": to_float(entry.get("chg")) or 0.0,
                })
                added += 1
                total += pos
        if total > 0:
            oi_sums[(symbol, contract)] = oi_sums.get((symbol, contract), 0.0) + total
    status["DCE"] = f"OK（东财妙想 {len(contracts)} 合约 / {added} 行，前10口径）" if added else "空（原始文件无有效行）"


def fetch_all() -> tuple[list[dict], dict[tuple[str, str], float], dict[str, str]]:
    import akshare as ak

    rows: list[dict] = []
    oi_sums: dict[tuple[str, str], float] = {}
    status: dict[str, str] = {}

    for label, exchange, fn in (
        ("上期所", "SHFE", lambda: ak.get_shfe_rank_table(date=RUN_DATE)),
        ("郑商所", "CZCE", lambda: ak.get_rank_table_czce(date=RUN_DATE)),
        ("广期所", "GFEX", lambda: ak.futures_gfex_position_rank(date=RUN_DATE)),
        ("大商所", "DCE", lambda: ak.futures_dce_position_rank(date=RUN_DATE)),
    ):
        try:
            block = fn()
            count_before = len(rows)
            harvest(block, rows, exchange, oi_sums)
            groups = len(iter_frames(block))
            harvested = len(rows) - count_before
            if harvested:
                status[exchange] = f"OK（{groups} 组 / {harvested} 行）"
            else:
                status[exchange] = f"空（{groups} 组，未解析出持仓行）"
        except Exception as exc:  # noqa: BLE001 — 单所失败不阻断其余交易所
            status[exchange] = f"失败（{type(exc).__name__}: {str(exc)[:80]}）"
        print(f"  {label}({exchange}): {status[exchange]}")
    if not status.get("DCE", "").startswith("OK"):
        harvest_dce_raw(rows, oi_sums, status)
        print(f"  大商所(DCE 东财妙想): {status['DCE']}")
    return rows, oi_sums, status


def main() -> None:
    if not RUN_DATE:
        print("[error] 需指定 REPORT_DATE=YYYYMMDD")
        sys.exit(2)

    iso_date = f"{RUN_DATE[:4]}-{RUN_DATE[4:6]}-{RUN_DATE[6:]}"
    now_ym = (int(RUN_DATE[:4]), int(RUN_DATE[4:6]))
    print(f"[info] akshare 席位排行抓取 date={RUN_DATE}")
    raw_rows, oi_sums, status = fetch_all()
    if not raw_rows:
        print("[error] 所有交易所均未取到数据")
        sys.exit(2)

    targets = pick_main_by_rank(oi_sums, now_ym)
    print(f"[info] 主力合约（前20持仓合计最大）: {len(targets)} 品种")
    overrides = parse_contract_override(CONTRACT_OVERRIDE_RAW)
    for symbol, contract in overrides.items():
        available = {c for (sym, c) in oi_sums if sym == symbol}
        if contract not in available:
            print(f"[warn] 覆盖失败 {symbol} → {contract}：该合约不在当日排行中"
                  f"（可选 {','.join(sorted(available)) or '无'}）")
            continue
        print(f"[info] 合约覆盖 {symbol}: {targets.get(symbol, '-')} → {contract}")
        targets[symbol] = contract
    nominal = load_nominal_value_per_lot()

    merged: dict[tuple[str, str], dict] = {}
    for row in raw_rows:
        symbol = row["symbol"]
        if symbol not in targets or row["contract"] != targets[symbol]:
            continue
        slot = merged.setdefault((symbol, row["broker"]), {"contract": row["contract"], "long": None, "short": None})
        if row["rank_type"] == "long" and slot["long"] is None:
            slot["long"] = (row["pos"], row["chg"])
        elif row["rank_type"] == "short" and slot["short"] is None:
            slot["short"] = (row["pos"], row["chg"])

    if not merged:
        print("[error] 未匹配到任何主力合约持仓行")
        sys.exit(2)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    position_rows: list[dict] = []
    for (symbol, broker), slot in sorted(merged.items()):
        long_pair = slot["long"] or (0.0, 0.0)
        short_pair = slot["short"] or (0.0, 0.0)
        position_rows.append(derive_flow({
            "symbol": symbol, "contract": slot["contract"], "broker": broker,
            "long_pos": long_pair[0], "long_chg": long_pair[1],
            "short_pos": short_pair[0], "short_chg": short_pair[1],
            "date": iso_date,
        }))

    out_positions = OUT_DIR / f"akshare_main_position_rows_{RUN_DATE}.csv"
    with out_positions.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=POSITION_CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(position_rows)

    # ---- seat_flow 金额聚合（8 家经纪商，margin_reference 名义价值加权）----
    brokers_out: dict[str, list[dict]] = {}
    for broker in SEAT_FLOW_BROKERS:
        rows_out = []
        for (symbol, name), slot in merged.items():
            if name != broker:
                continue
            net_chg_lots = (slot["long"][1] if slot["long"] else 0.0) - (slot["short"][1] if slot["short"] else 0.0)
            if net_chg_lots == 0:
                continue
            value_per_lot = nominal.get(symbol)
            if not value_per_lot:
                continue
            rows_out.append({
                "variety": VARIETY_NAMES.get(symbol, symbol),
                "symbol": symbol,
                "netValueChange": round(net_chg_lots * value_per_lot),
            })
        if rows_out:
            rows_out.sort(key=lambda r: r["netValueChange"], reverse=True)
            brokers_out[broker] = rows_out

    missing = [b for b in SEAT_FLOW_BROKERS if b not in brokers_out]
    payload = {
        "date": iso_date,
        "fetchedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": "akshare 交易所持仓排行（SHFE/CZCE/GFEX）× 东方财富保证金表名义价值",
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
    if "DCE" in status and not status["DCE"].startswith("OK"):
        print(f"[warn] 大商所缺口: {status['DCE']} — 见脚本 docstring 的替代方案")


if __name__ == "__main__":
    main()
