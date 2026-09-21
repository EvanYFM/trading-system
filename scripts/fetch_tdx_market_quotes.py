# -*- coding: utf-8 -*-
"""通达信期货行情 → 网站行情 CSV 转换器（数据源迁移 2026-09-22）。

上游：Agent 在会话中调用 tdx_futures_quotes（整市场列表，setDomain=28/29/30/47/66，
subCode=""，wantNum=500），把原始返回落盘为 data/tdx_raw/futures_quotes_<date>.json：
    {"date": "20260921", "fetchedAt": "...", "domains": {"28": {"rows": [...]}, ...}}

本脚本职责：
1. 解析各市场合约行情（宽容字段名匹配，兼容后续 tdx 返回结构微调）；
2. 每品种识别主力合约（排除 EXCLUDED_SYMBOLS；剔除交割月；持仓量最大优先，
   平手取成交量，再平手取远月）；
3. 输出 data/tdx_main_quotes_<date>.csv —— 列与 sina_quhe_main_quotes 完全兼容，
   build_research_dashboard.py 的 quote_index 零改动消费；
4. 输出 data/ths_main_quotes_<date>.csv（marketFlow 行：OI/仓差/量/额 + 区间涨幅），
   区间涨幅从 data/tdx_raw/kline/<SYM>_<date>.json（主力日线，Agent 落盘）计算，
   缺历史时留空（与 2026-09-18 退化行为一致）。

用法：
    REPORT_DATE=20260921 python scripts/fetch_tdx_market_quotes.py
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
RAW_DIR = Path(os.environ["TDX_RAW_DIR"]) if os.environ.get("TDX_RAW_DIR") else ROOT / "data" / "tdx_raw"
OUT_DIR = Path(os.environ["TDX_OUT_DIR"]) if os.environ.get("TDX_OUT_DIR") else ROOT / "data"

# 与 build_research_dashboard.py 保持一致（2026-09-17 品种纳入规则）
EXCLUDED_SYMBOLS = {
    "IC", "IF", "IH", "IM", "T", "TF", "TL", "TS", "CS",
    "AD", "PL", "RR", "CY", "OP", "RS",
    "PF", "PR", "BC",
    # tdx 首跑（2026-09-21）新增可见品种：是否纳入网站宇宙待用户确认，先排除保持与 0921 口径一致
    "SC", "EC", "PD", "PT",
}
# 中金所金融期货：网站不纳入
FINANCE_DOMAINS = {"47"}
DOMAIN_MARKET = {"28": "郑商所", "29": "大商所", "30": "上期所", "66": "广期所", "47": "中金所"}

# margin_reference 提供 symbol→variety 中文名映射（东方财富保证金表，每日已更新）
MARGIN_REF = ROOT / "data" / "margin_reference.csv"

QUOTE_CSV_COLUMNS = [
    "symbol", "variety", "contract", "market", "source_date",
    "open", "high", "low", "close", "change_pct", "change_amount",
    "volume", "turnover", "amplitude_pct", "source", "source_url",
    "validation_status", "status",
]
THS_CSV_COLUMNS = [
    "symbol", "contract", "status", "source_date",
    "close", "change_pct", "return_10d", "return_20d", "return_30d",
    "monthly_return", "volume", "turnover", "open_interest",
    "open_interest_change", "open_interest_change_pct", "capital_flow", "source",
]


def norm_key(key: str) -> str:
    return re.sub(r"[_\s]", "", str(key)).upper()


def pick(row: dict, candidates: list[str]) -> str:
    """按候选键名宽容取值（大小写/下划线不敏感）。"""
    flat = {norm_key(k): v for k, v in row.items()}
    for cand in candidates:
        value = flat.get(cand)
        if value not in (None, "", "\t"):
            return str(value).strip()
    return ""


def to_float(text: str) -> float | None:
    text = str(text).replace(",", "").replace("%", "").strip()
    if text in ("", "\t", "--", "None"):
        return None
    # 防御科学计数/带单位
    try:
        return float(text)
    except ValueError:
        return None


def parse_contract(code: str) -> tuple[str, int] | None:
    """'rb2610' / 'RB2610' → ('RB', 2610)；解析失败返回 None。"""
    match = re.fullmatch(r"([A-Za-z]{1,3})(\d{3,4})", str(code).strip())
    if not match:
        return None
    return match.group(1).upper(), int(match.group(2))


def contract_ym(code: str) -> tuple[int, int] | None:
    """'rb2610' → (2026, 10)；'MA610' → (2026, 10)；'i2701' → (2027, 1)。

    4 位数字：前两位年（26→2026），后两位月；3 位数字（郑商所）：首位年（6→2026），后两位月。
    """
    match = re.fullmatch(r"[A-Za-z]{1,3}(\d{3,4})", str(code).strip())
    if not match:
        return None
    digits = match.group(1)
    if len(digits) == 4:
        return 2000 + int(digits[:2]), int(digits[2:])
    return 2020 + int(digits[0]), int(digits[1:])


def load_variety_names() -> dict[str, str]:
    mapping: dict[str, str] = {}
    if MARGIN_REF.is_file():
        with MARGIN_REF.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                symbol = row.get("symbol", "").strip().upper()
                variety = row.get("variety", "").strip()
                if symbol and variety and symbol not in mapping:
                    mapping[symbol] = variety
    return mapping


def extract_rows(payload: object) -> list[dict]:
    """宽容提取行数组：支持 [...]、{"rows": [...]}、{"data": {"rows": [...]}} 等包装。"""
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        for key in ("rows", "data", "list", "records", "table"):
            inner = payload.get(key)
            if isinstance(inner, list):
                return [r for r in inner if isinstance(r, dict)]
            if isinstance(inner, dict):
                result = extract_rows(inner)
                if result:
                    return result
    return []


def extract_name(code: str, row: dict) -> str:
    name = pick(row, ["NAME", "ZQMC", "NAME1", "SECURITYNAME", "INSTRUMENTNAME"])
    if name:
        # "螺纹钢2610" → "螺纹钢"
        return re.sub(r"\d{3,4}$", "", name).strip()
    return code


def pick_main_contract(rows: list[dict], symbol: str, now_ym: tuple[int, int]) -> dict | None:
    """主力合约识别：非交割月（含跨年合约）中持仓量最大；平手取成交量；再平手取远月。"""
    candidates = []
    for row in rows:
        code = pick(row, ["CODE", "OBJ", "SECURITYCODE", "CONTRACTCODE"])
        parsed = parse_contract(code)
        if not parsed or parsed[0] != symbol:
            continue
        ym = contract_ym(code)
        if ym and ym <= now_ym:  # 交割月或已过月（跨年合约如 9 月的 2701 不会被误杀）
            continue
        oi = to_float(pick(row, ["OPENINTEREST", "POSITION", "POSITIONCOUNT", "CJZL", "VOLINSTOCK"])) or 0.0
        vol = to_float(pick(row, ["VOL", "VOLUME", "CJSL"])) or 0.0
        candidates.append((-oi, -vol, ym or (99, 99), row))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[:3])
    return candidates[0][3]


def load_kline_returns(symbol: str) -> dict[str, float | None]:
    """从 data/tdx_raw/kline/<SYM>_<date>.json（主力日线，Agent 落盘）计算区间涨幅。

    期望结构：{"date": ..., "rows": [{"datetime"/"DATE": "20260921", "close": ...}, ...]}
    按日期升序排列后取最近一根为现值。月度涨幅 = 当月首根收盘 → 现值。
    """
    empty = {"return_10d": None, "return_20d": None, "return_30d": None, "monthly_return": None}
    path = RAW_DIR / "kline" / f"{symbol}_{RUN_DATE}.json"
    if not path.is_file():
        return empty
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return empty
    rows = extract_rows(payload)
    series: list[tuple[str, float]] = []
    for row in rows:
        day = pick(row, ["DATETIME", "DATE", "TRADINGDAY", "DAY"])
        close = to_float(pick(row, ["CLOSE", "CLOSEPRICE", "SPJ"]))
        day = re.sub(r"[^\d]", "", day)[:8]
        if len(day) == 8 and close is not None:
            series.append((day, close))
    series.sort(key=lambda item: item[0])
    if not series:
        return empty
    last_day, last_close = series[-1]

    def pct_over(bars: int) -> float | None:
        if len(series) <= bars:
            return None
        base = series[-1 - bars][1]
        return round((last_close / base - 1) * 100, 2) if base else None

    month_prefix = last_day[:6]
    month_first = next((c for d, c in series if d.startswith(month_prefix)), None)
    return {
        "return_10d": pct_over(10),
        "return_20d": pct_over(20),
        "return_30d": pct_over(30),
        "monthly_return": (
            round((last_close / month_first - 1) * 100, 2)
            if month_first else None
        ),
    }


def main() -> None:
    global RUN_DATE
    raw_path = RAW_DIR / f"futures_quotes_{RUN_DATE}.json"
    if not raw_path.is_file():
        candidates = sorted(RAW_DIR.glob("futures_quotes_*.json")) if RAW_DIR.is_dir() else []
        if not candidates:
            print(f"[error] 未找到 tdx 行情原始数据 {raw_path}")
            print("        请先在会话中调用 tdx_futures_quotes（28/29/30/47/66 整市场列表）")
            print("        并将返回落盘为 data/tdx_raw/futures_quotes_<date>.json")
            sys.exit(2)
        raw_path = candidates[-1]
        RUN_DATE = re.search(r"(\d{8})", raw_path.stem).group(1)  # type: ignore[union-attr]
        print(f"[info] 使用最新原始数据: {raw_path.name} (date={RUN_DATE})")

    payload = json.loads(raw_path.read_text(encoding="utf-8"))
    domains = payload.get("domains", {})
    if not isinstance(domains, dict) or not domains:
        print("[error] 原始数据缺少 domains 字段")
        sys.exit(2)

    variety_names = load_variety_names()
    iso_date = f"{RUN_DATE[:4]}-{RUN_DATE[4:6]}-{RUN_DATE[6:]}"
    now_ym = (int(RUN_DATE[:4]), int(RUN_DATE[4:6]))

    by_symbol: dict[str, list[tuple[str, dict]]] = {}
    for domain, block in domains.items():
        rows = extract_rows(block)
        if not rows:
            print(f"[warn] setDomain={domain} 无行")
            continue
        market = DOMAIN_MARKET.get(str(domain), str(domain))
        for row in rows:
            code = pick(row, ["CODE", "OBJ", "SECURITYCODE", "CONTRACTCODE"])
            parsed = parse_contract(code)
            if not parsed:
                continue
            symbol = parsed[0]
            if symbol in EXCLUDED_SYMBOLS or str(domain) in FINANCE_DOMAINS:
                continue
            by_symbol.setdefault(symbol, []).append((market, row))

    quote_rows: list[dict] = []
    ths_rows: list[dict] = []
    for symbol in sorted(by_symbol):
        entries = by_symbol[symbol]
        main_row = pick_main_contract([row for _, row in entries], symbol, now_ym)
        if main_row is None:
            print(f"[warn] {symbol}: 无有效主力合约候选")
            continue
        market = next(m for m, r in entries if r is main_row)
        code = pick(main_row, ["CODE", "OBJ", "SECURITYCODE", "CONTRACTCODE"])

        close = to_float(pick(main_row, ["NOW", "CLOSEPRICE", "SPJ"]))
        # tdx 真实行语义（2026-09-21 实测）：CLOSE=昨结算、NOW=最新价、MGJZC=买价、AVERAGE=均价。
        # ClearPrice 恒为 "0" 是占位字段，绝不能进候选表（pick 取首个命中，会压过 CLOSE）。
        presettle = to_float(pick(main_row, ["PRESETTLE", "PRESETTLEMENTPRICE", "ZJJJ", "YSDJ", "CLOSE"]))
        change_pct = to_float(pick(main_row, ["PERCENT", "ZDF", "CHANGEPERCENT", "PCTCHANGE", "ZDF1"]))
        change_amount = to_float(pick(main_row, ["CHANGE", "ZDE", "CHANGEAMOUNT"]))
        open_ = to_float(pick(main_row, ["OPEN", "KPJ", "OPENPRICE"]))
        high = to_float(pick(main_row, ["HIGH", "ZGJ", "HIGHPRICE", "MAX"]))
        low = to_float(pick(main_row, ["LOW", "ZDJ", "LOWPRICE", "MIN"]))
        volume = to_float(pick(main_row, ["VOL", "VOLUME", "CJSL"]))
        turnover = to_float(pick(main_row, ["AMOUNT", "TURNOVER", "CJJE"]))
        open_interest = to_float(pick(main_row, ["OPENINTEREST", "POSITION", "POSITIONCOUNT", "CJZL", "VOLINSTOCK"]))
        oi_change = to_float(
            pick(main_row, ["OPENINTERESTCHANGE", "CANGCHA", "POSITIONCHANGE", "QYCC"])
        )
        if oi_change is None and open_interest is not None:
            prev_oi = to_float(pick(main_row, ["PREVOLINSTOCK"]))
            if prev_oi is not None:
                oi_change = round(open_interest - prev_oi, 2)

        # tdx 真实行无现成涨跌幅字段（LB=量比），按期货口径自算：现价 vs 昨结算
        if change_pct is None and change_amount is None and close and presettle:
            change_pct = round((close - presettle) / presettle * 100, 4)
            change_amount = round(close - presettle, 4)
        # 涨跌幅兜底：change_amount / 昨结（与新浪"涨跌按前结算"口径一致）
        if change_pct is None and change_amount is not None and presettle:
            change_pct = round(change_amount / presettle * 100, 4)
        # 涨跌额兜底：涨跌幅 × 昨结
        if change_amount is None and change_pct is not None and presettle:
            change_amount = round(change_pct / 100 * presettle, 4)
        # 校验：两者互相推导一致（±0.05 个百分点内）
        validation = "OK"
        if change_pct is not None and change_amount is not None and presettle:
            derived = change_amount / presettle * 100
            validation = "TDX_SETTLE_AGREES" if abs(derived - change_pct) <= 0.05 else "TDX_SETTLE_DIFFERS"

        if close is None or close <= 0 or change_pct is None:
            print(f"[warn] {symbol}: 缺收盘或涨跌幅，跳过")
            continue

        variety = variety_names.get(symbol) or extract_name(code, main_row)
        quote_rows.append({
            "symbol": symbol,
            "variety": variety,
            "contract": code,
            "market": market,
            "source_date": iso_date,
            "open": open_, "high": high, "low": low, "close": close,
            "change_pct": change_pct, "change_amount": change_amount,
            "volume": volume, "turnover": turnover,
            "amplitude_pct": "",
            "source": "通达信期货整市场行情（主力合约）",
            "source_url": "tdx-connector tdx_futures_quotes",
            "validation_status": validation,
            "status": "OK",
        })

        returns = load_kline_returns(symbol)
        oi_change_pct = (
            round(oi_change / open_interest * 100, 2)
            if oi_change is not None and open_interest else None
        )
        ths_rows.append({
            "symbol": symbol,
            "contract": code,
            "status": "OK",
            "source_date": iso_date,
            "close": close, "change_pct": change_pct,
            "return_10d": returns["return_10d"], "return_20d": returns["return_20d"],
            "return_30d": returns["return_30d"], "monthly_return": returns["monthly_return"],
            "volume": volume, "turnover": turnover,
            "open_interest": open_interest,
            "open_interest_change": oi_change,
            "open_interest_change_pct": oi_change_pct,
            # 通达信/iFinD 无同花顺"资金流向"直接等价指标；市场维度资金流信号
            # 由 open_interest_change 体现，席位维度由 seat_flow 保证金加权覆盖。
            "capital_flow": "",
            "source": "通达信期货（主力合约，区间涨幅为主力日线）",
        })

    if not quote_rows:
        print("[error] 未解析出任何品种行情，请检查原始数据结构")
        sys.exit(2)

    quote_path = OUT_DIR / f"tdx_main_quotes_{RUN_DATE}.csv"
    with quote_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=QUOTE_CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(quote_rows)

    ths_path = OUT_DIR / f"ths_main_quotes_{RUN_DATE}.csv"
    with ths_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=THS_CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(ths_rows)

    kline_missing = [r["symbol"] for r in ths_rows if r["return_10d"] is None]
    print(f"out={quote_path} | 品种 {len(quote_rows)}")
    print(f"out={ths_path} | marketFlow 行 {len(ths_rows)}")
    if kline_missing:
        print(f"[info] {len(kline_missing)} 个品种缺主力日线历史（return_*留空）: {','.join(kline_missing[:12])}{'...' if len(kline_missing) > 12 else ''}")


if __name__ == "__main__":
    main()
