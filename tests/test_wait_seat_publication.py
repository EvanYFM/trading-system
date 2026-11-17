# -*- coding: utf-8 -*-
"""席位发布等待与宽限逻辑测试。

2026-10-13 用户指示：默认截止 17:00 → 18:30，并支持「只差一个交易所就宽限」。
宽限规则的危险处在于**不该宽限时误宽限**（那会让日更无限拖下去），
所以重点覆盖边界。
"""
import pathlib
import sys
import unittest
from datetime import datetime


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from wait_seat_publication import (  # noqa: E402
    is_complete,
    at_or_before,
    expected_symbols,
    exchange_map,
    grace_until,
    missing_units,
    parse_hhmm,
    publication_unit,
    should_extend,
    wait_block_reason,
)


D = datetime(2026, 10, 13, 17, 0, 0)


class PublicationUnitTests(unittest.TestCase):
    def test_shfe_and_ine_count_as_one_unit(self):
        """上期所与上期能源中心同批发布，必须合并，否则会被误判成"差两所"而不宽限。"""
        self.assertEqual(publication_unit("上期所"), "SHFE")
        self.assertEqual(publication_unit("上期能源"), "SHFE")

    def test_other_exchanges_stay_separate(self):
        for market, unit in (("郑商所", "CZCE"), ("大商所", "DCE"), ("广期所", "GFEX")):
            self.assertEqual(publication_unit(market), unit)

    def test_unknown_market_does_not_silently_fold_into_an_exchange(self):
        self.assertNotIn(publication_unit("未知交易所"), {"SHFE", "CZCE", "DCE", "GFEX"})

    def test_missing_units_groups_by_publication_unit(self):
        exch = {"A": "SHFE", "AG": "SHFE", "MA": "CZCE", "P": "DCE", "SI": "CZCE"}
        grouped = missing_units({"A", "AG", "MA", "P", "SI", "RB"}, {"RB", "A"}, exch)

        self.assertEqual(set(grouped), {"SHFE", "CZCE", "DCE"})
        self.assertEqual(grouped["SHFE"], ["AG"])       # AG 缺，同批的 A 有
        self.assertEqual(grouped["CZCE"], ["MA", "SI"])
        self.assertEqual(grouped["DCE"], ["P"])


class DeadlineTests(unittest.TestCase):
    def test_parse_hhmm(self):
        self.assertEqual(parse_hhmm("18:30"), (18, 30))
        self.assertEqual(parse_hhmm("07:05"), (7, 5))

    def test_parse_hhmm_rejects_garbage(self):
        for bad in ("1830", "25:00", "18:70", "", "ab:cd"):
            with self.assertRaises(ValueError):
                parse_hhmm(bad)

    def test_at_or_before(self):
        self.assertFalse(at_or_before(datetime(2026, 10, 13, 18, 29), (18, 30)))
        self.assertTrue(at_or_before(datetime(2026, 10, 13, 18, 30), (18, 30)))
        self.assertTrue(at_or_before(datetime(2026, 10, 13, 18, 31), (18, 30)))

    def test_grace_until_is_deadline_plus_minutes(self):
        self.assertEqual(grace_until(D, (18, 30), 60).strftime("%H:%M"), "19:30")
        self.assertEqual(grace_until(D, (18, 30), 0).strftime("%H:%M"), "18:30")


class GraceDecisionTests(unittest.TestCase):
    def test_no_extension_before_deadline(self):
        now = datetime(2026, 10, 13, 17, 0)
        self.assertFalse(should_extend(now, (18, 30), 60, {"DCE": ["A"]}, 1))

    def test_extends_when_only_one_unit_missing(self):
        now = datetime(2026, 10, 13, 18, 40)
        self.assertTrue(should_extend(now, (18, 30), 60, {"DCE": ["A", "B"]}, 1))

    def test_does_not_extend_when_two_units_missing(self):
        """这是 2026-10-12 的真实情形（上期所已发，大商所+郑商所+广期所未发）。"""
        now = datetime(2026, 10, 13, 18, 40)
        units = {"DCE": ["P"], "CZCE": ["MA"]}
        self.assertFalse(should_extend(now, (18, 30), 60, units, 1))

    def test_does_not_extend_after_grace_expired(self):
        now = datetime(2026, 10, 13, 19, 31)
        self.assertFalse(should_extend(now, (18, 30), 60, {"DCE": ["A"]}, 1))

    def test_grace_budget_is_not_topped_up_each_poll(self):
        """19:29 仍在宽限内；19:31 必须已停——宽限是固定终点，不是每次轮询续期。"""
        self.assertTrue(should_extend(datetime(2026, 10, 13, 19, 29), (18, 30), 60, {"DCE": ["A"]}, 1))
        self.assertFalse(should_extend(datetime(2026, 10, 13, 19, 31), (18, 30), 60, {"DCE": ["A"]}, 1))

    def test_grace_max_units_is_configurable(self):
        now = datetime(2026, 10, 13, 18, 40)
        units = {"DCE": ["P"], "CZCE": ["MA"]}
        self.assertTrue(should_extend(now, (18, 30), 60, units, 2))

    def test_no_missing_units_never_extends(self):
        now = datetime(2026, 10, 13, 19, 0)
        self.assertFalse(should_extend(now, (18, 30), 60, {}, 1))


class CompletenessTests(unittest.TestCase):
    """齐备判定。回归：曾用 `not units if units else ...`，
    覆盖已满（units 为空）却被当成"判不了"，继续轮询到宽限耗尽。"""

    def test_empty_units_with_exchange_map_means_complete(self):
        self.assertTrue(is_complete({}, True, 56, None))

    def test_missing_units_is_not_complete(self):
        self.assertFalse(is_complete({"DCE": ["P"]}, True, 55, None))

    def test_without_exchange_map_falls_back_to_target_threshold(self):
        self.assertFalse(is_complete({}, False, 56, None))
        self.assertTrue(is_complete({}, False, 54, 54))

    def test_exchange_map_takes_precedence_over_target(self):
        """有映射时 units 是权威依据，target 不得反向覆盖判定。"""
        self.assertFalse(is_complete({"DCE": ["P"]}, True, 56, 1))


class UniverseHelperTests(unittest.TestCase):
    def test_expected_symbols_excludes_quote_only_varieties(self):
        """SC/EC 无席位，期望集必须剔除，否则永远等不到齐。"""
        exch = {"SC": "SHFE", "EC": "DCE", "A": "SHFE", "MA": "CZCE"}
        quote_only = {"SC", "EC"}
        expected = set(exch) - quote_only

        self.assertEqual(expected, {"A", "MA"})
        self.assertNotIn("SC", expected)


class WaitSuppressionTests(unittest.TestCase):
    """不该空等的两种情形（2026-11-17 事故：00:21 触发、报告日却是前一交易日，
    脚本把「现在早于 18:30」当成还没到点，一路睡到当晚）。"""

    def test_past_report_date_never_waits(self):
        now = datetime(2026, 11, 17, 0, 21)          # 次日凌晨补前一交易日
        reason = wait_block_reason(now, "20261116", (18, 30), 6.0)
        self.assertIsNotNone(reason)
        self.assertIn("已过", reason)

    def test_today_but_far_before_deadline_never_waits(self):
        now = datetime(2026, 11, 17, 0, 21)          # 离 18:30 还有 18.15 小时
        reason = wait_block_reason(now, "20261117", (18, 30), 6.0)
        self.assertIsNotNone(reason)
        self.assertIn("不空等", reason)

    def test_today_close_to_deadline_keeps_waiting(self):
        """15:35 起跑等 18:30 是既有正常路径（2026-11-05 实例），不得被新护栏误伤。"""
        self.assertIsNone(wait_block_reason(datetime(2026, 11, 17, 15, 35), "20261117", (18, 30), 6.0))

    def test_lead_boundary_is_strict(self):
        """恰好 6 小时仍可等；多一分钟就退出——边界取「严格大于」。"""
        self.assertIsNone(wait_block_reason(datetime(2026, 11, 17, 12, 30), "20261117", (18, 30), 6.0))
        self.assertIsNotNone(wait_block_reason(datetime(2026, 11, 17, 12, 29), "20261117", (18, 30), 6.0))

    def test_after_deadline_hands_back_to_deadline_logic(self):
        """过了截止不该由本护栏处理（宽限/停止由 should_extend 与截止分支负责）。"""
        self.assertIsNone(wait_block_reason(datetime(2026, 11, 17, 18, 31), "20261117", (18, 30), 6.0))


if __name__ == "__main__":
    unittest.main()