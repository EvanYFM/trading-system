# -*- coding: utf-8 -*-
"""富途 MCP 校验层：把 agent 抓到的富途读数与当日快照逐项对账。

为什么需要：管线（Yahoo/FRED/财政部）是唯一数据源，但广度口径、VIX 期限结构、
收益率水平这三处最容易「静默错」——降级不报错、日期错配不报错。
本脚本只读快照 + 一份富途读数 JSON，输出对账表与告警，**不修改任何快照**。

用法
    # 1) agent 用 mcp__futu-mcp__ 抓数，写成 tmp/futu_<date>.json（格式见下）
    # 2) 对账
    python scripts/check_us_market_futu.py --date 20261030
    python scripts/check_us_market_futu.py --date 20261030 --futu tmp/futu_20261030.json

tmp/futu_<date>.json 格式（缺项可省略，缺失即跳过对应检查）
{
  "captured_at": "2026-11-02T18:30:00+08:00",
  "indices": {"US..SPX": {"last": 7580.07, "data_date": "2026-10-30"},
              "US..NDX": {"last": 28384.85, "data_date": "2026-10-30"}},
  "vol":     {"US..VIX": {"last": 19.42, "data_date": "2026-10-30"},
              "US..VIX3M": {"last": 20.78, "data_date": "2026-10-30"},
              "US..VVIX": {"last": 106.43, "data_date": "2026-10-30"},
              "US..SKEW": {"last": 149.76, "data_date": "2026-10-30"}},
  "breadth": {"US..SPX": {"raise": 228, "fall": 275, "equal": 0, "data_date": "2026-10-30"}},
  "yields":  {"US..TNX": 49.29, "US..FVX": 47.21, "US..TYX": 53.09},
  "pe":      {"current_value": 24.628, "percentile": 56.19, "as_of": "2026-10-30"}
}

退出码：0 = 无 CRIT；1 = 存在 CRIT（口径降级 / 日期错配 / 读数对不上）
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = REPO_ROOT.parent
DEPLOY_DATA = WORKSPACE / "futures-workstation-deploy2" / "us-market" / "data"

# 告警阈值（经验值，改动需同步 docs/us-market-data-pipeline-handoff.md）
TOL_INDEX_PCT = 0.05      # 指数收盘偏差
TOL_ADV_PP = 5.0          # 广度 adv_ratio 偏差（百分点）
TOL_YIELD_BP = 3.0        # 收益率偏差（bp）

# 富途代码 → 快照字段
INDEX_MAP = {"US..SPX": "SPX", "US..IXIC": "IXIC", "US..NDX": "NDX", "US..DJI": "DJI"}
VOL_MAP = {"US..VIX": "vix", "US..VIX3M": "vix3m", "US..VVIX": "vvix", "US..SKEW": "skew"}
YIELD_MAP = {"US..TNX": "10 Yr", "US..FVX": "5 Yr", "US..TYX": "30 Yr"}

rows: list[tuple[str, str, str, str, str]] = []   # 检查项 / 快照 / 富途 / 偏差 / 结论
crit: list[str] = []
warn: list[str] = []


def add(item: str, snap, futu, diff: str, verdict: str) -> None:
    rows.append((item, str(snap), str(futu), diff, verdict))


def num(v):
    """快照里的浮点常带长尾（19.420000076293945），展示时收敛到 2 位。"""
    return round(v, 2) if isinstance(v, float) else v


def check_dates(snap: dict, futu: dict) -> None:
    """所有富途读数必须与快照同日——跨周末抓取会拿到次日的实时价。"""
    want = snap.get("date")
    seen: dict[str, str] = {}
    for group in ("indices", "vol", "breadth"):
        for code, v in (futu.get(group) or {}).items():
            if isinstance(v, dict) and v.get("data_date"):
                seen[code] = v["data_date"]
    bad = {k: d for k, d in seen.items() if d.replace("-", "") != want}
    if not seen:
        return
    if bad:
        detail = "、".join(f"{k}={d}" for k, d in list(bad.items())[:4])
        crit.append(f"富途读数日期与快照 {want} 不一致：{detail}——须改用该交易日收盘值")
        add("读数日期", want, f"{len(bad)}/{len(seen)} 项不符", detail, "CRIT")
    else:
        add("读数日期", want, f"{len(seen)} 项全部同日", "一致", "OK")


def check_index(snap: dict, futu: dict) -> None:
    idx = {i["key"]: i for i in (snap.get("market") or {}).get("indices") or []}
    for code, key in INDEX_MAP.items():
        f = (futu.get("indices") or {}).get(code)
        if not f or key not in idx:
            continue
        s = idx[key]["price"]
        d = (f["last"] / s - 1) * 100 if s else None
        verdict = "OK"
        if d is not None and abs(d) > TOL_INDEX_PCT:
            verdict = "CRIT"
            crit.append(f"{key} 收盘 {s} vs 富途 {f['last']}（{d:+.2f}%）——收盘价不应有偏差")
        add(f"{key} 收盘", f"{s}", f"{f['last']}", f"{d:+.3f}%" if d is not None else "—", verdict)


def check_vol(snap: dict, futu: dict) -> None:
    vol = ((snap.get("liquidity") or {}).get("vol")) or {}
    dates = {}
    for code, key in VOL_MAP.items():
        f = (futu.get("vol") or {}).get(code)
        if not f:
            continue
        s = vol.get(key)
        d = (f["last"] - s) if isinstance(s, (int, float)) else None
        dates[key] = f.get("data_date")
        add(f"{key.upper()}", f"{num(s)}", f"{f['last']}",
            f"{d:+.2f}" if d is not None else "—",
            "OK" if (d is None or abs(d) < 0.5) else "WARN")
        if d is not None and abs(d) >= 0.5:
            warn.append(f"{key.upper()} 与富途差 {d:+.2f}")
    # 期限结构前置条件：VIX 与 VIX3M 必须同日
    dv, d3 = dates.get("vix"), dates.get("vix3m")
    if dv and d3:
        if dv != d3:
            crit.append(f"VIX({dv}) 与 VIX3M({d3}) 不同日——term 不可算，须置 null")
            add("VIX/VIX3M 同日", dv, d3, "日期不一致", "CRIT")
        else:
            add("VIX/VIX3M 同日", dv, d3, "一致", "OK")
    term = vol.get("term")
    if term is not None and dv and d3 and dv != d3:
        crit.append("快照给了 term 但两腿不同日，应置 null")


def check_breadth(snap: dict, futu: dict) -> None:
    b = snap.get("breadth") or {}
    f = (futu.get("breadth") or {}).get("US..SPX")
    if not f or not b.get("adv_ratio"):
        return
    total = (f.get("raise") or 0) + (f.get("fall") or 0) + (f.get("equal") or 0)
    if not total:
        return
    futu_ratio = round((f["raise"] / total) * 100, 1)
    d = round(futu_ratio - b["adv_ratio"], 1)
    degraded = b.get("universe_key") != "sp500"
    verdict = "OK"
    if degraded and abs(d) > TOL_ADV_PP:
        verdict = "CRIT"
        crit.append(
            f"广度口径已降级为 {b.get('universe_key')}，且 adv_ratio 与全成分股差 {d:+.1f}pp"
            f"（快照 {b['adv_ratio']}% vs 富途 {futu_ratio}%）")
    elif abs(d) > TOL_ADV_PP:
        verdict = "WARN"
        warn.append(f"adv_ratio 与富途差 {d:+.1f}pp（同口径下应更接近）")
    add("adv_ratio", f"{b['adv_ratio']}%（{b.get('adv', '—')}涨/{b.get('dec', '—')}跌，{b.get('covered', '—')}只）",
        f"{futu_ratio}%（{f['raise']}涨/{f['fall']}跌，{total}只）", f"{d:+.1f}pp", verdict)
    add("广度口径", b.get("universe_label") or b.get("universe_key"), "S&P 500 全成分股", "—",
        "OK" if not degraded else "CRIT")


def check_yields(snap: dict, futu: dict) -> None:
    curve = (snap.get("rates") or {}).get("curve") or {}
    tenors, values = curve.get("tenors") or [], curve.get("values") or []
    table = dict(zip(tenors, values))
    for code, tenor in YIELD_MAP.items():
        raw = (futu.get("yields") or {}).get(code)
        if raw is None or tenor not in table:
            continue
        futu_pct = raw / 10  # Cboe 收益率指数 = 收益率 × 10
        d_bp = (futu_pct - table[tenor]) * 100
        verdict = "OK"
        if abs(d_bp) > TOL_YIELD_BP:
            verdict = "WARN" if abs(d_bp) <= 10 else "CRIT"
            (warn if verdict == "WARN" else crit).append(
                f"{tenor} 收益率差 {d_bp:+.1f}bp（快照 {table[tenor]}% vs 富途 {futu_pct:.3f}%）")
        add(f"{tenor} 收益率", f"{table[tenor]}%", f"{futu_pct:.3f}%", f"{d_bp:+.1f}bp", verdict)


def check_pe(snap: dict, futu: dict) -> None:
    v = snap.get("valuation") or {}
    f = futu.get("pe") or {}
    if not v.get("pe") or not f.get("current_value"):
        return
    d = f["current_value"] - v["pe"]
    add("标普500 PE", f"{v['pe']}（multpl，分位 {v.get('pe_pct10y')}%）",
        f"{f['current_value']}（富途，分位 {f.get('percentile')}%）", f"{d:+.2f}点",
        "INFO（来源定义不同，不可混用）")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="快照日期 YYYYMMDD")
    ap.add_argument("--futu", help="富途读数 JSON（默认 tmp/futu_<date>.json）")
    ap.add_argument("--snapshot", help="快照路径（默认部署仓 us-market/data/snapshots/<date>.json）")
    ap.add_argument("--out", help="对账报告输出路径（默认 tmp/futu-crosscheck/<date>.md）")
    args = ap.parse_args()

    snap_path = Path(args.snapshot) if args.snapshot else DEPLOY_DATA / "snapshots" / f"{args.date}.json"
    futu_path = Path(args.futu) if args.futu else REPO_ROOT / "tmp" / f"futu_{args.date}.json"
    if not snap_path.exists():
        print(f"[error] 快照不存在：{snap_path}", file=sys.stderr)
        return 2
    if not futu_path.exists():
        print(f"[error] 富途读数不存在：{futu_path}", file=sys.stderr)
        return 2

    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    futu = json.loads(futu_path.read_text(encoding="utf-8"))
    if snap.get("date") != args.date:
        print(f"[warn] 快照 date={snap.get('date')} 与 --date={args.date} 不一致", file=sys.stderr)

    for fn in (check_dates, check_index, check_vol, check_breadth, check_yields, check_pe):
        fn(snap, futu)

    lines = [f"# 富途校验对账 · {args.date}", "",
             f"- 快照：`{snap_path.name}`（generated_at {snap.get('generated_at')}）",
             f"- 富途读数：`{futu_path.name}`（captured_at {futu.get('captured_at', '—')}）",
             f"- CRIT {len(crit)} · WARN {len(warn)}", "",
             "| 检查项 | 快照 | 富途 | 偏差 | 结论 |", "|---|---|---|---|---|"]
    lines += [f"| {a} | {b} | {c} | {d} | {e} |" for a, b, c, d, e in rows]
    if crit:
        lines += ["", "## CRIT", *[f"- {x}" for x in crit]]
    if warn:
        lines += ["", "## WARN", *[f"- {x}" for x in warn]]
    lines += ["", "> 富途仅作交叉校验：TNX/FVX/TYX 为 Cboe 收益率指数（÷10），IRX 是 13 周贴现率"
                  "不可当 3M 票息等价；指数 PE 与 multpl 定义不同，不可混用。"]

    out_path = Path(args.out) if args.out else REPO_ROOT / "tmp" / "futu-crosscheck" / f"{args.date}.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n".join(lines))
    print(f"\n[ok] 报告写入 {out_path}")
    return 1 if crit else 0


if __name__ == "__main__":
    sys.exit(main())
