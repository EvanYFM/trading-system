# -*- coding: utf-8 -*-
"""生成 macro_frame 草稿，把四行的填写成本压到「只写判断与验证点」（2026-11-25）。

自动做的三件事：
  1. `snapshot_ref` 从观澜 `latest.json` 带上站点 / 时间 / 置信度 / 链接
  2. `new_info` 从快照自身的已公布事件汇总成素材（过去 3 天的 actual）
  3. `cards` / `sig` 从目标日期的现有快照原样继承，不用手工重抄

不做的事：不生成判断。`judgment` / `market_response` / `next_check` 一律留 TODO，
因为这三句是研究结论，机器给不出来。`apply_us_market_calls.py` 的 validate
会拒绝含 TODO 的字段，未改写就 apply 会直接失败。

用法：
  python scripts/draft_us_market_macro_frame.py --date 20261124
  # 编辑 tmp/calls_20261124_draft.json，替换全部 TODO
  # 重命名为 tmp/calls_20261124.json 后：
  python scripts/apply_us_market_calls.py --file tmp/calls_20261124.json --date 20261124
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = REPO_ROOT.parent
DEPLOY_DATA = WORKSPACE / "futures-workstation-deploy2" / "us-market" / "data"
MACRO_LATEST = WORKSPACE / "macro-workstation-site" / "data" / "latest.json"
MACRO_URL = "https://evanyfm.github.io/macro-workstation-site/"
CN_TZ = timezone(timedelta(hours=8))


def build_new_info(snap: dict) -> str:
    """把「过去 3 天已公布」汇总成素材句。

    只做事实罗列，不做解读——解读属于判断，留给人工。
    """
    items = ((snap.get("events") or {}).get("items") or [])
    past = [e for e in items if e.get("actual")]
    if not past:
        return "TODO 过去 3 天窗口内无已公布数据；若确认无，改写为「无新数据：<原因>」"
    parts = []
    for e in past[:6]:
        s = f"{e['date'][5:]} {e.get('label', '')} {e['actual']}"
        if e.get("consensus"):
            s += f"（预期 {e['consensus']}"
            s += f"，前值 {e['previous']}）" if e.get("previous") else "）"
        elif e.get("previous"):
            s += f"（前值 {e['previous']}）"
        parts.append(s)
    return "TODO 改写为判断，素材：" + "；".join(parts)


def load_macro_ref(path: Path) -> dict | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    ref = {"site": "观澜", "url": MACRO_URL,
           "referenced_at": datetime.now(CN_TZ).isoformat(timespec="seconds")}
    if d.get("asOf"):
        ref["as_of"] = d["asOf"]
    if d.get("confidence"):
        ref["confidence"] = d["confidence"]
    return ref


def build_draft(snap: dict, ref: dict | None) -> dict:
    calls = snap.get("calls") or {}
    if not calls.get("cards") or not calls.get("sig"):
        raise ValueError("目标快照缺少 calls.cards / calls.sig，无法继承；请先 apply 当日研判")
    return {
        "cards": calls["cards"],
        "sig": calls["sig"],
        "macro_frame": {
            # 2026-11-30（方案 A）：judgment / next_check 改由观澜判断卡自动带入，不再手填。
            # 美股站只负责「市场怎么响应」+「今天美股这边有什么新数据」。
            "new_info": build_new_info(snap),
            "market_response": "TODO 美股如何响应（先看研判区顶部的市场侧参考读数：等权−市值 / 广度 / 板块 / HY OAS）",
            "relevance": None,
            "snapshot_ref": ref,
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="YYYYMMDD，缺省为快照目录最新日期")
    ap.add_argument("--macro-latest", default=str(MACRO_LATEST))
    ap.add_argument("--out", default=None)
    ap.add_argument("--out-dir", default=str(DEPLOY_DATA))
    args = ap.parse_args()

    snap_dir = Path(args.out_dir) / "snapshots"
    if args.date:
        date = args.date
    else:
        cands = sorted(p.stem for p in snap_dir.glob("2026*.json"))
        if not cands:
            raise SystemExit(f"没有快照：{snap_dir}")
        date = cands[-1]

    path = snap_dir / f"{date}.json"
    if not path.exists():
        raise SystemExit(f"快照不存在：{path}")
    snap = json.loads(path.read_text(encoding="utf-8"))

    ref = load_macro_ref(Path(args.macro_latest))
    try:
        draft = build_draft(snap, ref)
    except ValueError as e:
        raise SystemExit(str(e))

    out = Path(args.out) if args.out else (Path("tmp") / f"calls_{date}_draft.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"已生成 {out}")
    if ref:
        print(f"  引用观澜：{ref.get('as_of', '—')} · 置信度 {ref.get('confidence', '—')}")
    else:
        print("  [warn] 未读到观澜 latest.json，snapshot_ref 置空")
    try:
        ml = json.loads(Path(args.macro_latest).read_text(encoding="utf-8"))
        print(f"  观澜冲突项：{ml.get('mainConflict') or '—'}")
        if ml.get("summary"):
            print(f"  观澜摘要：{str(ml['summary'])[:160]}")
    except Exception:  # noqa: BLE001
        pass
    print(f"  已公布素材：{build_new_info(snap)[:160]}")
    print("\n下一步：")
    print(f"  1. 编辑 {out}，替换 TODO（market_response）——判断与验证点已由观澜判断卡自动带入")
    print(f"  2. 重命名为 {out.with_name(out.name.replace('_draft', ''))}")
    print(f"  3. python scripts/apply_us_market_calls.py --file {out.with_name(out.name.replace('_draft', ''))} --date {date}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
