# -*- coding: utf-8 -*-
"""结构判别（regime）与广度口径的回归护栏（2026-11-02 修正）。

背景：2026-10-30 快照把当日判为「结构性去AI」，但
  - 等权 RSP 实际下跌 0.79%（该标签的 desc 写的是「等权上涨 / 多数个股在涨」）
  - 全成分股口径 228 涨 / 275 跌，仅 45.3% 上涨，与「多数个股在涨」相反
根因：`spread > 0.2` 单独触发该标签，把「等权相对抗跌」误当成「等权上涨」，
与 handoff §4b 规则 6 冲突。本测试锁住修正后的判定表。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402


class RegimeTests(unittest.TestCase):
    def judge(self, spx, rsp, spread, ai_vs_spx=None, sector_up=0, adv=None):
        return us.classify_regime(spx, rsp, spread, ai_vs_spx, sector_up, adv)["code"]

    def test_1030_actual_is_mixed_pullback_not_structural_deai(self):
        # 指数跌、等权也跌（−0.79），但 6/11 板块上涨 → 分化回落
        self.assertEqual(self.judge(-1.82, -0.79, 0.98, None, 6), "mixed-pullback")

    def test_1022_documented_case_is_structural_deai(self):
        # 文档 §5 实例：SPX −1.21、RSP +0.73、AI 链 −4.91、非 AI +0.97
        self.assertEqual(self.judge(-1.21, 0.73, 0.90, -3.70, 2), "structural-deai")

    def test_equal_weight_up_but_lagging_is_not_structural(self):
        self.assertEqual(self.judge(-1.0, 0.05, 0.10, 0.0, 2), "mixed-pullback")

    def test_broad_riskoff_needs_both_legs_down(self):
        self.assertEqual(self.judge(-2.0, -2.5, -0.30, -0.2, 1), "broad-riskoff")

    def test_risk_on_and_narrow_rally(self):
        self.assertEqual(self.judge(1.0, 1.5, 0.50, 0.0, 9), "broad-riskon")
        self.assertEqual(self.judge(1.0, 0.2, -0.50, 1.5, 3), "narrow-rally")

    def test_missing_rsp_does_not_claim_broad_riskoff(self):
        self.assertEqual(self.judge(-1.0, None, 0.30, 0.0, 2), "mixed-pullback")
        self.assertEqual(us.classify_regime(None, -1.0, 0.0, 0.0, 2)["code"], "unknown")

    def test_risk_on_requires_equal_weight_actually_up(self):
        # 2026-11-02 二次修正：broad-riskon 的 desc 是「指数与宽度同涨」，
        # 等权下跌时不得据此断言上涨扩散（旧实现只看 spread>0.2 会误判）
        self.assertEqual(self.judge(0.02, -0.05, 0.25, 0.0, 5), "narrow-rally")
        self.assertEqual(self.judge(0.30, 0.01, 0.21, 0.0, 6), "broad-riskon")

    # ── 2026-11-10 修正：上行分支以广度裁决，不再让 narrow-rally 当价差兜底 ──

    def test_1109_breadth_confirmed_is_broad_riskon(self):
        # 实盘：SPX +2.35 / RSP +2.27（spread −0.10 噪声区）、全成分股 423/502 上涨（84.3%）、11/11 板块上涨。
        # 旧实现判 narrow-rally，desc「少数权重股拉动」与事实相反。
        self.assertEqual(self.judge(2.35, 2.27, -0.10, 5.30 - 2.35, 11, 84.3), "broad-riskon")

    def test_1106_concentrated_rally_still_narrow(self):
        # 实盘：SPX +0.31 / RSP −0.38（spread −0.69）、上涨仅 36.5% → 仍须判抱团，不得被新规则翻掉
        self.assertEqual(self.judge(0.31, -0.38, -0.69, 3.39, 3, 36.5), "narrow-rally")

    def test_ambiguous_breadth_band_uses_spread(self):
        # 45–60% 模糊带：价差显著为正才算扩散
        self.assertEqual(self.judge(1.0, 0.6, 0.05, 0.0, 6, 50.0), "narrow-rally")
        self.assertEqual(self.judge(1.0, 0.9, 0.30, 0.0, 7, 50.0), "broad-riskon")

    def test_poor_breadth_but_equal_weight_leads_is_broad(self):
        # 广度差但等权显著领涨（spread>0.2 且 RSP 上涨）仍算扩散，不被广度一票否决
        self.assertEqual(self.judge(1.0, 0.6, 0.50, 0.0, 4, 36.0), "broad-riskon")

    def test_breadth_cannot_rescue_when_equal_weight_falls(self):
        # 广度 ≥60% 但等权下跌：desc「指数与宽度同涨」不成立 → 仍落抱团
        self.assertEqual(self.judge(1.0, -0.05, -0.30, 0.0, 8, 62.0), "narrow-rally")

    def test_missing_breadth_falls_back_to_spread_rule(self):
        # adv_ratio 缺失（无成分股数据/历史回放）：退回原价差规则，保持向后兼容
        self.assertEqual(self.judge(1.0, 1.5, 0.50, 0.0, 9, None), "broad-riskon")
        self.assertEqual(self.judge(1.0, 0.2, -0.50, 0.0, 3, None), "narrow-rally")


class RateTripletTests(unittest.TestCase):
    """利率三件套日期对齐（2026-11-10 修正）。

    FRED 的 T10YIE 比 DFII10/DGS10 早一日更新，各取末点会拼出跨日组合，
    使「实际 + 盈亏平衡 = 名义」不闭合（11-09 实见 2.63 + 2.22 = 4.85 ≠ 4.86）。
    """

    def test_aligns_to_common_date_when_be_is_ahead(self):
        be = [("2026-11-06", 2.23), ("2026-11-09", 2.22)]
        real = [("2026-11-05", 2.60), ("2026-11-06", 2.63)]
        nom = [("2026-11-05", 4.84), ("2026-11-06", 4.86)]
        common, trio = us.align_rate_triplet(be, real, nom)
        self.assertEqual(common, "2026-11-06")
        self.assertEqual(trio, {"be10": 2.23, "real10": 2.63, "nom10": 4.86})
        # 恒等式必须闭合（三位小数容差）
        self.assertAlmostEqual(trio["real10"] + trio["be10"], trio["nom10"], places=2)

    def test_no_overlap_falls_back_to_last_points(self):
        be = [("2026-11-09", 2.22)]
        real = [("2026-11-06", 2.63)]
        common, trio = us.align_rate_triplet(be, real, [("2026-11-06", 4.86)])
        self.assertIsNone(common)
        self.assertEqual(trio["be10"], 2.22)
        self.assertEqual(trio["real10"], 2.63)


class BreadthUniverseTests(unittest.TestCase):
    def test_default_universe_is_full_index(self):
        # 2026-11-02 起默认全成分股；sp100 仅作快速手工口径
        self.assertEqual(us.BREADTH_UNIVERSE, "sp500")

    def test_sp100_label_and_key(self):
        syms, label, key = us.pick_universe("sp100")
        self.assertEqual(key, "sp100")
        self.assertIn("S&P 100", label)
        self.assertGreater(len(syms), 90)

    def test_failed_sp500_fetch_degrades_label_not_silently(self):
        # 维基不可用时不得用 95 只冒充全成分股，标签/键必须同步降级
        original = us.fetch_sp500_symbols
        us.fetch_sp500_symbols = lambda: None
        try:
            syms, label, key = us.pick_universe("sp500")
        finally:
            us.fetch_sp500_symbols = original
        self.assertEqual(key, "sp100")
        self.assertIn("S&P 100", label)
        self.assertLess(len(syms), 120)


if __name__ == "__main__":
    unittest.main()
