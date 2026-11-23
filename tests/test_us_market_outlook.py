# -*- coding: utf-8 -*-
"""净流动性前瞻外推的回归护栏（2026-11-23）。

设计约束：只做机械外推，不给单点预测。用最近 4 周与 13 周的平均周变化各推一条，
区间由两条路径包住——财政收支有季节性，单条线性外推会给出假精确。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402


def series(vals: list[float]) -> list[list]:
    return [[f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}", v] for i, v in enumerate(vals)]


class OutlookTests(unittest.TestCase):
    def test_steady_rise_gives_narrow_range(self):
        # 每周 +10，14 个点 → 4 周与 13 周速度相同，区间退化为单点
        o = us.build_liquidity_outlook(series([100 + 10 * i for i in range(14)]))
        p4 = next(p for p in o["paths"] if p["weeks"] == 4)
        self.assertAlmostEqual(o["rate_per_week"]["w4"], 10.0, places=2)
        self.assertAlmostEqual(o["rate_per_week"]["w13"], 10.0, places=2)
        self.assertAlmostEqual(p4["low_bn"], p4["high_bn"], places=1)
        self.assertAlmostEqual(p4["low_bn"], 230 + 40, places=1)   # base 230 + 4*10

    def test_fast_and_slow_paths_bracket_the_range(self):
        # 前 10 周每周 +5（100→145），后 4 周每周 +20（145→225）
        vals = [100 + 5 * i for i in range(10)] + [165, 185, 205, 225]
        o = us.build_liquidity_outlook(series(vals))
        r = o["rate_per_week"]
        self.assertAlmostEqual(r["w4"], 20.0, places=2)
        self.assertAlmostEqual(r["w13"], 9.62, places=1)
        p4 = next(p for p in o["paths"] if p["weeks"] == 4)
        self.assertLess(p4["low_bn"], p4["high_bn"])              # 一快一慢必须成区间
        self.assertAlmostEqual(p4["high_bn"], 225 + 4 * 20, places=1)
        self.assertAlmostEqual(p4["low_bn"], 225 + 4 * r["w13"], places=1)
        p13 = next(p for p in o["paths"] if p["weeks"] == 13)
        self.assertAlmostEqual(p13["high_bn"], 225 + 13 * 20, places=1)

    def test_declining_trend_stays_below_base(self):
        o = us.build_liquidity_outlook(series([300 - 5 * i for i in range(14)]))
        p4 = next(p for p in o["paths"] if p["weeks"] == 4)
        self.assertLess(p4["high_bn"], o["base_bn"])

    def test_percentiles_are_monotone_with_level(self):
        o = us.build_liquidity_outlook(series([100 + 10 * i for i in range(14)]))
        p13 = next(p for p in o["paths"] if p["weeks"] == 13)
        self.assertGreaterEqual(p13["pctile_high"], p13["pctile_low"])

    def test_short_series_returns_empty(self):
        self.assertEqual(us.build_liquidity_outlook(series([100 + i for i in range(10)])), {})
        self.assertEqual(us.build_liquidity_outlook([]), {})

    def test_note_disclaims_forecast_and_fiscal_events(self):
        o = us.build_liquidity_outlook(series([100 + i for i in range(14)]))
        self.assertIn("不是预测", o["note"])
        self.assertIn("财政事件", o["note"])


if __name__ == "__main__":
    unittest.main()
