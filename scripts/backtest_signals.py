# -*- coding: utf-8 -*-
"""信号后验：用 5 日远期收益检验网站现有信号是否有额外信息。

为什么单独成脚本而不是并入 build
--------------------------------
这是研究工具，不是日更产物：结果依赖样本区间与阈值，需要反复调参与解读，
不应该每次日更都重算、更不应该自动改变首页结论。

口径
----
- 信号来源：快照自身的 resonance（家人反向 / 三方共振）与 cta（score / signal）。
- 远期收益：close[t+5] / close[t] − 1，close 取快照 quote.close。
- 同时给两种入场口径：
    same_day  以信号日收盘为起点（信号在收盘后生成，属乐观口径）
    next_day  以次一交易日收盘为起点（更接近「看到信号后再行动」）
- 基准：同期全部品种等权平均，用于判断信号是否只是跟随大盘。

已知限制（必须与结果一起读）
----------------------------
1. 快照收盘价来自各自主力合约，跨换月时含价差不含真实盈亏；本脚本不修正。
2. 未计交易成本、滑点、保证金占用。
3. 样本仅为站内快照期数，跨品种混合，不构成统计显著的策略结论。

用法
----
    python scripts/backtest_signals.py            # 打印 + 写 JSON
    HORIZON=5 python scripts/backtest_signals.py
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_research_dashboard import resolve_deploy_snapshots  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_DIR = ROOT / "output" / "research_dashboard" / "data" / "snapshots"
OUT_DIR = ROOT / "output" / "research_notes"
HORIZON = int(os.environ.get("HORIZON", "5"))
# 可选样本窗口（YYYYMMDD）。留空=全部快照。用于复核外部审计指定的区间。
FROM_DATE = os.environ.get("FROM_DATE", "").strip()
TO_DATE = os.environ.get("TO_DATE", "").strip()


def load_snapshots() -> list[dict]:
    """本地优先，缺失的从部署仓只读补读（2026-12-09 补洞）。

    背景：同日 3f521e7 把 dashboard 的历史快照改成只读穿透后，本地
    output/.../snapshots 长期只保留当期一份。本脚本原先只扫本地目录，
    `make backtest` 直接报「快照不足：1 份」，整条日更链在 backtest 处中断。
    这里复用 build_research_dashboard.resolve_deploy_snapshots()，与 dashboard
    同一套定位逻辑（PUBLIC_REPO_DIR 优先，其次同级 futures-workstation*），
    避免两处各写一份路径规则。
    """
    payloads: dict[str, dict] = {}
    for path in SNAPSHOT_DIR.glob("*.json"):
        if not re.fullmatch(r"\d{8}", path.stem):
            continue
        try:
            payloads[path.stem] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
    deployed = resolve_deploy_snapshots()
    if deployed is not None:
        borrowed = 0
        for old in deployed.glob("*.json"):
            if not re.fullmatch(r"\d{8}", old.stem) or old.stem in payloads:
                continue
            try:
                payloads[old.stem] = json.loads(old.read_text(encoding="utf-8"))
                borrowed += 1
            except (OSError, json.JSONDecodeError):
                continue
        if borrowed:
            print(f"[info] 从 {deployed} 只读取用 {borrowed} 份历史快照（不落盘）")
    rows = []
    for date in sorted(payloads):
        if FROM_DATE and date < FROM_DATE:
            continue
        if TO_DATE and date > TO_DATE:
            continue
        rows.append(payloads[date])
    return rows


def forward_return(closes: list[float], index: int, offset: int) -> float | None:
    target = index + offset + HORIZON
    if target >= len(closes):
        return None
    start, end = closes[index + offset], closes[target]
    if not start or start <= 0:
        return None
    return end / start - 1


def collect(snapshots: list[dict]) -> list[dict]:
    """把每个 (日期, 品种) 展平成一行：信号 + 两种口径的远期收益。"""
    # 每个品种的时间序列收盘价，用于取 forward return
    closes: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for snapshot in snapshots:
        for item in snapshot.get("instruments", []):
            quote = item.get("quote") or {}
            close = quote.get("close")
            if close:
                closes[str(item["symbol"])].append((str(snapshot.get("date")), float(close)))
    index_of = {symbol: {day: i for i, (day, _) in enumerate(rows)} for symbol, rows in closes.items()}

    records: list[dict] = []
    for snapshot in snapshots:
        date = str(snapshot.get("date") or "")
        cta = {row["symbol"]: row for row in (snapshot.get("cta") or []) if row.get("symbol")}
        for item in snapshot.get("instruments", []):
            symbol = str(item["symbol"])
            series = closes.get(symbol) or []
            position = index_of.get(symbol, {}).get(date)
            if position is None:
                continue
            values = [value for _, value in series]
            same = forward_return(values, position, 0)
            nxt = forward_return(values, position, 1)
            if same is None:
                continue
            resonance = item.get("resonance") or {}
            score_row = cta.get(symbol) or {}
            records.append({
                "date": date,
                "symbol": symbol,
                "variety": item.get("variety") or symbol,
                "sector": item.get("sector") or "",
                "triple": bool(resonance.get("triple")),
                "familyReverse": bool(resonance.get("familyReverse")),
                "domesticForeign": bool(resonance.get("domesticForeign")),
                "ctaScore": score_row.get("score"),
                "ctaSignal": score_row.get("signal"),
                "ret_same": same,
                "ret_next": nxt,
            })
    return records


def summarize(records: list[dict]) -> dict:
    def bucket(rows: list[dict]) -> dict:
        same = [row["ret_same"] for row in rows if row["ret_same"] is not None]
        nxt = [row["ret_next"] for row in rows if row["ret_next"] is not None]
        return {
            "n": len(rows),
            "mean_same_pct": round(sum(same) / len(same) * 100, 3) if same else None,
            "mean_next_pct": round(sum(nxt) / len(nxt) * 100, 3) if nxt else None,
            "win_rate_same": round(sum(1 for value in same if value > 0) / len(same) * 100, 1) if same else None,
            # 标的上涨率只说明涨跌；做空信号要看「跌的比例」。两者经济含义相反，
            # 混在一个「胜率」里会误导（2026-11-20 审计 P0-4）。
            "up_rate_same": round(sum(1 for value in same if value > 0) / len(same) * 100, 1) if same else None,
        }

    groups: dict[str, list[dict]] = {
        "基准（全样本）": records,
        "三方共振": [row for row in records if row["triple"]],
        "家人反向共振": [row for row in records if row["familyReverse"]],
        "内外资同向": [row for row in records if row["domesticForeign"]],
        "CTA 强多": [row for row in records if row["ctaSignal"] == "强多"],
        "CTA 偏多": [row for row in records if row["ctaSignal"] == "偏多"],
        "CTA 偏空": [row for row in records if row["ctaSignal"] == "偏空"],
        "CTA 强空": [row for row in records if row["ctaSignal"] == "强空"],
    }
    result = {name: bucket(rows) for name, rows in groups.items() if rows}

    # 方向性检验：偏空组若收益为负，说明信号方向有效
    for name in ("CTA 偏空", "CTA 强空"):
        if name in result and result[name]["mean_same_pct"] is not None:
            result[name]["direction_hit"] = round(-result[name]["mean_same_pct"], 3)

    base = result.get("基准（全样本）") or {}
    for name, stat in result.items():
        if name == "基准（全样本）" or stat["mean_same_pct"] is None or base.get("mean_same_pct") is None:
            continue
        stat["excess_vs_base_pct"] = round(stat["mean_same_pct"] - base["mean_same_pct"], 3)
    return {"horizon": HORIZON, "groups": result}


def main() -> int:
    snapshots = load_snapshots()
    if len(snapshots) < HORIZON + 1:
        print(f"[error] 快照不足：{len(snapshots)} 份，至少需要 {HORIZON + 1} 份")
        return 2
    records = collect(snapshots)
    if not records:
        print("[error] 没有可用的收益样本")
        return 2
    report = summarize(records)
    report["span"] = {"from": snapshots[0].get("date"), "to": snapshots[-1].get("date"), "snapshots": len(snapshots)}
    # 方向调整后的命中率：看多信号要求标的上涨，看空信号要求标的下跌
    short_signals = {"CTA 偏空", "CTA 强空"}
    for name, stat in report["groups"].items():
        up = stat.get("up_rate_same")
        if up is None:
            stat["direction_hit"] = None
        else:
            stat["direction_hit"] = round(100 - up, 1) if name in short_signals else up
            mean = stat.get("mean_same_pct")
            # 按信号方向计算的收益：看空组取反，否则长空两组没法放到同一把尺子上
            stat["signal_return_pct"] = None if mean is None else round(-mean if name in short_signals else mean, 3)
    report["meta"] = {
        "horizon": HORIZON,
        "entryConventions": ["signal_day_close", "next_day_close"],
        "modelVersion": snapshots[-1].get("modelVersion") or "unknown",
        "universe": "站内 58 品种，按快照 quote.close 计算，未剔除跨换月合约",
        "cost": "未计手续费、滑点与保证金占用",
    }
    print()
    print("方向命中率（多看涨 / 看空看跌）：")
    for name, stat in report["groups"].items():
        print(f"  {name:<12} {stat['direction_hit'] if stat['direction_hit'] is not None else '—'}%")

    print(f"样本区间 {report['span']['from']} ~ {report['span']['to']}｜快照 {len(snapshots)} 份｜记录 {len(records)} 条｜持有 {HORIZON} 日")
    print()
    header = f"{'分组':<14}{'样本':>6}{'均值(当日入场)':>16}{'均值(次日入场)':>16}{'胜率':>8}{'超额':>9}"
    print(header)
    print("-" * len(header.encode("gbk")))
    for name, stat in report["groups"].items():
        def fmt(value):
            return "—" if value is None else f"{value:+.2f}%"
        excess = stat.get("excess_vs_base_pct")
        print(f"{name:<14}{stat['n']:>6}{fmt(stat['mean_same_pct']):>16}{fmt(stat['mean_next_pct']):>16}"
              f"{(str(stat['win_rate_same']) + '%') if stat['win_rate_same'] is not None else '—':>8}"
              f"{(fmt(excess) if excess is not None else '—'):>9}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = Path(os.environ["EMIT_PATH"]) if os.environ.get("EMIT_PATH") else OUT_DIR / f"signal_backtest_{HORIZON}d.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print()
    print(f"out={out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())