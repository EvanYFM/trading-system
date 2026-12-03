#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回填已有快照的 rates_shadow 与修正后的信用分层（不重新采集行情）。

用途
----
2026-12-03 起采集脚本会产出 `rates_shadow`（FRED 口径利率影子序列）与修正后的
`liquidity.credit.tiers`（AA 改用真 AA 序列）。但已经发布的当日快照不该为了加字段
而整天重抓：Yahoo 侧的标的随机失败会让快照劣化，而这两个字段的数据源是 FRED，
与行情无关。故用本脚本只调 FRED 完成补齐。

纪律
----
* 只改 `rates_shadow` 与 `liquidity.credit.tiers`，其余字段原样保留（脚本会断言）。
* 不动 `snapshots/first/<date>.json`（首次发布版是冻结副本）。
* 追加一条 `revisions` 记录：谁在什么时候、改了什么、为什么，便于事后审计。
* 不重算 calls；研判由 apply_us_market_calls.py 负责。

用法
----
  python scripts/refresh_rates_shadow.py --date 20261202 --reason "首次接入影子序列"
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fetch_us_market_daily as F  # noqa: E402

WORKSPACE = Path(__file__).resolve().parents[2]
SNAP_DIR = WORKSPACE / "futures-workstation-deploy2" / "us-market" / "data" / "snapshots"

PROTECTED = ("market", "sectors", "ai_tech", "liquidity", "structure", "breadth",
             "valuation", "inflation", "events", "rates", "calls", "shock",
             "checklist", "oil", "etf_ratios")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="快照日期 YYYYMMDD")
    ap.add_argument("--reason", required=True, help="写进 revisions 的修订说明")
    ap.add_argument("--compare", default=None,
                    help="用该日快照的 rates.hist_10y（财政部口径）做两源差值对照")
    args = ap.parse_args()

    path = SNAP_DIR / f"{args.date}.json"
    if not path.exists():
        print(f"快照不存在：{path}")
        return 2
    snap = json.loads(path.read_text(encoding="utf-8"))
    before = {k: json.dumps(snap.get(k), sort_keys=True, ensure_ascii=False) for k in PROTECTED}

    shadow = F.build_rates_shadow(snap.get("rates"))
    if not shadow:
        print("影子序列获取失败，未做任何修改")
        return 1
    tiers = F.build_credit_tiers()

    # 按原键顺序重建，把 rates_shadow 放在 rates 之后（避免追加到文件末尾影响可读性）
    out = {}
    for k, v in snap.items():
        out[k] = v
        if k == "rates":
            out["rates_shadow"] = shadow
    if "rates_shadow" not in out:
        out["rates_shadow"] = shadow

    if tiers:
        out.setdefault("liquidity", {}).setdefault("credit", {})["tiers"] = tiers

    # 断言：受保护字段未被改动（liquidity 只允许 credit.tiers 变化）
    after = {k: json.dumps(out.get(k), sort_keys=True, ensure_ascii=False) for k in PROTECTED}
    changed = [k for k in PROTECTED if before[k] != after[k] and k != "liquidity"]
    if changed:
        print(f"拒绝写入：以下字段被意外修改 {changed}")
        return 3

    rev = list(out.get("revisions") or [])
    rev.append({
        "at": datetime.now(F.CN_TZ).isoformat(timespec="seconds"),
        "kind": "patch",
        "fields": ["rates_shadow"] + (["liquidity.credit.tiers"] if tiers else []),
        "note": args.reason,
    })
    out["revisions"] = rev

    path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"已回填 {args.date}：rates_shadow（{shadow['curve_date']}）+ "
          f"tiers={tiers['bbb_aa_bp'] if tiers else '—'}bp，revisions +1")

    if args.compare:
        cpath = SNAP_DIR / f"{args.compare}.json"
        if not cpath.exists():
            print(f"对照快照不存在：{cpath}")
            return 0
        c = json.loads(cpath.read_text(encoding="utf-8"))
        tre = {d: v for d, v in ((c.get("rates") or {}).get("hist_10y") or [])}
        shr = {d: v for d, v in shadow["hist_10y"]}
        ov = sorted(set(tre) & set(shr))
        diffs = [round((shr[d] - tre[d]) * 100, 1) for d in ov]
        if diffs:
            nz = sum(1 for x in diffs if x != 0)
            print(f"两源 10Y 对照（{args.compare} 的财政部 hist_10y）：重叠 {len(ov)} 期 "
                  f"{ov[0]}→{ov[-1]}，差值 中位 {sorted(diffs)[len(diffs)//2]}bp、"
                  f"min {min(diffs)}bp、max {max(diffs)}bp、非零 {nz}/{len(diffs)}")
        else:
            print("两源无重叠日期，无法对照")
    return 0


if __name__ == "__main__":
    sys.exit(main())
