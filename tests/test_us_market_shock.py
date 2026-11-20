# -*- coding: utf-8 -*-
"""结构性去AI 判定的回归护栏（2026-11-20 重写，审计 P0-1）。

背景：旧实现把 4 项等权计分，其中两项是否定性**背景条件**
  - 非AI 链当日 ≥ −3%（未同步崩）
  - HY OAS < 3.6%（信用未确认）
它们与「抛压集中在 AI/权重」没有识别力：市场只要温和下跌、信用稳定就自动满足 2 项，
2/4 = 0.5 越过 0.4 阈值后被标为「多数确认」。实测 2026-11-06 至 11-19 连续 11 份快照
全部输出该标签，其中 11-09（广度 84.3%）、11-11（AI 链跑赢 4.00pp）是上涨日。

本测试锁住新规则：直接证据计分、背景只作约束、上涨日不参评、2 项不叫「多数确认」。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402


class StructuralTests(unittest.TestCase):
    def judge(self, spx, ai_rel, spread, non_ai, hy):
        return us.classify_structural(spx, ai_rel, spread, non_ai, hy)

    # ── 实盘实例：应当判「直接证据充分」 ──

    def test_1022_documented_case_is_sufficient(self):
        # SPX −1.21 / AI 链 −4.91（相对 −3.70）/ 等权 +0.73（价差 1.91）/ 非AI +0.97 / HY 3.27
        r = self.judge(-1.21, -3.70, 1.91, 0.97, 3.27)
        self.assertEqual(r["code"], "structural")
        self.assertEqual((r["direct"], r["context"]), (2, 2))

    def test_1105_liquidation_day_still_structural(self):
        # SPX −4.36 / AI 相对 −5.14 / 价差 1.52 / 非AI −2.33 / HY 3.32
        self.assertEqual(self.judge(-4.36, -5.14, 1.52, -2.33, 3.32)["code"], "structural")

    def test_1113_genuine_ai_underperformance_stays(self):
        # SPX −0.40 / AI 相对 −2.19 / 价差 0.56 —— 真的 AI 跑输，不应被新规则误杀
        self.assertEqual(self.judge(-0.40, -2.19, 0.56, 0.46, 3.20)["code"], "structural")

    # ── 实盘实例：修复前被误判，必须不再成立 ──

    def test_1118_no_direct_evidence_is_not_structural(self):
        # SPX −0.23 / AI 相对 +0.15 / 价差 0.16：两项直接证据都不成立，只剩背景条件
        r = self.judge(-0.23, 0.15, 0.16, -0.92, 3.43)
        self.assertEqual(r["code"], "na")
        self.assertEqual(r["direct"], 0)
        self.assertNotIn("结构性", r.get("label", ""))

    def test_1119_broad_riskoff_is_not_structural(self):
        # SPX −2.02 / AI 相对 −0.84 / 价差 0.20：AI 只跑输 0.84pp，不足以归因
        r = self.judge(-2.02, -0.84, 0.20, -1.58, 3.47)
        self.assertEqual(r["code"], "na")

    def test_up_day_never_structural(self):
        # 11-11 实盘：SPX 上涨、AI 链跑赢 4.00pp。旧实现仍输出「结构性去AI（多数确认）」
        r = self.judge(0.31, 4.00, -0.69, 0.5, 3.30)
        self.assertEqual(r["code"], "na")
        self.assertIn("非下跌日", r["reason"])
        self.assertEqual(self.judge(2.35, 3.00, 0.5, 1.0, 3.2)["code"], "na")

    # ── 边界：部分证据、背景全部恶化、缺数据 ──

    def test_single_direct_evidence_is_partial_not_confirmed(self):
        # AI 跑输但等权未抗跌：1/2 直接证据 → 部分证据，措辞不得含「多数确认」
        r = self.judge(-1.5, -2.50, 0.10, 0.20, 3.30)
        self.assertEqual(r["code"], "structural-partial")
        self.assertIn("部分证据", r["label"])
        self.assertNotIn("多数确认", r["label"])

    def test_ai_led_but_everything_crashing_is_not_structural(self):
        # AI 领跌、但非AI 也崩（−5%）、信用走阔到 4.1% → 应按全面避险/衰退处理
        r = self.judge(-3.0, -4.00, 0.80, -5.00, 4.10)
        self.assertEqual(r["code"], "na")
        self.assertEqual(r["context"], 0)

    def test_missing_inputs_do_not_claim_anything(self):
        self.assertEqual(self.judge(None, -3.0, 1.0, 0.0, 3.2)["code"], "na")
        self.assertEqual(self.judge(-1.0, None, None, 0.0, 3.2)["code"], "na")


class ScoreSemanticsTests(unittest.TestCase):
    """确保「多数确认」不会再被 2/4 触发。"""

    def test_two_of_four_cannot_be_majority(self):
        # 旧实现：2/4 = 0.5 ≥ 0.4 → ratio 最高 → 「多数确认」
        # 新语义：structural 满分是 2（直接证据），背景不计分；2/4 这种组合不可能出现
        r = us.classify_structural(-0.23, 0.15, 0.16, -0.92, 3.43)
        self.assertEqual(r["code"], "na")
        self.assertEqual(r["direct"] + r["context"], 2)   # 背景确实满足了 2 项
        self.assertEqual(r["direct"], 0)                  # 但直接证据为 0


if __name__ == "__main__":
    unittest.main()
