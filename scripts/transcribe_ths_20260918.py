# -*- coding: utf-8 -*-
"""2026-09-18 无同花顺截图 → 仅生成 SC/EC quote-only 行（行情取自 qhkch 概览）。

依据 2026-09-17 品种规则变更：每日截图转录已排除 16 品种；今日无用户截图，
宇宙行行情由 AKShare/新浪提供，SC/EC（quote-only 品种）行情取
data/qhkch_overview_quotes_20260918.json（奇货可查概览，权威收盘口径）。
"""
import csv
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "ths_main_quotes_20260918.csv"
SRC = "2026-09-18"
SOURCE = "奇货可查商品概览（无截图日，SC/EC quote-only 行）"

CONTRACTS = {"SC": "sc2611", "EC": "ec2610"}

overview = json.load(open(ROOT / "data" / "qhkch_overview_quotes_20260918.json", encoding="utf-8"))
rows = []
for sym, contract in CONTRACTS.items():
    q = overview.get(sym)
    if not q:
        print(f"!! qhkch 概览缺 {sym}，跳过")
        continue
    rows.append({
        "symbol": sym,
        "contract": contract,
        "status": "OK",
        "source_date": SRC,
        "close": q.get("close_price"),
        "change_pct": q.get("price_change_rate"),
        "return_10d": None,
        "return_20d": None,
        "return_30d": None,
        "monthly_return": None,
        "volume": None,
        "turnover": q.get("turnover"),
        "open_interest": q.get("open_interest"),
        "open_interest_change": q.get("open_interest_change"),
        "open_interest_change_pct": None,
        "capital_flow": None,
        "source": SOURCE,
    })

with OUT.open("w", encoding="utf-8-sig", newline="") as handle:
    writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
print(f"OK {OUT} rows={len(rows)}")
