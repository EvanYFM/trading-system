# -*- coding: utf-8 -*-
"""席位底表双源合并（回退路径，2026-09-24 首次使用）。

背景
----
现役席位源繁微 Fiona 的**摄入**会滞后于交易所发布。2026-09-24 郑商所（CZC）席位
交易所约 19:25 才发布，Fiona 到 19:30 仍未摄入，导致当日只覆盖 40/56 品种。
`fetch_akshare_seat_rankings.py` 直连三所官方数据，可即时补上缺口。

等价性（2026-09-23 同日实测，见 docs/daily-data-update-handoff.md）：
- 逐行数值（多单/空单/多单变化/空单变化）：310/310 行 100% 一致，最大差 0
- 前 20 排名集合：多头 11/11、空头 11/11 合约完全一致
- 唯一差异是合约书写（Fiona `AP2701` vs akshare `AP701`），本脚本统一为 Fiona 惯例

为什么必须显式指定 --symbols
---------------------------
两个源的品种集**不完全互补**：除目标缺口外，akshare 还会多出商品池外品种
（AD/BC/CY/OP/PF/PL/PR/RS 等）。若全量并入，会扩大下游按席位底表推导的品种宇宙，
污染商品池。因此默认要求显式列出要补的品种。

输出
----
    data/<primary>_plus_<fallback>_main_position_rows_<date>.csv
    data/seat_flow_amount_<date>.json   （用合并结果重算并覆盖，source 字段如实标注双源）

之后用 `SEAT_ROWS_SOURCE=<primary>_plus_<fallback>` 跑两份日报即可。

用法
----
    REPORT_DATE=20260924 python scripts/merge_seat_rows_fallback.py \
        --primary fiona --fallback akshare \
        --symbols AP,CF,CJ,FG,MA,OI,PK,PX,RM,SA,SF,SH,SM,SR,TA,UR
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from fetch_fiona_seat_rankings import (  # noqa: E402
    POSITION_CSV_COLUMNS,
    SEAT_FLOW_BROKERS,
    VARIETY_NAMES,
    load_nominal_value_per_lot,
)

RUN_DATE = os.environ.get("REPORT_DATE", "").strip()
DATA_DIR = ROOT / "data"

# akshare 的郑商所合约写作 3 位（AP701），Fiona 写作 4 位（AP2701）。
# 与 build_research_dashboard.normalize_contract 同一规则，此处只补世纪位以对齐书写习惯。
THREE_DIGIT_CONTRACT = re.compile(r"^([A-Za-z]+)(\d{3})$")


def canonical_contract(contract: str) -> str:
    match = THREE_DIGIT_CONTRACT.fullmatch(contract.strip())
    return f"{match.group(1).upper()}2{match.group(2)}" if match else contract.strip().upper()


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--primary", required=True, help="现役源名，如 fiona")
    parser.add_argument("--fallback", required=True, help="回退源名，如 akshare")
    parser.add_argument("--symbols", required=True, help="逗号分隔：要用回退源补的品种")
    args = parser.parse_args()

    if not RUN_DATE:
        print("[error] 需指定 REPORT_DATE=YYYYMMDD")
        sys.exit(2)

    wanted = {s.strip().upper() for s in args.symbols.split(",") if s.strip()}
    primary_path = DATA_DIR / f"{args.primary}_main_position_rows_{RUN_DATE}.csv"
    fallback_path = DATA_DIR / f"{args.fallback}_main_position_rows_{RUN_DATE}.csv"
    for path in (primary_path, fallback_path):
        if not path.is_file():
            print(f"[error] 缺少输入 {path}")
            sys.exit(2)

    primary_rows = read_rows(primary_path)
    fallback_rows = read_rows(fallback_path)
    primary_symbols = {r["symbol"].strip().upper() for r in primary_rows}
    fallback_symbols = {r["symbol"].strip().upper() for r in fallback_rows}

    overlap = wanted & primary_symbols
    absent = wanted - fallback_symbols
    if overlap:
        # 现役源已有该品种就不该再从回退源取，否则同品种混两个来源
        print(f"[error] 这些品种现役源已有，不应从回退源补: {','.join(sorted(overlap))}")
        sys.exit(2)
    if absent:
        print(f"[error] 回退源也缺这些品种: {','.join(sorted(absent))}")
        sys.exit(2)

    taken = [r for r in fallback_rows if r["symbol"].strip().upper() in wanted]
    for row in taken:
        row["contract"] = canonical_contract(row.get("contract", ""))

    merged = primary_rows + taken
    out_path = DATA_DIR / f"{args.primary}_plus_{args.fallback}_main_position_rows_{RUN_DATE}.csv"
    with out_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=POSITION_CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(merged)

    # ---- seat_flow 金额聚合（口径与 fetch_fiona_seat_rankings.py 一致）----
    nominal = load_nominal_value_per_lot()
    slots: dict[tuple[str, str], tuple[float, float]] = {}
    for row in merged:
        symbol = row["symbol"].strip().upper()
        broker = row["broker"].strip()
        long_chg = float(row.get("long_chg") or 0)
        short_chg = float(row.get("short_chg") or 0)
        slots[(symbol, broker)] = (long_chg, short_chg)

    brokers_out: dict[str, list[dict]] = {}
    for broker in SEAT_FLOW_BROKERS:
        rows_out = []
        for (symbol, name), (long_chg, short_chg) in slots.items():
            if name != broker:
                continue
            net_chg = long_chg - short_chg
            value_per_lot = nominal.get(symbol)
            if net_chg == 0 or not value_per_lot:
                continue
            rows_out.append({
                "variety": VARIETY_NAMES.get(symbol, symbol),
                "symbol": symbol,
                "netValueChange": round(net_chg * value_per_lot),
            })
        if rows_out:
            rows_out.sort(key=lambda r: r["netValueChange"], reverse=True)
            brokers_out[broker] = rows_out

    iso_date = f"{RUN_DATE[:4]}-{RUN_DATE[4:6]}-{RUN_DATE[6:]}"
    missing = [b for b in SEAT_FLOW_BROKERS if b not in brokers_out]
    payload = {
        "date": iso_date,
        "fetchedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": (
            f"双源合并：{args.primary}（主）+ {args.fallback}（补 "
            f"{len(wanted)} 个品种：{','.join(sorted(wanted))}）"
            "× 东方财富保证金表名义价值"
        ),
        "brokers": brokers_out,
    }
    if missing:
        payload["failures"] = [f"{b}: 未进入交易所前20排行" for b in missing]
    flow_path = DATA_DIR / f"seat_flow_amount_{RUN_DATE}.json"
    flow_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    covered = sorted({r["symbol"].strip().upper() for r in merged})
    print(f"主源 {args.primary}: {len(primary_rows)} 行 / {len(primary_symbols)} 品种")
    print(f"回退源补入: {len(taken)} 行 / {len(wanted)} 品种 → {','.join(sorted(wanted))}")
    print(f"out={out_path} | 持仓行 {len(merged)}（品种 {len(covered)}）")
    print(f"out={flow_path} | 席位 {len(brokers_out)}/8")
    print(f"[info] 覆盖品种: {','.join(covered)}")


if __name__ == "__main__":
    main()
