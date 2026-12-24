# -*- coding: utf-8 -*-
"""对已存在的当日快照增量挂载 pullback 段（不重建主行情、不覆盖 calls / first/）。

用途：新模块上线首日给最近一个已发布交易日补齐新字段，避免为补一段本地计算重跑 30 分钟的全量采集
（尤其是 Nasdaq 日历整段超时时）。
约定（沿用 2026-12-18 研判 v2 规则）：
  - 只改主快照 snapshots/<date>.json，不动 snapshots/first/ 冻结副本；
  - 在 revisions 追加 kind=patch 记录改动字段；
  - 不触碰 calls 与 signal-log.json、dashboard-meta.json（dates 不变）；
  - 所有外部序列在模块内部按 <= snapshot.date_display（美东交易日）截断，不写晚于该日的数据。

用法：
  python scripts/attach_us_pullback_desk.py --date 20261223 [--pc-max-fetch 120]
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from fetch_us_market_daily import (
    CN_TZ, DEPLOY_DATA, fetch_cboe_history, http_get, http_json, yahoo_daily,
)
from build_us_pullback_desk import NOTE_PREFIX, build_pullback_desk, fetch_cboe_pc_by_date


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, metavar="YYYYMMDD")
    ap.add_argument("--out-dir", default=str(DEPLOY_DATA))
    ap.add_argument("--pc-max-fetch", type=int, default=120)
    ap.add_argument("--pc-lookback-days", type=int, default=260)
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    snap_path = out_dir / "snapshots" / f"{args.date}.json"
    if not snap_path.exists():
        print(f"FATAL: 快照不存在 {snap_path}", flush=True)
        return 2
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    trade_date = snap.get("date_display") or datetime.strptime(args.date, "%Y%m%d").strftime("%Y-%m-%d")

    prev_n = len((((snap.get("pullback") or {}).get("put_call")) or {}).get("hist") or [])
    live_pc = None
    try:
        live_pc = fetch_cboe_pc_by_date(http_get, None)
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] CBOE 实时页获取失败：{e}", flush=True)

    pb_blk, pb_notes = build_pullback_desk(
        trade_date=trade_date,
        breadth=snap.get("breadth"),
        rates_block=snap.get("rates"),
        liquidity=snap.get("liquidity"),
        prev_pullback=(snap.get("pullback") or None),
        live_pc=live_pc,
        http_get=http_get, http_json=http_json, yahoo_daily=yahoo_daily,
        fetch_cboe_history=fetch_cboe_history, as_of=None,
        pc_max_fetch=args.pc_max_fetch, pc_lookback_days=args.pc_lookback_days,
    )
    # 先剔除本模块上一轮写入的 notes（幂等重跑），再并入本轮 notes；不碰采集脚本原有 notes
    notes = [n for n in (snap.get("notes") or [])
             if not n.startswith(NOTE_PREFIX) and not n.startswith("估值（蛋卷）")]
    for n in pb_notes:
        if n not in notes:
            notes.append(n)
    # 仅 attach 本地重跑时：若蛋卷本次瞬时失败但快照里已有 <= 交易日的估值段，保留旧读数（自带 date）且不记误导性降级 note
    prev_vj = (snap.get("pullback") or {}).get("valuation_dj")
    if pb_blk.get("valuation_dj") is None and prev_vj:
        pb_blk["valuation_dj"] = prev_vj
        notes = [n for n in notes if "估值（蛋卷）" not in n]
        snap["notes"] = notes

    snap["notes"] = notes
    snap["pullback"] = pb_blk

    liq_pc = (snap.get("liquidity") or {}).get("vol", {}).get("put_call")
    if isinstance(liq_pc, dict) and live_pc and live_pc.get("date"):
        # 保证 total/index/equity 与 source date 同属一页，不用旧值混新日期
        liq_pc.update({"total": live_pc.get("total"), "index": live_pc.get("index"),
                       "equity": live_pc.get("equity"), "date": live_pc["date"]})
        liq_pc["stale"] = bool(live_pc["date"] < trade_date)
        liq_pc["ma10"] = pb_blk["put_call"].get("ma10")
        liq_pc["ma10_as_of"] = pb_blk["put_call"].get("ma10_as_of")
        liq_pc["zone"] = pb_blk["put_call"].get("zone")

    patch_fields = ["pullback", "liquidity.vol.put_call"]
    revs = [r for r in (snap.get("revisions") or [])
            if not (r.get("kind") == "patch" and r.get("fields") == patch_fields)]
    revs.append({
        "at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "kind": "patch",
        "fields": patch_fields,
        "note": ("增量挂载回调观察与信号验证段（pullback）；Put/Call 补齐 selectedDate 源日期、stale 与 10 日均值字段；"
                 "不改 calls 与首次发布冻结副本（snapshots/first/）"),
    })
    snap["revisions"] = revs

    snap_path.write_text(json.dumps(snap, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    pc = pb_blk.get("put_call") or {}
    vj = (pb_blk.get("valuation_dj") or {}).get("sp500") or {}
    print(json.dumps({
        "ok": True, "date": args.date, "trade_date": trade_date,
        "valuation_dj_sp500_date": vj.get("date"), "pe": vj.get("pe"),
        "pc_ma10": pc.get("ma10"), "pc_n_days": pc.get("n_days"),
        "pc_source_date": pc.get("source_date"), "pc_stale": pc.get("stale"),
        "pc_ref_window_n": (pc.get("ref") or {}).get("window_n"),
        "prev_hist_n": prev_n, "written_hist_n": len(pc.get("hist") or []),
        "new_notes": pb_notes,
    }, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
