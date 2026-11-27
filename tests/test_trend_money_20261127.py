# -*- coding: utf-8 -*-
"""趋势资金（海通 / 东证 / 永安 三家共同方向）的回归测试。

2026-11-27 用户需求：三家单独汇成一个指标，看 3/5/10 日内是否在同一品种上同向加仓。

关键口径：
- 交易所只公布前 20 名会员，缺席 ≠ 零持仓 → 缺失必须排除，不能当 0 相加
- 共同方向 = 最新日三家都在榜 + 窗口内每家至少 W-1 天有数据 + 三家累计同号
"""
import pathlib
import sys
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_research_dashboard as build  # noqa: E402

DATES = ["20261120", "20261123", "20261124", "20261125", "20261126"]


def instrument(symbol):
    return {
        "symbol": symbol,
        "variety": symbol,
        "sector": "测试板块",
        "margin": {"perLot": 10.0},
    }


def seat_rows(mapping):
    """mapping: {(date, symbol): {broker: flow}} → load_position_rows 的返回形态。"""
    rows = []
    for (date, symbol), flows in mapping.items():
        for broker, flow in flows.items():
            rows.append({
                "symbol": symbol,
                "contract": f"{symbol}2701",
                "broker": f"{broker}期货",
                "flow_score": str(flow),
                "date": date,
            })
    return rows


class TrendMoneyTests(unittest.TestCase):
    def setUp(self):
        self.original_dates = build._seat_dates
        self.original_rows = build.load_position_rows

    def tearDown(self):
        build._seat_dates = self.original_dates
        build.load_position_rows = self.original_rows

    def _run(self, mapping, symbols=("CU",)):
        build._seat_dates = lambda report_date, count: DATES[-count:]
        build.load_position_rows = lambda date: seat_rows(
            {key: value for key, value in mapping.items() if key[0] == date}
        )
        return build.build_trend_money("20261126", [instrument(symbol) for symbol in symbols])

    def test_three_brokers_same_direction_counts(self):
        mapping = {}
        for date in DATES:
            mapping[(date, "CU")] = {"海通": 100, "东证": 200, "永安": 300}
        result = self._run(mapping)
        five = result["windows"]["5"]

        self.assertEqual([row["symbol"] for row in five["inflow"]], ["CU"])
        self.assertEqual(3000, five["inflow"][0]["total"])
        self.assertEqual({"海通": 500, "东证": 1000, "永安": 1500}, five["inflow"][0]["brokers"])

    def test_mixed_directions_go_to_partial(self):
        mapping = {}
        for date in DATES:
            mapping[(date, "CU")] = {"海通": 100, "东证": -200, "永安": 300}
        result = self._run(mapping)

        self.assertEqual([], result["windows"]["5"]["inflow"])
        self.assertEqual([], result["windows"]["5"]["outflow"])
        self.assertEqual(["CU"], [row["symbol"] for row in result["windows"]["5"]["partial"]])

    def test_missing_broker_on_latest_day_is_excluded(self):
        """最新日只有两家在榜，不能判为「共同」。"""
        mapping = {}
        for date in DATES[:-1]:
            mapping[(date, "CU")] = {"海通": 100, "东证": 200, "永安": 300}
        mapping[(DATES[-1], "CU")] = {"海通": 100, "东证": 200}
        result = self._run(mapping)

        self.assertEqual([], result["windows"]["5"]["inflow"])
        self.assertEqual([], result["windows"]["5"]["partial"])

    def test_absence_is_not_zero(self):
        """缺席日不能按 0 计入合计——否则「没数据」会被读成「没动作」。"""
        mapping = {}
        for date in DATES:
            mapping[(date, "CU")] = {"海通": 100, "东证": 200, "永安": 300}
        del mapping[(DATES[-2], "CU")]["永安"]          # 中间缺一天（仍满足 W-1）
        result = self._run(mapping)
        row = result["windows"]["5"]["inflow"][0]

        self.assertEqual(1200, row["brokers"]["永安"])   # 4 天 × 300，而不是 5 天含 0
        self.assertEqual(1, row["missing"]["永安"])

    def test_too_many_missing_days_is_partial(self):
        mapping = {}
        for date in DATES:
            mapping[(date, "CU")] = {"海通": 100, "东证": 200, "永安": 300}
        for date in DATES[-3:-1]:                        # 5 日窗口缺 2 天
            del mapping[(date, "CU")]["永安"]
        result = self._run(mapping)

        self.assertEqual([], result["windows"]["5"]["inflow"])
        self.assertEqual(["CU"], [row["symbol"] for row in result["windows"]["5"]["partial"]])

    def test_other_brokers_ignored(self):
        mapping = {}
        for date in DATES:
            mapping[(date, "CU")] = {"海通": 100, "东证": 200, "永安": 300, "中信": 99999}
        result = self._run(mapping)

        self.assertEqual(3000, result["windows"]["5"]["inflow"][0]["total"])

    def test_windows_use_last_n_days(self):
        mapping = {}
        for index, date in enumerate(DATES):
            mapping[(date, "CU")] = {"海通": 100 * (index + 1), "东证": 100, "永安": 100}
        result = self._run(mapping)

        # 最近 3 天：海通 300+400+500 = 1200，东证 300，永安 300 → 1800
        self.assertEqual(1800, result["windows"]["3"]["inflow"][0]["total"])
        # 最近 5 天：海通 100+200+300+400+500 = 1500，东证 500，永安 500 → 2500
        self.assertEqual(2500, result["windows"]["5"]["inflow"][0]["total"])

    def test_single_day_window_uses_only_latest(self):
        """1 日窗口只看当日：前面几天的大额同向不能带进来。"""
        mapping = {}
        for date in DATES[:-1]:
            mapping[(date, "CU")] = {"海通": 99999, "东证": 99999, "永安": 99999}
        mapping[(DATES[-1], "CU")] = {"海通": 10, "东证": 20, "永安": 30}
        result = self._run(mapping)

        self.assertEqual(60, result["windows"]["1"]["inflow"][0]["total"])
        # 5 日窗口把前 4 天的大额都算进来：4 × 99999 × 3 家 + 当日 60
        self.assertEqual(99999 * 3 * 4 + 60, result["windows"]["5"]["inflow"][0]["total"])

    def test_single_day_needs_no_history_quorum(self):
        """W=1 时「≥W−1 天有数据」应为 0，即只要当日三家在榜即可判定。"""
        mapping = {(DATES[-1], "CU"): {"海通": 10, "东证": 20, "永安": 30}}
        result = self._run(mapping)

        self.assertEqual(60, result["windows"]["1"]["inflow"][0]["total"])
        # 3 日窗口需要至少 2 天，只有 1 天数据 → 进 partial
        self.assertEqual([], result["windows"]["3"]["inflow"])

    def test_empty_input_is_safe(self):
        result = self._run({})

        self.assertEqual([], result["windows"]["5"]["inflow"])


if __name__ == "__main__":
    unittest.main()