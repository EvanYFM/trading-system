# -*- coding: utf-8 -*-
"""历史分位函数的回归护栏（2026-11-23）。

背景：净流动性 5,825bn 这个绝对数无法跨年份读——美联储资产负债表扩张后，
同样的规模在不同年份含义完全不同。分位是唯一能跨周期比较的口径。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402


class PctileTests(unittest.TestCase):
    def test_middle_value(self):
        # [1,2,3] 中 2 的分位 = 2/3 = 66.7%
        self.assertAlmostEqual(us.pctile_rank([1, 2, 3], 2), 66.7, places=1)

    def test_min_and_max(self):
        self.assertEqual(us.pctile_rank([1, 2, 3], 0), 0.0)
        self.assertEqual(us.pctile_rank([1, 2, 3], 10), 100.0)

    def test_ties_count_as_at_or_below(self):
        self.assertEqual(us.pctile_rank([5, 5, 5], 5), 100.0)

    def test_missing_inputs_return_none(self):
        self.assertIsNone(us.pctile_rank([], 1))
        self.assertIsNone(us.pctile_rank([1, 2], None))

    def test_direction_is_higher_means_looser(self):
        # 净流动性越高越宽松：当前值 5825 落在历史中位 3749 之上，分位应 > 50
        hist = [1000, 2000, 3000, 3749, 4500, 5000, 6000, 7000]
        self.assertGreater(us.pctile_rank(hist, 5825), 50)
        self.assertLess(us.pctile_rank(hist, 1500), 50)


if __name__ == "__main__":
    unittest.main()
