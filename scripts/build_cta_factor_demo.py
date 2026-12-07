from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
from html import escape
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_DIR = ROOT / "output" / "research_dashboard" / "data" / "snapshots"
OUTPUT_DIR = ROOT / "output" / "cta_factor_demo"
EXCLUDED = {"IC", "IF", "IH", "IM", "T", "TF", "TL", "TS", "CS", "AD", "PL", "RR", "CY", "OP", "RS"}
WEIGHTS = {"trend": 0.36, "seat": 0.315, "position": 0.135, "carry": 0.09, "option": 0.10}
LOSS_BROKERS = {"中信期货"}
RELATIVE_STRENGTH_SECTORS = {"家人品种", "有色金属", "油化工", "谷物饲料", "黑色系"}
DEFAULT_MACRO_PATH = ROOT.parent / "宏观经济-codex" / "site" / "public" / "data" / "latest.json"


def clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def signed_rank(value: float, peers: list[float]) -> float:
    nonzero = sorted(abs(item) for item in peers if item)
    if not value or not nonzero:
        return 0.0
    rank = sum(item <= abs(value) for item in nonzero) / len(nonzero)
    return math.copysign(rank, value)


DIRECTION_THRESHOLD = 0.15   # 与 signal 的 ±15 分档保持一致（因子为 −1~1 尺度）


def direction_label(value: float | None) -> str:
    """因子值 → 方向标签。None 表示该因子未覆盖，不能当作中性。"""
    if value is None:
        return "未覆盖"
    if value >= DIRECTION_THRESHOLD:
        return "偏多"
    if value <= -DIRECTION_THRESHOLD:
        return "偏空"
    return "中性"


def consistency_label(trend: float | None, seat: float | None) -> str:
    """趋势与席位存量是否互相印证。

    同向 = 两者指向同一侧；背离 = 明确相反；证据不全 = 任一侧未覆盖或落在中性带。
    审计指出「沪银 −94 趋势 / +50 席位 → 总分中性」把冲突抹平了，冲突本身才是结论。
    """
    left, right = direction_label(trend), direction_label(seat)
    if left in ("未覆盖", "中性") or right in ("未覆盖", "中性"):
        return "证据不全"
    return "同向" if left == right else "背离"


def pct_change(values: list[float], periods: int) -> float | None:
    if len(values) <= periods or not values[-periods - 1]:
        return None
    return values[-1] / values[-periods - 1] - 1


def realized_vol(values: list[float]) -> float | None:
    if len(values) < 6:
        return None
    returns = [values[index] / values[index - 1] - 1 for index in range(1, len(values)) if values[index - 1]]
    return statistics.pstdev(returns[-20:]) * math.sqrt(252) if len(returns) >= 5 else None


def carry_factor(fundamentals: dict) -> tuple[float | None, list[str]]:
    parts: list[float] = []
    evidence: list[str] = []
    basis = [row for row in fundamentals.get("basis", []) if row.get("basis_pct") is not None]
    if len(basis) >= 5:
        latest = float(basis[-1]["basis_pct"])
        median = statistics.median(float(row["basis_pct"]) for row in basis[-20:])
        parts.append(math.tanh((latest - median) / 5))
        evidence.append(f"基差率 {latest:.1f}%，20日中位 {median:.1f}%")
    # 仓单用「固定交易日窗口」，不是「最近 5 条有变动的记录」（2026-11-20 审计 P1-7）。
    # 旧写法先过滤 change 非空再取末 5 条：沪金这 5 条实际横跨 10-16 至 11-19，
    # 相加得 +3,870，而 11-12→11-19 五个交易日的真实净增只有 +1,494。
    # 活跃品种几乎每天都有变动、两者接近；不活跃品种会被严重放大，且不可跨品种比较。
    # 先取最近 6 个交易日，再要求窗口内每一天都有绝对量（FW-002）。
    # 旧写法先过滤掉空值再取 6 条，等于用跨过缺口的首尾相减，
    # 标签写「近5个交易日」而实际跨度更长。
    raw_rows = fundamentals.get("warehouseReceipt", [])
    stock_rows = raw_rows[-6:]
    complete = len(stock_rows) >= 2 and all(row.get("warehouse_receipt") is not None for row in stock_rows)
    if complete:
        window = stock_rows
        delta = float(window[-1]["warehouse_receipt"]) - float(window[0]["warehouse_receipt"])
        # scale 用约 20 日的日变动中位数，只取两端都有绝对量的相邻对。
        # 注意不能复用上面的 6 日窗口：那会把 scale 压成 5 个值，
        # 导致所有品种的 carry 分数同时漂移（本轮实测误伤 43 个品种）。
        scale_rows = raw_rows[-21:]
        daily = [
            float(later["warehouse_receipt"]) - float(earlier["warehouse_receipt"])
            for earlier, later in zip(scale_rows[:-1], scale_rows[1:])
            if earlier.get("warehouse_receipt") is not None and later.get("warehouse_receipt") is not None
        ]
        nonzero = [abs(value) for value in daily if value]
        scale = statistics.median(nonzero) if nonzero else 1.0
        parts.append(math.tanh(-delta / max(scale * 3, 1)))
        evidence.append(f"近5个交易日仓单净变 {delta:+,.0f}（{window[0].get('sourceDate')}→{window[-1].get('sourceDate')}）")
    elif raw_rows:
        evidence.append("仓单窗口内有缺披露，仓单部分不计入（基差仍计）")
    return (sum(parts) / len(parts), evidence) if parts else (None, evidence)


def load_snapshots(report_date: str | None) -> list[dict]:
    files = sorted(SNAPSHOT_DIR.glob("*.json"))
    if report_date:
        files = [path for path in files if path.stem <= report_date]
    if not files:
        raise SystemExit("No workstation snapshots found")
    return [json.loads(path.read_text(encoding="utf-8")) for path in files]


def load_loss_rows(report_date: str) -> dict[str, dict[str, float]]:
    path = ROOT / "data" / f"qhkch_main_position_rows_{report_date}.csv"
    if not path.exists():
        return {}
    result: dict[str, dict[str, float]] = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row.get("broker") not in LOSS_BROKERS:
                continue
            item = result.setdefault(row["symbol"], {"net": 0.0, "flow": 0.0})
            item["net"] += float(row.get("net_pos") or 0)
            item["flow"] += float(row.get("flow_score") or 0)
    return result


def load_option_rows(report_date: str) -> dict[str, dict[str, str]]:
    path = ROOT / "data" / f"openvlab_option_factors_{report_date}.csv"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return {row["symbol"]: row for row in csv.DictReader(handle) if row.get("status") == "OK"}


def option_factor(row: dict[str, str] | None) -> tuple[float | None, str]:
    if not row or not row.get("skew_percentile"):
        return None, "未提供期权截面"
    value = clamp((float(row["skew_percentile"]) - 50) / 50)
    evidence = (
        f"隐波 {float(row['implied_vol']):.2f}% / 实波 {float(row['realized_vol']):.2f}%；"
        f"偏度 {float(row['skew']):+.2f}；IV 分位 {float(row['iv_percentile']):.0f}；"
        f"偏度分位 {float(row['skew_percentile']):.0f}"
    )
    return value, evidence


def load_macro_context(report_date: str) -> dict:
    paths = [Path(os.environ["MACRO_WORKBENCH_DATA"])] if os.environ.get("MACRO_WORKBENCH_DATA") else []
    paths.append(DEFAULT_MACRO_PATH)
    for path in paths:
        if not path.exists():
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        if str(payload.get("asOf", ""))[:10].replace("-", "") == report_date:
            return payload
    return {}


def find_indicator(payload: object, indicator_id: str) -> dict:
    if isinstance(payload, dict):
        if payload.get("id") == indicator_id:
            return payload
        for value in payload.values():
            found = find_indicator(value, indicator_id)
            if found:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = find_indicator(value, indicator_id)
            if found:
                return found
    return {}


def build_precious_metals_4d(rows: list[dict], macro: dict, report_date: str) -> dict | None:
    by_symbol = {row["symbol"]: row for row in rows}
    gold, silver = by_symbol.get("AU"), by_symbol.get("AG")
    if not gold or not silver:
        return None
    copper = by_symbol.get("CU")
    dxy, tips, pmi = (find_indicator(macro, key) for key in ("dxy", "tips10", "ismMfg"))

    def dimension(name: str, confirmed: bool | None, evidence: str, pending: bool = False) -> dict:
        status = "待确认" if pending or confirmed is None else "确认" if confirmed else "冲突"
        return {"name": name, "status": status, "evidence": evidence}

    gold_ret = gold.get("return20d")
    gold_sentiment = [gold["factors"].get(key) for key in ("position", "option") if gold["factors"].get(key) is not None]
    momentum_ok = gold_ret is not None and gold_ret > 0 and all(value >= 0 for value in gold_sentiment)
    momentum_pending = gold_ret is None or not gold_sentiment
    momentum_text = f"黄金20日 {gold_ret:+.1f}%" if gold_ret is not None else "黄金20日数据缺失"
    momentum_text += "；投机/边际 " + (" / ".join(f"{value:+.0f}" for value in gold_sentiment) if gold_sentiment else "缺失")

    dxy_change = dxy.get("pctChange")
    gold_day = gold.get("changePct")
    dxy_pending = dxy_change is None or gold_day is None
    dxy_ok = bool(gold_day > 0 and float(dxy_change) <= 0) if not dxy_pending else None
    if not dxy_pending and gold_day > 0 and float(dxy_change) > 0:
        dxy_pending = True
    dxy_text = "DXY或黄金日涨跌缺失" if dxy_change is None or gold_day is None else f"黄金 {gold_day:+.2f}% / DXY {float(dxy_change):+.2f}%"
    if dxy_pending and dxy_change is not None and gold_day is not None:
        dxy_text += "，同向状态需信用/流动性确认"

    pmi_value = float(pmi.get("displayValue")) if pmi.get("displayValue") not in (None, "") else None
    copper_ret = copper.get("return20d") if copper else None
    industrial_pending = pmi_value is None or copper_ret is None
    industrial_ok = bool(pmi_value >= 50 and copper_ret >= 0) if not industrial_pending else None
    industrial_text = f"ISM PMI {pmi_value:.1f} / 沪铜20日 {copper_ret:+.1f}%" if not industrial_pending else "ISM PMI或沪铜20日趋势缺失"

    tips_value, tips_previous = tips.get("value"), tips.get("previous")
    tips_pending = tips_value is None or tips_previous is None
    tips_ok = bool(float(tips_value) <= float(tips_previous)) if not tips_pending else None
    tips_text = f"10Y TIPS {float(tips_previous):.2f}% → {float(tips_value):.2f}%（{tips.get('dataDate', '日期缺失')}）" if not tips_pending else "10Y TIPS变化缺失"

    dimensions = [
        dimension("黄金动量 × 投机情绪", momentum_ok, momentum_text, momentum_pending),
        dimension("DXY × 黄金", dxy_ok, dxy_text, dxy_pending),
        dimension("工业 PMI 领先", industrial_ok, industrial_text, industrial_pending),
        dimension("实际利率", tips_ok, tips_text, tips_pending),
    ]
    relative20 = silver.get("return20d") - gold_ret if silver.get("return20d") is not None and gold_ret is not None else None
    relative_ok = relative20 is not None and relative20 > 0
    silver_position, silver_option = silver["factors"].get("position"), silver["factors"].get("option")
    flow_ok = silver_position is not None and silver_position >= 0 and silver_option is not None and silver_option > 0
    call_ready = all(item["status"] == "确认" for item in dimensions) and relative_ok and flow_ok
    blockers = [item["name"] for item in dimensions if item["status"] != "确认"]
    if not relative_ok:
        blockers.append("白银20日相对黄金转强")
    if not flow_ok:
        blockers.append("白银席位边际与期权偏度同向")
    missing = any(item["status"] == "待确认" for item in dimensions) or silver_position is None or silver_option is None or relative20 is None
    return {
        "asOf": macro.get("asOf") or report_date,
        "signal": "可考虑 Call 白银" if call_ready else "暂不 Call 白银" if any(item["status"] == "冲突" for item in dimensions) else "数据不足，继续观察" if missing else "暂不 Call 白银",
        "callSilver": call_ready,
        "relative20d": round(relative20, 1) if relative20 is not None else None,
        "dimensions": dimensions,
        "blockers": blockers,
    }


def cta_items(snapshot: dict) -> list[dict]:
    # 股指板块已取消（2026-09-22）：快照不再产出 stockIndices，只评商品池。
    return [item for item in snapshot.get("instruments", []) if item.get("symbol") not in EXCLUDED]


def seat_components(item: dict, loss_rows: dict[str, dict[str, float]]) -> tuple[dict[str, float], dict[str, float]]:
    groups = item.get("groups") or {}
    loss = loss_rows.get(item["symbol"], {})
    family = groups.get("family") or {}
    stock = {
        "机构": float((groups.get("domestic") or {}).get("netPosition") or 0),
        "外资": float((groups.get("foreign") or {}).get("netPosition") or 0),
        "家人反向": -(float(family.get("netPosition") or 0) - float(loss.get("net") or 0)),
        "亏损机构反向": -float(loss.get("net") or 0),
    }
    flow = {
        "机构": float((groups.get("domestic") or {}).get("hands") or 0),
        "外资": float((groups.get("foreign") or {}).get("hands") or 0),
        "家人反向": -(float(family.get("hands") or 0) - float(loss.get("flow") or 0)),
        "亏损机构反向": -float(loss.get("flow") or 0),
    }
    return stock, flow


def component_text(parts: dict[str, float]) -> str:
    return " / ".join(f"{name} {value:+,.0f}" for name, value in parts.items())


MOMENTUM_WINDOWS = (5, 10, 20)
RECOVERY_LOOKBACK = 3          # 恢复触发参照的前 N 个交易日最高/最低收盘，先作为待验证参数


def _compound(logs: list[float | None], size: int) -> float | None:
    """最近 size 个交易日复利收益。窗口内有缺失就返回 None，不做插补。"""
    if size <= 0 or len(logs) < size:
        return None
    window = logs[-size:]
    if any(value is None for value in window):
        return None
    return math.exp(sum(window)) - 1


def momentum_block(bars: list[dict]) -> dict[str, object]:
    """从「收盘 + 当日涨跌幅 + 合约」序列算动量类指标（2026-11-23 审计）。

    收益链用每日 changePct 构造，而不是串联收盘价：
    主力换月那天收盘价会跳（EC 10/27 EC2611 2253 → 10/28 EC2612 2688 = +19.3%），
    串联就把不可交易的跨月价差算成了涨幅。changePct 是各合约自身
    「收盘/前结算 − 1」，换月日同样连续，因此复利后没有跳空。
    代价：基准是前结算而非前收盘，两者有微小差异（结算价通常贴近收盘）。

    输出：
      ret5/ret10/ret20      复利收益（小数）
      volAdjusted           20 日对数收益 ÷（20 日日对数收益标准差 × √20）
                            —— 相对该品种自身平时波动，趋势到底有多强
      pathEfficiency        |近 10 日净对数变动| ÷ Σ|每日对数变动|，1=顺畅、0=来回折返
      recovery              固定 20 日方向下的状态：顺势延伸 / 回调中 / 恢复触发 / 无方向
    """
    empty: dict[str, object] = {
        "ret5": None, "ret10": None, "ret20": None,
        "volAdjusted": None, "pathEfficiency": None, "recovery": None,
        "logReturns": [],
    }
    if not bars:
        return empty
    logs: list[float | None] = []
    for bar in bars:
        pct = bar.get("changePct")
        logs.append(math.log(1 + pct / 100) if pct is not None and pct > -100 else None)
    ret5, ret10, ret20 = (_compound(logs, size) for size in MOMENTUM_WINDOWS)

    vol_adjusted = None
    if len(logs) >= 20 and all(value is not None for value in logs[-20:]):
        window = [float(value) for value in logs[-20:]]
        deviation = statistics.stdev(window)
        scale = deviation * math.sqrt(20)
        if scale > 0:
            vol_adjusted = round(sum(window) / scale, 2)

    path_efficiency = None
    if len(logs) >= 10 and all(value is not None for value in logs[-10:]):
        window = [float(value) for value in logs[-10:]]
        gross = sum(abs(value) for value in window)
        if gross > 0:
            path_efficiency = round(abs(sum(window)) / gross, 2)

    recovery = None
    closes = [float(bar["close"]) for bar in bars]
    if len(closes) >= RECOVERY_LOOKBACK + 1 and ret20 is not None and ret5 is not None:
        recent = closes[-RECOVERY_LOOKBACK - 1:-1]
        # 「恢复触发」必须是**今天刚发生**的转折，而不是「最近反弹过」。
        # 首版用「近 10 天出现过反向 5 日收益」，在普跌行情里半数品种都满足，
        # 28/58 同标——短名单失去意义。改为比较昨日与今日的 5 日收益：
        # 昨日仍在回调、今日转正（多头）/转负（空头）并突破前 3 日极值，才算触发。
        ret5_prev = None
        if len(logs) >= 6 and all(value is not None for value in logs[-6:-1]):
            ret5_prev = math.exp(sum(logs[-6:-1])) - 1
        if ret20 > 0:
            if ret5 < 0:
                recovery = "回调中"
            elif ret5_prev is not None and ret5_prev < 0 and closes[-1] > max(recent):
                recovery = "恢复触发"
            else:
                recovery = "顺势延伸"
        elif ret20 < 0:
            if ret5 > 0:
                recovery = "回调中"
            elif ret5_prev is not None and ret5_prev > 0 and closes[-1] < min(recent):
                recovery = "恢复触发"
            else:
                recovery = "顺势延伸"
        else:
            recovery = "无方向"

    return {
        "ret5": ret5, "ret10": ret10, "ret20": ret20,
        "volAdjusted": vol_adjusted, "pathEfficiency": path_efficiency,
        "recovery": recovery, "logReturns": logs,
    }


def trend_evidence(momentum: dict) -> str:
    """趋势证据串：统一为自动计算的 10 日 + 20 日，5 日单列为短线状态。"""
    ret5, ret10, ret20 = momentum["ret5"], momentum["ret10"], momentum["ret20"]
    if ret10 is None and ret20 is None:
        return "历史不足"
    parts = []
    if ret10 is not None:
        parts.append(f"10日 {ret10 * 100:+.1f}%")
    if ret20 is not None:
        parts.append(f"20日 {ret20 * 100:+.1f}%")
    text = " / ".join(parts) + "（自动计算·同合约收益链）"
    if ret5 is not None:
        text += f"；5日短线 {ret5 * 100:+.1f}%"
    if momentum.get("volAdjusted") is not None:
        text += f"；波动调整 {momentum['volAdjusted']:+.2f}"
    if momentum.get("pathEfficiency") is not None:
        text += f"；路径效率 {momentum['pathEfficiency']:.2f}"
    if momentum.get("recovery"):
        text += f"；{momentum['recovery']}"
    return text


def build_rows(snapshots: list[dict], loss_rows: dict[str, dict[str, float]], option_rows: dict[str, dict[str, str]], macro_context: dict | None = None) -> list[dict]:
    latest = snapshots[-1]
    # 按品种收「收盘 + 当日涨跌幅 + 合约」，用于构造无换月跳空的收益链（2026-11-23 审计 P0-1）。
    # 直接串联收盘价会把主力换月的价差算成涨幅：EC 10/27 EC2611 收 2253、
    # 10/28 EC2612 收 2688，串联即 +19.3%，而这是不可交易的跨合约价差。
    history: dict[str, list[dict]] = {}
    for snapshot in snapshots:
        for item in cta_items(snapshot):
            quote = item.get("quote") or {}
            close = quote.get("close")
            if not close:
                continue
            history.setdefault(item["symbol"], []).append({
                "close": float(close),
                "changePct": (float(quote["changePct"]) if quote.get("changePct") is not None else None),
                "contract": str(quote.get("contract") or "").upper(),
            })

    instruments = cta_items(latest)
    components = {item["symbol"]: seat_components(item, loss_rows) for item in instruments}
    stock_amounts = {
        item["symbol"]: sum(components[item["symbol"]][0].values()) * float((item.get("margin") or {}).get("perLot") or 0)
        for item in instruments
    }
    flow_amounts = {
        item["symbol"]: sum(components[item["symbol"]][1].values()) * float((item.get("margin") or {}).get("perLot") or 0)
        for item in instruments
    }
    rows: list[dict] = []
    for item in instruments:
        symbol = item["symbol"]
        bars = history.get(symbol, [])
        market_flow = item.get("marketFlow") or {}
        momentum = momentum_block(bars)
        ret5, ret10, ret20 = momentum["ret5"], momentum["ret10"], momentum["ret20"]
        # 统一口径：全榜固定用自动计算的 10 日 + 20 日（2026-11-23 审计 P0-2）。
        # 旧实现 35/58 走截图 10+20，23/58 走快照 5+20，同一列「趋势分」实际两把尺，
        # 逆势反转时 5 日已翻多、10 日仍偏空，排名于是也反映了它走了哪条数据路径。
        # 注意量纲：ret10/ret20 是小数（0.235），而 6 / 10 是按百分数设计的缩放，
        # 必须乘 100 再除，否则 tanh 输入被压成 0.04，全榜趋势分会集体塌成个位数。
        trend_parts = [value for value in (
            math.tanh(ret10 * 100 / 6) if ret10 is not None else None,
            math.tanh(ret20 * 100 / 10) if ret20 is not None else None,
        ) if value is not None]
        trend = sum(trend_parts) / len(trend_parts) if trend_parts else None

        stock_parts, flow_parts = components[symbol]
        stock_amount = stock_amounts[symbol]
        flow_amount = flow_amounts[symbol]
        # 席位因子：无席位数据时置 None，不能按 0 参与打分（2026-10-26 审计修正）。
        # signed_rank 在 value=0 时返回 0.0，SC/EC 这类行情型品种会因此被当作
        # 「席位中性」并以 68% 覆盖率参与排名，与「缺失因子不按中性计分」的承诺矛盾。
        # 缺失应体现在 coverage 下降上，而非伪造一个中性因子。
        has_seat = bool(
            (item.get("brokerRanking") or {}).get("netLong")
            or (item.get("brokerRanking") or {}).get("netShort")
        )
        seat = signed_rank(stock_amount, list(stock_amounts.values())) if has_seat else None
        if seat is not None and (item.get("resonance") or {}).get("triple"):
            seat = clamp(seat + math.copysign(0.12, stock_amount))

        change_pct = float((item.get("quote") or {}).get("changePct") or 0)
        position_change = sum(flow_parts.values())
        position = signed_rank(flow_amount, list(flow_amounts.values())) if flow_amount else None

        carry, carry_evidence = carry_factor(item.get("fundamentals") or {})
        option, option_evidence = option_factor(option_rows.get(symbol))
        factors = {"trend": trend, "seat": seat, "position": position, "carry": carry, "option": option}
        available = {name: value for name, value in factors.items() if value is not None}
        denominator = sum(WEIGHTS[name] for name in available)
        score = 100 * sum(WEIGHTS[name] * value for name, value in available.items()) / denominator if denominator else 0
        score = round(clamp(score, -100, 100))
        if score >= 35:
            signal = "强多"
        elif score >= 15:
            signal = "偏多"
        elif score <= -35:
            signal = "强空"
        elif score <= -15:
            signal = "偏空"
        else:
            signal = "中性"

        # 波动率同样改用收益链（2026-11-23 审计）：原实现用串联收盘价，
        # 换月跳空会同时抬高波动率，进而污染「波动调整动量」的分母。
        chain = [value for value in momentum["logReturns"][-20:] if value is not None]
        vol = statistics.pstdev(chain) * math.sqrt(252) if len(chain) >= 5 else None
        coverage_pct = round(100 * denominator / sum(WEIGHTS.values()))
        rows.append({
            "symbol": symbol,
            "variety": item.get("variety") or symbol,
            "sector": item.get("sector") or "未分类",
            "score": score,
            "signal": signal,
            "coverage": coverage_pct,
            "close": (item.get("quote") or {}).get("close"),
            "changePct": change_pct,
            "amountSignal": flow_amount,
            "positionChange": position_change,
            "volatility": round(vol * 100, 1) if vol is not None else None,
            "return20d": round(ret20 * 100, 1) if ret20 is not None else None,
            # 新增观测项（2026-11-23 审计 P1/P2）。三者都不改权重，只作为排序辅助与状态描述。
            "ret5": round(ret5 * 100, 1) if ret5 is not None else None,
            "ret10": round(ret10 * 100, 1) if ret10 is not None else None,
            "volAdjusted": momentum["volAdjusted"],
            "pathEfficiency": momentum["pathEfficiency"],
            "recovery": momentum["recovery"],
            "factors": {name: None if value is None else round(value * 100) for name, value in factors.items()},
            # 拆解展示（2026-10-26 审计）：总分会把「趋势强空 + 席位强多」平均成中性，
            # 掩盖真正的分歧。这里把方向、边际与一致性拆开，总分只保留排序职责。
            "direction": {
                "trend": direction_label(factors["trend"]),
                "seat": direction_label(factors["seat"]),
                "marginal": direction_label(factors["position"]),
                "consistency": consistency_label(factors["trend"], factors["seat"]),
            },
            # 榜单分层（2026-11-20 审计 P0-2）：覆盖率低到只剩趋势的品种
            # 与多因子齐全的品种共用同一排名，会让「单因子强信号」抢走综合榜前列。
            # EC +89/36%、SC −85/36% 都只有趋势因子，与 MA +40/90% 不可比。
            "board": "single" if coverage_pct < 60 else "composite",
            # 趋势与综合结论方向相反 = 正分主要来自席位/持仓/基差，需单独解读
            "directionConflict": bool(
                trend is not None and abs(score) >= 15 and trend * score < 0
            ),
            "evidence": {
                "trend": trend_evidence(momentum),
                "seat": f"合成存量 {stock_amount / 1e8:+.2f} 亿；{component_text(stock_parts)}",
                "position": f"合成边际 {flow_amount / 1e8:+.2f} 亿；{component_text(flow_parts)}" if position is not None else "当日席位增减仓不足",
                "carry": "；".join(carry_evidence) or "基差/仓单不足",
                "option": option_evidence,
            },
        })
    framework = build_precious_metals_4d(rows, macro_context if macro_context is not None else load_macro_context(str(latest.get("date", ""))), str(latest.get("date", "")))
    if framework:
        for row in rows:
            if row["symbol"] in {"AU", "AG"}:
                row["metal4d"] = framework
    return sorted(rows, key=lambda row: row["score"], reverse=True)


def render_html(report_date: str, rows: list[dict]) -> str:
    for sector in RELATIVE_STRENGTH_SECTORS:
        peers = [row for row in rows if row["sector"] == sector]
        if not peers:
            continue
        max(peers, key=lambda row: row["score"])["relative_strength"] = "板块最强"
        if len(peers) > 1:
            min(peers, key=lambda row: row["score"])["relative_strength"] = "板块最弱"
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    sectors = sorted({row["sector"] for row in rows})
    options = "".join(f'<option value="{escape(sector)}">{escape(sector)}</option>' for sector in sectors)
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,">
<title>CTA 因子评分 Demo · {report_date}</title>
<style>
:root{{--bg:#eef1f4;--ink:#17212b;--muted:#6d7885;--line:#cfd7df;--paper:#fff;--bull:#c9445a;--bear:#008271;--gold:#b48a2c}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 "Microsoft YaHei",sans-serif}}button,select,input{{font:inherit}}
header{{padding:24px max(24px,calc((100vw - 1180px)/2));background:#14202b;color:#fff;border-bottom:4px solid var(--gold)}}
.eyebrow{{color:#d5b45b;font:12px Georgia,serif}}h1{{margin:6px 0 2px;font-size:30px}}header p{{margin:0;color:#aab6c2}}
main{{max-width:1180px;margin:auto;padding:22px}}.toolbar{{display:grid;grid-template-columns:1fr 220px 190px;gap:10px;margin-bottom:16px}}
input,select{{width:100%;min-height:42px;padding:8px 12px;border:1px solid var(--line);background:#fff;border-radius:2px}}
.summary{{display:grid;grid-template-columns:2fr repeat(4,1fr);border:1px solid var(--line);background:var(--paper)}}.summary>div{{padding:17px;border-right:1px solid var(--line)}}.summary>div:last-child{{border:0}}
.summary strong{{display:block;margin-top:4px;font-size:24px}}.bull{{color:var(--bull)}}.bear{{color:var(--bear)}}.muted{{color:var(--muted)}}
.layout{{display:grid;grid-template-columns:minmax(0,1.55fr) minmax(340px,.85fr);gap:16px;margin-top:16px}}
.panel{{background:var(--paper);border:1px solid var(--line)}}.panel h2{{margin:0;padding:15px 17px;border-bottom:2px solid var(--ink);font-size:18px}}
.rank-head,.rank-row{{display:grid;grid-template-columns:46px minmax(130px,1fr) 90px 86px 78px;align-items:center;gap:8px;padding:10px 14px;border-bottom:1px solid #e2e7ec}}
.rank-head{{color:var(--muted);font-size:12px;background:#f5f7f8}}.rank-row{{cursor:pointer}}.rank-row:hover,.rank-row.active{{background:#f3f6f8}}.rank-row strong{{font-size:15px}}
.relative-badge{{display:inline-block;margin-left:6px;padding:1px 4px;border:1px solid currentColor;border-radius:2px;font-size:10px;font-weight:700;vertical-align:2px;white-space:nowrap}}
.score{{font-size:22px;font-weight:800;text-align:right;font-variant-numeric:tabular-nums}}.bar{{height:6px;background:#e7ecef}}.bar i{{display:block;height:100%}}
.detail{{position:sticky;top:12px;align-self:start}}.detail-body{{padding:17px}}.detail-title{{display:flex;justify-content:space-between;align-items:end;border-bottom:1px solid var(--line);padding-bottom:14px}}
.detail-title h3{{margin:0;font-size:25px}}.detail-title b{{font-size:34px}}.factor{{padding:13px 0;border-bottom:1px solid #e2e7ec}}.factor-top{{display:flex;justify-content:space-between;font-weight:700}}
.factor p{{margin:5px 0 0;color:var(--muted);font-size:12px}}.factor .bar{{margin-top:8px;position:relative}}.factor .bar:after{{content:"";position:absolute;left:50%;top:-3px;height:12px;border-left:1px solid #7f8a94}}
.factor .bar i{{position:absolute;max-width:50%}}.source{{margin-top:16px;padding:14px;background:#f4f6f7;color:var(--muted);font-size:12px}}.source b{{color:var(--ink)}}
footer{{max-width:1180px;margin:0 auto 24px;padding:0 22px;color:var(--muted);font-size:12px}}
@media(max-width:820px){{.toolbar{{grid-template-columns:1fr 1fr}}.toolbar input{{grid-column:1/-1}}.summary{{grid-template-columns:1fr 1fr}}.summary>div{{border-bottom:1px solid var(--line)}}.layout{{grid-template-columns:1fr}}.detail{{position:static}}}}
@media(max-width:520px){{main{{padding:12px}}header{{padding:20px 14px}}h1{{font-size:24px}}.rank-head,.rank-row{{grid-template-columns:34px minmax(110px,1fr) 66px 62px}}.rank-head span:nth-child(4),.rank-row .coverage{{display:none}}.summary strong{{font-size:20px}}}}
</style></head><body>
<header><div class="eyebrow">QUANT RESEARCH · EXPLAINABLE V1</div><h1>CTA 因子评分 Demo</h1><p>{report_date[:4]}-{report_date[4:6]}-{report_date[6:]} · 同口径结果已并入研究工作站</p></header>
<main><div class="toolbar"><input id="search" placeholder="筛选品种或代码"><select id="sector"><option value="">全部板块</option>{options}</select><select id="direction"><option value="">全部方向</option><option>强多</option><option>偏多</option><option>中性</option><option>偏空</option><option>强空</option></select></div>
<section class="summary"><div><span class="muted">市场方向</span><strong id="marketRead">—</strong></div><div><span class="muted">偏多</span><strong class="bull" id="bullCount">0</strong></div><div><span class="muted">中性</span><strong id="flatCount">0</strong></div><div><span class="muted">偏空</span><strong class="bear" id="bearCount">0</strong></div><div><span class="muted">平均覆盖</span><strong id="coverage">0%</strong></div></section>
<div class="layout"><section class="panel"><h2>CTA 截面评分</h2><div class="rank-head"><span>排名</span><span>品种</span><span>分数</span><span>覆盖</span><span>信号</span></div><div id="rank"></div></section>
<aside class="panel detail"><h2>因子拆解</h2><div class="detail-body" id="detail"></div></aside></div></main>
<footer>Demo 评分不是回测后的交易策略。奇货可查提供席位/保证金事实；价格、基差与仓单沿用工作站已核验底表；同花顺与 OpenVLab 截图属于二级证据。隐波分位只作拥挤风险证据，偏度分位决定方向，缺失品种不扣分。</footer>
<script>const DATA={payload};
const labels={{trend:'量价趋势',seat:'席位存量',position:'席位边际',carry:'基差与仓单',option:'期权偏度'}};
const rank=document.querySelector('#rank'),detail=document.querySelector('#detail');let selected=DATA[0]?.symbol;
function tone(v){{return v>0?'bull':v<0?'bear':''}}function fmt(v,d=0){{return Number(v).toLocaleString('zh-CN',{{maximumFractionDigits:d}})}}
function bar(v){{if(v==null)return '<div class="bar"></div>';const left=v<0?50+v/2:50,width=Math.abs(v)/2;return `<div class="bar"><i style="left:${{left}}%;width:${{width}}%;background:${{v>=0?'var(--bull)':'var(--bear)'}}"></i></div>`}}
function showDetail(row){{if(!row)return;selected=row.symbol;document.querySelectorAll('.rank-row').forEach(el=>el.classList.toggle('active',el.dataset.symbol===selected));detail.innerHTML=`<div class="detail-title"><div><h3>${{row.variety}} <small>${{row.symbol}}</small></h3><span class="muted">${{row.sector}} · 年化波动 ${{row.volatility??'—'}}%</span></div><b class="${{tone(row.score)}}">${{row.score>0?'+':''}}${{row.score}}</b></div>${{Object.entries(labels).map(([key,label])=>`<div class="factor"><div class="factor-top"><span>${{label}}</span><span class="${{tone(row.factors[key])}}">${{row.factors[key]==null?'未覆盖':(row.factors[key]>0?'+':'')+row.factors[key]}}</span></div>${{bar(row.factors[key])}}<p>${{row.evidence[key]}}</p></div>`).join('')}}<div class="source"><b>解释边界</b><br>可用因子覆盖 ${{row.coverage}}%。分数按可用权重重算，缺失不等于中性；波动率只作风险标签，不决定方向。</div>`}}
function render(){{const q=document.querySelector('#search').value.trim().toLowerCase(),sector=document.querySelector('#sector').value,direction=document.querySelector('#direction').value;const rows=DATA.filter(r=>(!q||(r.variety+r.symbol).toLowerCase().includes(q))&&(!sector||r.sector===sector)&&(!direction||r.signal===direction));rank.innerHTML=rows.map((r,i)=>`<div class="rank-row ${{r.symbol===selected?'active':''}}" data-symbol="${{r.symbol}}"><span>${{i+1}}</span><span><strong>${{r.variety}}</strong>${{r.relative_strength?`<em class="relative-badge ${{r.relative_strength==='板块最强'?'bull':'bear'}}">${{r.relative_strength}}</em>`:''}} <small>${{r.symbol}}</small>${{bar(r.score)}}</span><span class="score ${{tone(r.score)}}">${{r.score>0?'+':''}}${{r.score}}</span><span class="coverage">${{r.coverage}}%</span><span class="${{tone(r.score)}}">${{r.signal}}</span></div>`).join('')||'<p class="muted" style="padding:20px">没有匹配品种</p>';document.querySelectorAll('.rank-row').forEach(el=>el.onclick=()=>showDetail(DATA.find(r=>r.symbol===el.dataset.symbol)));const bull=rows.filter(r=>r.score>=15).length,bear=rows.filter(r=>r.score<=-15).length,flat=rows.length-bull-bear;bullCount.textContent=bull;bearCount.textContent=bear;flatCount.textContent=flat;coverage.textContent=(rows.length?Math.round(rows.reduce((s,r)=>s+r.coverage,0)/rows.length):0)+'%';marketRead.textContent=bull>bear?'多头占优':bear>bull?'空头占优':'多空均衡';marketRead.className=bull>bear?'bull':bear>bull?'bear':'';showDetail(rows.find(r=>r.symbol===selected)||rows[0])}}
document.querySelectorAll('.toolbar input,.toolbar select').forEach(el=>el.addEventListener('input',render));render();</script></body></html>"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", help="YYYYMMDD; defaults to latest snapshot")
    args = parser.parse_args()
    snapshots = load_snapshots(args.date)
    report_date = snapshots[-1]["date"]
    rows = build_rows(snapshots, load_loss_rows(report_date), load_option_rows(report_date))
    assert rows and all(-100 <= row["score"] <= 100 for row in rows)
    assert not ({row["symbol"] for row in rows} & EXCLUDED)
    assert all("亏损机构反向" in row["evidence"]["seat"] for row in rows)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    target = OUTPUT_DIR / "index.html"
    target.write_text(render_html(report_date, rows), encoding="utf-8")
    marked = [row for row in rows if row.get("relative_strength")]
    assert len(marked) == 2 * len(RELATIVE_STRENGTH_SECTORS)
    assert not any(row.get("relative_strength") for row in rows if row["sector"] not in RELATIVE_STRENGTH_SECTORS)
    assert target.stat().st_size > 20_000 and f"CTA 因子评分 Demo" in target.read_text(encoding="utf-8")
    print(target)


if __name__ == "__main__":
    main()
