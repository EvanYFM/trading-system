# -*- coding: utf-8 -*-
"""通达信持仓排行 → 网站席位数据转换器（数据源迁移 2026-09-22，退役 qhkch cookie 链路）。

上游：Agent 在会话中逐品种调用 tdx_futures_deep_info（query="<SYM> <date> 持仓排行"），
把原始返回落盘为 data/tdx_raw/seat_rankings/<SYM>_<date>.json。

tdx 排行口径（交易所权威，与 qhkch 同源）：
    955001 = 成交量排行、955002 = 多头排行（持买单量）、955003 = 空头排行（持卖单量）
    每行：member_name（会员/经纪商）、position_or_volume（持仓手数）、change_amount（较昨增减）

本脚本职责：
1. 解析每品种前 20 多头榜 / 空头榜，按 (broker, symbol) 合成持仓行 —— 列与
   qhkch_main_position_rows 兼容：symbol,contract,broker,long_pos,long_chg,
   short_pos,short_chg,date；
2. 输出 data/tdx_main_position_rows_<date>.csv，供 generate_institutional_seat_report.py
   以 SEAT_ROWS_SOURCE=tdx 直接消费（add_flow_columns 派生逻辑零改动）；
3. 聚合席位大资金动向 8 家经纪商的品种净流动金额，输出 data/seat_flow_amount_<date>.json
   （schema 与 fetch_seat_flow.py 一致，build_seat_flow 零改动）。
   金额 = 净持仓变化手数 × 名义价值每手；名义价值每手 = margin_per_lot / margin_rate
   （来自东方财富保证金表 data/margin_reference.csv）。

口径差异（相对 qhkch 经纪商页）：tdx 只有交易所前 20 排行，榜外经纪商无数据；
qhkch 经纪商页覆盖榜外持仓。关注名单中头部经纪商基本常驻前 20，尾部小所
（大地、宝城等）可能缺行——属预期，不做榜外补数。

用法：
    REPORT_DATE=20260921 python scripts/fetch_tdx_seat_rankings.py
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
RAW_DIR = Path(os.environ["TDX_SEAT_RAW_DIR"]) if os.environ.get("TDX_SEAT_RAW_DIR") else ROOT / "data" / "tdx_raw" / "seat_rankings"
OUT_DIR = Path(os.environ["TDX_OUT_DIR"]) if os.environ.get("TDX_OUT_DIR") else ROOT / "data"
MARGIN_REF = ROOT / "data" / "margin_reference.csv"

# 席位/品种口径唯一来源：config/seat_universe.yaml
import ts_config  # noqa: E402

# fetch_seat_flow.py 的席位分组（外资 + 内资）
SEAT_FLOW_FOREIGN = ts_config.seat_flow_foreign()
SEAT_FLOW_DOMESTIC = ts_config.seat_flow_domestic()
SEAT_FLOW_BROKERS = SEAT_FLOW_FOREIGN + SEAT_FLOW_DOMESTIC

# 交易所前 20 排行中需要排除的金融品种（与 build 层 SEAT_FLOW_EXCLUDED_SYMBOLS 一致）
FINANCE_SYMBOLS = ts_config.finance_symbols()

# 品种名映射（structure 页品种名 → 代码，fetch_seat_flow.py 同款，用于 seat_flow 输出）
VARIETY_NAMES: dict[str, str] = {}


def norm_key(key: str) -> str:
    return re.sub(r"[_\s]", "", str(key)).upper()


def pick(row: dict, candidates: list[str]) -> str:
    flat = {norm_key(k): v for k, v in row.items()}
    for cand in candidates:
        value = flat.get(cand)
        if value not in (None, "", "\t"):
            return str(value).strip()
    return ""


def to_float(text: str) -> float | None:
    text = str(text).replace(",", "").strip()
    if text in ("", "\t", "--", "None"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def extract_result_set_rows(payload: object) -> list[dict] | None:
    """tdx 真实结构：data.result_sets = [position_rankings(无chg), position_change_rankings(带chg), net_position_rankings]。

    优先取带 change_amount 的 position_change_rankings（id 含 change）；
    缺失时回退为其余集合全部行。非该结构返回 None 交给通用逻辑。
    """
    if not isinstance(payload, dict):
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    sets = data.get("result_sets") if isinstance(data, dict) else None
    if not isinstance(sets, list):
        return None
    rows: list[dict] = []
    for s in sets:
        if isinstance(s, dict) and "change" in str(s.get("id", "")).lower() and isinstance(s.get("rows"), list):
            rows.extend(r for r in s["rows"] if isinstance(r, dict))
    if rows:
        return rows
    for s in sets:
        if isinstance(s, dict) and isinstance(s.get("rows"), list):
            rows.extend(r for r in s["rows"] if isinstance(r, dict))
    return rows or None


def extract_rows(payload: object) -> list[dict]:
    """宽容提取行数组：优先 tdx result_sets（change 榜），否则递归寻找最深的 dict 列表。"""
    preferred = extract_result_set_rows(payload)
    if preferred is not None:
        return preferred
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        # 优先级：明确的排行键 → 通用键 → 深度递归
        for key in ("rankings", "rows", "data", "list", "records", "table", "answer"):
            inner = payload.get(key)
            if isinstance(inner, list):
                return [r for r in inner if isinstance(r, dict)]
            if isinstance(inner, dict):
                result = extract_rows(inner)
                if result:
                    return result
            if isinstance(inner, str) and key == "answer" and ("|" in inner):
                return parse_markdown_table(inner)
    return []


def parse_markdown_table(text: str) -> list[dict]:
    """解析 tdx 自然语言返回中的 markdown 表格（| 会员名称 | ... |）为行字典。"""
    rows: list[dict] = []
    header: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        if not header:
            header = cells
            continue
        if len(cells) == len(header):
            rows.append(dict(zip(header, cells)))
    return rows


RANK_TYPE_MAP = {
    "955002": "long",
    "955003": "short",
    "955001": "volume",
    "多头": "long", "多单": "long", "持买单量": "long", "持买仓量": "long",
    "空头": "short", "空单": "short", "持卖单量": "short", "持卖仓量": "short",
    "成交量": "volume",
}


def classify_rank_type(row: dict) -> str | None:
    text = " ".join(str(v) for v in row.values())
    code = pick(row, ["RANKTYPECODE", "RANKTYPE", "TYPECODE"])
    if code in RANK_TYPE_MAP:
        return RANK_TYPE_MAP[code]
    if "持买单" in text or "多头持仓" in text or "多单量排名" in text:
        return "long"
    if "持卖单" in text or "空头持仓" in text or "空单量排名" in text:
        return "short"
    return None


def parse_contract(code: str) -> tuple[str, str] | None:
    """'rb2610' → ('RB', 'rb2610')"""
    match = re.fullmatch(r"([A-Za-z]{1,3})(\d{3,4})", str(code).strip())
    if not match:
        return None
    return match.group(1).upper(), match.group(0)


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


def collect_symbol_files() -> list[Path]:
    files = sorted(RAW_DIR.glob(f"*_{RUN_DATE}.json"))
    if not files:
        files = sorted(RAW_DIR.glob("*.json"))
    return files


def main() -> None:
    global RUN_DATE
    if not RAW_DIR.is_dir():
        print(f"[error] 未找到原始排行目录 {RAW_DIR}")
        print("        请先在会话中逐品种调用 tdx_futures_deep_info（'<SYM> <date> 持仓排行'）")
        print("        并把返回落盘为 data/tdx_raw/seat_rankings/<SYM>_<date>.json")
        sys.exit(2)

    files = collect_symbol_files()
    if not files:
        print("[error] 原始排行目录为空")
        sys.exit(2)

    nominal = load_nominal_value_per_lot()
    iso_date = f"{RUN_DATE[:4]}-{RUN_DATE[4:6]}-{RUN_DATE[6:]}"
    # (symbol, broker) → {"long": (pos, chg), "short": (pos, chg), "contract": ...}
    merged: dict[tuple[str, str], dict] = {}
    skipped: list[str] = []

    for path in files:
        symbol_hint = ""
        match = re.match(r"([A-Za-z0-9]+)_\d{8}", path.stem)
        if match:
            symbol_hint = match.group(1).upper()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[warn] {path.name} 解析失败: {exc}")
            skipped.append(path.stem)
            continue

        for row in extract_rows(payload):
            rank_type = classify_rank_type(row)
            if rank_type not in ("long", "short"):
                continue
            member = pick(row, ["MEMBERNAME", "BROKERNAME", "MEMBER", "BROKER", "会员简称", "会员名称", "经纪商"])
            if not member:
                continue
            pos = to_float(pick(row, ["POSITIONORVOLUME", "POSITION", "VOLUME", "持仓量", "持买仓量", "持卖仓量", "持仓"]))
            chg = to_float(pick(row, ["CHANGEAMOUNT", "CHANGE", "增减", "较昨增减", "增减量"]))
            if pos is None:
                continue
            # 品种与合约：优先行内字段；tdx 真实行无合约字段，退化为文件名品种 hint
            code = pick(row, ["CONTRACT", "CODE", "INSTRUMENTID", "合约", "合约代码"]) or symbol_hint
            parsed = parse_contract(code)
            if parsed:
                symbol, contract = parsed
            elif re.fullmatch(r"[A-Za-z]{1,3}", code):
                # 行内只有品种（无合约月份）：品种=hint，合约稍后从主力行情 CSV 补齐
                symbol, contract = code.upper(), ""
            else:
                continue
            if symbol in FINANCE_SYMBOLS:
                continue
            key = (symbol, member)
            slot = merged.setdefault(key, {"contract": contract, "long": None, "short": None})
            if rank_type == "long" and slot["long"] is None:
                slot["long"] = (pos, chg or 0.0)
            elif rank_type == "short" and slot["short"] is None:
                slot["short"] = (pos, chg or 0.0)

    if not merged:
        print("[error] 未解析出任何持仓行，请检查原始数据结构（rank_type/member_name 字段）")
        sys.exit(2)

    # 合约列补齐：tdx 排行行内无合约代码，从主力行情 CSV（tdx → sina_quhe 回退）取主连合约
    contract_by_symbol: dict[str, str] = {}
    for quote_name in (f"tdx_main_quotes_{RUN_DATE}.csv", f"sina_quhe_main_quotes_{RUN_DATE}.csv"):
        quote_path = OUT_DIR / quote_name
        if quote_path.is_file():
            with quote_path.open("r", encoding="utf-8-sig", newline="") as handle:
                for qrow in csv.DictReader(handle):
                    sym = (qrow.get("symbol") or "").strip().upper()
                    con = (qrow.get("contract") or "").strip()
                    if sym and con and sym not in contract_by_symbol:
                        contract_by_symbol[sym] = con
            break
    for (symbol, _broker), slot in merged.items():
        if not slot["contract"]:
            slot["contract"] = contract_by_symbol.get(symbol, "")
    unfilled = sorted({s for (s, _b), sl in merged.items() if not sl["contract"]})
    if unfilled:
        print(f"[warn] {len(unfilled)} 个品种无主力行情可补合约列: {','.join(unfilled)}")

    position_rows: list[dict] = []
    for (symbol, broker), slot in sorted(merged.items()):
        long_pair = slot["long"] or (0.0, 0.0)
        short_pair = slot["short"] or (0.0, 0.0)
        position_rows.append({
            "symbol": symbol,
            "contract": slot["contract"],
            "broker": broker,
            "long_pos": long_pair[0],
            "long_chg": long_pair[1],
            "short_pos": short_pair[0],
            "short_chg": short_pair[1],
            "date": iso_date,
        })

    out_positions = OUT_DIR / f"tdx_main_position_rows_{RUN_DATE}.csv"
    with out_positions.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "symbol", "contract", "broker", "long_pos", "long_chg", "short_pos", "short_chg", "date",
        ])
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
            variety = VARIETY_NAMES.get(symbol, symbol)
            rows_out.append({
                "variety": variety,
                "symbol": symbol,
                "netValueChange": round(net_chg_lots * value_per_lot),
            })
        if rows_out:
            rows_out.sort(key=lambda r: r["netValueChange"], reverse=True)
            brokers_out[broker] = rows_out

    missing_brokers = [b for b in SEAT_FLOW_BROKERS if b not in brokers_out]
    payload = {
        "date": iso_date,
        "fetchedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": "tdx_futures_deep_info 持仓排行 × 东方财富保证金表名义价值",
        "brokers": brokers_out,
    }
    if missing_brokers:
        payload["failures"] = [f"{b}: 未进入交易所前20排行（tdx 口径无榜外数据）" for b in missing_brokers]
    out_flow = OUT_DIR / f"seat_flow_amount_{RUN_DATE}.json"
    out_flow.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"out={out_positions} | 持仓行 {len(position_rows)}（品种 {len({r['symbol'] for r in position_rows})} × 经纪商 {len({r['broker'] for r in position_rows})}）")
    print(f"out={out_flow} | 席位 {len(brokers_out)}/8" + (f" | 榜外缺失: {','.join(missing_brokers)}" if missing_brokers else ""))
    if skipped:
        print(f"[warn] 解析失败文件: {','.join(skipped)}")


if __name__ == "__main__":
    main()
