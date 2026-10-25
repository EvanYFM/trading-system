# -*- coding: utf-8 -*-
"""把「每日研判」合并进美股美债快照（校验后写入 calls 字段）。

用途：数据管线只产机器数据，研判由自动化 agent 在快照基础上撰写，
本脚本负责结构校验与幂等写入，避免手改压缩 JSON 出错。

用法：
  python scripts/apply_us_market_calls.py --file tmp/calls_20261022.json [--date 20261022]

输入 JSON 结构：
{
  "cards": [
    {"tag": "结构", "cls": "watch", "t": "标题", "b": "正文（含快照内数字）", "e": "触发/证伪条件"},
    ... 共 3-4 条
  ],
  "sig": {"t": "一句话结论", "b": "补充说明"}
}
cls ∈ {over, watch, reduce}（对应看多/观察/看空 三色标签）
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DATA = REPO_ROOT.parent / "futures-workstation-deploy2" / "us-market" / "data"
ALLOWED_CLS = {"over", "watch", "reduce"}
ALLOWED_H = {"1D", "5D", "20D", "1D / 5D", "5D / 20D", "20-60D"}


def validate(calls: dict) -> list[str]:
    errs = []
    cards = calls.get("cards")
    if not isinstance(cards, list) or not (3 <= len(cards) <= 4):
        errs.append("cards 必须是 3-4 条")
        return errs
    for i, c in enumerate(cards):
        for k in ("tag", "cls", "t", "b", "e"):
            if not c.get(k) or not str(c[k]).strip():
                errs.append(f"cards[{i}].{k} 缺失或为空")
        if c.get("cls") not in ALLOWED_CLS:
            errs.append(f"cards[{i}].cls={c.get('cls')!r} 非法，应为 {sorted(ALLOWED_CLS)}")
        if c.get("h") is not None and c.get("h") not in ALLOWED_H:
            errs.append(f"cards[{i}].h={c.get('h')!r} 非法，应为 {sorted(ALLOWED_H)} 或省略")
        if len(str(c.get("b", ""))) < 40:
            errs.append(f"cards[{i}].b 过短（<40 字），研判需给出数据依据")
    sig = calls.get("sig")
    if not isinstance(sig, dict) or not sig.get("t") or not sig.get("b"):
        errs.append("sig.{t,b} 缺失")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--date", default=None, help="YYYYMMDD，缺省为 meta 最新日期")
    ap.add_argument("--out-dir", default=str(DEPLOY_DATA))
    args = ap.parse_args()

    out = Path(args.out_dir)
    date_key = args.date
    if not date_key:
        meta = json.loads((out / "dashboard-meta.json").read_text(encoding="utf-8"))
        date_key = meta["dates"][0]
    snap_path = out / "snapshots" / f"{date_key}.json"
    if not snap_path.exists():
        print(f"FATAL: 快照不存在 {snap_path}", flush=True)
        return 2

    calls = json.loads(Path(args.file).read_text(encoding="utf-8"))
    errs = validate(calls)
    if errs:
        print("FATAL: 研判格式不合规：", flush=True)
        for e in errs:
            print("  -", e, flush=True)
        return 3

    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    snap["calls"] = {"cards": calls["cards"], "sig": calls["sig"]}
    snap_path.write_text(json.dumps(snap, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(json.dumps({"ok": True, "date": date_key, "cards": len(calls["cards"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
