# -*- coding: utf-8 -*-
"""信号存档的回归护栏（2026-11-20，审计第三节 benchmark 建议）。

关键约束：
  1. 只能使用**当时发布**的 cls（来自快照 calls），不能用事后重算的判定；
  2. 结算按「之后第 N 份快照」取 SPX 收盘，天然跳过周末；
  3. 缺后续快照时不产出半截结算值。
"""
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_us_market_signal_log import build_signal_log  # noqa: E402


def snap(date: str, spx: float, cls: str | None = None, tag: str = "结构") -> dict:
    s = {
        "date": date,
        "generated_at": f"{date[:4]}-{date[4:6]}-{date[6:]}T07:00:00+08:00",
        "market": {"indices": [{"key": "SPX", "name": "标普500", "price": spx}]},
        "structure": {"regime": {"label": "分化回落"}},
        "shock": {"verdict": {"label": "无明确冲击签名"}},
    }
    if cls:
        s["calls"] = {"cards": [{"tag": tag, "cls": cls, "t": "标题", "b": "正文" * 30, "e": "条件"}]}
    return s


class SignalLogTests(unittest.TestCase):
    def build(self, snaps: list[dict]) -> dict:
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            for s in snaps:
                (d / f"{s['date']}.json").write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
            return build_signal_log(d, d / "signal-log.json")

    def test_records_only_for_snapshots_with_calls(self):
        log = self.build([
            snap("20261110", 7000.0),                    # 无研判
            snap("20261111", 7100.0, "reduce"),
            snap("20261112", 7200.0, "watch"),
        ])
        self.assertEqual(log["stats"]["total_records"], 2)
        self.assertEqual([r["date"] for r in log["records"]], ["20261111", "20261112"])

    def test_settlement_uses_next_snapshot_close(self):
        log = self.build([
            snap("20261111", 7000.0, "reduce"),
            snap("20261112", 6930.0, "reduce"),
            snap("20261113", 7140.0, "watch"),
            snap("20261114", 7000.0, "watch"),
            snap("20261115", 6860.0, "watch"),
            snap("20261116", 7000.0, "watch"),
        ])
        r = log["records"][0]
        self.assertAlmostEqual(r["settle"]["t1"]["ret"], -1.0, places=2)   # 7000 → 6930
        self.assertAlmostEqual(r["settle"]["t5"]["ret"], 0.0, places=2)    # 7000 → 7000

    def test_no_partial_settlement_at_tail(self):
        log = self.build([
            snap("20261111", 7000.0, "reduce"),
            snap("20261112", 6930.0, "reduce"),
        ])
        last = log["records"][-1]
        self.assertEqual(last["settle"], {})

    def test_stats_grouped_by_published_cls(self):
        log = self.build([
            snap("20261111", 7000.0, "reduce"),
            snap("20261112", 6930.0, "watch"),   # 1111 的 T+1 = −1.0%
            snap("20261113", 7140.0, "watch"),   # 1112 的 T+1 = +3.03%
        ])
        red = log["stats"]["by_cls"]["reduce"]["t1"]
        self.assertEqual(red["n"], 1)
        self.assertAlmostEqual(red["avg"], -1.0, places=2)
        self.assertEqual(red["down_rate"], 100.0)
        watch = log["stats"]["by_cls"]["watch"]["t1"]
        self.assertEqual(watch["n"], 1)
        self.assertAlmostEqual(watch["avg"], 3.03, places=1)
        self.assertEqual(watch["down_rate"], 0.0)

    def test_cls_comes_from_snapshot_not_recomputed(self):
        # 把同一批快照的 cls 从 watch 改成 reduce，统计必须跟着变——
        # 证明脚本读的是已发布内容，而不是重新判断
        log = self.build([snap("20261111", 7000.0, "watch"), snap("20261112", 6930.0, "watch")])
        self.assertIn("watch", log["stats"]["by_cls"])
        self.assertNotIn("reduce", log["stats"]["by_cls"])
        log2 = self.build([snap("20261111", 7000.0, "reduce"), snap("20261112", 6930.0, "reduce")])
        self.assertIn("reduce", log2["stats"]["by_cls"])
        self.assertNotIn("watch", log2["stats"]["by_cls"])

    def test_note_warns_about_short_sample_and_costs(self):
        log = self.build([snap("20261111", 7000.0, "reduce"), snap("20261112", 6900.0, "reduce")])
        note = log["stats"]["note"]
        self.assertIn("交易成本", note)
        self.assertIn("T+1", note)

    def test_empty_dir_is_safe(self):
        log = self.build([])
        self.assertEqual(log["records"], [])
        self.assertEqual(log["stats"]["total_records"], 0)


if __name__ == "__main__":
    unittest.main()
