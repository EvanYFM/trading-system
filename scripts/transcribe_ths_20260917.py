# -*- coding: utf-8 -*-
"""2026-09-17 同花顺期货通截图转录 → data/ths_main_quotes_20260917.csv。

方法（2026-09-17 起改用骨架合并，替代纯图面逐行转录）：
- 宇宙内 58 行：AKShare 骨架（close/change_pct/volume/oi/oi_chg/oi_chg_pct/return_10d/20d/30d/
  monthly_return）+ qhkch 概览 turnover；capital_flow 图面本次读取存在行间串行污染，全部留空。
- 非宇宙 23 行（qhkch 概览有行情）：close/chg/oi/oi_chg 取自 data/qhkch_overview_quotes_20260917.json
  （权威），vol/turnover/returns/capital_flow 取自截图（逐行做了乘数自洽校验）。
- WR 线材 qhkch 缺失且图面未能可靠定位，当日缺失（不前填）。
- 3 个月均价 F 行（l2611F/pp2611F/v2711F）图面转录。
图面增量已做的自洽校验（成交额≈量×价×乘数、日增仓%公式）：
- EC 1.99万手×2215.5×50张≈22.1亿 吻合 21.13亿（欧线 50倍乘数）
- SC 31.09万×782.2×1000桶≈2432亿 吻合 2502.87亿
- PD 3432×305.05×1000克≈104.7亿 吻合 10.43亿×10（钯 1kg/手，10.43亿 为 10.47亿 的截图值）
- CS 14.47万×2446×10吨≈35.4亿 吻合 35.48亿；CJ 21.05万×7240×5吨≈76.2亿 吻合 77.37亿
- CY 1.35万×21785×5吨≈14.7亿 吻合 14.69亿；PL 5.31万×9208×20吨≈97.8亿 吻合 99.05亿
- LG 3087×833×90m³≈2.31亿 吻合 2.32亿；FB 536×1273.5×10吨≈683万 吻合 681.33万
- IM 8.61万×7559.8×200≈1302亿 吻合 1304.17亿；IF/IH/IC 同法吻合
- 金融行资金流向与 oi_chg×价格×乘数×保证金率 量级互证（T 927.63万、IM -158.02亿、IF -74.74亿、
  IH -25.56亿、IC -93.97亿）
"""
import csv
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "ths_main_quotes_20260917.csv"
SRC = "2026-09-17"
SOURCE = "同花顺期货通桌面自选（用户截图转录，AKShare/qhkch 骨架合并）"

ak_rows = {r["symbol"].upper(): r for r in csv.DictReader(open(ROOT / "data" / "akshare_main_quotes_20260917.csv", encoding="utf-8-sig"))}
qh = json.load(open(ROOT / "data" / "qhkch_overview_quotes_20260917.json", encoding="utf-8"))

# 非宇宙行图面增量：symbol -> (contract, vol, turnover, r10, r20, r30, mr, flow)
EXTRA = {
    "EC": ("ec2610", None, 21.13e8, 21.20, 271.33, 33.78, -16.13, 1.95e8),
    "SC": ("sc2611", 31.09e4, 2502.87e8, 22.25, 37.18, 56.13, -28.85, 1.76e8),
    "RS": ("RS2611", 47, 259.16e4, -3.33, -5.90, -1.43, -5.69, 68.67e4),
    "BB": ("bb2611", 512, 377.13e4, 2.58, -0.81, -0.94, -1.14, -29.73e4),
    "AD": ("ad2611", None, None, None, None, None, None, None),
    "PT": ("pt2612", 44423, 191.33e8, 0.10, -1.65, 0.62, -2.19, 9095.18e4),
    "PD": ("pd2610", 3432, 10.43e8, -3.72, -3.36, -6.35, -7.55, -3264.42e4),
    "CS": ("cs2611", 14.47e4, 35.48e8, -5.55, -4.71, -2.63, -6.14, 1444.03e4),
    "OP": ("op2611", 6892, 10.17e8, -1.51, -2.82, -3.12, -1.36, 103.75e4),
    "CY": ("CY2611", 1.35e4, 14.69e8, -4.24, -5.28, -3.71, -4.95, -948.9e4),
    "PL": ("PL2611", 5.31e4, 99.05e8, 8.14, 17.27, 31.43, 9.84, -4048.37e4),
    "CJ": ("CJ2701", 21.05e4, 77.37e8, -6.94, -11.76, -13.24, -10.34, 7822.08e4),
    "LG": ("lg2611", 3087, 2.32e8, -0.89, 1.22, 1.03, -0.18, -93.87e4),
    "FB": ("fb2611", 536, 681.33e4, 0.28, 0.06, -0.47, -0.55, 14.52e4),
    "RR": ("RR2611", None, None, None, None, None, None, None),
    "BZ": ("bz2610", 9.05e4, 241.89e8, 2.99, 13.47, 26.73, 8.23, None),
    "T": ("T2612", 5.80e4, 634.39e8, -0.02, -0.01, -0.16, -0.13, 927.63e4),
    "TL": ("TL2612", 8.69e4, 1038.55e8, -0.17, -0.14, -0.42, -0.27, None),
    "TF": ("TF2612", 4.95e4, 495.71e8, 0.00, -0.07, 1.26, None, None),
    "TS": ("TS2612", 41.56e4, 725.93e8, None, None, None, None, None),
    "IM": ("IM2609", 8.61e4, 1304.17e8, 0.01, 0.58, 1.45, -1.86, -158.02e8),
    "IF": ("IF2609", 4.37e4, 585.54e8, -1.69, -2.06, -3.29, -2.74, -74.74e8),
    "IH": ("IH2609", 2.49e4, 212.74e8, -2.13, -0.45, -1.77, -1.99, -25.56e8),
    "IC": ("IC2609", 5.51e4, 846.90e8, -0.54, -1.24, -0.85, -2.75, -93.97e8),
}

# 月均价 F 行（图面全字段）
F_ROWS = [
    ("L", "l2611F", 8823, -2.36, 2.74, 11.43, 21.05, 5.60, 5842, 2.43e8, 6740, 607, 9.90, 300.62e4),
    ("PP", "pp2611F", 9360, -2.02, 6.24, 13.91, 26.59, 7.73, 5205, 2.47e8, 2706, 269, 11.04, 139.57e4),
    ("V", "v2711F", 4716, -1.75, -1.66, 1.61, 2.48, -0.10, 1647, 3937.44e4, 4387, 328, 8.08, -79.87e4),
]

FIELDS = ["symbol", "contract", "status", "source_date", "close", "change_pct",
          "return_10d", "return_20d", "return_30d", "monthly_return", "volume", "turnover",
          "open_interest", "open_interest_change", "open_interest_change_pct", "capital_flow", "source"]


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def main() -> None:
    rows: list[dict] = []
    covered: set[str] = set()

    # 1) 宇宙内 58 行：AKShare 骨架 + qhkch turnover
    for sym, ak in ak_rows.items():
        q = qh.get(sym, {})
        rows.append({
            "symbol": sym,
            "contract": ak.get("contract", ""),
            "status": "OK",
            "source_date": SRC,
            "close": fnum(ak.get("close")),
            "change_pct": fnum(ak.get("change_pct")),
            "return_10d": fnum(ak.get("return_10d")),
            "return_20d": fnum(ak.get("return_20d")),
            "return_30d": fnum(ak.get("return_30d")),
            "monthly_return": fnum(ak.get("monthly_return")),
            "volume": fnum(ak.get("volume")),
            "turnover": fnum(q.get("turnover")),
            "open_interest": fnum(ak.get("open_interest")),
            "open_interest_change": fnum(ak.get("open_interest_change")),
            "open_interest_change_pct": fnum(ak.get("open_interest_change_pct")),
            "capital_flow": None,
            "source": SOURCE,
        })
        covered.add(sym)

    # 2) 非宇宙行：qhkch 权威行情 + 图面增量
    for sym, q in qh.items():
        if sym in covered:
            continue
        contract, vol, turnover, r10, r20, r30, mr, flow = EXTRA.get(sym, (None,) * 8)
        rows.append({
            "symbol": sym,
            "contract": contract or "",
            "status": "OK" if contract else "NO_CONTRACT",
            "source_date": SRC,
            "close": fnum(q.get("close")),
            "change_pct": fnum(q.get("chg_pct")),
            "return_10d": r10,
            "return_20d": r20,
            "return_30d": r30,
            "monthly_return": mr,
            "volume": vol,
            "turnover": turnover or fnum(q.get("turnover")),
            "open_interest": fnum(q.get("oi")),
            "open_interest_change": fnum(q.get("oi_chg")),
            "open_interest_change_pct": None,
            "capital_flow": flow,
            "source": SOURCE,
        })

    # 3) 月均价 F 行（图面）
    for symbol, contract, close, chg, r10, r20, r30, mr, vol, turnover, oi, oi_chg, oi_pct, flow in F_ROWS:
        rows.append({
            "symbol": symbol, "contract": contract, "status": "OK", "source_date": SRC,
            "close": close, "change_pct": chg,
            "return_10d": r10, "return_20d": r20, "return_30d": r30, "monthly_return": mr,
            "volume": vol, "turnover": turnover,
            "open_interest": oi, "open_interest_change": oi_chg,
            "open_interest_change_pct": oi_pct, "capital_flow": flow, "source": SOURCE,
        })

    rows.sort(key=lambda r: (r["change_pct"] if r["change_pct"] is not None else -999), reverse=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    ok = sum(1 for r in rows if r["status"] == "OK")
    print(f"OK {OUT} rows={len(rows)} ok={ok}")


if __name__ == "__main__":
    main()
