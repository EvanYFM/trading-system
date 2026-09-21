# -*- coding: utf-8 -*-
"""端到端验证：用 9/21 真实已发布数据构造 tdx 风格 fixture，校验转换器输出。"""
import csv
import json
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable

tmp = Path(__file__).parent / "tmp_tdx_fixture"
raw = tmp / "tdx_raw"
seat_raw = raw / "seat_rankings"
kline_dir = raw / "kline"
out = tmp / "out"
for d in (seat_raw, kline_dir, out):
    d.mkdir(parents=True, exist_ok=True)

DATE = "20260921"
ISO = "2026-09-21"

# ---------- 1) 行情 fixture：从 margin_reference 取真实主力合约代码，从 sina CSV 取价 ----------
real_quotes = {}
with (ROOT / "data" / "sina_quhe_main_quotes_20260921.csv").open(encoding="utf-8-sig", newline="") as h:
    for row in csv.DictReader(h):
        if row.get("status") == "OK":
            real_quotes[row["symbol"].upper()] = row

# 真实主力合约代码（东方财富保证金表，每日更新）
real_contracts = {}
with (ROOT / "data" / "margin_reference.csv").open(encoding="utf-8-sig", newline="") as h:
    for row in csv.DictReader(h):
        sym = row.get("symbol", "").strip().upper()
        contract = row.get("contract", "").strip()
        if sym and contract and sym not in real_contracts:
            real_contracts[sym] = contract

domains = {"28": [], "29": [], "30": []}
DOMAIN_OF = {"RB": "30", "CU": "30", "M": "29", "MA": "28", "AU": "30", "SC": "30", "SR": "28", "I": "29"}
for sym in DOMAIN_OF:
    if sym not in real_quotes or sym not in real_contracts:
        continue
    src = real_quotes[sym]
    contract = real_contracts[sym]
    # tdx 风格整市场行：主力 + 一两个远月干扰行（用于主力判定测试）
    base = {
        "CODE": contract, "NAME": f"{src['variety']}{contract[-4:]}",
        "NOW": src["close"], "CLOSE": src["close"],
        "OPEN": src.get("open") or "", "HIGH": src.get("high") or "", "LOW": src.get("low") or "",
        "VOL": src.get("volume") or "", "AMOUNT": src.get("turnover") or "",
        "PCTCHANGE": src.get("change_pct") or "", "CHANGE": src.get("change_amount") or "",
        "PRESETTLE": float(src["close"]) - float(src["change_amount"]) if src.get("change_amount") else "",
        "OpenInterest": "", "OpenInterestChange": "",
    }
    # 远月干扰合约：月份+2，持仓量设为更小
    far = dict(base)
    far["CODE"] = contract[:-2] + f"{int(contract[-2:]) + 2:02d}"
    far["OpenInterest"] = 1000.0
    main = dict(base)
    main["OpenInterest"] = 500000.0
    main["OpenInterestChange"] = -1256.0
    domains[DOMAIN_OF[sym]].extend([main, far])

(raw / f"futures_quotes_{DATE}.json").write_text(
    json.dumps({"date": DATE, "fetchedAt": "fixture", "domains": domains}, ensure_ascii=False), encoding="utf-8")

# ---------- 2) kline fixture：RB 主力日线 40 根（真实历史价格附近） ----------
rb_close = float(real_quotes["RB"]["close"])
kline_rows = []
for i in range(40, 0, -1):
    day = 20260800 + (40 - i) + 1  # 伪日期序列，仅测试计算逻辑
    day = f"2026{((40-i)//28)+8:02d}{(40-i)%28+1:02d}"
    kline_rows.append({"DATE": day, "CLOSE": rb_close * (1 + 0.002 * (i - 10) / 10)})
(kline_dir / f"RB_{DATE}.json").write_text(json.dumps({"rows": kline_rows}, ensure_ascii=False), encoding="utf-8")

# ---------- 3) 席位排行 fixture：tdx 排行风格 ----------
def rank_row(code, rank_type, member, pos, chg):
    return {"合约": code, "rank_type_code": rank_type, "member_name": member,
            "position_or_volume": pos, "change_amount": chg}

rm_rows = []
# 多头榜前3 + 空头榜前3 + 成交量榜
for member, pos, chg in [("国泰君安", 120000, 3000), ("高盛期货", 45000, 1500), ("永安期货", 98000, -500)]:
    rm_rows.append(rank_row("RM2611", "955002", member, pos, chg))
for member, pos, chg in [("摩根大通", 30000, -800), ("东证期货", 76000, 1200), ("中信期货", 110000, 2000)]:
    rm_rows.append(rank_row("RM2611", "955003", member, pos, chg))
for member, pos, chg in [("海通期货", 90000, 100)]:
    rm_rows.append(rank_row("RM2611", "955001", member, pos, chg))

cu_rows = []
for member, pos, chg in [("国泰君安", 30000, 500), ("瑞银期货", 8000, 300)]:
    cu_rows.append(rank_row("CU2611", "955002", member, pos, chg))

(seat_raw / f"RM_{DATE}.json").write_text(json.dumps({"rows": rm_rows}, ensure_ascii=False), encoding="utf-8")
(seat_raw / f"CU_{DATE}.json").write_text(json.dumps({"rows": cu_rows}, ensure_ascii=False), encoding="utf-8")

# ---------- 4) 运行两个转换器 ----------
env_common = {"REPORT_DATE": DATE, "TDX_RAW_DIR": str(raw), "TDX_OUT_DIR": str(out),
              "PYTHONIOENCODING": "utf-8"}
import os
env = dict(os.environ)
env.update(env_common)

print("=== run fetch_tdx_market_quotes.py ===")
r1 = subprocess.run([PY, str(ROOT / "scripts" / "fetch_tdx_market_quotes.py")], env=env, capture_output=True, text=True)
print(r1.stdout, r1.stderr)

print("=== run fetch_tdx_seat_rankings.py ===")
env2 = dict(os.environ)
env2.update({"REPORT_DATE": DATE, "TDX_SEAT_RAW_DIR": str(seat_raw), "TDX_OUT_DIR": str(out), "PYTHONIOENCODING": "utf-8"})
r2 = subprocess.run([PY, str(ROOT / "scripts" / "fetch_tdx_seat_rankings.py")], env=env2, capture_output=True, text=True)
print(r2.stdout, r2.stderr)

print("=== outputs ===")
for f in sorted(out.iterdir()):
    print(f"--- {f.name}")
    print(f.read_text(encoding="utf-8-sig")[:1500])
