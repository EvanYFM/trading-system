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

    def test_parts_are_summed_across_brokers_and_window(self):
        """四个分项独立累加，且恒等式 net = 加多 − 减多 − 加空 + 减空 成立。"""
        mapping = {}
        for date in DATES[-3:]:
            mapping[(date, "CU")] = {
                # net 必须与四要素自洽：200−50−20+70 = 200
                "海通": {"net": 200, "addLong": 200, "reduceLong": 50, "addShort": 20, "reduceShort": 70},
                "东证": {"net": 200, "addLong": 200, "reduceLong": 50, "addShort": 20, "reduceShort": 70},
                "永安": {"net": 200, "addLong": 200, "reduceLong": 50, "addShort": 20, "reduceShort": 70},
            }
        row = self._run(mapping)["windows"]["3"]["inflow"][0]
        parts = row["parts"]

        scale = 3 * 3                                    # 3 家 × 3 天
        self.assertEqual(200 * scale, parts["addLong"])
        self.assertEqual(50 * scale, parts["reduceLong"])
        self.assertEqual(20 * scale, parts["addShort"])
        self.assertEqual(70 * scale, parts["reduceShort"])
        self.assertEqual(200 * scale, row["total"])
        # 恒等式：net = 加多 − 减多 − 加空 + 减空
        self.assertEqual(row["total"],
                         parts["addLong"] - parts["reduceLong"] - parts["addShort"] + parts["reduceShort"])

    def test_driver_prefers_new_longs(self):
        mapping = {}
        for date in DATES[-3:]:
            mapping[(date, "CU")] = {
                broker: {"net": 1000, "addLong": 1000, "reduceLong": 0, "addShort": 0, "reduceShort": 10}
                for broker in ("海通", "东证", "永安")
            }
        row = self._run(mapping)["windows"]["3"]["inflow"][0]

        self.assertEqual("加多驱动", row["driver"])

    def test_driver_detects_short_covering(self):
        """净增主要来自空头回补时，不能读成新多进场。"""
        mapping = {}
        for date in DATES[-3:]:
            mapping[(date, "CU")] = {
                broker: {"net": 1000, "addLong": 20, "reduceLong": 0, "addShort": 0, "reduceShort": 980}
                for broker in ("海通", "东证", "永安")
            }
        row = self._run(mapping)["windows"]["3"]["inflow"][0]

        self.assertEqual("减空驱动", row["driver"])

    def test_driver_mixed_when_neither_dominates(self):
        mapping = {}
        for date in DATES[-3:]:
            mapping[(date, "CU")] = {
                broker: {"net": 1000, "addLong": 600, "reduceLong": 0, "addShort": 0, "reduceShort": 500}
                for broker in ("海通", "东证", "永安")
            }
        row = self._run(mapping)["windows"]["3"]["inflow"][0]

        self.assertEqual("混合", row["driver"])

    def test_empty_input_is_safe(self):
        result = self._run({})

        self.assertEqual([], result["windows"]["5"]["inflow"])

    # ---- 观察组（2026-12-14 用户定：高盛 / 国泰君安 / 中财 纳入观察） ----

    def test_watch_brokers_do_not_gate_common_direction(self):
        """只有核心三家在榜也应照常计为共同方向；观察组缺席不是剔除理由。"""
        mapping = {}
        for date in DATES:
            mapping[(date, "CU")] = {"海通": 100, "东证": 200, "永安": 300}
        row = self._run(mapping)["windows"]["5"]["inflow"][0]

        self.assertEqual(3000, row["total"])
        self.assertEqual({"高盛": None, "国泰君安": None, "中财": None}, row["watch"])
        self.assertEqual("观察组 0/3 在榜", row["watchAlign"])

    def test_watch_amount_never_enters_total(self):
        """观察组净额再大也不能进合计——它们是旁证，不是判据。"""
        mapping = {}
        for date in DATES:
            mapping[(date, "CU")] = {
                "海通": 100, "东证": 200, "永安": 300,
                "高盛": 99999, "国泰君安": 99999, "中财": 99999,
            }
        row = self._run(mapping)["windows"]["5"]["inflow"][0]

        self.assertEqual(3000, row["total"])
        self.assertEqual(99999 * 5, row["watch"]["高盛"])

    def test_watch_alignment_labels(self):
        base = {"海通": 100, "东证": 200, "永安": 300}          # 核心偏多：+3000

        def align(watch):
            mapping = {}
            for date in DATES:
                mapping[(date, "CU")] = {**base, **watch}
            return self._run(mapping)["windows"]["5"]["inflow"][0]["watchAlign"]

        self.assertEqual("观察组同向", align({"高盛": 10, "国泰君安": 20, "中财": 30}))
        self.assertEqual("观察组反向", align({"高盛": -10, "国泰君安": -20, "中财": -30}))
        self.assertEqual("观察组相左", align({"高盛": 10, "国泰君安": -20, "中财": 30}))

    def test_watch_partial_presence_is_not_guessed(self):
        """两家在榜不猜方向，只报 n/3；在榜那家的数值仍按实际天数累计。"""
        mapping = {}
        for date in DATES:
            mapping[(date, "CU")] = {"海通": 100, "东证": 200, "永安": 300,
                                     "高盛": 10, "国泰君安": 20}
        row = self._run(mapping)["windows"]["5"]["inflow"][0]

        self.assertEqual("观察组 2/3 在榜", row["watchAlign"])
        self.assertEqual(50, row["watch"]["高盛"])
        self.assertIsNone(row["watch"]["中财"])

    def test_watch_single_day_presence_summed_without_zero_fill(self):
        """窗口内只有 1 天在榜：只累加那 1 天，不按 5 天补 0。"""
        mapping = {(DATES[-1], "CU"): {"海通": 100, "东证": 200, "永安": 300,
                                       "高盛": 7, "国泰君安": 8, "中财": 9}}
        for date in DATES[:-1]:
            mapping[(date, "CU")] = {"海通": 100, "东证": 200, "永安": 300}
        row = self._run(mapping)["windows"]["5"]["inflow"][0]

        self.assertEqual(7, row["watch"]["高盛"])
        self.assertEqual("观察组同向", row["watchAlign"])

    def test_watch_coverage_reports_symbols_with_all_three(self):
        mapping = {}
        for date in DATES:
            mapping[(date, "CU")] = {"海通": 100, "东证": 200, "永安": 300,
                                     "高盛": 10, "国泰君安": 20, "中财": 30}
            mapping[(date, "AL")] = {"海通": 100, "东证": 100, "永安": 100,
                                     "高盛": 10, "国泰君安": 20}
        result = self._run(mapping, symbols=("CU", "AL"))

        self.assertEqual(1, result["watchCoverage"]["latestAllWatch"])
        self.assertEqual(["高盛", "国泰君安", "中财"], result["watchBrokers"])


if __name__ == "__main__":
    unittest.main()