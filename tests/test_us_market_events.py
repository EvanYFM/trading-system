# -*- coding: utf-8 -*-
"""宏观事件实际值与研判四行的回归护栏（2026-11-25，A1/A2）。

背景：
  A1 —— 事件窗口从「未来 7 天」扩到「过去 3 天 + 未来 7 天」，因为过去的日期
        Nasdaq 才返回 actual；这是「今天有没有新数据」唯一可核对的硬来源。
        consensus 覆盖率仅约 27%，故预期差只在同单位时给出，缺失不得当 0。
  A2 —— 研判加可选的四行（判断/新增/响应/验证点），缺失则前端不显示，不填空话。
"""
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402
import apply_us_market_calls as ac  # noqa: E402
import draft_us_market_macro_frame as dr  # noqa: E402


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
    """方案 A（2026-11-30）：判断与验证点由观澜带入，美股站只填 new_info + market_response。"""

    def test_absent_frame_is_allowed(self):
        errs, warns = ac.validate(_calls())
        self.assertEqual(errs, [])

    def test_complete_frame_passes(self):
        mf = {"new_info": "11-21 密歇根通胀预期 3.7%（预期 4.3%）",
              "market_response": "AI 链 −5.08pp、等权 +1.66pp，属结构性去 AI",
              "relevance": "低"}
        errs, warns = ac.validate(_calls(macro_frame=mf))
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])

    def test_missing_required_field_fails(self):
        mf = {"new_info": "无新数据"}          # 缺 market_response
        errs, _ = ac.validate(_calls(macro_frame=mf))
        self.assertTrue(any("market_response" in e for e in errs))

    def test_legacy_judgment_only_warns(self):
        # 旧四行残留不再报错，但要提示已改由观澜带入
        mf = {"new_info": "a", "market_response": "b",
              "judgment": "通胀降温", "next_check": "5 日内广度回到 55%"}
        errs, warns = ac.validate(_calls(macro_frame=mf))
        self.assertEqual(errs, [])
        self.assertTrue(any("judgment" in w for w in warns))
        self.assertTrue(any("next_check" in w for w in warns))

    def test_non_standard_relevance_only_warns(self):
        mf = {"new_info": "a", "market_response": "b", "relevance": "极高"}
        errs, warns = ac.validate(_calls(macro_frame=mf))
        self.assertEqual(errs, [])
        self.assertTrue(any("relevance" in w for w in warns))

    def test_frame_must_be_object(self):
        errs, _ = ac.validate(_calls(macro_frame="四行"))
        self.assertTrue(any("macro_frame" in e for e in errs))


class DraftToolTests(unittest.TestCase):
    """草稿工具：只自动填能推导的部分，判断一律留 TODO。"""

    def test_new_info_lists_actuals(self):
        s = {"events": {"items": [
            {"date": "2026-11-21", "label": "Michigan Consumer Sentiment",
             "actual": "51.5", "consensus": "51.0", "previous": "48.0"}]}}
        t = dr.build_new_info(s)
        self.assertIn("11-21", t)
        self.assertIn("51.5", t)
        self.assertIn("预期 51.0", t)
        self.assertIn("TODO", t)          # 素材不等于判断，必须仍标注待改写

    def test_new_info_without_actuals(self):
        t = dr.build_new_info({"events": {"items": []}})
        self.assertIn("TODO", t)
        self.assertIn("无已公布数据", t)

    def test_draft_inherits_cards_and_sig(self):
        d = dr.build_draft({"calls": {"cards": [_card()], "sig": {"t": "结论", "b": "说明"}}},
                           {"site": "观澜"})
        self.assertEqual(len(d["cards"]), 1)
        self.assertEqual(d["sig"]["t"], "结论")
        # 方案 A 之后草稿不再产出 judgment：判断由观澜带入
        self.assertNotIn("judgment", d["macro_frame"])
        self.assertIn("TODO", d["macro_frame"]["market_response"])
        self.assertEqual(d["macro_frame"]["snapshot_ref"]["site"], "观澜")

    def test_draft_requires_existing_calls(self):
        with self.assertRaises(ValueError):
            dr.build_draft({}, None)

    def test_load_macro_ref_reads_asof_and_confidence(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "latest.json"
            p.write_text(json.dumps({"asOf": "2026-11-24T15:06:43+08:00", "confidence": "中"},
                                    ensure_ascii=False), encoding="utf-8")
            ref = dr.load_macro_ref(p)
        self.assertEqual(ref["site"], "观澜")
        self.assertIn("2026-11-24", ref["as_of"])
        self.assertEqual(ref["confidence"], "中")

    def test_load_macro_ref_missing_file(self):
        self.assertIsNone(dr.load_macro_ref(pathlib.Path("nope/latest.json")))

    def test_apply_rejects_todo_placeholders(self):
        mf = {"new_info": "a", "market_response": "TODO 美股如何响应"}
        errs, _ = ac.validate(_calls(macro_frame=mf))
        self.assertTrue(any("TODO" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
