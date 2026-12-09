# -*- coding: utf-8 -*-
"""AI 融资链的四阶段判定（2026-12-09）。

口径来自《AI信贷：当六个钱包枯竭之后》的资金链四阶段：
  ① 自有资金 → ② 发债/银行 → ③ 常规渠道用尽 → ④ 非标/私募信贷/表外
本站只对 ③ 和 ④ 做二元标注，且判据写死可复核，不预测。

为什么 ③ 用「且」、④ 用「或」：
  ③ 是系统性信号，短端变贵与信用走阔必须同时出现，单独一个只说明局部；
  ④ 本来就是局部现象（新云/SPV/私募信贷），任一成立即算。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402


class AiFundingStageTests(unittest.TestCase):
    def test_current_state_c_false_d_true(self):
        # 2026-12-07 实测：CP -2bp、HY 20日 +29bp、CCC-BB 1147bp、CRWV 60日 -45.9%
        st = us.ai_funding_stage(-2.0, 29.0, 1147.0, -45.93)
        self.assertEqual(st, {"c": False, "d": True})

    def test_stage_c_needs_both_conditions(self):
        # 只有 CP 贵、信用没走阔 → 不算 ③
        self.assertFalse(us.ai_funding_stage(20.0, 5.0, 900.0, -5.0)["c"])
        # 只有信用走阔、CP 没贵 → 也不算 ③
        self.assertFalse(us.ai_funding_stage(-2.0, 60.0, 900.0, -5.0)["c"])
        # 两者同时 → ③
        self.assertTrue(us.ai_funding_stage(15.0, 30.0, 900.0, -5.0)["c"])

    def test_stage_c_threshold_is_strict(self):
        self.assertFalse(us.ai_funding_stage(10.0, 25.0, 900.0, -5.0)["c"])
        self.assertTrue(us.ai_funding_stage(10.1, 25.1, 900.0, -5.0)["c"])

    def test_stage_d_is_either_or(self):
        # 只有 CCC-BB 极端
        self.assertTrue(us.ai_funding_stage(-2.0, 0.0, 1200.0, 0.0)["d"])
        # 只有 CRWV 腰斩
        self.assertTrue(us.ai_funding_stage(-2.0, 0.0, 800.0, -35.0)["d"])
        # 两个都不极端
        self.assertFalse(us.ai_funding_stage(-2.0, 0.0, 800.0, -10.0)["d"])

    def test_stage_d_threshold_is_strict(self):
        self.assertFalse(us.ai_funding_stage(-2.0, 0.0, 1100.0, -30.0)["d"])

    def test_missing_values_never_trigger(self):
        st = us.ai_funding_stage(None, None, None, None)
        self.assertEqual(st, {"c": False, "d": False})

    def test_partial_missing_still_evaluates_other_branch(self):
        # CP 缺值不该影响 ④ 的判断
        st = us.ai_funding_stage(None, None, 1200.0, None)
        self.assertEqual(st, {"c": False, "d": True})


class EtfRatioConfigTests(unittest.TestCase):
    def test_lqd_ief_configured(self):
        keys = [k for _, _, k, *_ in us.ETF_RATIOS]
        self.assertIn("lqd_ief", keys)

    def test_lqd_ief_is_credit_vs_duration_matched(self):
        row = next(r for r in us.ETF_RATIOS if r[2] == "lqd_ief")
        self.assertEqual((row[0], row[1]), ("LQD", "IEF"))


if __name__ == "__main__":
    unittest.main()
