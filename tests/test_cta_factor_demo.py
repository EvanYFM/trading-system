import unittest
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_cta_factor_demo import build_rows, option_factor


class OptionFactorTests(unittest.TestCase):
    def test_skew_percentile_sets_direction_without_penalizing_missing_rows(self):
        self.assertAlmostEqual(0.72, option_factor({"skew_percentile": "86", "implied_vol": "47.97", "realized_vol": "40.60", "skew": "2.89", "iv_percentile": "53"})[0])
        self.assertAlmostEqual(-0.96, option_factor({"skew_percentile": "2", "implied_vol": "40.49", "realized_vol": "34.25", "skew": "-0.65", "iv_percentile": "64"})[0])
        self.assertIsNone(option_factor(None)[0])

    def test_precious_metals_4d_requires_macro_relative_strength_and_silver_flow(self):
        """金银四维的相对强弱改用自动收益链（2026-11-23 审计移除截图口径）。

        构造 21 个交易日的日涨跌幅：沪金持平、沪银每日 +0.3855%（20 日约 +8%），
        使相对强弱稳定为 8.0 个百分点。旧版直接给 marketFlow.return20d 喂数，
        那条路径已不再参与计算。
        """
        # 沪金 20 日 +4%、沪银 20 日 +12%，相对强弱恰为 8 个百分点。
        # 沪金必须同时上涨，否则「黄金动量」与「DXY × 黄金」两项会判为冲突。
        gold_daily = (1.04 ** (1 / 20) - 1) * 100
        silver_daily = (1.12 ** (1 / 20) - 1) * 100

        def item(symbol, variety, close, change_pct, hands):
            return {
                "symbol": symbol,
                "variety": variety,
                "sector": "贵金属" if symbol in {"AU", "AG"} else "有色金属",
                "quote": {"close": close, "changePct": change_pct},
                "marketFlow": {},
                "margin": {"perLot": 1},
                "groups": {"domestic": {"netPosition": hands, "hands": hands}},
                "resonance": {},
                "fundamentals": {},
            }

        gold_close, silver_close = 100.0, 100.0
        snapshots = []
        for index in range(21):
            gold_close *= 1 + gold_daily / 100
            silver_close *= 1 + silver_daily / 100
            snapshots.append({"date": f"202608{index + 1:02d}", "instruments": [
                item("AU", "沪金", gold_close, gold_daily, 50),
                item("AG", "沪银", silver_close, silver_daily, 100),
                item("CU", "沪铜", 100.0, 0.5, 20),
            ], "stockIndices": []})

        option_rows = {
            symbol: {"skew_percentile": "70", "implied_vol": "30", "realized_vol": "25", "skew": "1", "iv_percentile": "50"}
            for symbol in ("AU", "AG")
        }
        macro = {
            "asOf": "2026-08-28T17:00:00+08:00",
            "indicators": [{"id": "tips10", "value": 2.30, "previous": 2.40, "dataDate": "2026-08-27"}],
            "markets": [{"id": "dxy", "pctChange": -0.2}],
            "growth": [{"id": "ismMfg", "displayValue": "55.0"}],
        }

        rows = build_rows(snapshots, {}, option_rows, macro)
        framework = next(row for row in rows if row["symbol"] == "AG")["metal4d"]
        self.assertAlmostEqual(8.0, framework["relative20d"], delta=0.2)
        self.assertTrue(framework["callSilver"])
        self.assertEqual("可考虑 Call 白银", framework["signal"])
        self.assertEqual(["确认"] * 4, [dimension["status"] for dimension in framework["dimensions"]])


if __name__ == "__main__":
    unittest.main()
