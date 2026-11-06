# -*- coding: utf-8 -*-
"""大资金趋势变化（2026-11-06 用户需求）的回归测试。

口径要点：
- 只统计内资 + 外资，家人不计入大资金
- 持续性用同向占比（|ΣN| / Σ|日|），不是严格连续天数
  ——实测严格连续 5 日同号的品种为 0，会让板块永远空白
- 家人只判方向是否相反，不比较金额
"""
import pathlib
import sys
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_research_dashboard import build_big_money_trend  # noqa: E402


def snapshot(date, rows):
    """rows: {symbol: (domestic_amount, foreign_amount, family_net, big_net, sector)}"""
    instruments = []
    for symbol, (domestic, foreign, family_net, big_net, sector) in rows.items():
        instruments.append({
            "symbol": symbol,
            "variety": symbol,
            "sector": sector,
            "groups": {
                "domestic": {"amount": domestic, "netPosition": big_net},
                "foreign": {"amount": foreign, "netPosition": 0.0},
                "family": {"amount": 0.0, "netPosition": family_net},
            },
        })
    return {"date": date, "instruments": instruments}


def series(symbol, amounts, family_net=0.0, big_net=1e8, sector="有色金属"):
    return [
        snapshot(f"2026110{i + 1}", {symbol: (amount, 0.0, family_net, big_net, sector)})
        for i, amount in enumerate(amounts)
    ]


class BigMoneyTrendTests(unittest.TestCase):
    def test_consistent_inflow_is_selected(self):
        history = series("CU", [1e8, 1e8, 1e8, 1e8, 1e8])
        result = build_big_money_trend(history)

        self.assertEqual([row["symbol"] for row in result["inflow"]], ["CU"])
        self.assertAlmostEqual(result["inflow"][0]["net5"], 5.0, places=2)
        self.assertEqual(result["inflow"][0]["consistency5"], 1.0)

    def test_choppy_flow_is_rejected(self):
        """来回抵消的资金不是趋势。同向占比会趋近 0，应被阈值挡掉。"""
        history = series("CU", [3e8, -3e8, 3e8, -3e8, 0.05e8])
        result = build_big_money_trend(history)

        self.assertEqual(result["inflow"], [])
        self.assertEqual(result["outflow"], [])

    def test_strict_streak_is_not_required(self):
        """最后一日翻转但整体同向 —— 仍应入选（这是改用同向占比的原因）。"""
        history = series("CU", [1e8, 1e8, 1e8, 1e8, -0.2e8])
        result = build_big_money_trend(history)

        self.assertEqual([row["symbol"] for row in result["inflow"]], ["CU"])
        self.assertGreaterEqual(result["inflow"][0]["consistency5"], 0.6)

    def test_outflow_direction(self):
        history = series("AU", [-2e8, -2e8, -2e8, -2e8, -2e8])
        result = build_big_money_trend(history)

        self.assertEqual([row["symbol"] for row in result["outflow"]], ["AU"])
        self.assertLess(result["outflow"][0]["net5"], 0)

    def test_excludes_index_and_bond(self):
        for sector in ("股指", "国债"):
            history = series("IF", [1e8] * 5, sector=sector)
            result = build_big_money_trend(history)
            self.assertEqual(result["inflow"], [], f"{sector} 不应参与")

    def test_family_reverse_flag(self):
        """大资金净多、家人净空 → 反向；家人只判方向，不看金额。"""
        inflow = series("CU", [1e8] * 5, family_net=-1e6, big_net=5e8)
        self.assertEqual(build_big_money_trend(inflow)["inflow"][0]["family"], "反向")

        same_side = series("CU", [1e8] * 5, family_net=1e6, big_net=5e8)
        self.assertEqual(build_big_money_trend(same_side)["inflow"][0]["family"], "同向")

        flat = series("CU", [1e8] * 5, family_net=0.0, big_net=5e8)
        self.assertEqual(build_big_money_trend(flat)["inflow"][0]["family"], "无方向")

    def test_returns_at_most_five_each_side(self):
        rows_snapshots = []
        symbols = [f"S{i}" for i in range(8)]
        for i in range(5):
            day = {}
            for rank, symbol in enumerate(symbols):
                day[symbol] = ((rank + 1) * 1e8, 0.0, 0.0, 0.0, "有色金属")
            rows_snapshots.append(snapshot(f"2026110{i + 1}", day))
        result = build_big_money_trend(rows_snapshots)

        self.assertEqual(len(result["inflow"]), 5)
        self.assertEqual([row["net5"] for row in result["inflow"]], sorted([row["net5"] for row in result["inflow"]], reverse=True))

    def test_windows_report_none_when_history_short(self):
        history = series("CU", [1e8] * 5)
        row = build_big_money_trend(history)["inflow"][0]

        self.assertIsNotNone(row["net5"])
        self.assertIsNone(row["net10"])
        self.assertIsNone(row["net20"])

    def test_empty_history(self):
        self.assertEqual(build_big_money_trend([])["inflow"], [])


if __name__ == "__main__":
    unittest.main()