import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from fetch_fiona_market_quotes import (
    build_weighted_index,
    build_weighted_returns,
    fetch_all_contract_rows,
    fetch_series,
    pick,
)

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


class WeightedContractReturnTests(unittest.TestCase):
    """换月期区间涨幅替代：持仓量加权合约指数不得受跨月价差污染。"""

    @staticmethod
    def _row(contract, day, close, oi):
        return {"合约代码": contract, "交易日期": day, "收盘价": close, "持仓量": oi}

    def test_rollover_price_jump_does_not_create_return(self):
        """旧主力 100、新主力 200 接替，若合约各自横盘，加权指数收益应为 0。"""
        days = [f"202611{d:02d}" for d in range(1, 32)]
        rows = [self._row("A2701", d, 100.0, 1000.0) for d in days[:16]]
        rows += [self._row("A2705", d, 200.0, 500.0) for d in days[10:]]
        result = build_weighted_returns(rows, days[-1])
        self.assertIsNotNone(result)
        for key in ("return_10d", "return_20d", "return_30d", "monthly_return"):
            self.assertEqual(result[key], 0.0, key)

    def test_weighted_by_prior_day_open_interest(self):
        """前一日持仓 300:100，两个合约分别 +10% / −10% → 加权 +5%。"""
        rows = [
            self._row("A2701", "20261102", 100.0, 300.0),
            self._row("B2701", "20261102", 100.0, 100.0),
            self._row("A2701", "20261103", 110.0, 300.0),
            self._row("B2701", "20261103", 90.0, 100.0),
        ]
        series = build_weighted_index(rows)
        self.assertEqual([day for day, _ in series], ["20261102", "20261103"])
        self.assertAlmostEqual(series[-1][1], 105.0, places=6)

    def test_new_contract_without_prior_row_not_counted(self):
        """新上市合约当日无前一日行情，不参与当日加权，次日才纳入。"""
        rows = [
            self._row("A2701", "20261102", 100.0, 1000.0),
            self._row("A2701", "20261103", 100.0, 1000.0),
            self._row("B2705", "20261103", 999.0, 100000.0),
        ]
        series = build_weighted_index(rows)
        self.assertAlmostEqual(series[-1][1], 100.0, places=6)

    def test_missing_history_or_stale_report_day_returns_none(self):
        rows = [self._row("A2701", f"202611{d:02d}", 100.0, 1000.0) for d in range(1, 13)]
        result = build_weighted_returns(rows, "20261112")
        self.assertIsNotNone(result["return_10d"])
        self.assertIsNone(result["return_30d"])
        self.assertIsNone(build_weighted_returns(rows, "20261113"))
        self.assertIsNone(build_weighted_returns([], "20261112"))


class FetchAllContractRowsSplitTests(unittest.TestCase):
    """全合约按品种查询超行数上限（SC/BU）时应按日期对半拆分合并，而不是整品种失败。"""

    def test_splits_range_when_first_call_rejected(self):
        columns = ["合约代码", "交易日期", "收盘价", "持仓量"]
        calls = []

        def fake_mcp_call(tool, args):
            calls.append((args["start_date"], args["end_date"]))
            if len(calls) == 1:
                raise RuntimeError("get_futures_timeseries_quotes 缺少 structuredContent")
            day = args["start_date"]
            return block(columns, [[f"A2701", day, 100.0, 1000.0]])

        with mock.patch("fetch_fiona_market_quotes.mcp_call", side_effect=fake_mcp_call):
            rows, error = fetch_all_contract_rows("SC", "20261101", "20261110")

        self.assertIsNone(error)
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["交易日期"] for r in rows}, {"20261101", "20261106"})

    def test_non_capacity_error_not_split(self):
        calls = []

        def fake_mcp_call(tool, args):
            calls.append(args)
            raise RuntimeError("get_futures_timeseries_quotes 调用失败: timeout")

        with mock.patch("fetch_fiona_market_quotes.mcp_call", side_effect=fake_mcp_call):
            rows, error = fetch_all_contract_rows("SC", "20261101", "20261110")

        self.assertIsNone(rows)
        self.assertIn("timeout", error)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
