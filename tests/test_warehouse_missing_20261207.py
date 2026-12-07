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


if __name__ == "__main__":
    unittest.main()
