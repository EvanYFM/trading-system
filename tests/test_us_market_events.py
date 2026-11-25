# -*- coding: utf-8 -*-
"""宏观事件实际值与研判四行的回归护栏（2026-11-25，A1/A2）。

背景：
  A1 —— 事件窗口从「未来 7 天」扩到「过去 3 天 + 未来 7 天」，因为过去的日期
        Nasdaq 才返回 actual；这是「今天有没有新数据」唯一可核对的硬来源。
        consensus 覆盖率仅约 27%，故预期差只在同单位时给出，缺失不得当 0。
  A2 —— 研判加可选的四行（判断/新增/响应/验证点），缺失则前端不显示，不填空话。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402
import apply_us_market_calls as ac  # noqa: E402


class ParseEconValueTests(unittest.TestCase):
    def test_billions(self):
        v, u = us._parse_econ_value("4.089B")
        self.assertAlmostEqual(v, 4.089e9, delta=1)
        self.assertEqual(u, "B")

    def test_percent(self):
        v, u = us._parse_econ_value("0.80%")
        self.assertAlmostEqual(v, 0.8, places=4)
        self.assertEqual(u, "%")

    def test_plain_with_separator(self):
        self.assertEqual(us._parse_econ_value("1,253"), (1253.0, ""))

    def test_blank_and_placeholder(self):
        for s in ("", "  ", "--", "N/A", None):
            self.assertEqual(us._parse_econ_value(s), (None, ""))

    def test_garbage(self):
        self.assertEqual(us._parse_econ_value("abc"), (None, ""))


class SurpriseTests(unittest.TestCase):
    def test_same_unit_computes_difference(self):
        val, unit = us._econ_surprise("4.089B", "4.0B")
        self.assertAlmostEqual(val, 8.9e7, delta=1)
        self.assertEqual(unit, "B")

    def test_unit_mismatch_refuses_to_convert(self):
        # 单位不同宁可不给，也不做量级换算
        self.assertEqual(us._econ_surprise("4.089B", "16.6M"), (None, None))

    def test_missing_consensus(self):
        self.assertEqual(us._econ_surprise("4.089B", None), (None, None))
        self.assertEqual(us._econ_surprise(None, "1.0B"), (None, None))

    def test_percent_difference(self):
        val, unit = us._econ_surprise("0.80%", "0.50%")
        self.assertAlmostEqual(val, 0.3, places=6)
        self.assertEqual(unit, "%")


def _card():
    return {"tag": "结构", "cls": "watch", "t": "标题",
            "b": "正文" * 20, "e": "触发条件", "h": "1D / 5D"}


def _calls(**extra):
    d = {"cards": [_card(), _card(), _card()], "sig": {"t": "结论", "b": "说明"}}
    d.update(extra)
    return d


class MacroFrameValidationTests(unittest.TestCase):
    def test_absent_frame_is_allowed(self):
        errs, warns = ac.validate(_calls())
        self.assertEqual(errs, [])

    def test_complete_frame_passes(self):
        mf = {"judgment": "通胀降温、增长尚稳", "new_info": "无新数据",
              "market_response": "七巨头领涨、广度未改善",
              "relevance": "低", "next_check": "5 日内广度回到 55%"}
        errs, warns = ac.validate(_calls(macro_frame=mf))
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])

    def test_missing_required_field_fails(self):
        mf = {"judgment": "判断", "new_info": "无", "market_response": "响应"}  # 缺 next_check
        errs, _ = ac.validate(_calls(macro_frame=mf))
        self.assertTrue(any("next_check" in e for e in errs))

    def test_non_standard_relevance_only_warns(self):
        mf = {"judgment": "a", "new_info": "b", "market_response": "c", "next_check": "d",
              "relevance": "极高"}
        errs, warns = ac.validate(_calls(macro_frame=mf))
        self.assertEqual(errs, [])
        self.assertTrue(any("relevance" in w for w in warns))

    def test_frame_must_be_object(self):
        errs, _ = ac.validate(_calls(macro_frame="四行"))
        self.assertTrue(any("macro_frame" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
