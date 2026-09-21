# -*- coding: utf-8 -*-
"""2026-09-21 无同花顺截图 → 仅生成 SC/EC quote-only 行。

今日 qhkch 概览日度数据仍为 2026-09-18（周一日度更新延迟），改用
AKShare futures_zh_daily_sina 直取 sc2611/ec2610 当日日线（与 fetch_akshare 同源）。
宇宙行行情由 AKShare/新浪提供。品种规则（2026-09-17）：PF/PR/BC 与 16 个截图行排除。
"""
import csv
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import akshare as ak

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "ths_main_quotes_20260921.csv"
SRC = "2026-09-21"
SOURCE = "新浪财经日线（AKShare，无截图日 SC/EC quote-only 行）"

CONTRACTS = {"SC": "SC2611", "EC": "EC2610"}

rows = []
for symbol, sina_symbol in CONTRACTS.items():
    df = ak.futures_zh_daily_sina(symbol=sina_symbol)
    last, prev = df.iloc[-1], df.iloc[-2]
    if str(last["date"]) != SRC:
        print(f"!! {sina_symbol} 最新日线 {last['date']} ≠ {SRC}，仍记录但需人工复核")
    oi, oi_prev = last.get("hold"), prev.get("hold")
    rows.append({
        "symbol": symbol,
        "contract": sina_symbol.lower(),
        "status": "OK",
        "source_date": SRC,
        "close": float(last["close"]),
        "change_pct": round((float(last["close"]) - float(prev["close"])) / float(prev["close"]) * 100, 2),
        "return_10d": None,
        "return_20d": None,
        "return_30d": None,
        "monthly_return": None,
        "volume": float(last["volume"]),
        "turnover": None,
        "open_interest": float(oi) if oi else None,
        "open_interest_change": (float(oi) - float(oi_prev)) if oi and oi_prev else None,
        "open_interest_change_pct": None,
        "capital_flow": None,
        "source": SOURCE,
    })

with OUT.open("w", encoding="utf-8-sig", newline="") as handle:
    writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
print(f"OK {OUT} rows={len(rows)}")
