# -*- coding: utf-8 -*-
"""信号存档与结算：把每日研判的 cls 与后续指数收益对齐（2026-11-20 新增）。

背景（审计报告第三节 benchmark 建议）：
  要回答「总仓位或 reduce 是否有价值」，必须能把「信号发布时点」与「之后的可成交收益」
  对上，而且只能使用**当时发布**的判定——不能拿事后重算的标签去回测。

口径（严守，避免前视与夸大）：
  1. 信号取自快照 `calls.cards` 的 `cls`（结构卡优先），`published_at` = 快照 `generated_at`。
     这些是当时写进快照的内容，之后不再改写（重建会生成新的 revisions，旧版在 first/）。
  2. 结算基准 = 信号日 SPX 收盘；T+N = 之后第 N 份快照的 SPX 收盘。
     用「份」而不是日历日，天然跳过周末与休市。
  3. 信号在北京时间次日 07:00 发布，此时美东已收盘，最早可成交是同日开盘。
     用收盘结算属**保守口径**，T+1 里包含一段发布后不可得的隔夜跳空，
     因此 T+1 只作方向参考，T+5/T+20 才用于判断信号是否有区分力。
  4. 不含交易成本、不含仓位幅度，也不与「固定 β 组合」比较——
     那需要历史持仓与换手数据，本站没有。这里只回答「信号方向与后续市场收益是否一致」。
"""
from __future__ import annotations

import json
from pathlib import Path

SCHEMA = 1
WINDOWS = (1, 5, 20)
MIN_SAMPLE = 10   # 少于 10 条结算样本时只记录、不出统计结论


def _load_snapshots(snap_dir: Path) -> list[dict]:
    out = []
    for p in sorted(snap_dir.glob("2026*.json")):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        idx = (s.get("market") or {}).get("indices") or []
        spx = next((x.get("price") for x in idx if x.get("key") == "SPX"), None)
        out.append({
            "date": s.get("date"),
            "generated_at": s.get("generated_at"),
            "spx": spx,
            "calls": s.get("calls") or {},
            "regime": (((s.get("structure") or {}).get("regime")) or {}).get("label"),
            "shock": (((s.get("shock") or {}).get("verdict")) or {}).get("label"),
        })
    return out


def _aggregate(rows: list[dict], key: str) -> dict | None:
    vals = [r["settle"][key]["ret"] for r in rows if (r.get("settle") or {}).get(key)]
    if not vals:
        return None
    return {
        "n": len(vals),
        "avg": round(sum(vals) / len(vals), 2),
        "down_rate": round(sum(1 for v in vals if v < 0) / len(vals) * 100, 1),
        "min": min(vals),
        "max": max(vals),
    }


def build_signal_log(snap_dir: Path, out_path: Path) -> dict:
    snaps = _load_snapshots(snap_dir)
    records: list[dict] = []
    for i, s in enumerate(snaps):
        cards = (s["calls"] or {}).get("cards") or []
        if not cards:
            continue
        struct = next((c for c in cards if c.get("tag") == "结构"), cards[0])
        rec = {
            "date": s["date"],
            "published_at": s["generated_at"],
            "cls": struct.get("cls"),
            "cls_by_tag": {c.get("tag"): c.get("cls") for c in cards if c.get("tag")},
            "headline": struct.get("t"),
            "spx": s["spx"],
            "regime": s["regime"],
            "shock": s["shock"],
            "settle": {},
        }
        for n in WINDOWS:
            j = i + n
            if j < len(snaps) and s["spx"] and snaps[j]["spx"]:
                rec["settle"][f"t{n}"] = {
                    "date": snaps[j]["date"],
                    "spx": snaps[j]["spx"],
                    "ret": round((snaps[j]["spx"] / s["spx"] - 1) * 100, 2),
                }
        records.append(rec)

    groups: dict[str, list[dict]] = {}
    for r in records:
        if r.get("cls"):
            groups.setdefault(r["cls"], []).append(r)

    stats = {
        "by_cls": {k: {f"t{n}": _aggregate(v, f"t{n}") for n in WINDOWS} for k, v in groups.items()},
        "settled_records": sum(1 for r in records if r["settle"]),
        "total_records": len(records),
        "min_sample": MIN_SAMPLE,
        "note": ("收益为信号日收盘至之后第 N 份快照日的 SPX 涨跌。"
                 "T+1 含发布后不可得的隔夜跳空，只作方向参考；T+5/T+20 才用于判断区分力。"
                 "不含交易成本与仓位幅度，不等价于组合收益。"
                 f"结算样本少于 {MIN_SAMPLE} 条时只看记录、不下结论。"),
    }

    payload = {
        "schema": SCHEMA,
        "generated_for": snaps[-1]["date"] if snaps else None,
        "records": records,
        "stats": stats,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return payload
