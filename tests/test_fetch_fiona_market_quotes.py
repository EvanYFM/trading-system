import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from fetch_fiona_market_quotes import fetch_series, pick

CHINESE_COLUMNS = ["品种代码", "交易日期", "收盘价", "持仓量"]
ENGLISH_COLUMNS = ["underlying_symbol", "date", "close", "open_interest"]


def block(columns, rows):
    return {"columns": columns, "rows": rows, "total": len(rows), "returned": len(rows), "truncated": False}


class PickTests(unittest.TestCase):
    def test_returns_first_non_empty_candidate(self):
        self.assertEqual(pick({"a": None, "b": "RB"}, "a", "b"), "RB")
        self.assertEqual(pick({"a": 0, "b": "RB"}, "a", "b"), 0)
        self.assertEqual(pick({"a": "", "b": "RB"}, "a", "b"), "RB")

    def test_returns_none_when_no_candidate_matches(self):
        self.assertIsNone(pick({"其它": "x"}, "a", "b"))


class FetchSeriesSchemaTests(unittest.TestCase):
    """Fiona 主力日线接口的列名会在中英文之间切换，两套都必须能解析。

    2026-09-24 接口改用英文列名（underlying_symbol/date/close/open_interest），
    旧实现只认中文键 → 12 个批次全部解析为 0 行 → 58/58 品种区间涨幅与日增仓
    静默为空。此用例锁死该回归。
    """

    def _series(self, columns, rows):
        with mock.patch("fetch_fiona_market_quotes.mcp_call", return_value=block(columns, rows)):
            return fetch_series(["RB"], "20260901", "20260924")

    def test_parses_chinese_columns(self):
        closes, ois, day_rows = self._series(CHINESE_COLUMNS, [
            ["RB", "2026-09-23T00:00:00", 3113.0, 1607164.0],
            ["RB", "2026-09-24T00:00:00", 3118.0, 1615888.0],
        ])

        self.assertEqual(closes["RB"], [("20260923", 3113.0), ("20260924", 3118.0)])
        self.assertEqual(ois["RB"], [1607164.0, 1615888.0])
        self.assertEqual(set(day_rows), {("RB", "20260923"), ("RB", "20260924")})

    def test_parses_english_columns(self):
        closes, ois, day_rows = self._series(ENGLISH_COLUMNS, [
            ["RB", "2026-09-23T00:00:00", 3113.0, 1607164.0],
            ["RB", "2026-09-24T00:00:00", 3118.0, 1615888.0],
        ])

        self.assertEqual(closes["RB"], [("20260923", 3113.0), ("20260924", 3118.0)])
        self.assertEqual(ois["RB"], [1607164.0, 1615888.0])
        self.assertEqual(day_rows[("RB", "20260924")]["close"], 3118.0)

    def test_sorts_rows_by_day_regardless_of_response_order(self):
        closes, _, _ = self._series(ENGLISH_COLUMNS, [
            ["RB", "2026-09-24T00:00:00", 3118.0, 1615888.0],
            ["RB", "2026-09-23T00:00:00", 3113.0, 1607164.0],
        ])

        self.assertEqual([day for day, _ in closes["RB"]], ["20260923", "20260924"])

    def test_unknown_schema_yields_empty_series(self):
        closes, ois, day_rows = self._series(["unexpected", "shape"], [["RB", "2026-09-24"]])

        self.assertEqual(closes, {})
        self.assertEqual(ois, {})
        self.assertEqual(day_rows, {})


if __name__ == "__main__":
    unittest.main()
