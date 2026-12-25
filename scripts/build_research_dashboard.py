from __future__ import annotations

import csv
import json
import os
import re
import shutil
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    from .build_cta_factor_demo import build_rows as build_cta_rows
    from .build_cta_factor_demo import load_loss_rows, load_option_rows
except ImportError:
    from build_cta_factor_demo import build_rows as build_cta_rows
    from build_cta_factor_demo import load_loss_rows, load_option_rows

try:
    from .focus_technical_overlay import apply_focus_scores, load_observations, write_browser_data
except ImportError:
    from focus_technical_overlay import apply_focus_scores, load_observations, write_browser_data

try:
    from .ec_observation import build_ec_observation
except ImportError:
    from ec_observation import build_ec_observation


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = ROOT / "output"
SOURCE_DIR = ROOT / "web" / "research_dashboard"
TARGET_DIR = OUTPUT_ROOT / "research_dashboard"
SNAPSHOT_DIR = TARGET_DIR / "data" / "snapshots"
FUNDAMENTAL_SOURCE_CONFIG = ROOT / "config" / "fundamental_sources.json"
DATE_RE = re.compile(r"(\d{8})$")
# 席位/品种口径唯一来源：config/seat_universe.yaml（经 ts_config 加载，README 由测试守门同步）
try:
    import ts_config  # noqa: E402  脚本方式运行（python scripts/xxx.py）
except ImportError:  # 包成员方式导入（tests: from scripts import xxx）
    from scripts import ts_config  # noqa: E402

EXCLUDED_SYMBOLS = ts_config.excluded_symbols("research_dashboard")
SECTOR_OVERRIDES = ts_config.sector_overrides()
ANALYSIS_SECTORS = ts_config.analysis_sectors()
WATCHLIST_SYMBOLS = ts_config.watchlist_symbols()
# 油化工特殊品种（SC/EC），无席位持仓数据但补充行情/基差/仓单等；
# brokerRanking 与 marketFlow 留空。
QUOTE_ONLY_VARIETIES = ts_config.quote_only_varieties()
# 排名板未公布、但机构 broker 追踪页仍有真实持仓的品种：ranking 从机构 contract_rows
# 补充生成，且豁免 validate_seat_evidence（证据 CSV 无行属预期）。
# 2026-09-18 曾为 BZ 纯苯设置 = {"BZ"}；2026-11-19 BZ 源端恢复 variety 板发布，
# 用户确认移出，本集合清空。**清空是必须的**：留在集合里会把 contract_rows 中该品种的
# 持仓行再追加一次（rankings_rows 已含同一批行），导致席位数字翻倍
# （2026-11-19 实测国泰君安 4039 → 8078）。新增成员前须确认该品种不在
# fiona 主力持仓行里，否则会重复计数。
SEAT_BOARD_UNPUBLISHED: set[str] = set()
BASELINE_LOOKBACK = 10   # 宇宙规模基线取最近 N 个历史快照（见 validate_universe_not_shrunk）
BEIJING = ZoneInfo("Asia/Shanghai")


def broker_display_group(broker: str, group: str) -> str:
    if broker == "中信期货":
        return "亏损机构（特殊）"
    return {"内资": "机构", "外资": "外资", "家人": "家人"}.get(group, group)


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def read_json(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def fundamental_source_plans() -> dict[str, dict[str, object]]:
    payload = read_json(FUNDAMENTAL_SOURCE_CONFIG)
    profiles = payload.get("profiles", {}) if isinstance(payload, dict) else {}
    symbols = payload.get("symbols", {}) if isinstance(payload, dict) else {}
    if not isinstance(profiles, dict) or not isinstance(symbols, dict):
        return {}
    return {
        str(symbol).upper(): dict(profiles.get(profile_name, {}))
        for symbol, profile_name in symbols.items()
        if isinstance(profiles.get(profile_name), dict)
    }


def fundamental_fact_index(
    rows: list[dict[str, str]], report_date: str
) -> dict[str, list[dict[str, object]]]:
    # international: 内外盘价差（黄金白银），由 fetch_metal_international.py 产出
    allowed_dimensions = {"supply", "demand", "cost", "inventory", "international"}
    report_iso = f"{report_date[:4]}-{report_date[4:6]}-{report_date[6:]}"
    latest: dict[tuple[str, str, str], dict[str, object]] = {}
    for row in rows:
        symbol = row.get("symbol", "").strip().upper()
        dimension = row.get("dimension", "").strip().lower()
        metric = row.get("metric", "").strip()
        source_date = row.get("source_date", "").strip()
        if (
            not symbol
            or dimension not in allowed_dimensions
            or not metric
            or row.get("status", "").strip().upper() != "OK"
            or not source_date
            or source_date > report_iso
        ):
            continue
        try:
            value = float(row.get("value", ""))
        except (TypeError, ValueError):
            continue
        fact = {
            "dimension": dimension,
            "metric": metric,
            "value": value,
            "unit": row.get("unit", "").strip(),
            "sourceDate": source_date,
            "frequency": row.get("frequency", "").strip(),
            "source": row.get("source", "Mysteel").strip() or "Mysteel",
            "sourceUrl": row.get("source_url", "").strip(),
        }
        key = (symbol, dimension, metric)
        previous = latest.get(key)
        if previous is None or str(previous["sourceDate"]) < source_date:
            latest[key] = fact
    grouped: dict[str, list[dict[str, object]]] = defaultdict(list)
    for (symbol, _, _), fact in latest.items():
        grouped[symbol].append(fact)
    for facts in grouped.values():
        facts.sort(key=lambda item: (str(item["dimension"]), str(item["metric"])))
    return dict(grouped)


def latest_dated_file(pattern: str, report_date: str) -> Path | None:
    candidates: list[tuple[str, Path]] = []
    for path in (ROOT / "data").glob(pattern):
        match = re.search(r"(\d{8})", path.stem)
        if match and match.group(1) <= report_date:
            candidates.append((match.group(1), path))
    return max(candidates, default=("", None), key=lambda item: item[0])[1]


def load_position_rows(report_date: str) -> list[dict[str, str]]:
    """席位持仓行：优先双源合并产物（现役源摄入滞后时的回退路径，
    由 scripts/merge_seat_rows_fallback.py 生成，命名 <主源>_plus_<回退源>_main_position_rows_<date>.csv），
    其次繁微 Fiona（2026-09-22 起，单源覆盖四所、前20口径、约 6 次调用/天），
    回退 akshare（本地三所）、tdx（旧 MCP 链路）、qhkch 经纪商页。

    合并产物必须排在单源之前：单源那份往往存在但不完整（如 2026-09-24 Fiona
    缺整个郑商所 16 品种），若先命中它，席位证据复核会误判缺失。
    """
    merged = sorted((ROOT / "data").glob(f"*_plus_*_main_position_rows_{report_date}.csv"))
    if len(merged) > 1:
        print(f"[warn] 存在 {len(merged)} 个合并底表，取第一个: {merged[0].name}")
    if merged:
        return read_csv(merged[0])
    for name in (
        f"fiona_main_position_rows_{report_date}.csv",
        f"akshare_main_position_rows_{report_date}.csv",
        f"tdx_main_position_rows_{report_date}.csv",
        f"qhkch_main_position_rows_{report_date}.csv",
    ):
        path = ROOT / "data" / name
        if path.exists():
            return read_csv(path)
    return []


def number(value: object) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


# 模型版本：口径或算法变更时必须同步升级，历史快照保留当时版本，
# 便于日后区分"市场变化"与"规则调整"（2026-10-26 审计建议）。
MODEL_VERSION = "workstation-2026.10.26"


def contract_key(value: object) -> str:
    """合约代码规范化：去交易所后缀、统一大写、郑商所三位年码补全（CF701 → CF2701）。

    2026-11-20 审计 P1-6：跨品种金额排名用的是「行情合约 × 保证金合约」，
    两者可能不同月（沪铜 CU2701 行情 / CU2612 保证金），金额因此含邻月估算误差。
    先规范化再比对，避免把 CF701 与 CF2701 误判为不同合约。
    """
    raw = str(value or "").upper().split(".")[0].strip()
    match = re.fullmatch(r"([A-Z]+)(\d{3})", raw)
    return f"{match.group(1)}2{match.group(2)}" if match else raw


def amount_scope(quote_contract: object, margin_contract: object) -> str:
    """金额可比性：same=同合约；adjacent=同品种不同月（含邻月估算误差）；unknown=无法判断。"""
    left, right = contract_key(quote_contract), contract_key(margin_contract)
    if not left or not right:
        return "unknown"
    if left == right:
        return "same"
    left_root = re.sub(r"\d", "", left)
    right_root = re.sub(r"\d", "", right)
    return "adjacent" if left_root == right_root else "unknown"


def optional_number(value: object) -> float | None:
    if value in (None, "", "-", "--"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def derive_oi_change_pct(
    open_interest: float | None, change: float | None
) -> float | None:
    """持仓变化率 = 变化量 ÷ 前期持仓。

    前期持仓由「当前持仓 − 变化量」反推。缺失或前期持仓为 0 时返回 None，
    不用当前持仓兜底——那会把 −58% 算成 −138%（2026-10-26 审计案例）。

    另设可靠性护栏：|变化率| > 100% 时返回 None。实测中这类极端值集中在换月日
    （如 2026-09-28 沪金 +338%：持仓 226497、变化 +174843、推算前期仅 51654），
    根因是上游 open_interest_change 由主力日线序列相邻两日相减得到，跨合约换月
    时把新旧合约的持仓差混成了「变化」。这类值不可解释为趋势，宁可留空。
    """
    if open_interest is None or change is None:
        return None
    prior = open_interest - change
    if not prior or prior <= 0:
        return None
    pct = change / prior * 100
    if abs(pct) > 100:
        return None
    return round(pct, 2)


def flag(value: object) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes"}


def discover_dates(prefix: str) -> set[str]:
    dates: set[str] = set()
    for path in OUTPUT_ROOT.glob(f"{prefix}_*"):
        match = DATE_RE.search(path.name)
        if match:
            dates.add(match.group(1))
    return dates


def row_index(rows: list[dict[str, str]]) -> dict[str, dict[str, str]]:
    return {row.get("symbol", "").upper(): row for row in rows if row.get("symbol")}


def quote_index(rows: list[dict[str, str]], report_date: str) -> dict[str, dict[str, object]]:
    indexed: dict[str, dict[str, object]] = {}
    iso_date = f"{report_date[:4]}-{report_date[4:6]}-{report_date[6:]}"
    for row in rows:
        symbol = row.get("symbol", "").upper()
        if not symbol or row.get("status") != "OK":
            continue
        source_date = row.get("source_date", "")
        close = optional_number(row.get("close"))
        change_pct = optional_number(row.get("change_pct"))
        if close is None or change_pct is None:
            continue
        indexed[symbol] = {
            "close": close,
            "changePct": change_pct,
            "changeAmount": optional_number(row.get("change_amount")),
            "open": optional_number(row.get("open")),
            "high": optional_number(row.get("high")),
            "low": optional_number(row.get("low")),
            "contract": row.get("contract", ""),
            "source": row.get("source", "东方财富期货主力日线"),
            "sourceDate": source_date,
            "fresh": source_date == iso_date,
        }
    return indexed


def normalize_contract(value: str) -> str:
    contract = value.strip().lower()
    match = re.fullmatch(r"([a-z]+)(\d{3})", contract)
    return f"{match.group(1)}2{match.group(2)}" if match else contract


def ths_market_index(rows: list[dict[str, str]], report_date: str) -> dict[tuple[str, str], dict[str, object]]:
    indexed: dict[tuple[str, str], dict[str, object]] = {}
    iso_date = f"{report_date[:4]}-{report_date[4:6]}-{report_date[6:]}"
    for row in rows:
        symbol = row.get("symbol", "").upper()
        contract = normalize_contract(row.get("contract", ""))
        if not symbol or not contract or row.get("status") != "OK" or row.get("source_date") != iso_date:
            continue
        source_date = row.get("source_date", "")
        indexed[(symbol, contract)] = {
            "quote": {
                "close": optional_number(row.get("close")),
                "changePct": optional_number(row.get("change_pct")),
                "contract": row.get("contract", ""),
                "source": row.get("source", "同花顺期货通桌面自选"),
                "sourceDate": source_date,
                "fresh": source_date == iso_date,
            },
            "marketFlow": {
                "capitalFlow": optional_number(row.get("capital_flow")),
                "openInterest": optional_number(row.get("open_interest")),
                "openInterestChange": optional_number(row.get("open_interest_change")),
                # 变化率一律由持仓与变化量重算，不信任上游列（2026-10-26 审计修正）：
                # 旧口径以「当前持仓」为分母，沪金 6968/−9623 会算出 −138%，
                # 与通常意义的增减幅（÷前期持仓 = −58%）不符。
                # 重建任意历史日期也能得到一致口径。
                "openInterestChangePct": derive_oi_change_pct(
                    optional_number(row.get("open_interest")),
                    optional_number(row.get("open_interest_change")),
                ),
                # 换月感知：非空表示这些周期的起点与今日不是同一合约；
                # returnsSource=weighted_contract 表示该行区间涨幅已改用持仓量加权合约指数
                "returnsRollover": (row.get("returns_rollover") or "").strip(),
                "returnsSource": (row.get("returns_source") or "").strip(),
                "return10d": optional_number(row.get("return_10d")),
                "return20d": optional_number(row.get("return_20d")),
                "return30d": optional_number(row.get("return_30d")),
                "monthlyReturn": optional_number(row.get("monthly_return")),
                "turnover": optional_number(row.get("turnover")),
                "volume": optional_number(row.get("volume")),
                "source": row.get("source", "同花顺期货通桌面自选"),
                "sourceDate": source_date,
                "fresh": source_date == iso_date,
            },
        }
    return indexed


def select_ths_market(
    markets: dict[tuple[str, str], dict[str, object]], symbol: str, contract: str
) -> dict[str, object] | None:
    exact = markets.get((symbol, normalize_contract(contract)))
    if exact:
        return exact
    candidates = [market for (market_symbol, _), market in markets.items() if market_symbol == symbol]
    if len(candidates) != 1:
        return None
    source = str(candidates[0].get("quote", {}).get("source", ""))
    return candidates[0] if re.fullmatch(r"[a-z]+m", contract.strip().lower()) or source == "同花顺期货通截图" else None


def technical_index(payload: dict[str, object]) -> dict[str, dict[str, object]]:
    indexed: dict[str, dict[str, object]] = {}
    for item in payload.get("items", []):
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol", "")).upper()
        if symbol:
            indexed[symbol] = item
    return indexed


def normalize_warehouse_history(indexed: dict[str, list[dict[str, object]]]) -> dict[str, list[dict[str, object]]]:
    """仓单缺失语义归一化，并给出 change 的原因枚举（2026-12-07 FW-002 / 2026-12-14 收尾）。

    上游东方财富有两种空值，含义不同：
    1. 绝对量为空（ON_WARRANT_NUM 无值）→ 当日未披露，**不能当 0**；
    2. 绝对量有值、ADDCHANGE 为空 → 实测全部是「水平未变」：
       近 30 份快照里 change 为空共 12,951 条、水平全部与上一期相同，
       「水平变了却为空」0 条。源端用空值表达「无变化」而不是写 0。

    因此 change 保持 None（不伪造 0），另给 changeReason：
      OK              源端给了变化值
      UNCHANGED       水平与上一期相同，源端未列变化值（等价于 0，但不写死）
      UNDISCLOSED     紧邻上期有值、本期水平变了但变化值缺失（本轮 0 例，留作防御）
      NO_BASELINE     序列首条或紧随缺口，没有紧邻基线可比
      LEVEL_MISSING   绝对量本身缺失
    """
    for rows in indexed.values():
        previous: float | None = None
        for row in rows:
            level = row.get("warehouse_receipt")
            change = row.get("change")
            if level is None:
                row["sourceChange"] = change
                row["change"] = None
                row["levelMissing"] = True
                row["changeReason"] = "LEVEL_MISSING"
                previous = None          # 断开紧邻基线，跨缺口不比对
                continue
            if change is not None:
                row["changeReason"] = "OK"
            elif previous is None:
                row["changeReason"] = "NO_BASELINE"
            elif float(level) == previous:
                row["changeReason"] = "UNCHANGED"
            else:
                row["changeReason"] = "UNDISCLOSED"
            previous = float(level)
    return indexed


def market_history(rows: list[dict[str, str]], report_date: str, value_fields: tuple[str, ...]) -> dict[str, list[dict[str, object]]]:
    indexed: dict[str, list[dict[str, object]]] = defaultdict(list)
    iso_date = f"{report_date[:4]}-{report_date[4:6]}-{report_date[6:]}"
    for row in rows:
        symbol = row.get("symbol", "").upper()
        source_date = row.get("source_date", "")
        if not symbol or not source_date or source_date > iso_date or row.get("status") not in {"", "OK"}:
            continue
        item: dict[str, object] = {"sourceDate": source_date}
        for field in value_fields:
            item[field] = optional_number(row.get(field))
        indexed[symbol].append(item)
    for items in indexed.values():
        items.sort(key=lambda item: str(item["sourceDate"]))
    return indexed


def build_broker_rankings(
    rows: list[dict[str, str]], main_contracts: dict[str, str] | None = None
) -> dict[str, dict[str, list[dict[str, object]]]]:
    aggregated: dict[tuple[str, str, str], dict[str, object]] = {}
    for row in rows:
        symbol = row.get("symbol", "").upper()
        broker = row.get("broker", "")
        group = row.get("group", "")
        if not symbol or not broker:
            continue
        if main_contracts is not None and normalize_contract(row.get("contract", "")) != normalize_contract(main_contracts.get(symbol, "")):
            continue
        key = (symbol, group, broker)
        item = aggregated.setdefault(
            key,
            {"symbol": symbol, "group": group, "displayGroup": broker_display_group(broker, group), "broker": broker, "longPosition": 0.0, "shortPosition": 0.0, "netPosition": 0.0, "flowScore": 0.0, "longChange": 0.0, "shortChange": 0.0, "addLong": 0.0, "reduceLong": 0.0, "addShort": 0.0, "reduceShort": 0.0},
        )
        item["longPosition"] += number(row.get("long_pos"))
        item["shortPosition"] += number(row.get("short_pos"))
        item["netPosition"] += number(row.get("net_pos"))
        item["flowScore"] += number(row.get("flow_score"))
        item["longChange"] += number(row.get("long_chg"))
        item["shortChange"] += number(row.get("short_chg"))
        item["addLong"] += number(row.get("add_long"))
        item["reduceLong"] += number(row.get("reduce_long"))
        item["addShort"] += number(row.get("add_short"))
        item["reduceShort"] += number(row.get("reduce_short"))

    by_symbol: dict[str, list[dict[str, object]]] = defaultdict(list)
    for item in aggregated.values():
        by_symbol[str(item["symbol"])].append(item)

    rankings: dict[str, dict[str, list[dict[str, object]]]] = {}
    for symbol, items in by_symbol.items():
        rankings[symbol] = {
            "netLong": sorted((item for item in items if item["netPosition"] > 0), key=lambda item: item["netPosition"], reverse=True)[:5],
            "netShort": sorted((item for item in items if item["netPosition"] < 0), key=lambda item: item["netPosition"])[:5],
        }
    return rankings


def build_broker_highlights(
    rows: list[dict[str, str]], margin_by_symbol: dict[str, float]
) -> dict[str, dict[str, list[dict[str, object]]]]:
    aggregated: dict[tuple[str, str, str], dict[str, object]] = {}
    for row in rows:
        symbol = row.get("symbol", "").upper()
        broker = row.get("broker", "")
        group = row.get("group", "")
        if not symbol or not broker or symbol in EXCLUDED_SYMBOLS:
            continue
        key = (group, broker, symbol)
        item = aggregated.setdefault(
            key,
            {
                "group": group,
                "displayGroup": broker_display_group(broker, group),
                "broker": broker,
                "symbol": symbol,
                "variety": row.get("variety", ""),
                "hands": 0.0,
                "amount": 0.0,
            },
        )
        hands = number(row.get("flow_score"))
        item["hands"] += hands
        item["amount"] += hands * margin_by_symbol.get(symbol, 0.0)

    result: dict[str, dict[str, list[dict[str, object]]]] = {}
    for group in ("内资", "外资", "家人"):
        items = [item for item in aggregated.values() if item["group"] == group]
        if group == "家人":
            for item in items:
                item["displayHands"] = -float(item["hands"])
                item["displayAmount"] = -float(item["amount"])
        else:
            for item in items:
                item["displayHands"] = float(item["hands"])
                item["displayAmount"] = float(item["amount"])
        result[group] = {
            "bullish": sorted(
                (item for item in items if float(item["displayAmount"]) > 0),
                key=lambda item: float(item["displayAmount"]),
                reverse=True,
            )[:5],
            "bearish": sorted(
                (item for item in items if float(item["displayAmount"]) < 0),
                key=lambda item: float(item["displayAmount"]),
            )[:5],
        }
    return result


def group_values(row: dict[str, str], prefix: str) -> dict[str, float]:
    return {
        "hands": number(row.get(f"{prefix}_flow_score")),
        "amount": number(row.get(f"{prefix}_amount_score")),
        "netPosition": number(row.get(f"{prefix}_net_pos")),
        "longChange": number(row.get(f"{prefix}_long_chg")),
        "shortChange": number(row.get(f"{prefix}_short_chg")),
    }


def build_instrument(
    amount_row: dict[str, str],
    hands_row: dict[str, str],
    quote: dict[str, object] | None,
    market_flow: dict[str, object] | None,
    broker_ranking: dict[str, list[dict[str, object]]] | None,
    technical: dict[str, object] | None,
    basis_history: list[dict[str, object]] | None,
    warehouse_history: list[dict[str, object]] | None,
    source_plan: dict[str, object] | None,
    fundamental_facts: list[dict[str, object]] | None,
    wuxing_seasonality: dict[str, object] | None,
) -> dict[str, object]:
    domestic = group_values(amount_row, "domestic")
    foreign = group_values(amount_row, "foreign")
    family = group_values(amount_row, "family")
    family_reverse = {
        key: -value if key in {"hands", "amount", "netPosition", "longChange", "shortChange"} else value
        for key, value in family.items()
    }
    return {
        "variety": amount_row.get("variety", ""),
        "symbol": amount_row.get("symbol", "").upper(),
        "watchlist": amount_row.get("symbol", "").upper() in WATCHLIST_SYMBOLS,
        "sector": SECTOR_OVERRIDES.get(amount_row.get("symbol", "").upper(), amount_row.get("sector", "其他商品")),
        "direction": amount_row.get("signal_dir", "中性"),
        "handsSignal": number(hands_row.get("combined_signal")),
        "amountSignal": number(amount_row.get("combined_amount_signal")),
        "institutionHands": number(hands_row.get("institutional_score")),
        "institutionAmount": number(amount_row.get("institutional_amount_score")),
        "familyRawHands": number(hands_row.get("family_flow_score")),
        "familyRawAmount": number(amount_row.get("family_amount_score")),
        "totalPositionChange": number(hands_row.get("all_position_chg")),
        "totalActivity": number(hands_row.get("total_activity")),
        "totalActivityAmount": number(amount_row.get("total_activity_amount")),
        "marginalStructure": amount_row.get("institutional_marginal_structure", ""),
        "groups": {
            "domestic": domestic,
            "foreign": foreign,
            "family": family,
            "familyReverse": family_reverse,
        },
        "resonance": {
            "triple": flag(amount_row.get("triple_resonance")),
            "domesticForeign": flag(amount_row.get("domestic_foreign_same")),
            "familyReverse": flag(amount_row.get("family_reverse_resonance")),
            "label": amount_row.get("resonance_label", ""),
            "strength": number(amount_row.get("resonance_strength_amount")),
        },
        "margin": {
            "perLot": number(amount_row.get("domestic_margin_per_lot")),
            "rate": amount_row.get("domestic_margin_rate", ""),
            "contract": amount_row.get("domestic_margin_contract", ""),
            "exchange": amount_row.get("domestic_exchange", ""),
        },
        "quote": quote,
        # 金额口径：席位合成金额 = 手数 × 每手保证金。两者合约不同月时金额含估算误差，
        # 由前端在排名与详情中标注，避免被读成精确的资金净流入。
        "amountScope": amount_scope((quote or {}).get("contract"), (amount_row.get("domestic_margin_contract"))),
        "marketFlow": market_flow,
        "brokerRanking": broker_ranking or {"netLong": [], "netShort": []},
        "technical": technical,
        "fundamentals": {
            "basis": basis_history or [],
            "warehouseReceipt": warehouse_history or [],
            "sourcePlan": source_plan or {},
            "facts": fundamental_facts or [],
        },
        "wuxingSeasonality": wuxing_seasonality,
    }



def build_tide(instruments: list[dict[str, object]]) -> list[dict[str, object]]:
    buckets = {
        "inflowUp": {
            "label": "合成偏多 · 价涨", "meaning": "同向确认：价涨且席位合成偏多",
            "items": [],
        },
        "inflowDown": {
            "label": "合成偏多 · 价跌", "meaning": "背离：价跌但席位合成偏多",
            "items": [],
        },
        "outflowUp": {
            "label": "合成偏空 · 价涨", "meaning": "背离：价涨但席位合成偏空",
            "items": [],
        },
        "outflowDown": {
            "label": "合成偏空 · 价跌", "meaning": "同向确认：价跌且席位合成偏空",
            "items": [],
        },
    }
    # 严格分类（2026-11-20 审计 P0-3）：
    # 旧实现用 amount >= 0 与 changePct >= 0 判象限，把「席位为 0」和「价格平盘」
    # 也塞进偏多/价涨，导致四象限合计 58 而严格只有 55 个可比样本，
    # 且与 summary 的 36 多 / 20 空 对不上。改为：零额、平盘、无行情一律进例外，
    # 象限只放真正可比的方向 × 涨跌。
    exceptions: list[dict[str, object]] = []
    for item in instruments:
        quote = item.get("quote") or {}
        change_pct = quote.get("changePct")
        amount = float(item["amountSignal"])
        entry = {
            "symbol": item["symbol"],
            "variety": item["variety"],
            "amount": amount,
            "changePct": change_pct,
            "structure": item["marginalStructure"],
        }
        if not amount:
            entry["excludeReason"] = "席位未覆盖"
            exceptions.append(entry)
            continue
        if change_pct is None:
            entry["excludeReason"] = "无行情"
            exceptions.append(entry)
            continue
        if float(change_pct) == 0:
            entry["excludeReason"] = "价格平盘"
            entry["side"] = "偏多" if amount > 0 else "偏空"
            exceptions.append(entry)
            continue
        key = ("inflow" if amount > 0 else "outflow") + ("Up" if float(change_pct) > 0 else "Down")
        buckets[key]["items"].append(entry)
    for bucket in buckets.values():
        bucket["items"].sort(key=lambda item: abs(float(item["amount"])), reverse=True)
        bucket["count"] = len(bucket["items"])
        bucket["items"] = bucket["items"][:5]
    ordered = [buckets[key] for key in ("inflowUp", "inflowDown", "outflowUp", "outflowDown")]
    quadrant_total = sum(bucket["count"] for bucket in ordered)
    # 硬校验：象限 + 例外必须等于样本总数，否则计数不可信
    if quadrant_total + len(exceptions) != len(instruments):
        raise RuntimeError(
            f"tide census mismatch: quadrants {quadrant_total} + exceptions {len(exceptions)} "
            f"!= instruments {len(instruments)}"
        )
    return {
        "buckets": ordered,
        "exceptions": exceptions,
        "meta": {
            "quadrantTotal": quadrant_total,
            "exceptionCount": len(exceptions),
            "confidence": "high" if quadrant_total else "none",
            "total": len(instruments),
        },
    }


def validate_seat_evidence(
    snapshot: dict[str, object], position_rows: list[dict[str, str]], report_date: str
) -> None:
    instruments = snapshot.get("instruments", [])
    source_symbols = {
        row.get("symbol", "").upper()
        for row in position_rows
        if row.get("symbol") and row.get("contract") and row.get("broker")
    }
    # 整板占位识别（2026-09-15 bz2610 案例）：证据 CSV 中某品种全部行绝对持仓为 0
    # 且变化量非零 = 交易所未公布该合约席位排名，排行留空属合法状态，不算抓取失败。
    rows_by_symbol: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in position_rows:
        sym = row.get("symbol", "").upper()
        if sym:
            rows_by_symbol[sym].append(row)
    placeholder_symbols = {
        sym
        for sym, rows in rows_by_symbol.items()
        if rows
        and all(number(r.get("long_pos")) == 0 and number(r.get("short_pos")) == 0 for r in rows)
        and any(number(r.get("long_chg")) != 0 or number(r.get("short_chg")) != 0 for r in rows)
    }
    missing_source = []
    missing_long = []
    missing_short = []
    empty_board = []
    for item in instruments if isinstance(instruments, list) else []:
        symbol = str(item.get("symbol", "")).upper()
        if symbol in QUOTE_ONLY_VARIETIES or symbol in SEAT_BOARD_UNPUBLISHED:
            continue  # 无席位品种（SC/EC）与排名板未公布品种（BZ，2026-09-15 起），排行豁免
        ranking = item.get("brokerRanking") or {}
        if symbol not in source_symbols:
            if symbol in placeholder_symbols:
                empty_board.append(symbol)
            else:
                missing_source.append(symbol)
            continue
        if not ranking.get("netLong") or not ranking.get("netShort"):
            if symbol in placeholder_symbols:
                empty_board.append(symbol)
            else:
                if not ranking.get("netLong"):
                    missing_long.append(symbol)
                if not ranking.get("netShort"):
                    missing_short.append(symbol)
    if empty_board:
        print(f"[warn] 席位排名未公布（整板占位），排行留空: {','.join(sorted(set(empty_board)))}")
    if missing_source or missing_long or missing_short:
        details = []
        if missing_source:
            details.append(f"source rows missing: {','.join(missing_source)}")
        if missing_long:
            details.append(f"net-long seats missing: {','.join(missing_long)}")
        if missing_short:
            details.append(f"net-short seats missing: {','.join(missing_short)}")
        raise RuntimeError(f"Incomplete seat evidence for {report_date}: {'; '.join(details)}")


def validate_universe_not_shrunk(snapshot: dict[str, object], report_date: str) -> None:
    """宇宙规模回归护栏（2026-10-12 事故）。

    席位源只覆盖部分交易所时（如当日 16:21 仅上期所发布，大商所/郑商所未发布），
    两份日报的品种集会整体缩小——此时"留下来的品种证据是完整的"，
    validate_seat_evidence 的逐品种校验反而全部通过，降级快照会被当成完整快照发布。
    2026-10-12 实测：21 品种 / 6 板块（应 58 / 8），三重共振仅 2 条，全部静默通过。

    这里以最近 10 个历史快照中的最大品种数为基线，明显缩小时直接失败。
    只看近邻而不看全历史：股指板块 2026-09-22 取消后宇宙由62降到58属既定变更，
    用全历史最大值会把 6 月的旧宇宙当成基线造成误报。
    确需缩减商品池时用 ALLOW_UNIVERSE_SHRINK=<允许减少的品种数> 显式放行。
    """
    instruments = snapshot.get("instruments") or []
    current_symbols = {str(item.get("symbol", "")) for item in instruments} if isinstance(instruments, list) else set()
    current = len(current_symbols)
    baseline = 0
    baseline_date = ""
    baseline_symbols: set[str] = set()
    prior = [p for p in sorted(SNAPSHOT_DIR.glob("*.json")) if p.stem != report_date][-BASELINE_LOOKBACK:]
    for path in prior:
        try:
            with path.open("r", encoding="utf-8") as handle:
                rows = json.load(handle).get("instruments") or []
        except (OSError, ValueError):
            continue
        if len(rows) > baseline:
            baseline = len(rows)
            baseline_date = path.stem
            baseline_symbols = {str(item.get("symbol", "")) for item in rows}

    allowed = int(os.environ.get("ALLOW_UNIVERSE_SHRINK", "0") or 0)
    if baseline and current < baseline - allowed:
        missing = ",".join(sorted(baseline_symbols - current_symbols)) or "-"
        raise RuntimeError(
            f"Universe shrank for {report_date}: {current} instruments vs baseline "
            f"{baseline} ({baseline_date}); missing: {missing}. "
            f"席位源很可能只覆盖了部分交易所——先确认各交易所是否已发布，"
            f"确需缩减商品池再设 ALLOW_UNIVERSE_SHRINK={baseline - current}。"
        )
    if baseline:
        print(f"[info] 宇宙规模 {current}（基线 {baseline} @ {baseline_date}）")


SEAT_FLOW_FOREIGN = ts_config.seat_flow_foreign()
SEAT_FLOW_DOMESTIC = ts_config.seat_flow_domestic()
SEAT_FLOW_EXCLUDED_SYMBOLS = ts_config.finance_symbols()
SEAT_FLOW_TOP_N = 5


def build_seat_flow(report_date: str) -> dict[str, object] | None:
    """席位大资金动向（金额口径，2026-09-11 用户确认）：

    - 数据源：奇货可查席位持仓结构页「净实值变化」列（当日席位各品种净流动金额），
      由 scripts/fetch_seat_flow.py 抓取为 data/seat_flow_amount_YYYYMMDD.json。
    - 每组（外资/内资）先把成员席位的品种净流动金额相加，再按汇总金额排序取前五净多与前五净空；
      剔除股指与国债；品种记录参与席位供展示。
    - 席位数据缺失时不伪造：组内无任何席位则该组为 None。
    """
    rows_path = ROOT / "data" / f"seat_flow_amount_{report_date}.json"
    payload = read_json(rows_path)
    if not isinstance(payload, dict) or not payload.get("brokers"):
        return None

    def group_flow(broker_names: list[str]) -> dict[str, object] | None:
        variety_amount: dict[str, float] = {}
        variety_symbol: dict[str, str] = {}
        variety_brokers: dict[str, set[str]] = defaultdict(set)
        covered: list[str] = []
        for broker in broker_names:
            rows = payload["brokers"].get(broker) or []
            if not rows:
                continue
            covered.append(broker)
            for row in rows:
                symbol = str(row.get("symbol") or "").upper()
                if symbol in SEAT_FLOW_EXCLUDED_SYMBOLS:
                    continue
                variety = str(row.get("variety") or "")
                if not variety or "债" in variety or "沪深" in variety or "上证" in variety or "中证" in variety:
                    continue
                try:
                    amount = float(row.get("netValueChange") or 0)
                except (TypeError, ValueError):
                    continue
                variety_amount[variety] = variety_amount.get(variety, 0.0) + amount
                if symbol:
                    variety_symbol[variety] = symbol
                variety_brokers[variety].add(broker)
        if not covered:
            return None
        ranked = sorted(variety_amount.items(), key=lambda kv: kv[1], reverse=True)

        def entry(variety: str, amount: float) -> dict[str, object]:
            return {
                "variety": variety,
                "symbol": variety_symbol.get(variety, ""),
                "netAmount": round(amount),
                "brokers": sorted(variety_brokers.get(variety, set())),
            }

        top_long = [entry(variety, amount) for variety, amount in ranked if amount > 0][:SEAT_FLOW_TOP_N]
        top_short = [entry(variety, amount) for variety, amount in reversed(ranked) if amount < 0][:SEAT_FLOW_TOP_N]
        return {"topLong": top_long, "topShort": top_short, "brokers": covered}

    return {
        "date": payload.get("date", report_date),
        "fetchedAt": payload.get("fetchedAt", ""),
        "foreign": group_flow(SEAT_FLOW_FOREIGN),
        "domestic": group_flow(SEAT_FLOW_DOMESTIC),
    }


SEAT_CORE_FILES = (
    ("institutional", "institutional_resonance.csv"),
    ("amount", "institutional_amount_resonance.csv"),
)


def resolve_deploy_snapshots(root: Path | None = None) -> Path | None:
    """定位部署仓的 data/snapshots，用于补回本地缺失的历史快照。

    2026-12-09 补洞：旧默认写死 ../futures-workstation，而本机实际目录叫
    futures-workstation-deploy2，导致「自动补回」从未生效。删掉本地快照后，
    历史窗口（ret20 / 金银比 / 趋势资金）会静默变空。
    现在按以下顺序找，取快照最多的那个：
      1. PUBLIC_REPO_DIR 环境变量（显式指定优先）
      2. 仓库同级目录下所有 futures-workstation* / futures-workstation 命名的仓
    """
    repo_root = root or ROOT
    candidates: list[Path] = []
    explicit = os.environ.get("PUBLIC_REPO_DIR", "").strip()
    if explicit:
        candidates.append(Path(explicit))
    parent = repo_root.parent
    if parent.is_dir():
        candidates.extend(sorted(parent.glob("futures-workstation*")))
    best: tuple[Path, int] | None = None
    for candidate in candidates:
        target = candidate / "data" / "snapshots"
        if not target.is_dir():
            continue
        count = sum(1 for path in target.glob("*.json") if re.fullmatch(r"\d{8}", path.stem))
        if count and (best is None or count > best[1]):
            best = (target, count)
    return best[0] if best else None


def require_seat_inputs(
    report_date: str,
    institutional_dir: Path | None = None,
    amount_dir: Path | None = None,
) -> None:
    """席位报告目录存在但核心 CSV 缺失时直接失败，而不是静默读空。

    背景（2026-12-09）：这些目录同时承担两个隐式职责——
    discover_dates 用**目录名**做日期索引，build_snapshot 用**目录内容**做回填输入。
    清理 output/ 时若只清内容不清目录，索引仍在、read_csv 却读到空表，
    会生成一份看起来正常、实则零席位的快照。宁可在入口处报错。
    """
    institutional = institutional_dir or (OUTPUT_ROOT / f"institutional_seat_report_{report_date}" / "data")
    amount = amount_dir or (OUTPUT_ROOT / f"margin_weighted_seat_report_{report_date}" / "data")
    missing: list[Path] = []
    for label, name in SEAT_CORE_FILES:
        directory = institutional if label == "institutional" else amount
        path = directory / name
        if not path.exists() or path.stat().st_size == 0:
            missing.append(path)
    if missing:
        detail = "\n".join(f"  - {path}" for path in missing)
        raise SystemExit(
            f"[FATAL] {report_date} 的席位输入缺失或为空，拒绝生成空席位快照：\n{detail}\n"
            f"修复：make seats REPORT_DATE={report_date}（会从 data/*main_position_rows_*.csv 重建报告）\n"
            f"确认该日不应再纳入构建：把对应 *_seat_report_{report_date} 目录移走，使其不再被 discover_dates 发现。"
        )


def build_snapshot(report_date: str) -> dict[str, object]:
    institutional_dir = OUTPUT_ROOT / f"institutional_seat_report_{report_date}" / "data"
    amount_dir = OUTPUT_ROOT / f"margin_weighted_seat_report_{report_date}" / "data"
    require_seat_inputs(report_date, institutional_dir, amount_dir)
    hands_rows = read_csv(institutional_dir / "institutional_resonance.csv")
    amount_rows = read_csv(amount_dir / "institutional_amount_resonance.csv")
    hands_by_symbol = row_index(hands_rows)
    fetch_rows = read_csv(institutional_dir / "fetch_status.csv")
    disclosure_dates = sorted({row.get("date", "") for row in fetch_rows if row.get("date")})
    current_quote_file = ROOT / "data" / f"fiona_main_quotes_{report_date}.csv"
    if not current_quote_file.exists():
        current_quote_file = ROOT / "data" / f"tdx_main_quotes_{report_date}.csv"
    if not current_quote_file.exists():
        current_quote_file = ROOT / "data" / f"sina_quhe_main_quotes_{report_date}.csv"
    legacy_quote_file = ROOT / "data" / f"eastmoney_main_quotes_{report_date}.csv"
    quote_file = current_quote_file if current_quote_file.exists() else legacy_quote_file if legacy_quote_file.exists() else None
    quotes = quote_index(read_csv(quote_file) if quote_file else [], report_date)
    ths_file = ROOT / "data" / f"ths_main_quotes_{report_date}.csv"
    ths_markets = ths_market_index(read_csv(ths_file), report_date)
    technicals = technical_index(read_json(ROOT / "data" / f"eastmoney_technical_snapshot_{report_date}.json"))
    wuxing_file = latest_dated_file("wuxing_month_seasonality_*.json", report_date)
    wuxing_payload = read_json(wuxing_file) if wuxing_file else {}
    wuxing_methodology = wuxing_payload.get("methodology", {}) if isinstance(wuxing_payload, dict) else {}
    wuxing_calendar = wuxing_payload.get("monthCalendar", []) if isinstance(wuxing_payload, dict) else []
    wuxing_results = wuxing_payload.get("instruments", {}) if isinstance(wuxing_payload, dict) else {}
    basis_file = latest_dated_file("futures_basis_history_*.csv", report_date)
    warehouse_file = latest_dated_file("eastmoney_warehouse_receipts_*.csv", report_date)
    mysteel_fact_file = latest_dated_file("mysteel_fundamental_facts_*.csv", report_date)
    basis_by_symbol = market_history(read_csv(basis_file) if basis_file else [], report_date, ("spot_price", "main_price", "basis", "basis_pct"))
    warehouse_by_symbol = normalize_warehouse_history(
        market_history(read_csv(warehouse_file) if warehouse_file else [], report_date, ("warehouse_receipt", "change"))
    )
    contract_rows = read_csv(institutional_dir / "contract_rows.csv")
    broker_groups = {row.get("broker", ""): row.get("group", "") for row in contract_rows if row.get("broker")}
    full_position_rows = load_position_rows(report_date)
    for row in full_position_rows:
        row["group"] = broker_groups.get(row.get("broker", ""), "内资")
    contracts_by_symbol: dict[str, set[str]] = defaultdict(set)
    for row in full_position_rows:
        if row.get("symbol") and row.get("contract"):
            contracts_by_symbol[row["symbol"].upper()].add(row["contract"])
    position_contracts = {
        symbol: next(iter(contracts))
        for symbol, contracts in contracts_by_symbol.items()
        if len(contracts) == 1
    }
    # SEAT_BOARD_UNPUBLISHED 品种（BZ）的 variety 排名板未公布、证据 CSV 无行，
    # 但机构 broker 追踪页有真实持仓——从机构 contract_rows 补充进排名输入；
    # 其主力合约以机构行为准（margin 表可能滞后，如 BZ 已移仓 bz2611）。
    rankings_rows = full_position_rows or contract_rows
    unpublished_extra = [
        row for row in contract_rows
        if str(row.get("symbol", "")).upper() in SEAT_BOARD_UNPUBLISHED
    ]
    rankings_main_contracts = {
        row.get("symbol", "").upper(): position_contracts.get(row.get("symbol", "").upper())
        or quotes.get(row.get("symbol", "").upper(), {}).get("contract")
        or row.get("domestic_margin_contract", "")
        for row in amount_rows
        if row.get("symbol")
    }
    for sym in SEAT_BOARD_UNPUBLISHED:
        row_contract = next((r.get("contract") for r in unpublished_extra if r.get("contract")), None)
        if row_contract:
            rankings_main_contracts[sym] = row_contract
    broker_rankings = build_broker_rankings(
        rankings_rows + unpublished_extra,
        rankings_main_contracts,
    )
    source_plans = fundamental_source_plans()
    fact_rows = read_csv(mysteel_fact_file) if mysteel_fact_file else []
    # 贵金属内外盘价差（2026-10-26 审计建议，仅黄金白银）。期限结构不可得，未纳入。
    metal_file = ROOT / "data" / f"metal_international_{report_date}.csv"
    if metal_file.is_file():
        fact_rows = fact_rows + read_csv(metal_file)
    mysteel_facts = fundamental_fact_index(fact_rows, report_date)
    qhkch_overview = read_json(ROOT / "data" / f"qhkch_variety_overview_{report_date}.json")

    instruments = []
    for amount_row in amount_rows:
        symbol = amount_row.get("symbol", "").upper()
        sector = SECTOR_OVERRIDES.get(symbol, amount_row.get("sector", ""))
        if not symbol or symbol in EXCLUDED_SYMBOLS or sector not in ANALYSIS_SECTORS:
            continue
        ths_contract = quotes.get(symbol, {}).get("contract") or amount_row.get("domestic_margin_contract", "")
        ths_market = select_ths_market(ths_markets, symbol, str(ths_contract))
        instruments.append(
            build_instrument(
                amount_row,
                hands_by_symbol.get(symbol, {}),
                ths_market["quote"] if ths_market else quotes.get(symbol),
                ths_market["marketFlow"] if ths_market else None,
                broker_rankings.get(symbol),
                technicals.get(symbol),
                basis_by_symbol.get(symbol),
                warehouse_by_symbol.get(symbol),
                source_plans.get(symbol),
                mysteel_facts.get(symbol),
                (
                    {
                        **wuxing_results[symbol],
                        "reportDate": wuxing_payload.get("reportDate", ""),
                        "source": wuxing_payload.get("source", ""),
                        "methodology": wuxing_methodology,
                        "monthCalendar": wuxing_calendar,
                    }
                    if symbol in wuxing_results
                    else None
                ),
            )
        )

    # 无席位特殊品种（SC/EC）：行情等补充信息照常，席位与资金流留空。
    covered_symbols = {str(item["symbol"]) for item in instruments}
    for symbol, variety in QUOTE_ONLY_VARIETIES.items():
        if symbol in covered_symbols:
            continue
        # 直接取该品种唯一 THS 行（无席位品种不走 margin/quote 主力合约链）
        ths_market = next(
            (mkt for (mkt_symbol, _), mkt in ths_markets.items() if mkt_symbol == symbol),
            None,
        )
        instruments.append(
            build_instrument(
                {"symbol": symbol, "variety": variety, "sector": "油化工", "signal_dir": "中性"},
                {},
                ths_market["quote"] if ths_market else quotes.get(symbol),
                ths_market["marketFlow"] if ths_market else None,
                None,
                technicals.get(symbol),
                basis_by_symbol.get(symbol),
                warehouse_by_symbol.get(symbol),
                source_plans.get(symbol),
                mysteel_facts.get(symbol),
                None,
            )
        )

    instruments.sort(key=lambda item: abs(float(item["amountSignal"])), reverse=True)
    # 家人反向假设仍以完整权重参与合成，会把机构方向翻过来（2026-11-20 审计：
    # 11/58 个品种被翻转）。标出「机构单独看」与「合成后」方向相反的情况，
    # 由前端并列展示并提示模型分歧，而不是让读者以为方向是确定的。
    for item in instruments:
        institutional = float(item.get("institutionHands") or 0)
        combined = float(item.get("handsSignal") or 0)
        item["modelDivergence"] = bool(
            institutional and combined and (institutional > 0) != (combined > 0)
        )
    triples = [item for item in instruments if item["resonance"]["triple"]]
    bullish = [item for item in instruments if item["amountSignal"] > 0]
    bearish = [item for item in instruments if item["amountSignal"] < 0]
    sectors: dict[str, dict[str, list[dict[str, object]]]] = defaultdict(lambda: {"bullish": [], "bearish": []})
    for item in instruments:
        target = "bullish" if item["amountSignal"] > 0 else "bearish"
        sectors[str(item["sector"])][target].append(item)
    sector_summary = []
    for sector, sides in sectors.items():
        for side in sides.values():
            side.sort(key=lambda item: abs(float(item["amountSignal"])), reverse=True)
        sector_summary.append(
            {
                "sector": sector,
                "bullishCount": len(sides["bullish"]),
                "bearishCount": len(sides["bearish"]),
                "bullish": [{"symbol": item["symbol"], "variety": item["variety"], "value": item["amountSignal"]} for item in sides["bullish"][:3]],
                "bearish": [{"symbol": item["symbol"], "variety": item["variety"], "value": item["amountSignal"]} for item in sides["bearish"][:3]],
            }
        )
    sector_summary.sort(key=lambda item: item["sector"])

    margin_status = read_csv(amount_dir / "margin_fetch_status.csv")
    margin_source = margin_status[0] if margin_status else {}
    margin_by_symbol = {str(item["symbol"]): float(item["margin"]["perLot"]) for item in instruments}
    covered = sum(1 for item in instruments if item["margin"]["perLot"] > 0)
    quote_fresh = sum(1 for item in instruments if item.get("quote") and item["quote"].get("fresh"))
    status_counts = defaultdict(int)
    for row in fetch_rows:
        status_counts[row.get("note", "UNKNOWN")] += 1
    instrument_by_symbol = {str(item["symbol"]): item for item in instruments}
    key_events = []
    for event in qhkch_overview.get("events", []) if isinstance(qhkch_overview, dict) else []:
        instrument = instrument_by_symbol.get(str(event.get("symbol", "")).upper(), {})
        market_flow = instrument.get("marketFlow") or {}
        quote = instrument.get("quote") or {}
        key_events.append({
            **event,
            "priceChangePct": quote.get("changePct", event.get("priceChangePct")),
            "openInterestChangePct": market_flow.get("openInterestChangePct", event.get("openInterestChangePct")),
            "turnover": market_flow.get("turnover", event.get("turnover")),
        })

    tide_result = build_tide(instruments)
    trend_money = build_trend_money(report_date, instruments)

    return {
        "date": report_date,
        "disclosureDates": disclosure_dates,
        "summary": {
            "instrumentCount": len(instruments),
            "bullishCount": len(bullish),
            "bearishCount": len(bearish),
            "tripleCount": len(triples),
            "strongestBullish": bullish[0] if bullish else None,
            "strongestBearish": bearish[0] if bearish else None,
            "marginCoverage": covered / len(instruments) if instruments else 0,
            "quoteFreshCount": quote_fresh,
            "domesticForeignSameCount": sum(1 for item in instruments if item["resonance"]["domesticForeign"]),
            "familyReverseCount": sum(1 for item in instruments if item["resonance"]["familyReverse"]),
            "watchlistCovered": sum(1 for item in instruments if item.get("watchlist")),
            "fetchStatus": dict(status_counts),
            "marginSourceUpdate": margin_source.get("source_update", ""),
            "marginCacheNote": margin_source.get("note", ""),
            "quoteSourceFile": quote_file.name if quote_file else "",
            "thsSourceFile": ths_file.name if ths_file.exists() else "",
            "thsMarketCoveredCount": sum(1 for item in instruments if item.get("marketFlow")),
            "quoteSource": "曲合期货主力行情；新浪财经主力合约日线与实时收盘校验",
            "basisSourceFile": basis_file.name if basis_file else "",
            "warehouseSourceFile": warehouse_file.name if warehouse_file else "",
            "mysteelFundamentalSourceFile": mysteel_fact_file.name if mysteel_fact_file else "",
            "wuxingSourceFile": wuxing_file.name if wuxing_file else "",
            "basisCoveredCount": sum(1 for item in instruments if item["fundamentals"]["basis"]),
            # 仓单拆两个口径（FW-002）：只把「有最新值」当覆盖会让数字从 55 掉到 45，
            # 读者会误以为退步；实际是 10 个品种最新一条未披露。两个数并列更诚实。
            "warehouseCoveredCount": sum(1 for item in instruments if item["fundamentals"]["warehouseReceipt"]),
            "warehouseLatestCount": sum(
                1 for item in instruments
                if (item["fundamentals"]["warehouseReceipt"] or [{}])[-1].get("warehouse_receipt") is not None
            ),
            "fundamentalSourcePlanCount": sum(1 for item in instruments if item["fundamentals"]["sourcePlan"]),
            "mysteelFundamentalCoveredCount": sum(1 for item in instruments if item["fundamentals"]["facts"]),
        },
        "sectorSummary": sector_summary,
        "tripleResonance": triples,
        "modelVersion": MODEL_VERSION,
        "tide": tide_result["buckets"],
        "tideExceptions": tide_result["exceptions"],
        "tideMeta": tide_result["meta"],
        "trendMoney": trend_money,
        "keyEvents": key_events,
        "brokerHighlights": build_broker_highlights(contract_rows, margin_by_symbol),
        "seatFlow": build_seat_flow(report_date),
        "instruments": instruments,
    }


BIG_MONEY_WINDOWS = (5, 10, 20)
BIG_MONEY_EXCLUDE = ("股指", "国债")
# 连续性判据（2026-11-06 实测后确定）：
# 真实数据里连续 5 个交易日同号的品种为 0（最长仅 4 天）——日度符号本来就频繁翻转，
# 「严格连续」会让板块永远为空。改用同向占比：|ΣN日| / Σ|日|，
# 1 表示天天同向，0 表示来回完全抵消。再要求 |N日净额| >= 0.3 亿以剔除金额过小的品种。
# 阈值 0.4 的依据：0.6 对长窗口过严（实测 20 日仅 1~2 个品种达标，榜单凑不满五个），
# 0.4 是唯一能让 5/10/20 三个窗口各自都有 >=5 个候选的统一门槛
# （实测 5日 12/16、10日 11/10、20日 5/6）。三窗口共用同一门槛才可比。
BIG_MONEY_CONSISTENCY_MIN = 0.4
BIG_MONEY_AMOUNT_MIN = 0.3


def build_big_money_trend(history: list[dict]) -> dict[str, object]:
    """内资+外资的资金趋势，以及家人席位是否构成反向。

    口径（2026-11-06 用户定）：
    - 只统计内资与外资席位（groups.domestic + groups.foreign），家人不计入大资金。
    - 持续性用「同向占比」而非严格连续天数：日度净额符号本就频繁翻转，
      严格连续在真实数据下筛不出任何品种（实测 0/64）。同向占比能表达
      「资金是否持续朝一个方向走」，且不会因单日反复而归零。
    - 5/10/20 日同时给出净额与同向占比，便于看趋势是否在收敛或延长。
    - 家人反向：家人存量净持仓与大资金存量净持仓方向相反即标「反向」。
      只看方向，不看金额——家人金额量级与大资金不可比。
    """
    empty = {"asOf": "", "inflow": [], "outflow": [], "note": ""}
    if not history:
        return empty
    latest = history[-1]
    per_symbol: dict[str, list[float]] = {}
    meta: dict[str, dict[str, object]] = {}
    for snapshot in history:
        for item in snapshot.get("instruments", []):
            sector = str(item.get("sector") or "")
            if any(word in sector for word in BIG_MONEY_EXCLUDE):
                continue
            groups = item.get("groups") or {}
            domestic = groups.get("domestic") or {}
            foreign = groups.get("foreign") or {}
            family = groups.get("family") or {}
            combined = float(domestic.get("amount") or 0) + float(foreign.get("amount") or 0)
            per_symbol.setdefault(str(item["symbol"]), []).append(combined)
            meta[str(item["symbol"])] = {
                "variety": str(item.get("variety") or item["symbol"]),
                "sector": sector,
                "bigNet": float(domestic.get("netPosition") or 0) + float(foreign.get("netPosition") or 0),
                "familyNet": float(family.get("netPosition") or 0),
                # 当日距离最新日的全序列长度在最后统一算 streak 时使用
            }

    def sign(value: float) -> int:
        return 1 if value > 0 else -1 if value < 0 else 0

    def window_stats(values: list[float], size: int) -> tuple[float | None, float | None]:
        if len(values) < size:
            return None, None
        segment = values[-size:]
        denominator = sum(abs(value) for value in segment)
        if not denominator:
            return None, None
        total = sum(segment)
        return round(total / 1e8, 2), round(abs(total) / denominator, 2)

    rows: list[dict[str, object]] = []
    for symbol, values in per_symbol.items():
        net5, consistency5 = window_stats(values, 5)
        if net5 is None:
            continue
        # 注意：这里**不能**用 5 日门槛过滤 row。
        # 各窗口独立排名，5 日噪声大但 20 日趋势清晰的品种必须能进 20 日榜；
        # 早期版本在此处按 5 日门槛过滤，导致 20 日榜只剩 5 日合格者的子集。
        direction = sign(net5)
        if direction == 0 and not any(window_stats(values, window)[0] for window in BIG_MONEY_WINDOWS):
            continue
        streak = 0
        for value in reversed(values):
            if sign(value) != direction:
                break
            streak += 1
        info = meta.get(symbol, {})
        big_net = float(info.get("bigNet") or 0)
        family_net = float(info.get("familyNet") or 0)
        if sign(family_net) == 0:
            family = "无方向"
        elif sign(big_net) and sign(family_net) == -sign(big_net):
            family = "反向"
        else:
            family = "同向"
        net10, consistency10 = window_stats(values, 10)
        net20, consistency20 = window_stats(values, 20)
        rows.append({
            "symbol": symbol,
            "variety": info.get("variety", symbol),
            "sector": info.get("sector", ""),
            "direction": "流入" if direction > 0 else "流出",
            "net5": net5, "net10": net10, "net20": net20,
            "consistency5": consistency5, "consistency10": consistency10, "consistency20": consistency20,
            "streak": streak,
            "family": family,
        })

    # 分窗口排名：5/10/20 日的榜单必然不同，合成一张表会漏掉只在长窗口上榜的品种
    # （2026-11-06 用户指出）。因此按窗口各出一份 Top5，由前端切换展示。
    windows: dict[str, dict[str, list[dict[str, object]]]] = {}
    for window in BIG_MONEY_WINDOWS:
        entries = []
        for row in rows:
            net = row.get(f"net{window}")
            consistency = row.get(f"consistency{window}")
            if net is None or consistency is None:
                continue
            if consistency < BIG_MONEY_CONSISTENCY_MIN or abs(net) < BIG_MONEY_AMOUNT_MIN:
                continue
            # 方向必须按各自窗口判定：5 日净流入、20 日净流出的品种是真实存在的，
            # 沿用 5 日方向会让负值混进流入榜（2026-11-06 实测踩到：EB −5.7 亿
            # 被列进 10 日流入）。
            entries.append({**row, "windowDirection": "流入" if float(net) > 0 else "流出"})
        pick = lambda direction: sorted(  # noqa: E731
            [row for row in entries if row["windowDirection"] == direction],
            key=lambda row: abs(float(row[f"net{window}"])),
            reverse=True,
        )[:5]
        windows[str(window)] = {"inflow": pick("流入"), "outflow": pick("流出")}

    return {
        "asOf": str(latest.get("date") or ""),
        "windows": windows,
        "note": f"同向占比≥{BIG_MONEY_CONSISTENCY_MIN} 且 |N日净额|≥{BIG_MONEY_AMOUNT_MIN} 亿；各窗口按自身净额排序",
    }


# 趋势资金（2026-11-27 定三家，2026-12-14 用户扩容为六家）。
# 六家：海通 / 东证 / 永安（趋势跟随见长）+ 高盛 / 国泰君安 / 中财（2026-12-14 并入）。
#
# 口径（2026-12-14 用户改，取代原「三家同日同向才算共振」）：
#   **不再要求六家同时同向**——覆盖度差一个量级（中财当日仅 10 个品种、高盛 31、
#   国泰君安 56），六家交集只剩 3 个品种，等于把信号删掉。
#   改为「每家各自取窗口内净多前 5 / 净空前 5，六家汇总后按品种去重」：
#   同一品种被越多机构列进同侧前五，说明越多钱在同一方向上动了它——
#   强度由「上榜家数」表达，而不是靠六家全同向这种几乎不会发生的条件。
TREND_MONEY_BROKERS = ("海通", "东证", "永安", "高盛", "国泰君安", "中财")
# 2026-11-27 用户改为 1 / 3 / 5 日：这几家偏短线切换，10 日窗口把节奏抹平了。
TREND_MONEY_WINDOWS = (1, 3, 5)
TREND_MONEY_TOP_N = 5


def trend_money_driver(total: float, parts: dict[str, float]) -> str:
    """净变动由「主动加仓」还是「对手方减仓」驱动。

    多头净增可以来自加多，也可以来自空头回补；两者含义不同：
    前者是新资金进场，后者只是空头撤退，往往不足以支撑趋势。
    阈值取 1.5 倍，介于两可之间时标「混合」，不做过度解读。
    """
    if total > 0:
        primary, secondary = parts["addLong"], parts["reduceShort"]
    else:
        primary, secondary = parts["addShort"], parts["reduceLong"]
    if primary <= 0 and secondary <= 0:
        return "无"
    if primary >= secondary * 1.5:
        return "加多驱动" if total > 0 else "加空驱动"
    if secondary >= primary * 1.5:
        return "减空驱动" if total > 0 else "减多驱动"
    return "混合"


def _broker_flows(report_date: str) -> dict[str, dict[str, dict[str, float]]]:
    """{品种: {券商关键词: {net, addLong, reduceLong, addShort, reduceShort}}}。

    只保留目标六家（核心三家 + 观察三家）。拆开四个分项的原因（2026-11-27 用户要求）：
    净额会把「减仓」伪装成方向——东证 A 当日减多 1,566、减空 2,298，
    净 +732 读起来像加多，实际是双边撤退而非看多。
    恒等式：net = addLong − reduceLong − addShort + reduceShort。
    """
    flows: dict[str, dict[str, dict[str, float]]] = {}
    for row in load_position_rows(report_date):
        broker = str(row.get("broker") or "")
        for key in TREND_MONEY_BROKERS:
            if key in broker:
                flows.setdefault(str(row["symbol"]), {})[key] = {
                    "net": number(row.get("flow_score")),
                    "addLong": number(row.get("add_long")),
                    "reduceLong": number(row.get("reduce_long")),
                    "addShort": number(row.get("add_short")),
                    "reduceShort": number(row.get("reduce_short")),
                }
    return flows


def _seat_dates(report_date: str, count: int) -> list[str]:
    """可用的席位文件日期（≤ 报告日），用于确定趋势资金的回看窗口。

    直接从 data/*main_position_rows_*.csv 推导，而不是复用 snapshot history：
    回填历史时快照可能不全，但席位文件是按日独立落盘的，更可靠。
    """
    seen: set[str] = set()
    for path in (ROOT / "data").glob("*main_position_rows_*.csv"):
        match = re.search(r"(\d{8})", path.stem)
        if match and match.group(1) <= report_date:
            seen.add(match.group(1))
    return sorted(seen)[-count:]


def build_trend_money(report_date: str, instruments: list[dict]) -> dict[str, object]:
    """六家各自取净多 / 净空前五 → 汇总去重。

    口径（2026-12-14 用户定，取代「三家同日同向才算共振」）：
    - 每家在自己的窗口净额排名里各取前 5（净多榜 / 净空榜），六家合并后按品种去重。
      同一品种被几家列进同一侧前五 = 几家在同一个方向上动了它，强度看「上榜家数」，
      不再要求六家同时同向。
    - 不做六家同向门槛的原因：覆盖度差一个量级（中财当日 10 个品种、高盛 31、
      国泰君安 56），六家交集只剩 3 个品种，门槛等于删掉信号。
    - 交易所只公布**前 20 名会员**，某家没上榜 ≠ 零持仓：缺席不写 0，
      只按实际在榜天数累加（否则会把"没数据"读成"没动作"）。
    - 同一品种若被某家列净多、又被另一家列净空，只出现一次：按六家合计净额归侧，
      并标 `conflict` 与反侧家数，避免同一品种在两个榜上各说一次。
    - 单位是手；`amount` 是手数 × 每手保证金的估算，与行情合约可能不同月。
    """
    step = max(TREND_MONEY_WINDOWS)
    dates = _seat_dates(report_date, step)
    if not dates:
        return {"asOf": "", "brokers": list(TREND_MONEY_BROKERS), "windows": {}}
    per_date = {date: _broker_flows(date) for date in dates}
    meta = {str(item["symbol"]): item for item in instruments}

    windows: dict[str, object] = {}
    ranked_symbols = 0
    for window in TREND_MONEY_WINDOWS:
        span = dates[-window:]
        aggregated: dict[str, dict[str, object]] = {}
        for date in span:
            for symbol, flows in per_date[date].items():
                entry = aggregated.setdefault(symbol, {
                    "brokers": {},
                    "parts": {"addLong": 0.0, "reduceLong": 0.0,
                              "addShort": 0.0, "reduceShort": 0.0},
                })
                for key in TREND_MONEY_BROKERS:
                    flow = flows.get(key)
                    if flow is None:
                        continue                  # 当日没上榜 → 缺失，不补 0
                    entry["brokers"][key] = entry["brokers"].get(key, 0.0) + flow["net"]
                    for field in entry["parts"]:
                        entry["parts"][field] += flow[field]
        ranked_symbols = len(aggregated)

        long_hits: dict[str, list[str]] = {}
        short_hits: dict[str, list[str]] = {}
        for key in TREND_MONEY_BROKERS:
            ranked = sorted(
                ((float(entry["brokers"][key]), symbol)
                 for symbol, entry in aggregated.items() if key in entry["brokers"]),
                key=lambda pair: (pair[0], pair[1]),
                reverse=True,
            )
            for net, symbol in [pair for pair in ranked if pair[0] > 0][:TREND_MONEY_TOP_N]:
                long_hits.setdefault(symbol, []).append(key)
            for net, symbol in [pair for pair in ranked if pair[0] < 0][-TREND_MONEY_TOP_N:]:
                short_hits.setdefault(symbol, []).append(key)

        rows: list[dict] = []
        for symbol in set(long_hits) | set(short_hits):
            entry = aggregated[symbol]
            longs = sorted(long_hits.get(symbol, []), key=TREND_MONEY_BROKERS.index)
            shorts = sorted(short_hits.get(symbol, []), key=TREND_MONEY_BROKERS.index)
            total = sum(entry["brokers"].values())
            side_long = bool(longs) and (total > 0 or (total == 0 and len(longs) >= len(shorts)))
            hits = longs if side_long else shorts
            item = meta.get(symbol) or {}
            margin = number((item.get("margin") or {}).get("perLot"))
            parts = entry["parts"]
            rows.append({
                "symbol": symbol,
                "variety": item.get("variety") or symbol,
                "sector": item.get("sector") or "",
                "side": "净多" if side_long else "净空",
                "count": len(hits),
                "brokers": hits,
                "counterpart": shorts if side_long else longs,
                "conflict": bool(longs) and bool(shorts),
                "total": round(total),
                "amount": round(total * margin / 1e8, 2) if margin else None,
                "parts": {field: round(value) for field, value in parts.items()},
                "driver": trend_money_driver(total, parts),
            })
        rows.sort(key=lambda row: (row["count"], abs(row["total"])), reverse=True)
        windows[str(window)] = {
            "long": [row for row in rows if row["side"] == "净多"],
            "short": [row for row in rows if row["side"] == "净空"],
        }
    return {
        "asOf": dates[-1],
        "brokers": list(TREND_MONEY_BROKERS),
        "topN": TREND_MONEY_TOP_N,
        "coverage": {"rankedSymbols": ranked_symbols, "universe": len(instruments)},
        "note": f"每家各自取窗口净额前 {TREND_MONEY_TOP_N}（净多 / 净空分别排），"
                "六家汇总后按品种去重；同一品种只出现一次，合计按实际在榜天数累加，"
                "未上榜按缺失处理、不补 0。上榜家数 = 有几家在同一个方向上动了它。",
        "windows": windows,
    }


METAL_GROUPS = (
    ("贵金属", ("AU", "AG")),
    ("工业金属", ("CU", "AL", "ZN", "PB", "NI", "SN")),
    ("新能源金属", ("LC", "SI")),
    ("黑色与铝链", ("AO", "SS", "I")),
)
METAL_CORE = ("AU", "AG", "CU")
RATIO_WINDOW = 60


def _close_series(history: list[dict], symbol: str) -> list[float]:
    values: list[float] = []
    for snapshot in history:
        for item in snapshot.get("instruments", []):
            if item.get("symbol") != symbol:
                continue
            close = (item.get("quote") or {}).get("close")
            if close:
                values.append(float(close))
    return values


def _percentile(values: list[float], current: float) -> int | None:
    if not values:
        return None
    return round(100 * sum(1 for value in values if value <= current) / len(values))


def _metal_flags(ret20: float | None, seat: float | None, basis: float | None) -> list[str]:
    """背离标签：价格、席位、基差三者方向不一致时点出来。

    只用「明显不一致」的组合，避免每个品种都挂满标签而失去筛选意义。
    """
    flags: list[str] = []
    if ret20 is not None and seat is not None:
        if ret20 <= -3 and seat >= 50:
            flags.append("价格跌·席位多")
        elif ret20 >= 3 and seat <= -50:
            flags.append("价格涨·席位空")
    if ret20 is not None and basis is not None:
        if basis >= 3 and ret20 <= -3:
            flags.append("现货升水·期货跌")
        elif basis <= -1 and ret20 >= 3:
            flags.append("现货贴水·期货涨")
    return flags


def build_metals(snapshot: dict, history: list[dict]) -> dict[str, object]:
    """金属板块观察。全部字段来自现有快照，不引入外部成本数据。"""
    instruments = {str(item["symbol"]): item for item in snapshot.get("instruments", [])}
    cta = {str(row["symbol"]): row for row in snapshot.get("cta", [])}
    rows: list[dict] = []
    for group, symbols in METAL_GROUPS:
        for symbol in symbols:
            item = instruments.get(symbol)
            if not item:
                continue
            row = cta.get(symbol) or {}
            basis_rows = (item.get("fundamentals") or {}).get("basis") or []
            latest_basis = basis_rows[-1] if basis_rows else {}
            warehouse_rows = (item.get("fundamentals") or {}).get("warehouseReceipt") or []
            latest_warehouse = warehouse_rows[-1] if warehouse_rows else {}
            ret20 = row.get("return20d")
            seat = (row.get("factors") or {}).get("seat")
            basis_pct = latest_basis.get("basis_pct")
            rows.append({
                "symbol": symbol,
                "variety": item.get("variety") or symbol,
                "group": group,
                "close": (item.get("quote") or {}).get("close"),
                "ret10": row.get("ret10"),
                "ret20": ret20,
                "trend": (row.get("factors") or {}).get("trend"),
                "seat": seat,
                "basisPct": basis_pct,
                "basisDate": latest_basis.get("sourceDate"),
                "warehouse": latest_warehouse.get("warehouse_receipt"),
                "warehouseChange": latest_warehouse.get("change"),
                "cta": row.get("score"),
                "signal": row.get("signal"),
                "recovery": row.get("recovery"),
                "flags": _metal_flags(ret20, seat, basis_pct),
            })

    ratios: dict[str, object] = {}
    series = {symbol: _close_series(history, symbol) for symbol in ("AU", "AG", "CU")}
    for key, label, numerator, denominator, scale in (
        ("goldSilver", "金银比", "AU", "AG", 1000.0),
        ("copperGold", "铜金比", "CU", "AU", 1.0),
    ):
        left, right = series[numerator], series[denominator]
        size = min(len(left), len(right), RATIO_WINDOW + 1)
        if size < 21:
            continue
        values = [left[-size + index] / (right[-size + index] / scale) for index in range(size)]
        current = values[-1]
        ratios[key] = {
            "label": label,
            "value": round(current, 1),
            "change20": round(current - values[-21], 1),
            "percentile": _percentile(values, current),
            "low": round(min(values), 1),
            "high": round(max(values), 1),
            "window": size,
        }

    return {
        "asOf": str(snapshot.get("date") or ""),
        "core": [row for row in rows if row["symbol"] in METAL_CORE],
        "cross": rows,
        "ratios": ratios,
        "note": "成本曲线位置（尾部产能盈利、成本陡峭度）需按产能分位数的现金成本数据，"
                "本系统无授权来源，故不提供该维度；此处只用行情、席位、基差与仓单。",
    }


# ================= 总览首屏判读块（Hero P1，2026-12-22） =================
# 背景：总览原有 6 张等权摘要卡 + 7 个同权重章节，读者第一眼不知道「今天先看什么」。
# Hero 只回答三件事：① 三组核心读数各指向哪边；② 它们是否同向；③ 若只看一个品种，
# 今天看哪个、下一步看什么价位。所有字段都取自本快照既有结果，不在前端另算：
#   - 读数：summary（三方净方向）/ cta（强档数）/ trendMoney.windows["5"]；
#   - 焦点规则（2026-12-22 用户确认）：cta 中 directionConflict=true 的品种里，
#     取 |趋势因子分 − 席位因子分| 最大者。12-21 为碳酸锂 LC（+59 vs −100，差 159）；
#   - 价位：该品种 technical.keyLevels，取现价上方最近压力和下方最近两档支撑；
#     技术位与行情合约不同月时不给出价位（避免拿不同月份合约的价位作比较）。


def _hero_tone(long_count: int, short_count: int) -> str:
    if long_count > short_count:
        return "bull"
    if short_count > long_count:
        return "bear"
    return "neutral"


def _price_text(value: float) -> str:
    return f"{value:,.2f}" if abs(value) < 100 else f"{value:,.0f}"


def _hero_levels(instrument: dict[str, object] | None) -> tuple[dict[str, object] | None, str]:
    """返回 (关键位 dict, 下一步句)。缺技术位或合约不同月 → (None, "")。"""
    if not instrument:
        return None, ""
    technical = instrument.get("technical") or {}
    quote = instrument.get("quote") or {}
    key_levels = technical.get("keyLevels") or {}
    if not key_levels:
        return None, ""
    quote_contract = contract_key(quote.get("contract"))
    technical_contract = contract_key(technical.get("contract"))
    if quote_contract and technical_contract and quote_contract != technical_contract:
        return None, ""
    close = optional_number(quote.get("close"))
    if close is None:
        close = optional_number(technical.get("close"))
    if close is None:
        return None, ""

    def clean(entries: object, predicate) -> list[dict[str, object]]:
        rows = []
        for entry in entries or []:
            value = optional_number((entry or {}).get("value"))
            if value is not None and predicate(value):
                rows.append({
                    "label": str(entry.get("label") or ""),
                    "value": round(value, 2),
                    "text": _price_text(value),
                })
        return rows

    resistances = sorted(clean(key_levels.get("resistances"), lambda value: value > close), key=lambda row: row["value"])
    supports = sorted(clean(key_levels.get("supports"), lambda value: 0 < value < close), key=lambda row: row["value"], reverse=True)
    if not resistances and not supports:
        return None, ""
    levels: dict[str, object] = {
        "resistance": resistances[0] if resistances else None,
        "support1": supports[0] if supports else None,
        "support2": supports[1] if len(supports) > 1 else None,
    }
    parts = []
    if resistances:
        first = resistances[0]
        parts.append(f"站上 {first['text']}（{first['label'] or '上方压力'}）才算修复")
    if supports:
        first = supports[0]
        if len(supports) > 1:
            second = supports[1]
            parts.append(f"跌破 {first['text']}（{first['label'] or '支撑'}）看 {second['text']}（{second['label'] or '下一档'}）")
        else:
            parts.append(f"跌破 {first['text']}（{first['label'] or '支撑'}）转弱")
    return levels, "；".join(parts)


def _hero_focus(snapshot: dict[str, object]) -> dict[str, object] | None:
    candidates = []
    for row in snapshot.get("cta") or []:
        if not row.get("directionConflict"):
            continue
        factors = row.get("factors") or {}
        trend, seat = factors.get("trend"), factors.get("seat")
        if trend is None or seat is None:
            continue
        candidates.append((abs(float(trend) - float(seat)), str(row.get("symbol") or ""), row, float(trend), float(seat)))
    if not candidates:
        return None
    candidates.sort(key=lambda entry: (-entry[0], entry[1]))
    gap, symbol, row, trend, seat = candidates[0]
    instruments = snapshot.get("instruments") or []
    instrument = next((item for item in instruments if str(item.get("symbol")) == symbol), None)
    levels, next_step = _hero_levels(instrument)
    quote = (instrument or {}).get("quote") or {}
    close = optional_number(quote.get("close"))
    if close is None:
        close = optional_number(row.get("close"))
    score = row.get("score")
    numeric_score = float(score) if isinstance(score, (int, float)) else None
    tone = "bull" if numeric_score is not None and numeric_score > 0 else "bear" if numeric_score is not None and numeric_score < 0 else "neutral"
    return {
        "symbol": symbol,
        "variety": str(row.get("variety") or symbol),
        "sector": str(row.get("sector") or (instrument or {}).get("sector") or ""),
        "close": close,
        "changePct": optional_number(row.get("changePct")),
        "score": score,
        "signal": str(row.get("signal") or ""),
        "tone": tone,
        "trend": round(trend),
        "seat": round(seat),
        "gap": round(gap),
        "reason": f"趋势 {trend:+.0f} / 席位 {seat:+.0f}，差值 {gap:.0f}，为当日趋势与席位背离最大",
        "next": next_step,
        "levels": levels,
    }


def build_hero(snapshot: dict[str, object]) -> dict[str, object]:
    summary = snapshot.get("summary") or {}
    cta_rows = snapshot.get("cta") or []
    trend_money = snapshot.get("trendMoney") or {}
    window5 = (trend_money.get("windows") or {}).get("5") or {}

    bullish = int(summary.get("bullishCount") or 0)
    bearish = int(summary.get("bearishCount") or 0)
    instrument_count = int(summary.get("instrumentCount") or 0)
    strong_bull = sum(1 for row in cta_rows if row.get("signal") == "强多")
    strong_bear = sum(1 for row in cta_rows if row.get("signal") == "强空")
    tm_long = len(window5.get("long") or [])
    tm_short = len(window5.get("short") or [])
    has_cta = bool(cta_rows)
    has_trend = bool(window5)

    breadth_tone = _hero_tone(bullish, bearish)
    cta_tone = _hero_tone(strong_bull, strong_bear) if has_cta else "neutral"
    tm_tone = _hero_tone(tm_long, tm_short) if has_trend else "neutral"
    complete = has_cta and has_trend
    if complete and breadth_tone == cta_tone == tm_tone and breadth_tone != "neutral":
        sentence = "三组读数同向偏多。" if breadth_tone == "bull" else "三组读数同向偏空。"
    elif complete and breadth_tone == cta_tone == tm_tone == "neutral":
        sentence = "三组读数均无方向。"
    elif complete:
        headline = {"bull": "整体偏多", "bear": "整体偏空", "neutral": "多空均衡"}[breadth_tone]
        sentence = f"{headline}，三组读数未同向。"
    else:
        sentence = "该快照读数不完整，仅列可用项。"

    coverage = trend_money.get("coverage") or {}
    readings = [
        {
            "key": "netDirection",
            "label": "三方净方向",
            "value": f"{bullish} 多 / {bearish} 空",
            "note": f"商品样本 {instrument_count} 个，按保证金金额判断",
            "tone": breadth_tone,
        },
        {
            "key": "ctaStrong",
            "label": "CTA 强档",
            "value": f"{strong_bull} 强多 / {strong_bear} 强空" if has_cta else "未收录",
            "note": "总分 ≥ +35 / ≤ −35 · 覆盖按可用因子重算" if has_cta else "该日快照没有 CTA 评分",
            "tone": cta_tone,
        },
        {
            "key": "trendMoney5",
            "label": "趋势资金 5 日",
            "value": f"{tm_long} 净多 / {tm_short} 净空" if has_trend else "未收录",
            "note": (
                f"六家前五汇总去重 · 覆盖 {coverage.get('rankedSymbols', '—')}/{coverage.get('universe', '—')} 个品种"
                if has_trend else "该日快照没有趋势资金数据"
            ),
            "tone": tm_tone,
        },
    ]

    def amount_note(item: dict[str, object]) -> str:
        amount = optional_number(item.get("amountSignal"))
        if amount is None:
            return ""
        text = f"{amount / 1e8:+.2f} 亿"
        if item.get("amountScope") == "adjacent":
            text += "（邻月估算）"
        elif item.get("amountScope") == "unknown":
            text += "（合约无法对应）"
        return text

    def leader(item: dict[str, object] | None) -> dict[str, str]:
        if not item:
            return {"value": "暂无", "note": ""}
        value = f"{item.get('variety') or ''} {item.get('symbol') or ''}".strip()
        return {"value": value, "note": amount_note(item)}

    secondary = [
        {
            "label": "内外资同向",
            "value": f"{int(summary.get('domesticForeignSameCount') or 0)} 个",
            "note": f"家人反向 {int(summary.get('familyReverseCount') or 0)} 个，仅参考",
            "tone": "neutral",
        },
        {"label": "最强净多", **leader(summary.get("strongestBullish")), "tone": "bull"},
        {"label": "最强净空", **leader(summary.get("strongestBearish")), "tone": "bear"},
    ]

    return {
        "stance": {"bull": "偏多", "bear": "偏空", "neutral": "均衡"}[breadth_tone],
        "tone": breadth_tone,
        "sentence": sentence,
        "readings": readings,
        "focus": _hero_focus(snapshot),
        "secondary": secondary,
    }


def build_ec_snapshot_block(report_date: str) -> dict | None:
    """读取 fetch_ec_observation.py 生成的原料 JSON 与手录配置，构建快照 EC 块。缺文件返回 None。"""
    raw_path = ROOT / "data" / "ec_observation.json"
    manual_path = ROOT / "config" / "ec_observation_manual.json"
    if not raw_path.exists():
        print(f"[warn] 未找到 {raw_path}，快照 EC 块留空（先跑 make ec REPORT_DATE={report_date}）")
        return None
    try:
        raw = read_json(raw_path)
        manual = read_json(manual_path) if manual_path.exists() else {}
        return build_ec_observation(raw, report_date, manual)
    except Exception as exc:
        print(f"[warn] EC 观察块构建失败（不阻断主站快照）: {exc}")
        return None


def finalize_cta_snapshot(snapshot: dict, history: list[dict], path: Path) -> None:
    date = snapshot['date']
    snapshot['cta'] = build_cta_rows(history, load_loss_rows(date), load_option_rows(date))
    snapshot['bigMoneyTrend'] = build_big_money_trend(history)
    snapshot['metals'] = build_metals(snapshot, history)
    apply_focus_scores(snapshot, load_observations())
    # Hero 放在 apply_focus_scores 之后：人工复核过的技术分改写要反映到判读块。
    snapshot['hero'] = build_hero(snapshot)
    # 欧线观察（2026-12-25）：独立现金交割品种，无席位/仓单；build_ec_observation 内部严格截断到 <= report_date。
    snapshot['ec'] = build_ec_snapshot_block(date)
    # Do not touch the valid snapshot until all score and baseline checks have passed.
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(snapshot, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    temporary.replace(path)


def main() -> None:
    common_dates = sorted(
        discover_dates("institutional_seat_report") & discover_dates("margin_weighted_seat_report"),
        reverse=True,
    )
    if not common_dates:
        raise SystemExit("No common institutional and margin-weighted snapshots were found.")

    requested_date = os.environ.get("REPORT_DATE", "").strip()
    target_date = requested_date or common_dates[0]
    if target_date not in common_dates:
        raise SystemExit(f"No build inputs were found for REPORT_DATE={target_date}.")
    generated_snapshots = {target_date: build_snapshot(target_date)}
    validate_seat_evidence(
        generated_snapshots[target_date],
        load_position_rows(target_date),
        target_date,
    )
    validate_universe_not_shrunk(generated_snapshots[target_date], target_date)
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    target_path = SNAPSHOT_DIR / f"{target_date}.json"
    if target_path.exists() and os.environ.get("REBUILD_SNAPSHOT") != "1":
        raise SystemExit("Snapshot already exists; inspect evidence changes before explicitly setting REBUILD_SNAPSHOT=1")
    # 历史快照：本地优先，缺失的从部署仓**只读补读**，不复制落盘（2026-12-09）。
    # 旧实现 shutil.copy2 把 113 份（71 MB）复制回本地，等于每次构建都重建一份
    # 与部署仓完全重复的副本；改成只读穿透后本地只保留当期快照。
    # 本地优先是刻意的：回填刚重算完、尚未发布的那一期不能被部署仓旧版覆盖。
    persisted_snapshots: dict[str, dict[str, object]] = {}
    for path in SNAPSHOT_DIR.glob("*.json"):
        if re.fullmatch(r"\d{8}", path.stem):
            payload = read_json(path)
            if payload:
                persisted_snapshots[path.stem] = payload
    deployed = resolve_deploy_snapshots()
    if deployed is not None:
        borrowed = 0
        for old in deployed.glob("*.json"):
            if re.fullmatch(r"\d{8}", old.stem) and old.stem not in persisted_snapshots:
                payload = read_json(old)
                if payload:
                    persisted_snapshots[old.stem] = payload
                    borrowed += 1
        if borrowed:
            print(f"[info] 从 {deployed} 只读取用 {borrowed} 份历史快照（不落盘）")
    else:
        print("[warn] 未找到部署仓快照目录，历史窗口可能不完整（可设 PUBLIC_REPO_DIR 指定）")
    persisted_snapshots.update(generated_snapshots)
    snapshots = {
        date: persisted_snapshots[date]
        for date in sorted(persisted_snapshots, reverse=True)
    }
    history: list[dict] = []
    for date in sorted(snapshots):
        history.append(snapshots[date])
        if date == target_date:
            finalize_cta_snapshot(snapshots[date], history, SNAPSHOT_DIR / f"{date}.json")
    generated_at = datetime.now(BEIJING)
    payload = {
        "generatedAt": generated_at.isoformat(timespec="seconds"),
        "dates": list(snapshots),
        "latestDate": next(iter(snapshots)),
        "snapshots": snapshots,
    }

    TARGET_DIR.mkdir(parents=True, exist_ok=True)
    write_browser_data(SOURCE_DIR / "focus-technical-data.js", load_observations())
    # v2 前端资产（2026-09-11 前端统一：v1 styles.css 已退役，见 docs/daily-data-update-handoff.md）
    for asset in ("index.html", "styles-v2.css", "app.js", "history-store.js", "journal-sync.js", "review-import.js", "focus-technical.js", "focus-technical-data.js", "favicon.svg", "404.html", "robots.txt"):
        shutil.copy2(SOURCE_DIR / asset, TARGET_DIR / asset)
    hero_source = SOURCE_DIR / "assets" / "hero.svg"
    if hero_source.is_dir():
        shutil.copytree(hero_source, TARGET_DIR / "assets", dirs_exist_ok=True)
    elif hero_source.is_file():
        (TARGET_DIR / "assets").mkdir(exist_ok=True)
        shutil.copy2(hero_source, TARGET_DIR / "assets" / "hero.svg")
    for filename in ("cover.webp", "demo.mp4"):
        demo = SOURCE_DIR / "assets" / "demo" / filename
        if demo.is_file():
            dest = TARGET_DIR / "assets" / "demo" / filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(demo, dest)
    build_version = datetime.now().strftime("%Y%m%d%H%M%S")
    index_path = TARGET_DIR / "index.html"
    index_html = index_path.read_text(encoding="utf-8")
    # 版本戳：正则容忍 ./ 前缀与既有 ?v=（旧写法精确匹配 'src="app.js"'，
    # 对实际引用 './app.js?v=...' 全部静默失效，戳永远停在首次手写值）
    index_html = re.sub(r'(href="(?:\./)?styles(?:-v2)?\.css)(?:\?v=[^"]*)?"', rf'\1?v={build_version}"', index_html)
    index_html = re.sub(r'(src="(?:\./)?(?:app|history-store|journal-sync|review-import|focus-technical|focus-technical-data)\.js)(?:\?v=[^"]*)?"', rf'\1?v={build_version}"', index_html)
    index_path.write_text(index_html, encoding="utf-8")
    data_dir = TARGET_DIR / "data"
    data_dir.mkdir(exist_ok=True)
    for obsolete in ("dashboard.json", "dashboard-lite.json"):
        (data_dir / obsolete).unlink(missing_ok=True)
    # 首屏加速：页面先拉这份几 KB 的 meta + 最新日快照，其余历史快照由 app.js 按需补载
    meta_payload = {
        "generatedAt": payload["generatedAt"],
        "dates": payload["dates"],
        "latestDate": payload["latestDate"],
    }
    with (data_dir / "dashboard-meta.json").open("w", encoding="utf-8") as handle:
        json.dump(meta_payload, handle, ensure_ascii=False, separators=(",", ":"))
    latest_summary = snapshots[payload["latestDate"]]["summary"]
    manifest = {
        "schemaVersion": 1,
        "runId": f"{payload['latestDate']}-{generated_at.strftime('%Y%m%dT%H%M%S%z')}",
        "generatedAt": payload["generatedAt"],
        "latestDate": payload["latestDate"],
        "snapshotCount": len(snapshots),
        "snapshotDates": list(snapshots),
        "sourceFiles": {
            key: latest_summary.get(key, "")
            for key in (
                "quoteSourceFile",
                "thsSourceFile",
                "basisSourceFile",
                "warehouseSourceFile",
                "mysteelFundamentalSourceFile",
            )
        },
        "outputs": ["index.html", "styles-v2.css", "app.js", "history-store.js", "journal-sync.js", "review-import.js", "data/dashboard-meta.json", "data/snapshots/"],
    }
    with (TARGET_DIR / "run-manifest.json").open("w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
    print(f"Built {TARGET_DIR / 'index.html'} with {len(snapshots)} snapshots.")


if __name__ == "__main__":
    main()
