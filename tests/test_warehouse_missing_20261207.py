# -*- coding: utf-8 -*-
"""FW-002：仓单缺失与真零的区分（2026-12-07 运维周报）。

背景：上游东方财富在「绝对量为空」时仍会给出非零 ADDCHANGE
（20261204 文件 1806 行里 34 行如此）。豆粕 2026-11-30 绝对量空、
变化量 −33,549，恰好等于把空值当 0 减出来的结果。
近 5 份源文件里显式 0 出现 0 次 —— 源端用空值表达，我们无法区分
「真零」与「未披露」，所以既不猜 0，也不丢信息。
"""
import pathlib
import sys
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_cta_factor_demo import carry_factor  # noqa: E402
from build_research_dashboard import normalize_warehouse_history  # noqa: E402


class WarehouseNormalizeTests(unittest.TestCase):
    def test_missing_level_nulls_change_and_keeps_source(self):
        indexed = {"M": [{"sourceDate": "2026-11-30", "warehouse_receipt": None, "change": -33549.0}]}
        row = normalize_warehouse_history(indexed)["M"][0]

        self.assertIsNone(row["change"])
        self.assertEqual(-33549.0, row["sourceChange"])
        self.assertTrue(row["levelMissing"])

    def test_true_zero_is_preserved(self):
        """显式 0 是真零，不能被当成缺失。"""
        indexed = {"M": [{"sourceDate": "2026-11-30", "warehouse_receipt": 0.0, "change": -1200.0}]}
        row = normalize_warehouse_history(indexed)["M"][0]

        self.assertEqual(0.0, row["warehouse_receipt"])
        self.assertEqual(-1200.0, row["change"])
        self.assertNotIn("levelMissing", row)

    def test_normal_rows_untouched(self):
        indexed = {"M": [{"sourceDate": "2026-12-01", "warehouse_receipt": 8700.0, "change": 8700.0}]}
        row = normalize_warehouse_history(indexed)["M"][0]

        self.assertEqual(8700.0, row["change"])
        self.assertNotIn("sourceChange", row)


class WarehouseWindowTests(unittest.TestCase):
    """carry_factor 的仓单部分要求窗口内每天都披露绝对量。"""

    def _rows(self, levels):
        return [
            {"sourceDate": f"2026-12-{index + 1:02d}", "warehouse_receipt": level,
             "change": None if level is None else 100.0}
            for index, level in enumerate(levels)
        ]

    def test_window_with_missing_is_skipped(self):
        fundamentals = {"warehouseReceipt": self._rows([1000, 1100, None, 1300, 1400, 1500])}
        value, evidence = carry_factor(fundamentals)
        text = "；".join(evidence)

        self.assertIn("缺披露", text)
        self.assertIn("仓单部分不计入", text)
        # 没有基差时，仓单被跳过 → 整体无因子
        self.assertIsNone(value)

    def test_complete_window_is_computed(self):
        fundamentals = {"warehouseReceipt": self._rows([1000, 1100, 1200, 1300, 1400, 1500])}
        value, evidence = carry_factor(fundamentals)
        text = "；".join(evidence)

        self.assertIsNotNone(value)
        self.assertIn("+500", text)          # 1500 − 1000
        self.assertNotIn("缺披露", text)

    def test_window_is_last_six_rows_not_filtered_six(self):
        """旧实现先过滤空值再取 6 条，等于跨过缺口做首尾相减。"""
        levels = [100, 200, 300, None, 500, 600, 700]
        fundamentals = {"warehouseReceipt": self._rows(levels)}
        _, evidence = carry_factor(fundamentals)

        self.assertIn("缺披露", "；".join(evidence))


class WarehouseChangeReasonTests(unittest.TestCase):
    """源端在「水平未变」时留空 ADDCHANGE，与「源端缺披露」外观相同。

    实测（近 30 份、4.2 万条）：change 为空 12,951 条**全部**水平与上一期相同，
    「水平变了却为空」0 条 —— 所以可以按相邻水平判定，不需要猜。
    """

    def _rows(self, entries):
        return {"M": [
            {"sourceDate": f"2026-12-{index + 1:02d}", "warehouse_receipt": level, "change": change}
            for index, (level, change) in enumerate(entries)
        ]}

    def _reasons(self, entries):
        rows = normalize_warehouse_history(self._rows(entries))["M"]
        return [row["changeReason"] for row in rows]

    def test_ok_when_change_present(self):
        self.assertEqual(["OK"], self._reasons([(1000, 100)]))

    def test_unchanged_when_level_repeats(self):
        """报告里的豆粕形态：水平不变、change 为空。"""
        self.assertEqual(["OK", "UNCHANGED", "UNCHANGED"],
                         self._reasons([(44715, 6750), (44715, None), (44715, None)]))

    def test_undisclosed_when_level_changes_without_change(self):
        self.assertEqual(["OK", "UNDISCLOSED"], self._reasons([(44715, 6750), (47715, None)]))

    def test_no_baseline_on_first_row(self):
        self.assertEqual(["NO_BASELINE"], self._reasons([(44715, None)]))

    def test_level_missing_breaks_baseline(self):
        """跨过缺口不与更早的水平比对：紧随缺口的首条应无基线。"""
        self.assertEqual(["OK", "LEVEL_MISSING", "NO_BASELINE"],
                         self._reasons([(44715, 6750), (None, -33549), (47715, None)]))

    def test_change_is_not_fabricated_as_zero(self):
        """UNCHANGED 只标注原因，不把 change 改成 0。"""
        rows = normalize_warehouse_history(self._rows([(44715, 6750), (44715, None)]))["M"]
        self.assertIsNone(rows[1]["change"])
        self.assertEqual("UNCHANGED", rows[1]["changeReason"])

    def test_carry_still_works_when_change_missing(self):
        """carry 只用绝对量，change 为空不影响仓单因子。"""
        fundamentals = {
            "warehouseReceipt": [
                {"sourceDate": f"2026-12-{index + 1:02d}", "warehouse_receipt": level,
                 "change": change, "changeReason": reason}
                for index, (level, change, reason) in enumerate([
                    (40000, 0, "OK"), (41000, 1000, "OK"), (42000, 1000, "OK"),
                    (43000, 1000, "OK"), (43000, None, "UNCHANGED"), (44000, 1000, "OK"),
                ])
            ]
        }
        value, evidence = carry_factor(fundamentals)

        self.assertIsNotNone(value)
        self.assertIn("+4,000", "；".join(evidence))
        self.assertNotIn("缺披露", "；".join(evidence))


if __name__ == "__main__":
    unittest.main()
