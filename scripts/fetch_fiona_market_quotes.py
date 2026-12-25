# -*- coding: utf-8 -*-
"""繁微 Fiona 行情 → 网站行情 CSV（2026-09-22 迁移，替代本地新浪 sina_quhe 链路）。

数据源：`futures_market_data` MCP（streamable HTTP，公开免鉴权）
    https://track.finoview.com.cn/fiona/mcp/futures_market_data

调用构成（约 59 次/天）：
1. `get_futures_snapshot_quotes`（无参，1 次）→ 87 品种的活跃合约 + 当日行情快照
   字段：开盘价/收盘价/最高价/最低价/成交量/成交额/结算价/前结算价/涨跌额/涨跌幅/持仓量
2. `get_futures_dominant_quotes`（symbol 每次 1 个，日线）→ 主力收盘价序列
   用于计算 return_10d/20d/30d/monthly_return 与持仓量日变化（约 58 次）
   注：接口自 2026-11-09 起单次仅接受 1 个品种且已移除 limit 参数，
       多品种与 limit 都会返回无 structuredContent 的校验错误。

输出（列与既有 CSV 完全兼容，下游零改动）：
    data/fiona_main_quotes_<date>.csv   —— 与 sina_quhe_main_quotes 同 schema
    data/ths_main_quotes_<date>.csv     —— 与同花顺转录同 schema（marketFlow 行）
    data/fiona_raw/quotes_<date>.json   —— 原始快照（留档，便于回溯口径）

用法：
    REPORT_DATE=20260922 python scripts/fetch_fiona_market_quotes.py
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
RUN_DATE = os.environ.get("REPORT_DATE", "").strip()
OUT_DIR = Path(os.environ["FIONA_OUT_DIR"]) if os.environ.get("FIONA_OUT_DIR") else ROOT / "data"
RAW_DIR = OUT_DIR / "fiona_raw"

MCP_URL = os.environ.get(
    "FIONA_MCP_URL",
    "https://track.finoview.com.cn/fiona/mcp/futures_market_data",
)
SYMBOLS_PER_SERIES_CALL = 1   # 接口硬上限（2026-11-09 起单次仅支持 1 个品种）
SERIES_LOOKBACK_DAYS = 55     # 覆盖 30 个交易日 + 当月首日

# 席位/品种口径唯一来源：config/seat_universe.yaml。
# 本链路排除名单语义（SC/EC 必须保留、席位链路须排除）详见 yaml 注释。
import ts_config  # noqa: E402

FINANCE_SYMBOLS = ts_config.finance_symbols()
# SC(原油)、EC(集运欧线) 属 build 的 QUOTE_ONLY_VARIETIES，必须留在行情宇宙内
# （2026-09-22 Fiona 迁移时误排除，2026-09-23 修复）。
EXCLUDED_SYMBOLS = ts_config.excluded_symbols("fiona_market_quotes")
DEAD_SYMBOLS = ts_config.dead_symbols()
SKIP_SYMBOLS = FINANCE_SYMBOLS | EXCLUDED_SYMBOLS | DEAD_SYMBOLS

EXCHANGE_NAMES = {
    "SHF": "上期所", "INE": "上期能源", "DCE": "大商所",
    "CZC": "郑商所", "GFE": "广期所", "CFE": "中金所",
}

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
    "returns_rollover", "returns_source",
]

# 换月期区间涨幅替代：Fiona 无现成"加权合约"接口，用单品种全合约日线
# 按前一日持仓量加权构造收益链（持仓量加权合约指数）。每次按品种查询最多
# 返回 60 个交易日全合约，SERIES_LOOKBACK_DAYS=55 自然日一般 38-40 个交易日。
WEIGHTED_SERIES_WORKERS = 5
ROLLOVER_PERIOD_TOKENS = {"月度", "10d", "20d", "30d"}


# ---------------------------------------------------------------- MCP

def mcp_call(tool: str, arguments: dict, *, retries: int = 3) -> dict:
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
                raise RuntimeError(f"{tool} 响应无法解析")
            if "error" in payload:
                raise RuntimeError(f"{tool} 返回错误: {str(payload['error'])[:160]}")
            result = payload.get("result", {})
            if "structuredContent" not in result:
                raise RuntimeError(f"{tool} 缺少 structuredContent")
            return result["structuredContent"]
        except (urllib.error.URLError, TimeoutError, RuntimeError) as exc:
            last_error = exc
    raise RuntimeError(f"{tool} 调用失败: {last_error}")


def rows_as_dicts(block: dict) -> list[dict]:
    columns = block.get("columns") or []
    return [dict(zip(columns, row)) for row in (block.get("rows") or [])]


# ---------------------------------------------------------------- 工具

def to_float(value: object) -> float | None:
    text = str(value).replace(",", "").replace("%", "").strip()
    if text in ("", "-", "--", "None", "nan", "null", "\t"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def pick(item: dict, *keys: str) -> object:
    """按候选键顺序取第一个非空值。

    Fiona 接口的列名会在中英文之间切换：get_futures_snapshot_quotes 用中文
    （品种代码/交易日期/收盘价），而 get_futures_dominant_quotes 自 2026-09-24
    起改用英文（underlying_symbol/date/close/open_interest）。只认一套键名会
    静默丢掉全部行（2026-09-24 曾致 58/58 区间涨幅为空），故此处两套都认。
    """
    for key in keys:
        value = item.get(key)
        if value is not None and str(value).strip() != "":
            return value
    return None


def workdays_back(end: str, days: int) -> str:
    """粗略回溯自然日（覆盖足够交易日，多取无妨）。"""
    when = datetime.strptime(end, "%Y%m%d") - timedelta(days=days)
    return when.strftime("%Y%m%d")


def build_returns(
    series: list[tuple[str, float]],
    contract_by_day: dict[str, str] | None = None,
) -> dict[str, float | None]:
    """按日期升序的收盘价序列计算 10/20/30 交易日与当月涨幅。

    换月感知（2026-10-26 审计建议）：主力序列在换月日会把新旧两个合约的收盘价
    拼在一起，跨月价差（基差收敛、近远月升贴水）会被当成涨跌幅。
    若起点与终点的合约不同，该期收益置空，并把受阻周期写入 returns_rollover，
    由前端显示「因换月不可比」——宁可缺数，不给出可被误读的趋势值。
    """
    empty = {
        "return_10d": None, "return_20d": None, "return_30d": None,
        "monthly_return": None, "returns_rollover": "",
    }
    if not series:
        return empty
    last_day, last_close = series[-1]
    lookup = contract_by_day or {}
    last_contract = lookup.get(last_day)
    rolled: list[str] = []

    def same_contract(day: str) -> bool:
        anchor = lookup.get(day)
        if not last_contract or not anchor:
            return True          # 合约未知时不臆断为换月
        return anchor == last_contract

    def pct_over(bars: int) -> float | None:
        if len(series) <= bars or not series[-1 - bars][1]:
            return None
        anchor_day = series[-1 - bars][0]
        if not same_contract(anchor_day):
            rolled.append(f"{bars}d")
            return None
        return round((last_close / series[-1 - bars][1] - 1) * 100, 2)

    month_prefix = last_day[:6]
    month_row = next(((d, c) for d, c in series if d.startswith(month_prefix)), None)
    monthly = None
    if month_row and month_row[1]:
        if same_contract(month_row[0]):
            monthly = round((last_close / month_row[1] - 1) * 100, 2)
        else:
            rolled.append("月度")
    return {
        "return_10d": pct_over(10),
        "return_20d": pct_over(20),
        "return_30d": pct_over(30),
        "monthly_return": monthly,
        "returns_rollover": ",".join(rolled),
    }


def build_weighted_index(rows: list[dict]) -> list[tuple[str, float]]:
    """单品种全合约日线 → 持仓量加权连续指数（前一日持仓量权重，日收益链）。

    换月期区间涨幅替代口径（2026-12-16）：主力单合约跨月不可比时，改用该品种
    全部挂牌合约的加权指数。每日加权收益 = Σ(前一日持仓量 × 当日收盘/前收 − 1)
    ÷ Σ(前一日持仓量)，指数逐日复利；新上市合约无前一日行情，当日不计入，
    次日起按持仓量纳入。仅在至少一个合约有可用权重时推进指数。
    """
    by_contract: dict[str, dict[str, tuple[float, float]]] = {}
    dates: set[str] = set()
    for row in rows:
        contract = str(pick(row, "合约代码", "contract") or "").strip().upper()
        day = re.sub(r"[^\d]", "", str(pick(row, "交易日期", "date") or ""))[:8]
        close = to_float(pick(row, "收盘价", "close"))
        oi = to_float(pick(row, "持仓量", "open_interest"))
        if not contract or len(day) != 8 or close is None or close <= 0:
            continue
        by_contract.setdefault(contract, {})[day] = (
            close, oi if oi is not None and oi > 0 else 0.0)
        dates.add(day)
    if not dates:
        return []
    ordered = sorted(dates)
    index = 100.0
    series = [(ordered[0], index)]
    for pos in range(1, len(ordered)):
        day, prev_day = ordered[pos], ordered[pos - 1]
        weight_sum = 0.0
        ret_sum = 0.0
        for bars in by_contract.values():
            if day not in bars or prev_day not in bars:
                continue
            close, _ = bars[day]
            prev_close, prev_oi = bars[prev_day]
            if prev_close <= 0 or prev_oi <= 0:
                continue
            weight_sum += prev_oi
            ret_sum += prev_oi * (close / prev_close - 1)
        if weight_sum > 0:
            index *= 1 + ret_sum / weight_sum
        series.append((day, index))
    return series


def build_weighted_returns(rows: list[dict], report_day: str) -> dict[str, float | None] | None:
    """加权合约指数的 10/20/30 日与当月涨幅；末日不是报告日或序列为空时返回 None。"""
    series = build_weighted_index(rows)
    if not series or series[-1][0] != report_day:
        return None
    last_day, last_value = series[-1]

    def pct_over(bars: int) -> float | None:
        if len(series) <= bars or not series[-1 - bars][1]:
            return None
        return round((last_value / series[-1 - bars][1] - 1) * 100, 2)

    month_row = next(((d, v) for d, v in series if d.startswith(last_day[:6])), None)
    monthly = (
        round((last_value / month_row[1] - 1) * 100, 2)
        if month_row and month_row[1] else None
    )
    return {
        "return_10d": pct_over(10),
        "return_20d": pct_over(20),
        "return_30d": pct_over(30),
        "monthly_return": monthly,
    }


def fetch_all_contract_rows(symbol: str, start: str, end: str) -> tuple[list[dict] | None, str | None]:
    """按品种抓全合约日线；行数超后端上限（400/无 structuredContent）时按日期对半拆分重试。

    SC/BU 等挂牌合约多的品种，40 个交易日全合约超过接口单次行数上限（约 500 行），
    直接查询会被后端拒绝；拆成两段后各段均在上限内，合并后覆盖完整窗口。
    """
    try:
        block = mcp_call("get_futures_timeseries_quotes", {
            "start_date": start, "end_date": end,
            "symbol": symbol, "frequency": "1d",
        })
        return rows_as_dicts(block), None
    except RuntimeError as exc:
        message = str(exc)
        if "structuredContent" not in message or start >= end:
            return None, message[:120]
        begin = datetime.strptime(start, "%Y%m%d")
        finish = datetime.strptime(end, "%Y%m%d")
        if (finish - begin).days < 1:
            return None, message[:120]
        middle = begin + (finish - begin) // 2
        next_begin = middle + timedelta(days=1)
        left, error = fetch_all_contract_rows(symbol, start, middle.strftime("%Y%m%d"))
        if error:
            return None, error
        right, error = fetch_all_contract_rows(symbol, next_begin.strftime("%Y%m%d"), end)
        if error:
            return None, error
        merged = {(str(pick(r, "合约代码", "contract") or ""), str(pick(r, "交易日期", "date") or "")): r
                  for r in (left or []) + (right or [])}
        return list(merged.values()), None


def fetch_weighted_returns(
    symbols: list[str], start: str, end: str,
) -> dict[str, list[dict]]:
    """并发抓取换月期品种的全合约日线；失败品种不进结果（保留原换月置空）。"""
    results: dict[str, list[dict]] = {}
    if not symbols:
        return results

    def worker(symbol: str) -> tuple[str, list[dict] | None, str | None]:
        return (symbol, *fetch_all_contract_rows(symbol, start, end))

    with ThreadPoolExecutor(max_workers=min(WEIGHTED_SERIES_WORKERS, len(symbols))) as pool:
        for symbol, rows, error in pool.map(worker, symbols):
            if error:
                print(f"  [warn] {symbol}: 加权合约序列获取失败，换月期保留置空: {error}")
                continue
            results[symbol] = rows or []
    return results


def fetch_series(symbols: list[str], start: str, end: str) -> tuple[
    dict[str, list[tuple[str, float]]], dict[str, list[float]],
    dict[tuple[str, str], dict],
]:
    """按批拉主力日线，一次返回 (收盘价序列, 持仓量序列, 逐日完整行)——三者同源于同一响应。

    day_rows 以 (symbol, YYYYMMDD) 为键保留原始行，供快照非报告日时的历史回填使用：
    快照接口（get_futures_snapshot_quotes）只返回最新时段，且不接受日期参数，
    补历史日时它给出的是"未来时段"行情，绝不能写进当日 CSV。
    """
    closes: dict[str, list[tuple[str, float]]] = {}
    ois: dict[str, list[float]] = {}
    day_rows: dict[tuple[str, str], dict] = {}
    batches = [symbols[i:i + SYMBOLS_PER_SERIES_CALL] for i in range(0, len(symbols), SYMBOLS_PER_SERIES_CALL)]
    for index, batch in enumerate(batches, 1):
        try:
            block = mcp_call("get_futures_dominant_quotes", {
                "start_date": start, "end_date": end,
                "symbol": ",".join(batch), "frequency": "1d",
            })
        except RuntimeError as exc:
            print(f"  [warn] 序列批次 {index}/{len(batches)} 失败: {str(exc)[:110]}")
            continue
        if block.get("truncated"):
            print(f"  [warn] 序列批次 {index} 被截断（total={block.get('total')}）")
        raw_rows = rows_as_dicts(block)
        parsed = 0
        for item in raw_rows:
            symbol = str(pick(item, "品种代码", "underlying_symbol") or "").strip().upper()
            day = re.sub(r"[^\d]", "", str(pick(item, "交易日期", "date") or ""))[:8]
            close = to_float(pick(item, "收盘价", "close"))
            oi = to_float(pick(item, "持仓量", "open_interest"))
            if not symbol or len(day) != 8:
                continue
            parsed += 1
            if close is not None:
                closes.setdefault(symbol, []).append((day, close))
            if oi is not None:
                ois.setdefault(symbol, []).append(oi)
            day_rows[(symbol, day)] = item
        # 接口返回了行却一行都没解析出来 = 列名口径变了，必须显式失败而不是静默产出空序列
        if raw_rows and parsed == 0:
            print(f"  [warn] 序列批次 {index} 返回 {len(raw_rows)} 行但解析为 0 行，"
                  f"疑似接口列名变更，实际列: {list(raw_rows[0].keys())[:6]}")
        print(f"  序列批次 {index}/{len(batches)}: {len(batch)} 品种 → 解析 {parsed} 行")
    for symbol in closes:
        closes[symbol].sort(key=lambda pair: pair[0])
    return closes, ois, day_rows


# ---------------------------------------------------------------- 主流程

def fetch_contract_daily(symbol: str, contract: str, start: str, end: str) -> dict[str, dict]:
    """按具体合约代码拉日线 {YYYYMMDD: {open,high,low,close,prev_settlement,...}}。"""
    block = mcp_call("get_futures_timeseries_quotes", {
        "start_date": start, "end_date": end,
        "symbol": symbol, "contract": contract,
    })
    out: dict[str, dict] = {}
    for item in rows_as_dicts(block):
        day = re.sub(r"[^\d]", "", str(pick(item, "交易日期", "date") or ""))[:8]
        close = to_float(pick(item, "收盘价", "close"))
        if len(day) == 8 and close is not None:
            out[day] = {
                "open": to_float(pick(item, "开盘价", "open")),
                "high": to_float(pick(item, "最高价", "high")),
                "low": to_float(pick(item, "最低价", "low")),
                "close": close,
                "prev_settlement": to_float(pick(item, "前结算价", "prev_settlement")),
                "settlement": to_float(pick(item, "结算价", "settlement")),
                "volume": to_float(pick(item, "成交量", "volume")),
                "open_interest": to_float(pick(item, "持仓量", "open_interest")),
                "total_turnover": to_float(pick(item, "成交额", "total_turnover")),
            }
    return dict(sorted(out.items()))


def fix_mismatched_series_rows(
    symbols: list[str],
    series: dict[str, list[tuple[str, float]]],
    day_rows: dict[tuple[str, str], dict],
    run_date: str,
    fetch_contract_fn=None,
) -> list[dict]:
    """修正 get_futures_dominant_quotes 中 dominant_id 标签与价格不属于同一合约的行。

    2026-12-25 实测（经 Neodata 交叉核对）：Fiona 主力接口在 EC 上返回
    dominant_id=EC2701、close=2422.5（实为 EC2703 收盘价，真实 EC2701=3769.5），
    prev_settlement=2538.5（同属 EC2703），volume/OI 又来自 EC2701。
    快照非报告日走本序列回填时会把错位价格与假涨跌幅写进行情列。

    仅对 run_date 当日行触发核验；若不一致，整行价格/结算/量仓字段连同该合约
    在序列中的主导日一起替换为该合约精确时序，绝不只替换收盘价。
    """
    if fetch_contract_fn is None:
        start = workdays_back(run_date, SERIES_LOOKBACK_DAYS)

        def fetch_contract_fn(symbol: str, contract: str):
            return fetch_contract_daily(symbol, contract, start, run_date)

    candidates = []
    for symbol in symbols:
        srow = day_rows.get((symbol, run_date))
        if not srow:
            continue
        contract = str(pick(srow, "主力合约代码", "dominant_id", "合约代码", "contract") or "").split(".")[0].strip().upper()
        reported_close = to_float(pick(srow, "收盘价", "close"))
        if contract and reported_close is not None:
            candidates.append((symbol, contract, reported_close))

    corrections: list[dict] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda c: fetch_contract_fn(c[0], c[1]), candidates))

    def _same_close(a: float | None, b: float | None) -> bool:
        if a is None or b is None:
            return True
        return abs(a - b) <= max(0.01, abs(a) * 1e-5)

    for (symbol, contract, reported_close), bar_map in zip(candidates, results):
        if not bar_map:
            continue
        last_bar_day = sorted(bar_map)[-1]
        verified_close = bar_map[last_bar_day]["close"]
        if verified_close is None or _same_close(verified_close, reported_close):
            continue
        old_series = series.get(symbol) or []
        new_series = []
        changed_rows = 0
        for day, close in old_series:
            row = day_rows.get((symbol, day))
            row_contract = str(pick(row or {}, "主力合约代码", "dominant_id", "合约代码", "contract") or "").split(".")[0].strip().upper()
            bar = bar_map.get(day)
            if row_contract == contract and bar and not _same_close(bar["close"], close):
                new_series.append((day, bar["close"]))
                changed_rows += 1
            else:
                new_series.append((day, close))
        series[symbol] = new_series
        for day, close_new in new_series:
            row = day_rows.get((symbol, day))
            if not row:
                continue
            row_contract = str(pick(row, "主力合约代码", "dominant_id", "合约代码", "contract") or "").split(".")[0].strip().upper()
            bar = bar_map.get(day)
            if row_contract != contract or not bar:
                continue
            updates = {
                "open": bar.get("open"), "开盘价": bar.get("open"),
                "high": bar.get("high"), "最高价": bar.get("high"),
                "low": bar.get("low"), "最低价": bar.get("low"),
                "close": bar["close"], "收盘价": bar["close"],
                "prev_settlement": bar.get("prev_settlement"), "前结算价": bar.get("prev_settlement"),
                "settlement": bar.get("settlement"), "结算价": bar.get("settlement"),
                "volume": bar.get("volume"), "成交量": bar.get("volume"),
                "total_turnover": bar.get("total_turnover"), "成交额": bar.get("total_turnover"),
                "open_interest": bar.get("open_interest"), "持仓量": bar.get("open_interest"),
            }
            for k, v in updates.items():
                if v is not None:
                    row[k] = v
        corrections.append({
            "symbol": symbol, "contract": contract,
            "reportedClose": reported_close, "verifiedClose": verified_close,
            "seriesRowsFixed": changed_rows,
        })
        print(f"  [fix] {symbol} 主力标签 {contract} 序列价 {reported_close} → 逐合约实测 {verified_close}（修正 {changed_rows} 期，已同步前结算/量仓）")
    return corrections


def main() -> None:
    if not RUN_DATE:
        print("[error] 需指定 REPORT_DATE=YYYYMMDD")
        sys.exit(2)
    iso_date = f"{RUN_DATE[:4]}-{RUN_DATE[4:6]}-{RUN_DATE[6:]}"
    print(f"[info] Fiona 行情抓取 date={RUN_DATE}")

    snapshot = mcp_call("get_futures_snapshot_quotes", {})
    snap_rows = rows_as_dicts(snapshot)
    if not snap_rows:
        print("[error] 快照为空")
        sys.exit(2)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    (RAW_DIR / f"quotes_{RUN_DATE}.json").write_text(
        json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    print(f"[info] 快照 {len(snap_rows)} 品种（原始留档 {RAW_DIR.name}/quotes_{RUN_DATE}.json）")

    # 只保留网站宇宙
    universe = []
    for item in snap_rows:
        symbol = str(item.get("品种代码", "")).strip().upper()
        if not symbol or symbol in SKIP_SYMBOLS:
            continue
        universe.append((symbol, item))
    symbols = [s for s, _ in universe]
    print(f"[info] 宇宙内品种 {len(symbols)}")

    series, oi_series, day_rows = fetch_series(symbols, workdays_back(RUN_DATE, SERIES_LOOKBACK_DAYS), RUN_DATE)

    # 快照接口只返回最新时段且不接受日期参数：报告日不是快照的交易日期时，
    # 快照行情属于"未来时段"，绝不能写进当日 CSV（2026-09-29 回填事故：
    # 假期中补 9/29 拿到的是 9/30 行情，58/58 收盘价与 9/30 完全相同）。
    # 此时改用主力日线序列回填——该接口按日期查询，字段覆盖快照所需全部列。
    snap_dates = {re.sub(r"[^\d]", "", str(pick(item, "交易日期", "") or ""))[:8] for item in snap_rows}
    # 判据必须是「是否全部等于报告日」，不能用「报告日是否在集合内」：夜盘时段（21:00 后）
    # 上期所/能源已滚到次日交易日、郑商所/大商所仍停在当日，集合里同时有两个日期，
    # 旧写法 series_fallback=False，会把 11 个夜盘在跑的价格混进上一交易日的 CSV。
    series_fallback = bool(snap_dates - {RUN_DATE})
    if series_fallback:
        print(
            f"[warn] 快照交易日期 {sorted(snap_dates)} 未全部等于报告日 {RUN_DATE}"
            "（快照仅返回最新时段）→ 行情改用主力日线序列回填"
        )
        # 2026-12-25：Fiona 主力接口偶发标签与价格错位（EC 实测），回填前用逐合约时序复核
        series_fixes = fix_mismatched_series_rows(symbols, series, day_rows, RUN_DATE)
        if series_fixes:
            (RAW_DIR / f"series_label_fixes_{RUN_DATE}.json").write_text(
                json.dumps(series_fixes, ensure_ascii=False, indent=2), encoding="utf-8")

    quote_rows: list[dict] = []
    ths_rows: list[dict] = []
    ths_rows_by_symbol: dict[str, dict] = {}
    weighted_candidates: dict[str, str] = {}
    for symbol, item in universe:
        if series_fallback:
            srow = day_rows.get((symbol, RUN_DATE))
            if not srow:
                print(f"[warn] {symbol}: 序列无 {RUN_DATE} 行情，跳过")
                continue
            contract = str(pick(srow, "主力合约代码", "dominant_id") or "").split(".")[0].strip().upper()
            close = to_float(pick(srow, "收盘价", "close"))
            presettle = to_float(pick(srow, "昨结算价", "prev_settlement"))
            high = to_float(pick(srow, "最高价", "high"))
            low = to_float(pick(srow, "最低价", "low"))
            open_px = to_float(pick(srow, "开盘价", "open"))
            volume = to_float(pick(srow, "成交量", "volume"))
            turnover = to_float(pick(srow, "成交额", "total_turnover"))
            open_interest = to_float(pick(srow, "持仓量", "open_interest"))
            change_amount = round(close - presettle, 4) if (close is not None and presettle) else None
            change_pct = (
                round(change_amount / presettle * 100, 2)
                if change_amount is not None and presettle else None
            )
            validation = "SERIES_DERIVED"
            source_date = iso_date
            quote_source = "繁微 Fiona 主力日线序列（快照非报告日，历史回填）"
            quote_source_url = "fiona futures_market_data get_futures_dominant_quotes"
            ths_source = "繁微 Fiona 主力日线序列（快照非报告日，历史回填）"
        else:
            contract = str(item.get("合约代码", "")).strip().upper()
            close = to_float(item.get("收盘价"))
            presettle = to_float(item.get("前结算价"))
            change_pct = to_float(item.get("涨跌幅"))
            change_amount = to_float(item.get("涨跌额"))
            high = to_float(item.get("最高价"))
            low = to_float(item.get("最低价"))
            open_px = to_float(item.get("开盘价"))
            volume = to_float(item.get("成交量"))
            turnover = to_float(item.get("成交额"))
            open_interest = to_float(item.get("持仓量"))
            source_date = str(item.get("交易日期", iso_date))
            quote_source = "繁微 Fiona 期货快照（活跃合约）"
            quote_source_url = "fiona futures_market_data get_futures_snapshot_quotes"
            ths_source = "繁微 Fiona（活跃合约，区间涨幅为主力日线）"
            validation = "OK"
            if change_pct is not None and change_amount is not None and presettle:
                derived = change_amount / presettle * 100
                validation = "FIONA_SETTLE_AGREES" if abs(derived - change_pct) <= 0.05 else "FIONA_SETTLE_DIFFERS"

        if close is None or close <= 0:
            print(f"[warn] {symbol}: 无有效收盘价，跳过")
            continue
        if presettle and change_amount is None:
            change_amount = round(close - presettle, 4)

        amplitude = None
        if high is not None and low is not None and presettle:
            amplitude = round((high - low) / presettle * 100, 2)

        exchange = str(item.get("交易所代码", "")).strip().upper()
        quote_rows.append({
            "symbol": symbol,
            "variety": str(item.get("品种名称", "")).strip(),
            "contract": contract,
            "market": EXCHANGE_NAMES.get(exchange, exchange),
            "source_date": source_date,
            "open": open_px, "high": high, "low": low, "close": close,
            "change_pct": change_pct, "change_amount": change_amount,
            "volume": volume, "turnover": turnover,
            "amplitude_pct": amplitude,
            "source": quote_source,
            "source_url": quote_source_url,
            "validation_status": validation,
            "status": "OK",
        })

        # 序列接口的合约列叫 dominant_id；写错列名会让换月检测静默失效（曾踩过）
        contract_by_day = {
            day: str(pick(row, "主力合约代码", "dominant_id", "合约代码", "contract") or "").split(".")[0].strip().upper()
            for (sym, day), row in day_rows.items()
            if sym == symbol
        }
        returns = build_returns(series.get(symbol, []), contract_by_day)
        # 快照口径与序列口径可能不是同一合约（2026-10-23 燃油：快照 FU2612 / 序列 FU2701）。
        # 此时 quote.close 与 return_* 来自两个合约，不能并列展示，收益置空并标注。
        series_contract_today = contract_by_day.get(RUN_DATE, "")
        if not series_fallback and contract and series_contract_today and contract != series_contract_today:
            returns = {
                "return_10d": None, "return_20d": None, "return_30d": None,
                "monthly_return": None,
                "returns_rollover": f"快照 {contract} 与序列 {series_contract_today} 不同合约",
            }
        rollover_periods = [
            token for token in str(returns["returns_rollover"]).split(",")
            if token in ROLLOVER_PERIOD_TOKENS
        ]
        returns_source = "" if returns["returns_rollover"] else "dominant_contract"
        oi_change = None
        values = oi_series.get(symbol) or []
        if len(values) >= 2:
            oi_change = round(values[-1] - values[-2], 2)
        # 变化率分母用「前期持仓」而非当前持仓（2026-10-26 审计修正）。
        # 用当前持仓作分母会产生超出 -100% 的数值（沪金 6968 / -9623 → -138%），
        # 且与通常意义的「增减幅」不一致。前期持仓 = 当前持仓 − 变化量。
        prior_interest = (open_interest - oi_change) if (open_interest is not None and oi_change is not None) else None
        oi_change_pct = (
            round(oi_change / prior_interest * 100, 2)
            if oi_change is not None and prior_interest else None
        )
        ths_rows.append({
            "symbol": symbol, "contract": contract, "status": "OK",
            "source_date": source_date,
            "close": close, "change_pct": change_pct,
            "return_10d": returns["return_10d"], "return_20d": returns["return_20d"],
            "return_30d": returns["return_30d"], "monthly_return": returns["monthly_return"],
            "returns_rollover": returns["returns_rollover"],
            "returns_source": returns_source,
            "volume": volume, "turnover": turnover,
            "open_interest": open_interest,
            "open_interest_change": oi_change,
            "open_interest_change_pct": oi_change_pct,
            # Fiona 无同花顺"资金流向"等价字段；市场资金流信号由 open_interest_change 体现
            "capital_flow": "",
            "source": ths_source,
        })
        ths_rows_by_symbol[symbol] = ths_rows[-1]
        if rollover_periods:
            weighted_candidates[symbol] = returns["returns_rollover"]

    # 换月期区间涨幅替代（2026-12-16 用户定）：任一窗口起点与今日不同合约的品种，
    # 全行区间涨幅暂用持仓量加权合约指数；待真实主力合约历史足够（各窗口同合约）后
    # build_returns 自然不再产生 returns_rollover，自动切回单一合约口径。
    if weighted_candidates:
        weighted_inputs = fetch_weighted_returns(
            list(weighted_candidates), workdays_back(RUN_DATE, SERIES_LOOKBACK_DAYS), RUN_DATE)
        filled = 0
        for symbol in weighted_candidates:
            raw_rows = weighted_inputs.get(symbol)
            weighted = build_weighted_returns(raw_rows, RUN_DATE) if raw_rows else None
            if not weighted or not any(value is not None for value in weighted.values()):
                print(f"  [warn] {symbol}: 加权合约指数不可用，保留换月置空")
                continue
            ths_rows_by_symbol[symbol].update(weighted)
            ths_rows_by_symbol[symbol]["returns_source"] = "weighted_contract"
            filled += 1
        print(f"[info] {len(weighted_candidates)} 个品种换月期区间涨幅改用持仓量加权合约指数，成功 {filled}")

    if not quote_rows:
        print("[error] 未产出任何行情行")
        sys.exit(2)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    quote_path = OUT_DIR / f"fiona_main_quotes_{RUN_DATE}.csv"
    with quote_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=QUOTE_CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(quote_rows)

    ths_path = OUT_DIR / f"ths_main_quotes_{RUN_DATE}.csv"
    with ths_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=THS_CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(ths_rows)

    missing_returns = [r["symbol"] for r in ths_rows if r["return_10d"] is None]
    print(f"out={quote_path} | 品种 {len(quote_rows)}")
    print(f"out={ths_path} | marketFlow 行 {len(ths_rows)}")
    if missing_returns:
        print(f"[info] {len(missing_returns)} 个品种缺区间涨幅: {','.join(missing_returns[:12])}")


if __name__ == "__main__":
    main()
