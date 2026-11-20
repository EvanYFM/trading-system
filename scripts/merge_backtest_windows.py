# -*- coding: utf-8 -*-
"""把全样本与近期窗口的回测合并成前端可读的 backtest.json。

为什么同时发布两个窗口
----------------------
2026-11-20 审计指出：页面用固定字符串「强多 +0.80%、强空 −0.70%」为每天的信号背书。
复算后确认这组数字不仅过时，而且与近期窗口结论相反：
    全样本（6/25–11/19）  强多 按方向 +0.48%，方向命中 53.4%
    近期（10/27–11/12）   强多 按方向 −6.79%，方向命中 11.6%
只发布一个数就会变成新的「固定背书」。两个窗口并列，读者才能看到结论随窗口翻转。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output" / "research_dashboard" / "data" / "backtest.json"
TMP = ROOT / "tmp" / "bt"
PYTHON = sys.executable

WINDOWS = {
    "full": {},
    "recent": {"FROM_DATE": "20261027", "TO_DATE": "20261112"},
}
KEYS = ("CTA 强多", "CTA 强空", "三方共振", "家人反向共振")


def run(name: str, env_extra: dict[str, str]) -> dict:
    TMP.mkdir(parents=True, exist_ok=True)
    target = TMP / f"{name}.json"
    env = {**os.environ, **env_extra, "EMIT_PATH": str(target), "HORIZON": "5"}
    subprocess.run([PYTHON, str(ROOT / "scripts" / "backtest_signals.py")],
                   env=env, check=True, capture_output=True)
    return json.loads(target.read_text(encoding="utf-8"))


def main() -> int:
    result: dict[str, object] = {"generatedFrom": "scripts/backtest_signals.py", "windows": {}}
    for name, extra in WINDOWS.items():
        report = run(name, extra)
        groups = report.get("groups") or {}
        result["windows"][name] = {
            "span": report.get("span"),
            "meta": report.get("meta"),
            "groups": {
                key: {
                    "n": groups[key]["n"],
                    "meanPct": groups[key]["mean_same_pct"],
                    "signalReturnPct": groups[key].get("signal_return_pct"),
                    "directionHit": groups[key].get("direction_hit"),
                    "excessPct": groups[key].get("excess_vs_base_pct"),
                }
                for key in KEYS if key in groups
            },
            "baselineMeanPct": (groups.get("基准（全样本）") or {}).get("mean_same_pct"),
        }
    result["caveat"] = "样本为站内快照期数，跨品种混合，未计成本与换月价差，不构成统计显著结论。"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"out={OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
