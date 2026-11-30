# -*- coding: utf-8 -*-
"""把「每日研判」合并进美股美债快照（校验后写入 calls 字段）。

用途：数据管线只产机器数据，研判由自动化 agent 在快照基础上撰写，
本脚本负责结构校验、数字复核与幂等写入，避免手改压缩 JSON 出错。

用法：
  python scripts/apply_us_market_calls.py --file tmp/calls_20261022.json [--date 20261022]

输入 JSON 结构：
{
  "cards": [
    {"tag": "结构", "cls": "watch", "h": "1D / 5D",
     "t": "标题", "b": "正文（含快照内数字）", "e": "触发/证伪条件",
     "target": "作用对象（cls 为 reduce/over 时必填）",
     "horizon": "1-5 交易日",
     "expire": "恢复中性/到期的条件"}
  ],
  "sig": {"t": "一句话结论", "b": "补充说明"}
}
cls ∈ {over, watch, reduce}（对应看多/观察/看空 三色标签）

2026-11-20 变更（审计 P0-2 / P1-3）：
  1. 新增 audit_numbers：把正文引用的当日锚点数字（put/call、SOFR、IORB、HY OAS、WTI）
     与快照字段比对，不一致写入 calls.audit.number_mismatches 并在 stdout 告警。
     背景：11-18 正文写 put/call 0.98（index 0.98 / equity 0.71），字段实为
     1.05 / 1.14 / 0.72；SOFR 取 11-17、IORB 取 11-19 却相减写成 2bp。
  2. cls 为 reduce/over 的卡片必须声明 target / horizon / expire，缺失不阻塞但记 warning。
     背景：结构卡与流动性卡同时给 reduce，依据分别是股票趋势与信用走阔，
     若不写明作用对象与有效期，会在同一组合上重复减仓。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DATA = REPO_ROOT.parent / "futures-workstation-deploy2" / "us-market" / "data"
ALLOWED_CLS = {"over", "watch", "reduce"}
ALLOWED_H = {"1D", "5D", "20D", "1D / 5D", "5D / 20D", "20-60D"}
SIZING_CLS = {"reduce", "over"}
SCHEMA_VERSION = "4"
CN_TZ = timezone(timedelta(hours=8))
# 2026-11-30 起（方案 A）：判断与验证点由观澜判断卡自动带入，不再手填。
# 美股站只负责「市场怎么响应」——复述宏观判断必然漂移，且会与观澜原话冲突。
MACRO_FRAME_KEYS = ("new_info", "market_response")
MACRO_FRAME_LEGACY = ("judgment", "next_check")
ALLOWED_RELEVANCE = {"高", "中", "低", "无关"}


def audit_numbers(cards: list[dict], snap: dict) -> list[dict]:
    """把正文里引用的当日锚点数字与快照字段比对。

    只检查「字段名 + 数字」相邻出现的写法（如「put/call 0.98」「HY OAS 3.43%」）。
    正文也会引用历史值（「较 11-17 的 3.43%」），因此本函数只产出告警、不阻塞写入；
    判定为不一致时，优先人工确认引用的是哪一天的口径。
    """
    liq = snap.get("liquidity") or {}
    pc = (liq.get("vol") or {}).get("put_call") or {}
    fnd = liq.get("funding") or {}
    cr = liq.get("credit") or {}
    oil = (snap.get("oil") or {}).get("price") or {}
    targets = [
        ("put/call", pc.get("total"), 0.02),
        ("put_call", pc.get("total"), 0.02),
        ("index", pc.get("index"), 0.02),
        ("equity", pc.get("equity"), 0.02),
        ("SOFR", (fnd.get("sofr") or {}).get("value"), 0.02),
        ("IORB", (fnd.get("iorb") or {}).get("value"), 0.02),
        ("HY OAS", cr.get("hy_oas"), 0.02),
        ("WTI", oil.get("wti"), 0.20),
    ]
    # 阈值语境：「HY OAS 升破 3.6%」里的 3.6 是门槛不是读数，不能算不一致
    THRESHOLD_HINTS = ("升破", "突破", "阈值", "超过", "站上", "跌破", "回落到", "下方", "上方")
    out = []
    for card in cards:
        text = f"{card.get('t', '')} {card.get('b', '')}"
        for label, val, tol in targets:
            if val is None:
                continue
            # 标签与数字之间只允许空白（避免把「IORB 自 10 月以来」当成读数 10）；
            # 数字后紧跟 bp 说明是差值写法（「SOFR−IORB 0bp」），不是水平值，跳过
            pat = re.escape(label) + r"\s*(-?\d+(?:\.\d+)?)(?!\s*bp)"
            for m in re.finditer(pat, text, re.I):
                ctx = text[max(0, m.start() - 14):m.start()]
                if any(h in ctx for h in THRESHOLD_HINTS):
                    continue
                if m.start() > 0 and text[m.start() - 1] in "−-－":
                    continue
                got = float(m.group(1).replace("−", "-"))
                if abs(got - float(val)) > tol:
                    out.append({"card": card.get("tag"), "field": label,
                                "in_text": got, "in_snapshot": val,
                                "delta": round(got - float(val), 4)})
    return out


def validate(calls: dict) -> tuple[list[str], list[str]]:
    errs: list[str] = []
    warns: list[str] = []
    cards = calls.get("cards")
    if not isinstance(cards, list) or not (3 <= len(cards) <= 4):
        errs.append("cards 必须是 3-4 条")
        return errs, warns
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
        if c.get("cls") in SIZING_CLS:
            for k in ("target", "horizon", "expire"):
                if not c.get(k):
                    warns.append(f"cards[{i}].{k} 缺失：cls={c.get('cls')} 必须说明作用对象/有效期/退出条件")
    sig = calls.get("sig")
    if not isinstance(sig, dict) or not sig.get("t") or not sig.get("b"):
        errs.append("sig.{t,b} 缺失")
    # 宏观四行（2026-11-25，A2）：可选。缺失则前端不显示，不填空话。
    mf = calls.get("macro_frame")
    if mf is not None:
        if not isinstance(mf, dict):
            errs.append("macro_frame 必须是对象")
        else:
            for k in MACRO_FRAME_KEYS:
                v = str(mf.get(k) or "").strip()
                if not v:
                    errs.append(f"macro_frame.{k} 缺失或为空")
                elif v.startswith("TODO"):
                    # 草稿工具用 TODO 占位，防止未改写就被写进线上快照
                    errs.append(f"macro_frame.{k} 仍是 TODO 占位，请先改写")
            for k in MACRO_FRAME_LEGACY:
                if str(mf.get(k) or "").strip():
                    warns.append(f"macro_frame.{k} 已改由观澜判断卡自动带入，本字段前端不再渲染（保留不报错）")
            rel = mf.get("relevance")
            if rel is not None and rel not in ALLOWED_RELEVANCE:
                warns.append(f"macro_frame.relevance={rel!r} 非标准取值 {sorted(ALLOWED_RELEVANCE)}")
            ref = mf.get("snapshot_ref")
            if ref is not None and not isinstance(ref, dict):
                warns.append("macro_frame.snapshot_ref 应为对象（site/as_of/url/confidence）")
    return errs, warns


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--date", default=None, help="YYYYMMDD，缺省为 meta 最新日期")
    ap.add_argument("--out-dir", default=str(DEPLOY_DATA))
    ap.add_argument("--strict-numbers", action="store_true",
                    help="数字复核不一致时退出码 4（默认仅告警并写入 audit）")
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
    errs, warns = validate(calls)
    if errs:
        print("FATAL: 研判格式不合规：", flush=True)
        for e in errs:
            print("  -", e, flush=True)
        return 3

    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    mism = audit_numbers(calls["cards"], snap)
    if mism:
        print("WARN: 正文数字与快照字段不一致（可能是引用历史值，需人工确认口径）：", flush=True)
        for m in mism:
            print(f"  - [{m['card']}] {m['field']}: 正文 {m['in_text']} vs 快照 {m['in_snapshot']}"
                  f"（差 {m['delta']:+}）", flush=True)
    else:
        print("OK: 正文关键数字与快照一致", flush=True)
    if warns:
        print("WARN: 仓位类卡片缺少作用范围声明：", flush=True)
        for w in warns:
            print("  -", w, flush=True)

    snap["calls"] = {
        "schema_version": SCHEMA_VERSION,
        "cards": calls["cards"],
        "sig": calls["sig"],
        "macro_frame": calls.get("macro_frame"),
        "audit": {
            "checked_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
            "number_mismatches": mism,
            "warnings": warns,
            "note": "number_mismatches 仅表示正文数字与快照字段不同，可能是引用历史日期，需人工确认",
        },
    }
    snap_path.write_text(json.dumps(snap, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # 信号存档必须在研判写入后重建（2026-11-21 修）：fetch 阶段 calls 仍是 rules-v1 占位，
    # 那时建存档会把规则版的 cls 记成「当时发布的判定」，与实际发布的研判不一致，
    # 直接污染 §4f.10 的 benchmark 样本（20261120 实测：存档记 watch，实际发布 reduce）。
    try:
        from build_us_market_signal_log import build_signal_log
        log = build_signal_log(out / "snapshots", out / "signal-log.json")
        stats = log.get("stats") or {}
        meta_path = out / "dashboard-meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["signalStats"] = stats
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        print(f"  信号存档：{stats.get('total_records')} 条（已结算 {stats.get('settled_records')} 条）", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] signal log: {e}", flush=True)

    print(json.dumps({"ok": True, "date": date_key, "cards": len(calls["cards"]),
                      "mismatches": len(mism), "warnings": len(warns)}, ensure_ascii=False))
    return 4 if (args.strict_numbers and mism) else 0


if __name__ == "__main__":
    sys.exit(main())
