# -*- coding: utf-8 -*-
"""美股回调观察与信号验证模块（快照顶层 pullback 段）。

纳入范围（2026-12-24 与小马确认，参考 Jager「回调助手」但全部采用可核对口径）：
  ① 雪球蛋卷 SP500 / NDX 日频 PE-TTM、10 年分位、PB 及分位、ROE、股息率 + 周线 PE 曲线与官方分位参考线。
     独立字段 valuation_dj，绝不覆盖 multpl 的 valuation，也不与 multpl 分位混算。
  ② CBOE Put/Call 带 selectedDate 源日期校验（根治拿前一日缓存值当当日的问题）+ 10 个交易日均值 +
     StockCharts 默认 0.80/0.95 极值区间与近 N 个均值 P10/P90 参考（N 不足 252 时如实标窗口长度）。
  ③ VXN（纳指 100 隐含波动率，CBOE 官方 CLOSE 列）+ 5 年分位 + 四档阈值（VXN 25/30/35，VIX 20/25/30）+ VXN−VIX 差值。
  ⑦⑧⑨ 本地 10 年日线计算：距 52 周高点回撤、距样本高点回撤（标明窗口）、200 日 EMA 与 200 周 EMA 乖离、
     Wilder RSI(14) 与「上穿」事件（上穿只触发一次，区别于低于阈值的持续状态）。
  ⑪ 波动率 5 年分位 + 回撤双条件观察规则（恐慌：≥90% 且 ≥10%；深度恐慌：≥97% 且 ≥20%，深度两门槛均须高于恐慌）。
  方法论吸收：
     - 缺失暂停判定：任一启用条件数据缺失（no_data）→ 当日信号为 no_data（数据未齐），回测跳过该日，不判 True/False。
     - 连续命中只计首次：相邻交易日连续 met 合并为一个信号段，只取首日为触发日（no_data 日跳过、不中断连续段）。
     - 持有期未满不计入：21/63/126/252 交易日收益只对已满期样本统计（n / 胜率 / 均值 / 中位数），未满期单列 pending_n。
     - 最大续跌：触发后 252 个交易日最低收盘价相对触发收盘的跌幅（%），仅对满 252 日窗口的样本统计并单列 max_dd_n。

模块为纯标准库实现；网络访问通过参数注入 http_get / http_json，纯函数可离线单测。
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from datetime import datetime, timedelta, timezone
from statistics import median

CN_TZ = timezone(timedelta(hours=8))

DJ_DJ_URL = "https://danjuanfunds.com/djapi/index_eva/dj?day=today"
DJ_PE_HIST_URL = "https://danjuanfunds.com/djapi/index_eva/pe_history/{code}?day=all"
CBOE_DAILY_URL = "https://www.cboe.com/us/options/market_statistics/daily/"

PE_BANDS = (10, 30, 70, 90)  # 单位：%（pe_pct10y 字段为 0–100 的百分数）
PE_BAND_LABELS = ("极低", "较低", "适中", "较高", "极高")
NOTE_PREFIX = "回调观察（pullback）："
VIX_TIERS = [20, 25, 30]
VXN_TIERS = [25, 30, 35]
VOL_RANK_WINDOW = 1260  # 5 年交易日分位窗口（不含当日）

# 条件库：backtestable=True 的条件均有 10 年日频历史，可与回测预设 1:1 对应；
# 其余条件（宽度/期限比/信用/Put-Call）列入目录展示，默认不启用，避免当前判定与历史回测口径不一致。
CONDITION_SPECS = [
    {"id": "vix", "group": "市场情绪", "label": "VIX", "op": ">", "levels": [25, 30, 35, 40, 50], "unit": "", "backtestable": True},
    {"id": "vxn", "group": "市场情绪", "label": "VXN", "op": ">", "levels": [30, 35, 40, 45, 50], "unit": "", "backtestable": True},
    {"id": "dd52", "group": "价格回撤", "label": "距 52 周高点回撤", "op": ">=", "levels": [5, 10, 15, 20, 25, 30], "unit": "%", "backtestable": True},
    {"id": "ddsample", "group": "价格回撤", "label": "距样本高点回撤", "op": ">=", "levels": [5, 10, 15, 20, 30], "unit": "%", "backtestable": True},
    {"id": "rsi", "group": "技术指标", "label": "RSI(14) 低于", "op": "<", "levels": [20, 25, 30, 35], "unit": "", "backtestable": True},
    {"id": "rsi_cross", "group": "技术指标", "label": "RSI(14) 上穿", "op": "↑", "levels": [20, 25, 30, 35], "unit": "", "backtestable": True},
    {"id": "ema_d", "group": "技术指标", "label": "低于 200 日 EMA 幅度", "op": ">", "levels": [0, 5, 10, 15], "unit": "%", "backtestable": True},
    {"id": "ema_w", "group": "技术指标", "label": "低于 200 周 EMA 幅度", "op": ">", "levels": [0, 5, 10, 15], "unit": "%", "backtestable": True},
    {"id": "volrank", "group": "波动率分位", "label": "波动率 5 年分位高于", "op": ">", "levels": [90, 95, 98, 99], "unit": "%", "backtestable": True},
    {"id": "b50", "group": "市场宽度", "label": "高于 50 日均线比例低于", "op": "<", "levels": [10, 15, 20, 25, 30, 40], "unit": "%", "backtestable": False},
    {"id": "b200", "group": "市场宽度", "label": "高于 200 日均线比例低于", "op": "<", "levels": [10, 15, 20, 25, 30, 40], "unit": "%", "backtestable": False},
    {"id": "term_ratio", "group": "市场压力", "label": "VIX/VIX3M 比值高于", "op": ">", "levels": [1, 1.1, 1.2], "unit": "", "backtestable": False},
    {"id": "credit", "group": "市场压力", "label": "HY OAS 高于", "op": ">", "levels": [5, 6, 8, 10], "unit": "%", "backtestable": False},
    {"id": "pc", "group": "市场压力", "label": "总 Put/Call 高于", "op": ">", "levels": [1, 1.2, 1.5], "unit": "", "backtestable": False},
]
SPEC_BY_ID = {s["id"]: s for s in CONDITION_SPECS}

# 默认组合信号：三选二（VIX > 30 / VXN > 35 / 距 52 周高点回撤 >= 10%）
DEFAULT_SIGNAL_CONFIG = {
    "mode": "any",
    "min": 2,
    "desc": "至少满足 N 项（三选二）：VIX > 30、VXN > 35、距 52 周高点回撤 ≥10% 中至少两项成立",
    "items": [
        {"id": "vix", "level": 30},
        {"id": "vxn", "level": 35},
        {"id": "dd52", "level": 10},
    ],
}

HORIZONS = (21, 63, 126, 252)
HORIZON_LABELS = {"21": "1 个月", "63": "3 个月", "126": "6 个月", "252": "1 年"}


# ---------------------------------------------------------------- 纯计算函数

def ema_series(values: list[float], period: int) -> list[float | None]:
    """标准 EMA：第 period 个点用前 period 个值的 SMA 作种子，之后 alpha = 2/(period+1) 递推。"""
    out: list[float | None] = []
    e = None
    alpha = 2.0 / (period + 1)
    for i, v in enumerate(values):
        if i < period - 1:
            out.append(None)
        elif i == period - 1:
            e = sum(values[:period]) / period
            out.append(e)
        else:
            e = e + alpha * (v - e)
            out.append(e)
    return out


def rsi_wilder(closes: list[float], period: int = 14) -> list[float | None]:
    """Wilder RSI：前 period 个涨跌均值初始化，其后按 (prev*(period-1)+cur)/period 平滑。"""
    n = len(closes)
    out: list[float | None] = [None] * n
    if n <= period:
        return out
    gains, losses = [], []
    for i in range(1, period + 1):
        ch = closes[i] - closes[i - 1]
        gains.append(max(ch, 0.0))
        losses.append(max(-ch, 0.0))
    avg_g = sum(gains) / period
    avg_l = sum(losses) / period

    def to_rsi(ag: float, al: float) -> float:
        if al == 0 and ag == 0:
            return 50.0
        if al == 0:
            return 100.0
        return 100.0 - 100.0 / (1.0 + ag / al)

    out[period] = to_rsi(avg_g, avg_l)
    for i in range(period + 1, n):
        ch = closes[i] - closes[i - 1]
        avg_g = (avg_g * (period - 1) + max(ch, 0.0)) / period
        avg_l = (avg_l * (period - 1) + max(-ch, 0.0)) / period
        out[i] = to_rsi(avg_g, avg_l)
    return out


def weekly_ema_aligned(daily: list[tuple[str, float]], period: int = 200) -> list[float | None]:
    """逐日对齐的周线 EMA(period)：周度收盘序列中未完结周以当日最新收盘作本周当前值。

    不产生前视：在任意第 i 天，序列只用到 <= 第 i 天的收盘价；每进入新 ISO 周把上一周最后收盘价固化。
    """
    if not daily:
        return []
    out: list[float | None] = [None] * len(daily)
    closed: list[float] = []  # 已固化周收盘价
    alpha = 2.0 / (period + 1)
    ema_closed = None  # 已固化周序列的 EMA 状态
    prev_wk = datetime.strptime(daily[0][0], "%Y-%m-%d").date().isocalendar()[:2]

    def push_closed(v: float):
        nonlocal ema_closed
        n = len(closed)
        closed.append(v)
        if n < period - 1:
            return
        if n == period - 1:
            ema_closed = sum(closed) / period
        else:
            ema_closed = ema_closed + alpha * (v - ema_closed)

    for i, (ds, c) in enumerate(daily):
        wk = datetime.strptime(ds, "%Y-%m-%d").date().isocalendar()[:2]
        if wk != prev_wk:
            push_closed(daily[i - 1][1])
            prev_wk = wk
        if ema_closed is not None:
            out[i] = ema_closed + alpha * (c - ema_closed)
        elif len(closed) == period - 1:
            out[i] = (sum(closed) + c) / period
    return out


def drawdown_pct(close: float, peak: float) -> float | None:
    """回撤幅度（%），正数表示距高点下跌百分比；peak<=0 返回 None。"""
    if close is None or peak is None or peak <= 0:
        return None
    return round((1.0 - close / peak) * 100, 2)


def rolling_vol_rank(vals: list[float], i: int, window: int = VOL_RANK_WINDOW) -> float | None:
    """第 i 日波动率在之前 window 个交易日（不含当日）中的分位（<= 当前值占比，0–100）。"""
    cur = vals[i]
    if cur is None or i < window:
        return None
    base = vals[i - window:i]
    return round(sum(1 for v in base if v is not None and v <= cur) / len(base) * 100, 2)


def quantile(sorted_vals: list[float], p: float) -> float:
    """线性插值分位数；入参须已排序且非空。"""
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    slot = (len(sorted_vals) - 1) * p
    lo = int(slot)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (slot - lo) * (sorted_vals[hi] - sorted_vals[lo])


def pe_band(pe_pct10y: float | None) -> str | None:
    if pe_pct10y is None:
        return None
    for b, lab in zip(PE_BANDS, PE_BAND_LABELS):
        if pe_pct10y < b:
            return lab
    return PE_BAND_LABELS[-1]


def tier_info(value: float | None, cuts: list[float]) -> tuple[int | None, str | None]:
    """四档：cuts 三个递增分界点把区间分为 4 档，返回 (档位序号 1-4, 文案)。"""
    if value is None or len(cuts) != 3:
        return None, None
    idx = sum(1 for c in cuts if value >= c)
    labels = ["低波动档", "中波动档", "高波动档", "极高波动档"]
    bounds = f"<{cuts[0]}" if idx == 0 else (
        f"{cuts[idx - 1]}–{cuts[idx]}" if idx < 3 else f"≥{cuts[-1]}")
    return idx + 1, f"第{['一', '二', '三', '四'][idx]}档（{bounds} · {labels[idx]}）"


def eval_watch_rule(vol_pct: float | None, dd_pct: float | None,
                    p_min: float, d_min: float) -> dict:
    """⑪ 双条件观察规则：分位与回撤必须同时达标；任一缺失返回 no_data。"""
    if vol_pct is None or dd_pct is None:
        status = "no_data"
    else:
        status = "met" if (vol_pct >= p_min and dd_pct >= d_min) else "unmet"
    return {"vol_pct": vol_pct, "dd_pct": dd_pct, "p_min": p_min, "d_min": d_min, "status": status}


def eval_item(item: dict, row: dict) -> tuple[float | None, str]:
    """评估单个信号条件，返回 (展示值, 状态 met/unmet/no_data)。缺失值一律 no_data。"""
    cid = item["id"]
    level = item.get("level")
    op = item.get("op") or SPEC_BY_ID.get(cid, {}).get("op")
    spec = SPEC_BY_ID.get(cid)
    if spec is None or level is None:
        return None, "no_data"
    key_map = {
        "vix": "vix", "vxn": "vxn", "dd52": "dd52", "ddsample": "ddsample",
        "rsi": "rsi", "ema_d": "below_ema_d", "ema_w": "below_ema_w",
        "volrank": "vol_rank", "b50": "b50", "b200": "b200",
        "term_ratio": "term_ratio", "credit": "hy_oas", "pc": "pc_total",
    }
    if cid == "rsi_cross":
        cur, prev = row.get("rsi"), row.get("rsi_prev")
        if cur is None or prev is None:
            return None, "no_data"
        return round(cur, 2), ("met" if (prev < level <= cur) else "unmet")
    val = row.get(key_map.get(cid, ""))
    if val is None:
        return None, "no_data"
    if op == ">":
        ok = val > level
    elif op == ">=":
        ok = val >= level
    elif op == "<":
        ok = val < level
    elif op == "<=":
        ok = val <= level
    else:
        return round(val, 3), "no_data"
    return round(val, 3), ("met" if ok else "unmet")


def combine_states(states: list[str], mode: str, min_n: int) -> str:
    """合并启用条件状态。任一启用项 no_data → 整体 no_data（缺失暂停信号判定）。"""
    if not states or "no_data" in states:
        return "no_data"
    met_n = sum(1 for s in states if s == "met")
    if mode == "all":
        return "met" if met_n == len(states) else "unmet"
    if mode == "any":
        need = min_n if min_n and min_n >= 1 else 1
        return "met" if met_n >= need else "unmet"
    return "no_data"


def signal_series(rows: list[dict], items: list[dict], mode: str, min_n: int) -> tuple[list[str], list[list[tuple]]]:
    """逐日评估信号：返回 (整体状态序列, 各项明细 (val, state) 序列)。"""
    states, details = [], []
    for r in rows:
        det = [eval_item(it, r) for it in items]
        details.append(det)
        states.append(combine_states([d[1] for d in det], mode, min_n))
    return states, details


def dedup_trigger_indices(states: list[str]) -> list[int]:
    """连续命中只计首次；no_data 日跳过且不中断连续段；unmet 日结束连续段。"""
    out, in_run = [], False
    for i, s in enumerate(states):
        if s == "no_data":
            continue
        if s == "unmet":
            in_run = False
            continue
        if s == "met" and not in_run:
            out.append(i)
            in_run = True
    return out


def backtest_events(dates: list[str], prices: list[float | None],
                    states: list[str], horizons=HORIZONS,
                    max_dd_horizon: int = 252) -> dict:
    """对去重后的触发日计算后续收益与最大续跌。

    价格缺失或持有期未满的样本：收益不计入 n/胜率/均值/中位数，计入 pending_n（不含当日价格缺失时另计 invalid_n）。
    最大续跌仅统计满 max_dd_horizon 个后续交易日且窗口内价格完整的样本。
    """
    events = dedup_trigger_indices(states)
    h_out = {str(h): {"n": 0, "pending_n": 0, "invalid_n": 0,
                      "win_pct": None, "avg_pct": None, "median_pct": None,
                      "_rets": []} for h in horizons}
    mdd_vals: list[float] = []
    mdd_pending = 0
    for i in events:
        entry = prices[i] if i < len(prices) else None
        if entry is None or entry <= 0:
            for k in h_out.values():
                k["invalid_n"] += 1
            mdd_pending += 1
            continue
        for h in horizons:
            slot = h_out[str(h)]
            j = i + h
            if j >= len(prices) or prices[j] is None:
                slot["pending_n"] += 1
                continue
            slot["_rets"].append((prices[j] / entry - 1.0) * 100.0)
        j1 = i + max_dd_horizon
        if j1 >= len(prices):
            mdd_pending += 1
        else:
            fwd = prices[i + 1:j1 + 1]
            if len(fwd) == max_dd_horizon and all(p is not None and p > 0 for p in fwd):
                mdd_vals.append((1.0 - min(fwd) / entry) * 100.0)
            else:
                mdd_pending += 1
    for k in h_out.values():
        rets = k.pop("_rets")
        k["n"] = len(rets)
        if rets:
            k["win_pct"] = round(sum(1 for r in rets if r > 0) / len(rets) * 100, 1)
            k["avg_pct"] = round(sum(rets) / len(rets), 2)
            k["median_pct"] = round(median(rets), 2)
    return {
        "n_triggers": len(events),
        "first_trigger": dates[events[0]] if events else None,
        "last_trigger": dates[events[-1]] if events else None,
        "horizons": h_out,
        "horizon_labels": {str(h): HORIZON_LABELS[str(h)] for h in horizons if str(h) in HORIZON_LABELS},
        "max_dd_1y": {
            "n": len(mdd_vals), "pending_n": mdd_pending,
            "avg_pct": round(sum(mdd_vals) / len(mdd_vals), 2) if mdd_vals else None,
            "median_pct": round(median(mdd_vals), 2) if mdd_vals else None,
        },
    }


# ---------------------------------------------------------------- 日线指标序列

def build_asset_daily(daily: list[tuple[str, float]], vol_daily: list[tuple[str, float]],
                      vix_daily: list[tuple[str, float]], vxn_daily: list[tuple[str, float]]) -> tuple[list[dict], list[float]]:
    """对单标的日线构造逐日指标行（仅使用 <= 当日数据）+ 配对波动率 5 年分位。

    rows 同时携带 `vix`、`vxn` 水平值（按日期精确对齐，缺日期为 None → 触发 no_data 跳过），
    `vol_rank` 为该标的配对波动率（SPX→VIX，NDX→VXN）在其自身交易日序列上的近 1260 日分位。
    """
    import bisect
    closes = [c for _, c in daily]
    ema_d = ema_series(closes, 200)
    ema_w = weekly_ema_aligned(daily, 200)
    rsi = rsi_wilder(closes, 14)
    vix_map, vxn_map = dict(vix_daily), dict(vxn_daily)
    vol_sorted = sorted(vol_daily)
    vmap = {d: v for d, v in vol_sorted}
    vdates = [d for d, _ in vol_sorted]
    vvals = [v for _, v in vol_sorted]

    rows = []
    run_max = None
    for i, (ds, c) in enumerate(daily):
        run_max = c if run_max is None else max(run_max, c)
        dd52 = drawdown_pct(c, max(closes[i - 251:i + 1])) if i >= 251 else None
        dd_sample = drawdown_pct(c, run_max)
        vol_rank = rolling_vol_rank(vvals, bisect.bisect_left(vdates, ds)) if vmap.get(ds) is not None else None
        rows.append({
            "date": ds, "price": c,
            "dd52": dd52, "ddsample": dd_sample,
            "ema_d": ema_d[i], "ema_w": ema_w[i],
            "below_ema_d": round((1.0 - c / ema_d[i]) * 100, 3) if ema_d[i] else None,
            "below_ema_w": round((1.0 - c / ema_w[i]) * 100, 3) if ema_w[i] else None,
            "rsi": round(rsi[i], 3) if rsi[i] is not None else None,
            "rsi_prev": round(rsi[i - 1], 3) if i > 0 and rsi[i - 1] is not None else None,
            "vix": vix_map.get(ds), "vxn": vxn_map.get(ds),
            "vol_rank": vol_rank,
        })
    return rows, closes


# ---------------------------------------------------------------- CBOE Put/Call 解析与序列

def parse_cboe_pc_html(text: str) -> dict:
    """从 CBOE 日度统计页解析 ratios 与 selectedDate（同时支持 HTML 表格与 RSC 转义 JSON）。"""
    date_m = (re.search(r'selectedDate\\?":\\?"(\d{4}-\d{2}-\d{2})', text)
              or re.search(r'"selectedDate"\s*:\s*"(\d{4}-\d{2}-\d{2})"', text))
    src_date = date_m.group(1) if date_m else None

    def grab(label: str) -> float | None:
        m = re.search(re.escape(label) + r"</td>\s*<td[^>]*>\s*([0-9]+\.[0-9]+)", text)
        if not m:
            m = re.search(re.escape(label) + r'\\?",\\?"value\\?":\\?"([0-9]+\.[0-9]+)', text)
        if not m:
            m = re.search(re.escape(label) + r'"\s*,\s*"value"\s*:\s*"([0-9]+\.[0-9]+)', text)
        return float(m.group(1)) if m else None

    return {"total": grab("TOTAL PUT/CALL RATIO"),
            "index": grab("INDEX PUT/CALL RATIO"),
            "equity": grab("EQUITY PUT/CALL RATIO"),
            "date": src_date}


def fetch_cboe_pc_by_date(http_get, dt: str | None = None) -> dict | None:
    """按 dt（YYYY-MM-DD）取 CBOE 日度 Put/Call；dt 非空时校验返回 selectedDate 与请求日一致。"""
    url = CBOE_DAILY_URL + (f"?dt={dt}" if dt else "")
    raw = http_get(url, timeout=12, retries=1)
    txt = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    pc = parse_cboe_pc_html(txt)
    if pc.get("total") is None:
        return None
    if dt and pc.get("date") != dt:
        # 源端未按请求日期返回（如非交易日回退），拒绝混写键名，保证日期键真实
        return None
    return pc


def put_call_zone(ma10: float | None, low: float = 0.80, high: float = 0.95) -> str:
    if ma10 is None:
        return "数据未齐"
    if ma10 <= low:
        return "极低区"
    if ma10 >= high:
        return "极高区"
    return "常规区间"


# ---------------------------------------------------------------- 估值（雪球蛋卷）

def _ts_to_cn_date(ts_ms) -> str | None:
    try:
        return datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=CN_TZ).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return None


def fetch_danjuan_valuation(http_get, http_json, trade_date: str,
                            real10: float | None) -> tuple[dict | None, list[str]]:
    """抓取蛋卷当日估值截面 + 周线 PE 历史与官方分位参考线；截断到 <= trade_date。

    分位口径说明：pe_percentile 取源端公布的当日 10 年分位（不跨源重算），前端以 [0.1,0.3,0.7,0.9] 划分五档展示。
    """
    notes: list[str] = []

    def get_json(url: str, timeout: int = 10, retries: int = 1):
        raw = http_get(url, timeout=timeout, retries=retries)
        return json.loads(raw.decode("utf-8")) if isinstance(raw, (bytes, bytearray)) else json.loads(raw)

    ex = ThreadPoolExecutor(max_workers=3)
    f_dj = ex.submit(get_json, DJ_DJ_URL)
    f_hist = {code: ex.submit(get_json, DJ_PE_HIST_URL.format(code=code)) for code in ("SP500", "NDX")}
    items = []
    try:
        doc = f_dj.result(timeout=30)
        items = (doc.get("data") or {}).get("items") or []
    except Exception as e:  # noqa: BLE001
        ex.shutdown(wait=False)
        return None, [f"估值（蛋卷）：日频截面获取失败（{str(e)[:80]}），显示「—」"]

    by_code = {}
    for it in items:
        code = it.get("index_code")
        if code not in ("SP500", "NDX"):
            continue
        d = _ts_to_cn_date(it.get("ts"))
        if d is None or d > trade_date:
            continue  # 晚于报告交易日或为空的读数不入库（防前视）
        prev = by_code.get(code)
        if prev is None or d >= prev["date"]:
            pe = it.get("pe")
            ey = round(100.0 / pe, 2) if pe else None
            by_code[code] = {
                "date": d,
                "pe": pe,
                "pe_pct10y": round(it["pe_percentile"] * 100, 2) if it.get("pe_percentile") is not None else None,
                "pb": it.get("pb"),
                "pb_pct10y": round(it["pb_percentile"] * 100, 2) if it.get("pb_percentile") is not None else None,
                "roe_pct": round(it["roe"] * 100, 2) if it.get("roe") is not None else None,
                "div_yield_pct": round(it["yeild"] * 100, 2) if it.get("yeild") is not None else None,
                "earnings_yield": ey,
                "erp_vs_real_dj": round(ey - real10, 2) if (ey is not None and real10 is not None) else None,
                "band": pe_band(round(it["pe_percentile"] * 100, 2) if it.get("pe_percentile") is not None else None),
            }

    sp500 = by_code.get("SP500")
    ndx = by_code.get("NDX")
    if sp500 is None and ndx is None:
        return None, ["估值（蛋卷）：截面中无 SP500 / NDX 有效读数，显示「—」"]

    hist, lines = {}, {}
    for code, out_key in (("SP500", "sp500"), ("NDX", "ndx")):
        try:
            doc_h = f_hist[code].result(timeout=30)
            dh = (doc_h or {}).get("data") or {}
            pts = []
            for p in dh.get("index_eva_pe_growths") or []:
                d = _ts_to_cn_date(p.get("ts"))
                if d and d <= trade_date and p.get("pe"):
                    pts.append([d, p["pe"]])
            # 按日期去重排序，保留最近 260 个周线点（约 5 年）
            dedup = {d: v for d, v in pts}
            hist[out_key] = [[d, dedup[d]] for d in sorted(dedup)][-260:]
            line_map = {}
            for ln in dh.get("horizontal_lines") or []:
                name, val = ln.get("line_name"), ln.get("line_value")
                if val is None:
                    continue
                if "30" in str(name):
                    line_map["p30"] = round(float(val), 2)
                elif "中位" in str(name) or "50" in str(name):
                    line_map["p50"] = round(float(val), 2)
                elif "70" in str(name):
                    line_map["p70"] = round(float(val), 2)
            lines[out_key] = line_map or None
        except Exception as e:  # noqa: BLE001
            hist[out_key] = []
            lines[out_key] = None
            notes.append(f"估值（蛋卷）{code} 历史周线不可用（{str(e)[:60]}），仅显示当期截面")
    ex.shutdown(wait=False)

    return {
        "source": "雪球蛋卷（danjuanfunds）指数估值中心；成分股加总 PE-TTM，源端公布 10 年分位",
        "scale": {"bands": list(PE_BANDS), "labels": list(PE_BAND_LABELS), "unit": "%",
                  "basis": "近 10 年 PE-TTM 分位（0–100 百分数：<10% 极低、10–30% 较低、30–70% 适中、70–90% 较高、≥90% 极高）"},
        "sp500": sp500,
        "ndx": ndx,
        "hist": hist,
        "lines": lines,
        "real10_ref": real10,
        "note": ("蛋卷 PE 与 multpl 月度 PE 为两套口径，水平与分位不可跨源相减或拼曲线；"
                 "erp_vs_real_dj = 蛋卷 PE 盈利收益率 − 10Y 实际利率（财政部曲线 real10），单位 pp。"),
    }, notes


# ---------------------------------------------------------------- 组装入口

def build_backtest_presets(default_cfg: dict) -> list[dict]:
    return [
        {"key": "watch_panic", "name": "⑪ 恐慌观察（波动率 5 年分位 ≥90% 且 回撤 ≥10%）",
         "mode": "all", "min": 2,
         "items": [{"id": "volrank", "level": 90, "op": ">="}, {"id": "dd52", "level": 10, "op": ">="}]},
        {"key": "watch_deep", "name": "⑪ 深度恐慌观察（分位 ≥97% 且 回撤 ≥20%）",
         "mode": "all", "min": 2,
         "items": [{"id": "volrank", "level": 97, "op": ">="}, {"id": "dd52", "level": 20, "op": ">="}]},
        {"key": "pullback_dd10", "name": "⑦ 距 52 周高点回撤 ≥10%",
         "mode": "all", "min": 1, "items": [{"id": "dd52", "level": 10, "op": ">="}]},
        {"key": "rsi_cross_30", "name": "⑨ RSI(14) 上穿 30",
         "mode": "all", "min": 1, "items": [{"id": "rsi_cross", "level": 30}]},
        {"key": "below_ema200_d", "name": "⑧ 跌破 200 日 EMA（低于幅度 >0%）",
         "mode": "all", "min": 1, "items": [{"id": "ema_d", "level": 0}]},
        {"key": "default_combo", "name": "组合信号（与上方当前信号同一配置）",
         "mode": default_cfg["mode"], "min": default_cfg["min"],
         "items": [dict(it) for it in default_cfg["items"]]},
    ]


def build_pullback_desk(
    *,
    trade_date: str,
    breadth: dict | None,
    rates_block: dict | None,
    liquidity: dict | None,
    prev_pullback: dict | None = None,
    live_pc: dict | None = None,
    http_get,
    http_json,
    yahoo_daily,
    fetch_cboe_history,
    as_of: str | None = None,
    pc_max_fetch: int = 8,
    pc_lookback_days: int = 90,
    pc_time_budget_sec: float = 35.0,
) -> tuple[dict, list[str]]:
    """构建快照 pullback 段。返回 (block, notes)。任何外部源失败只降级对应子块并写 notes，不抛异常。"""
    notes: list[str] = []
    real10 = (rates_block or {}).get("real10")
    breadth = breadth or {}
    liq_vol = (liquidity or {}).get("vol") or {}

    # 1) 长历史行情与估值并发抓取（统一截断 <= trade_date）；硬超时防止外部慢源拖垮日更管线
    def trunc(ser):
        return [(d, v) for d, v in (ser or []) if d <= trade_date]

    def load_vix():
        s = trunc(fetch_cboe_history("VIX"))
        return s if len(s) >= 1261 else trunc(yahoo_daily("^VIX", "10y"))

    def load_vxn():
        s = trunc(fetch_cboe_history("VXN"))
        return s if len(s) >= 1261 else trunc(yahoo_daily("^VXN", "10y"))

    def load_dj():
        if as_of:
            return None, ["回调观察（回放模式）：蛋卷估值实时截面不回填，valuation_dj 留空"]
        try:
            b, n = fetch_danjuan_valuation(http_get, http_json, trade_date, real10)
            return b, n
        except Exception as e:  # noqa: BLE001
            return None, [f"估值（蛋卷）：构建异常（{str(e)[:80]}），valuation_dj 显示「—」"]

    ex_main = ThreadPoolExecutor(max_workers=5)
    futs = {
        "spx": ex_main.submit(lambda: trunc(yahoo_daily("^GSPC", "10y"))),
        "ndx": ex_main.submit(lambda: trunc(yahoo_daily("^NDX", "10y"))),
        "vix": ex_main.submit(load_vix),
        "vxn": ex_main.submit(load_vxn),
        "dj": ex_main.submit(load_dj),
    }
    res_map = {}
    for k, f in futs.items():
        try:
            res_map[k] = f.result(timeout=110)
        except Exception as e:  # noqa: BLE001
            res_map[k] = [] if k != "dj" else (None, [f"估值（蛋卷）：抓取超时/失败（{str(e)[:60]}），valuation_dj 显示「—」"])
    ex_main.shutdown(wait=False)

    spx_d, ndx_d, vix_d, vxn_d = res_map["spx"], res_map["ndx"], res_map["vix"], res_map["vxn"]
    valuation_dj, vnotes = res_map["dj"]
    notes.extend(vnotes)
    for label, s in (("SPX 10 年日线", spx_d), ("VIX 历史", vix_d)):
        if len(s) < 1261:
            notes.append(f"{label}样本不足（{len(s)} 条 < 1261），回撤/分位/回测相关项按「—」或数据未齐处理")

    # 3) 各标的逐日指标行与回测输入
    asset_specs = {}
    if len(spx_d) >= 252:
        spx_rows, spx_closes = build_asset_daily(spx_d, vix_d, vix_d, vxn_d)
        asset_specs["spx"] = {"name": "标普500", "rows": spx_rows, "closes": spx_closes, "dates": [d for d, _ in spx_d]}
    if len(ndx_d) >= 252:
        ndx_rows, ndx_closes = build_asset_daily(ndx_d, vxn_d, vix_d, vxn_d)
        asset_specs["ndx"] = {"name": "纳指100", "rows": ndx_rows, "closes": ndx_closes, "dates": [d for d, _ in ndx_d]}

    def position_view(key: str) -> dict | None:
        a = asset_specs.get(key)
        if not a or not a["rows"]:
            return None
        r = a["rows"][-1]
        closes = a["closes"]
        highs_52 = max(closes[-252:]) if len(closes) >= 252 else None
        hi_s = max(closes)
        cross = {str(t): (r["rsi_prev"] is not None and r["rsi"] is not None and r["rsi_prev"] < t <= r["rsi"])
                 for t in (20, 25, 30, 35)}
        rsi_state = None
        if r["rsi"] is not None:
            rsi_state = "超买" if r["rsi"] >= 70 else ("超卖" if r["rsi"] <= 30 else "中性")
        ema_d, ema_w = r["ema_d"], r["ema_w"]
        return {
            "name": a["name"], "date": r["date"], "price": round(r["price"], 2),
            "high_52w": round(highs_52, 2) if highs_52 else None,
            "sample_high": round(hi_s, 2),
            "dd_52w_pct": r["dd52"],
            "dd_sample_high_pct": r["ddsample"],
            "sample_span": [closes and a["dates"][0], a["dates"][-1]],
            "ema200_d": round(ema_d, 2) if ema_d else None,
            "ema200_w": round(ema_w, 2) if ema_w else None,
            "bias_ema200_d_pct": round((r["price"] / ema_d - 1) * 100, 2) if ema_d else None,
            "bias_ema200_w_pct": round((r["price"] / ema_w - 1) * 100, 2) if ema_w else None,
            "below_ema_d_pct": r["below_ema_d"], "below_ema_w_pct": r["below_ema_w"],
            "rsi14": r["rsi"], "rsi14_prev": r["rsi_prev"], "rsi_state": rsi_state, "rsi_cross_up": cross,
            "spark20": [round(x, 2) for x in closes[-20:]],
        }

    position = {k: position_view(k) for k in ("spx", "ndx")}

    # 4) 波动率与档位（③）
    def vol_view(ser: list[tuple[str, float]], cuts: list[float]) -> dict | None:
        if not ser:
            return None
        vals = [v for _, v in ser]
        d_last, v_last = ser[-1]
        p_rank = None
        # 分位窗口：此前 1260 个观测（不含当日）
        if len(vals) > VOL_RANK_WINDOW:
            base = vals[-VOL_RANK_WINDOW - 1:-1]
            p_rank = round(sum(1 for v in base if v <= v_last) / len(base) * 100, 2)
        t_idx, t_lab = tier_info(v_last, cuts)
        d1 = round((v_last / vals[-2] - 1) * 100, 2) if len(vals) >= 2 and vals[-2] else None
        return {"value": round(v_last, 2), "date": d_last, "d1": d1,
                "pct5y": p_rank, "rank_window": VOL_RANK_WINDOW,
                "tiers": cuts, "tier_index": t_idx, "tier_label": t_lab,
                "spark20": [round(v, 2) for v in vals[-20:]]}

    vix_blk = vol_view(vix_d, VIX_TIERS)
    vxn_blk = vol_view(vxn_d, VXN_TIERS)
    vxn_minus_vix = (round(vxn_blk["value"] - vix_blk["value"], 2)
                     if (vix_blk and vxn_blk and vix_blk["date"] == vxn_blk["date"]) else None)

    # 5) Put/Call 序列、MA10、极值区间（②）
    prev_pc = (prev_pullback or {}).get("put_call") or {}
    hist_map: dict[str, float] = {}
    for row in prev_pc.get("hist") or []:
        if isinstance(row, (list, tuple)) and len(row) >= 2 and row[1] is not None and row[0] <= trade_date:
            hist_map[row[0]] = float(row[1])

    pc_live_note_date = None
    if not as_of and isinstance(live_pc, dict):
        pc_live_note_date = live_pc.get("date")
        if pc_live_note_date and pc_live_note_date <= trade_date and live_pc.get("total") is not None:
            hist_map[pc_live_note_date] = float(live_pc["total"])

    # 补齐缺失历史交易日（增量：只抓缓存里没有的交易日；按交易日历找最近 pc_lookback_days 天）
    cal_dates = [d for d, _ in spx_d][-max(pc_lookback_days, pc_max_fetch + 10):] if spx_d else []
    missing = [d for d in reversed(cal_dates) if d not in hist_map][:max(0, pc_max_fetch)]

    def fetch_one(d):
        try:
            return d, fetch_cboe_pc_by_date(http_get, d)
        except Exception:  # noqa: BLE001
            return d, None

    if missing:
        ex_pc = ThreadPoolExecutor(max_workers=5)
        pfuts = [ex_pc.submit(fetch_one, d) for d in missing]
        try:
            for fut in as_completed(pfuts, timeout=pc_time_budget_sec):
                try:
                    _d, res = fut.result()
                except Exception:  # noqa: BLE001
                    continue
                if res and res.get("date") and res.get("total") is not None and res["date"] <= trade_date:
                    hist_map[res["date"]] = float(res["total"])
        except FuturesTimeoutError:
            notes.append(f"Put/Call 历史补抓超过 {int(pc_time_budget_sec)}s 预算，未完成部分留待下次增量补齐")
        finally:
            for fut in pfuts:
                fut.cancel()
            ex_pc.shutdown(wait=False)

    sorted_pc = sorted(hist_map.items())[-300:]
    ma10_series = []
    for i in range(len(sorted_pc)):
        if i < 9:
            continue
        seg = [v for _, v in sorted_pc[i - 9:i + 1]]
        ma10_series.append([sorted_pc[i][0], round(sum(seg) / 10.0, 3)])
    last_date = sorted_pc[-1][0] if sorted_pc else None
    last_total = sorted_pc[-1][1] if sorted_pc else None
    stale = bool(last_date and last_date < trade_date) if last_date else None
    ma10_last = ma10_series[-1][1] if ma10_series else None
    ma10_date = ma10_series[-1][0] if ma10_series else None
    recent_ma = [m for _, m in ma10_series[-252:]]
    p10 = round(quantile(sorted(recent_ma), 0.10), 3) if len(recent_ma) >= 20 else None
    p90 = round(quantile(sorted(recent_ma), 0.90), 3) if len(recent_ma) >= 20 else None

    stored_hist = [[d, v] for d, v in sorted_pc[-260:]]
    put_call_blk = {
        "total": last_total, "source_date": last_date, "report_date": trade_date, "stale": stale,
        "index": (live_pc or {}).get("index") if (not as_of and pc_live_note_date == last_date) else None,
        "equity": (live_pc or {}).get("equity") if (not as_of and pc_live_note_date == last_date) else None,
        "ma10": ma10_last, "ma10_as_of": ma10_date, "n_days": len(stored_hist),
        "thresholds": [0.80, 0.95],
        "ref": {"p10": p10, "p90": p90, "window_n": len(recent_ma), "min_for_ref": 20},
        "zone": put_call_zone(ma10_last),
        "hist": stored_hist,
        "note": ("源日期来自 CBOE 页 selectedDate；10 日均值按真实日期序列计算，源端滞后时重复值只更新原日期、不重复计入。"
                 "区间默认取 StockCharts 0.80/0.95；P10/P90 为近 window_n 个 10 日均值的第 10/90 分位参考（满 252 个后滚动）。"),
    }
    if stale and not as_of:
        notes.append(f"Put/Call：CBOE 页面最新源日期 {last_date} 早于报告交易日 {trade_date}"
                     "（源端尚未发布当日收盘统计），已标滞后、按源日期展示且不重复计入均线")

    # 6) ⑪ 双条件观察规则（SPX↔VIX、NDX↔VXN；三态）
    def watch_pair(px_key: str) -> dict | None:
        p = position.get(px_key)
        v = vix_blk if px_key == "spx" else vxn_blk
        if not p and not v:
            return None
        pct = v.get("pct5y") if v else None
        dd = p.get("dd_52w_pct") if p else None
        panic = eval_watch_rule(pct, dd, 90, 10)
        deep = eval_watch_rule(pct, dd, 97, 20)
        panic.update({"label": "恐慌观察", "vol_label": "VIX" if px_key == "spx" else "VXN"})
        deep.update({"label": "深度恐慌观察", "vol_label": "VIX" if px_key == "spx" else "VXN"})
        return {"panic": panic, "deep": deep}

    watch_rules = {"spx": watch_pair("spx"), "ndx": watch_pair("ndx"),
                   "rule_note": ("波动率 5 年分位与距 52 周高点回撤须同时达标；深度恐慌两门槛均高于恐慌（默认 97/20 对 90/10）；"
                                 "任一输入缺失状态为 no_data（数据未齐），不作未触发处理。SPX 配 VIX，NDX 配 VXN。")}

    # 7) 当前组合信号 + 条件目录（三态）
    cfg = {"mode": DEFAULT_SIGNAL_CONFIG["mode"], "min": DEFAULT_SIGNAL_CONFIG["min"],
           "desc": DEFAULT_SIGNAL_CONFIG["desc"], "items": [dict(it) for it in DEFAULT_SIGNAL_CONFIG["items"]]}
    # 当前信号以 SPX 标的视角评估，同时给出 NDX 视角
    cur_sig_view = {}
    for key in ("spx", "ndx"):
        a = asset_specs.get(key)
        if a and a["rows"]:
            r = dict(a["rows"][-1])
            r["b50"] = breadth.get("pct_above_50")
            r["b200"] = breadth.get("pct_above_200")
            r["hy_oas"] = ((liquidity or {}).get("credit") or {}).get("hy_oas")
            r["pc_total"] = put_call_blk.get("total")
            # term_ratio 必须同日：VIX 与 VIX3M 日期一致才计算
            if vix_blk and liq_vol.get("vix3m") and (liq_vol.get("vix3m_date") == vix_blk["date"]):
                r["term_ratio"] = round(vix_blk["value"] / liq_vol["vix3m"], 3)
            items_full = []
            states = []
            for it in cfg["items"]:
                val, st = eval_item(it, r)
                spec = SPEC_BY_ID[it["id"]]
                items_full.append({**it, "label": spec["label"], "op": it.get("op") or spec["op"],
                                   "unit": spec["unit"], "value": val, "state": st})
                states.append(st)
            cur_sig_view[key] = {
                "status": combine_states(states, cfg["mode"], cfg["min"]),
                "met_count": sum(1 for s in states if s == "met"),
                "enabled_count": len(cfg["items"]),
                "missing_count": sum(1 for s in states if s == "no_data"),
                "items": items_full,
            }
        else:
            cur_sig_view[key] = {"status": "no_data", "met_count": 0, "enabled_count": len(cfg["items"]),
                                 "missing_count": len(cfg["items"]), "items": []}

    signals_blk = {
        "config": cfg, "current": cur_sig_view,
        "state_labels": {"met": "已满足 / 触发", "unmet": "未满足", "no_data": "数据未齐（暂停判定）"},
        "catalog": CONDITION_SPECS,
        "policy": "任一启用条件缺失即当日 no_data 跳过；本页默认组合仅用可回测的日频条件，与回测预设一一对应。",
    }

    # 8) 历史信号回测（SPX 配 VIX、NDX 配 VXN；触发指标用对应标的自身序列）
    presets = build_backtest_presets(cfg)
    bt_results = {}
    span_info = {}
    for key, a in asset_specs.items():
        start_idx = VOL_RANK_WINDOW if len(a["dates"]) > VOL_RANK_WINDOW else 0
        # 指标本身仍用 start_idx 之前的历史预热；信号评估与收益统计只覆盖 [signal_start, end]
        rows = a["rows"][start_idx:]
        dates = a["dates"][start_idx:]
        prices = a["closes"][start_idx:]
        per_preset = {}
        warm_start = dates[0]
        for p in presets:
            states, _ = signal_series(rows, p["items"], p["mode"], p["min"])
            res = backtest_events(dates, prices, states)
            res["signal_window"] = [warm_start, dates[-1]]
            per_preset[p["key"]] = res
        span_info[key] = {"data_start": a["dates"][0], "signal_start": warm_start,
                          "end": a["dates"][-1], "trading_days": len(a["dates"]),
                          "window_days": len(dates)}
        bt_results[key] = per_preset

    backtest_blk = {
        "rules": {
            "price_basis": "指数收盘价计算，不含分红、税费与交易成本（非可成交收益承诺）",
            "asset_vol_map": {"spx": "价格/RSI/均线/回撤用 SPX 自身，波动率分位用 VIX 5 年分位",
                              "ndx": "价格/RSI/均线/回撤用 NDX 自身，波动率分位用 VXN 5 年分位"},
            "dedup": "连续触发只计首次（相邻交易日连续满足合并为一段；no_data 日跳过、不中断连续段；未满足日结束该段）",
            "missing": "任一启用条件缺失则当日为 no_data，跳过回测（既不计触发也不计未触发）",
            "maturity": "21/63/126/252 交易日收益仅统计持有期已满样本；未满期计入 pending_n，不进胜率/均值/中位数",
            "max_dd": "最大续跌 = 触发后 252 个交易日内最低收盘价相对触发收盘价的跌幅（%）；仅对满 252 日窗口样本统计",
            "scope": "回测窗口统一起于 signal_start（此前历史仅用于指标与 1260 日分位预热，不产生窗口外信号）",
        },
        "presets": presets,
        "span": span_info,
        "results": bt_results,
    }

    pb_notes_tagged = [NOTE_PREFIX + n for n in notes]

    block = {
        "as_of": trade_date,
        "built_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "valuation_dj": valuation_dj,
        "position": position,
        "vol": {"vix": vix_blk, "vxn": vxn_blk, "vxn_minus_vix": vxn_minus_vix,
                "note": "VXN 来自 CBOE VXN 指数官方收盘 CSV；四档分界 VIX 20/25/30、VXN 25/30/35 为观察参考，不与估值便宜与否挂钩"},
        "put_call": put_call_blk,
        "watch_rules": watch_rules,
        "signals": signals_blk,
        "backtest": backtest_blk,
    }
    return block, pb_notes_tagged
