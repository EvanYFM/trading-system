# -*- coding: utf-8 -*-
"""趋势资金（六家前五汇总）的回归测试。

2026-11-27 用户需求：三家单独汇成一个指标，看是否在同一品种上同向加仓。
2026-12-14 用户改为：**六家**（海通 / 东证 / 永安 / 高盛 / 国泰君安 / 中财）
各自取每日净多前五与净空前五，汇总后按品种去重；不再要求六家同时同向。

关键口径：
- 交易所只公布前 20 名会员，缺席 ≠ 零持仓 → 缺失必须排除，不能当 0 相加
- 每家各取前 5（净多为正、净空为负，分别排名），六家合并后按品种去重
- 同一品种被某家列多、又被另一家列空时只出现一次：按六家合计归侧并标 conflict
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
    """mapping: {(date, symbol): {broker: flow | dict}} → load_position_rows 的返回形态。

    flow 给数字时只填 flow_score（净额）；给 dict 时可带四个分项。
    """
    rows = []
    for (date, symbol), flows in mapping.items():
        for broker, flow in flows.items():
            parts = flow if isinstance(flow, dict) else {"net": flow}
            rows.append({
                "symbol": symbol,
                "contract": f"{symbol}2701",
                "broker": f"{broker}期货",
                "flow_score": str(parts.get("net", 0)),
                "add_long": str(parts.get("addLong", 0)),
                "reduce_long": str(parts.get("reduceLong", 0)),
                "add_short": str(parts.get("addShort", 0)),
                "reduce_short": str(parts.get("reduceShort", 0)),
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

    def test_roster_is_six_brokers(self):
        self.assertEqual(
            ("海通", "东证", "永安", "高盛", "国泰君安", "中财"),
            build.TREND_MONEY_BROKERS,
        )
        self.assertEqual(5, build.TREND_MONEY_TOP_N)

    def test_union_dedup_across_brokers(self):
        """三家列同一品种 → 只出现一次，上榜家数 = 3，排在最前。"""
        mapping = {(DATES[-1], "CU"): {"海通": 100, "高盛": 80, "东证": 20},
                   (DATES[-1], "AL"): {"海通": 50},
                   (DATES[-1], "ZN"): {"中财": 30}}
        long = self._run(mapping, symbols=("CU", "AL", "ZN"))["windows"]["1"]["long"]

        self.assertEqual(["CU", "AL", "ZN"], [row["symbol"] for row in long])
        self.assertEqual([3, 1, 1], [row["count"] for row in long])
        self.assertEqual(["海通", "东证", "高盛"], long[0]["brokers"])
        self.assertEqual(200, long[0]["total"])

    def test_each_broker_capped_at_top_five(self):
        """单家 6 个净多品种时只取前 5（净额最大的五个）。"""
        mapping = {}
        for index in range(6):
            mapping[(DATES[-1], f"S{index}")] = {"海通": 10 * (index + 1)}
        long = self._run(mapping, symbols=tuple(f"S{i}" for i in range(6)))["windows"]["1"]["long"]

        self.assertEqual(["S5", "S4", "S3", "S2", "S1"], [row["symbol"] for row in long])

    def test_absence_is_not_zero(self):
        """窗口内缺席的天数不计入，也不补 0。"""
        mapping = {}
        for date in DATES[-4:]:
            mapping[(date, "CU")] = {"海通": 100}
        row = self._run(mapping)["windows"]["5"]["long"][0]

        self.assertEqual(400, row["total"])
        self.assertEqual(1, row["count"])

    def test_flat_net_not_ranked(self):
        """净额为 0 不是方向，不进任何一榜。"""
        mapping = {(DATES[-1], "CU"): {"海通": 0}}
        result = self._run(mapping)

        self.assertEqual([], result["windows"]["1"]["long"])
        self.assertEqual([], result["windows"]["1"]["short"])

    def test_conflict_listed_once_and_sided_by_total(self):
        """多空并存只出现一次：按六家合计归侧，反侧家数写在 counterpart。"""
        mapping = {(DATES[-1], "CU"): {"海通": 1000, "中财": -800}}
        group = self._run(mapping)["windows"]["1"]

        self.assertEqual([], group["short"])
        row = group["long"][0]
        self.assertEqual(200, row["total"])
        self.assertEqual(1, row["count"])
        self.assertEqual(["海通"], row["brokers"])
        self.assertEqual(["中财"], row["counterpart"])
        self.assertTrue(row["conflict"])

    def test_short_side_ranks_most_negative(self):
        mapping = {(DATES[-1], "CU"): {"海通": -100},
                   (DATES[-1], "AL"): {"海通": -900, "国泰君安": -50},
                   (DATES[-1], "ZN"): {"海通": -300}}
        short = self._run(mapping, symbols=("CU", "AL", "ZN"))["windows"]["1"]["short"]

        self.assertEqual(["AL", "ZN", "CU"], [row["symbol"] for row in short])
        self.assertEqual(-950, short[0]["total"])

    def test_sorted_by_hit_count_then_size(self):
        mapping = {(DATES[-1], "CU"): {"海通": 10, "东证": 10, "高盛": 10},
                   (DATES[-1], "AL"): {"海通": 900, "东证": 900}}
        long = self._run(mapping, symbols=("CU", "AL"))["windows"]["1"]["long"]

        self.assertEqual(["CU", "AL"], [row["symbol"] for row in long])
        self.assertEqual([3, 2], [row["count"] for row in long])

    def test_parts_identity_holds_after_aggregation(self):
        """四个分项按六家在榜天数累加，恒等式 net = 加多 − 减多 − 加空 + 减空 成立。"""
        mapping = {}
        for date in DATES[-3:]:
            mapping[(date, "CU")] = {
                # 200 − 50 − 20 + 70 = 200
                "海通": {"net": 200, "addLong": 200, "reduceLong": 50, "addShort": 20, "reduceShort": 70},
                "中财": {"net": 100, "addLong": 150, "reduceLong": 30, "addShort": 10, "reduceShort": -10},
            }
        row = self._run(mapping)["windows"]["3"]["long"][0]
        parts = row["parts"]

        self.assertEqual(300 * 3, row["total"])
        self.assertEqual(200 * 3 + 150 * 3, parts["addLong"])
        self.assertEqual(50 * 3 + 30 * 3, parts["reduceLong"])
        self.assertEqual(20 * 3 + 10 * 3, parts["addShort"])
        self.assertEqual(70 * 3 - 10 * 3, parts["reduceShort"])
        # 恒等式：net = 加多 − 减多 − 加空 + 减空
        self.assertEqual(row["total"],
                         parts["addLong"] - parts["reduceLong"] - parts["addShort"] + parts["reduceShort"])

    def test_driver_uses_aggregated_parts(self):
        mapping = {}
        for date in DATES[-3:]:
            mapping[(date, "CU")] = {
                broker: {"net": 1000, "addLong": 1000, "reduceLong": 0, "addShort": 0, "reduceShort": 10}
                for broker in build.TREND_MONEY_BROKERS
            }
        row = self._run(mapping)["windows"]["3"]["long"][0]

        self.assertEqual("加多驱动", row["driver"])
        self.assertEqual(6, row["count"])

    def test_driver_detects_short_covering(self):
        """净增主要来自空头回补时，不能读成新多进场。"""
        mapping = {}
        for date in DATES[-3:]:
            mapping[(date, "CU")] = {
                broker: {"net": 1000, "addLong": 20, "reduceLong": 0, "addShort": 0, "reduceShort": 980}
                for broker in build.TREND_MONEY_BROKERS
            }
        row = self._run(mapping)["windows"]["3"]["long"][0]

        self.assertEqual("减空驱动", row["driver"])

    def test_driver_mixed_when_neither_dominates(self):
        mapping = {}
        for date in DATES[-3:]:
            mapping[(date, "CU")] = {
                broker: {"net": 1000, "addLong": 600, "reduceLong": 0, "addShort": 0, "reduceShort": 500}
                for broker in build.TREND_MONEY_BROKERS
            }
        row = self._run(mapping)["windows"]["3"]["long"][0]

        self.assertEqual("混合", row["driver"])

    def test_windows_use_last_n_days(self):
        mapping = {}
        for index, date in enumerate(DATES):
            mapping[(date, "CU")] = {"海通": 100 * (index + 1)}
        result = self._run(mapping)

        # 最近 3 天：300+400+500；最近 5 天：100…500 合计 1500
        self.assertEqual(1200, result["windows"]["3"]["long"][0]["total"])
        self.assertEqual(1500, result["windows"]["5"]["long"][0]["total"])

    def test_single_day_window_uses_only_latest(self):
        """1 日窗口只看当日：前面几天的大额不能带进来。"""
        mapping = {}
        for date in DATES[:-1]:
            mapping[(date, "CU")] = {"海通": 99999}
        mapping[(DATES[-1], "CU")] = {"海通": 10}
        result = self._run(mapping)

        self.assertEqual(10, result["windows"]["1"]["long"][0]["total"])
        self.assertEqual(99999 * 4 + 10, result["windows"]["5"]["long"][0]["total"])

    def test_coverage_counts_symbols_with_rows(self):
        mapping = {(DATES[-1], "CU"): {"海通": 10},
                   (DATES[-1], "AL"): {"中财": 10}}
        result = self._run(mapping, symbols=("CU", "AL"))

        self.assertEqual(2, result["coverage"]["rankedSymbols"])
        self.assertEqual(2, result["coverage"]["universe"])

    def test_empty_input_is_safe(self):
        result = self._run({})

        self.assertEqual([], result["windows"]["5"]["long"])
        self.assertEqual([], result["windows"]["5"]["short"])


if __name__ == "__main__":
    unittest.main()
