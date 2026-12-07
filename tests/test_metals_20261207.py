# -*- coding: utf-8 -*-
"""金属板块观察（①②③）的回归测试。

2026-12-07 用户需求：金银铜三品种状态卡、13 个金属横截面、金银比与铜金比。
明确不做成本曲线四象限——无授权成本数据（见 build_metals 的 note）。
"""
import pathlib
import sys
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_research_dashboard import (  # noqa: E402
    METAL_CORE,
    METAL_GROUPS,
    _metal_flags,
    _percentile,
    build_metals,
)


def instrument(symbol, close, basis=None, warehouse=None, variety=None):
    fundamentals = {"basis": [], "warehouseReceipt": []}
    if basis is not None:
        fundamentals["basis"] = [{"sourceDate": "2026-12-03", "basis_pct": basis}]
    if warehouse is not None:
        fundamentals["warehouseReceipt"] = [{"sourceDate": "2026-12-03", "warehouse_receipt": warehouse}]
    return {
        "symbol": symbol,
        "variety": variety or symbol,
        "sector": "有色金属",
        "quote": {"close": close, "changePct": 0.0},
        "fundamentals": fundamentals,
    }


def cta_row(symbol, ret20, seat, trend=0, score=0, signal="中性", recovery="回调中"):
    return {
        "symbol": symbol,
        "ret10": ret20 / 2,
        "return20d": ret20,
        "factors": {"trend": trend, "seat": seat},
        "score": score,
        "signal": signal,
        "recovery": recovery,
    }


class FlagTests(unittest.TestCase):
    def test_price_down_seat_long(self):
        self.assertEqual(["价格跌·席位多"], _metal_flags(-5.0, 80, 0))

    def test_price_up_seat_short(self):
        self.assertEqual(["价格涨·席位空"], _metal_flags(5.0, -80, 0))

    def test_basis_premium_with_falling_price(self):
        self.assertEqual(["现货升水·期货跌"], _metal_flags(-5.0, 0, 5.0))

    def test_aligned_has_no_flag(self):
        self.assertEqual([], _metal_flags(-5.0, -60, -2.0))

    def test_small_moves_do_not_flag(self):
        """阈值内的小幅不一致不点标签，避免每行都挂满。"""
        self.assertEqual([], _metal_flags(-1.0, 10, 0.5))

    def test_can_carry_two_flags(self):
        self.assertEqual(["价格跌·席位多", "现货升水·期货跌"], _metal_flags(-6.0, 90, 4.0))


class PercentileTests(unittest.TestCase):
    def test_current_is_median(self):
        self.assertEqual(60, _percentile([1, 2, 3, 4, 5], 3))

    def test_current_is_max(self):
        self.assertEqual(100, _percentile([1, 2, 3, 4, 5], 5))

    def test_empty_is_none(self):
        self.assertIsNone(_percentile([], 1))


class BuildMetalsTests(unittest.TestCase):
    def _history(self, gold, silver, copper):
        history = []
        for index in range(61):
            history.append({
                "date": f"2026{index:04d}",
                "instruments": [
                    instrument("AU", gold[index]),
                    instrument("AG", silver[index]),
                    instrument("CU", copper[index]),
                ],
            })
        return history

    def test_ratios_use_full_window(self):
        gold = [800.0] * 61
        silver = [10000.0 + index for index in range(61)]       # 银价逐日走高
        copper = [90000.0] * 61
        snapshot = {
            "date": "20261204",
            "instruments": [instrument("AU", 800.0), instrument("AG", 10060.0), instrument("CU", 90000.0)],
            "cta": [cta_row("AU", -9.8, 98), cta_row("AG", -11.5, 91), cta_row("CU", -12.9, -91)],
        }
        metals = build_metals(snapshot, self._history(gold, silver, copper))

        self.assertIn("goldSilver", metals["ratios"])
        self.assertEqual(61, metals["ratios"]["goldSilver"]["window"])
        # 银价单调上升 → 金银比单调下降 → 当前值处于最低分位
        self.assertEqual(2, metals["ratios"]["goldSilver"]["percentile"])
        self.assertLess(metals["ratios"]["goldSilver"]["change20"], 0)

    def test_core_contains_gold_silver_copper(self):
        snapshot = {
            "date": "20261204",
            "instruments": [instrument("AU", 800.0), instrument("AG", 10000.0), instrument("CU", 90000.0)],
            "cta": [cta_row(symbol, -5.0, 50) for symbol in ("AU", "AG", "CU")],
        }
        metals = build_metals(snapshot, [])

        self.assertEqual(list(METAL_CORE), [row["symbol"] for row in metals["core"]])

    def test_cross_keeps_groups_and_flags(self):
        symbols = [symbol for _, group in METAL_GROUPS for symbol in group]
        snapshot = {
            "date": "20261204",
            "instruments": [instrument(symbol, 100.0) for symbol in symbols],
            "cta": [cta_row(symbol, -5.0, 80) for symbol in symbols],
        }
        metals = build_metals(snapshot, [])

        self.assertEqual(len(symbols), len(metals["cross"]))
        self.assertTrue(all("价格跌·席位多" in row["flags"] for row in metals["cross"]))

    def test_missing_basis_is_none_not_zero(self):
        snapshot = {
            "date": "20261204",
            "instruments": [instrument("CU", 90000.0)],
            "cta": [cta_row("CU", -5.0, 0)],
        }
        row = build_metals(snapshot, [])["cross"][0]

        self.assertIsNone(row["basisPct"])
        self.assertEqual([], row["flags"])

    def test_short_history_skips_ratios(self):
        snapshot = {
            "date": "20261204",
            "instruments": [instrument("AU", 800.0), instrument("AG", 10000.0), instrument("CU", 90000.0)],
            "cta": [cta_row(symbol, -5.0, 0) for symbol in ("AU", "AG", "CU")],
        }
        metals = build_metals(snapshot, [])

        self.assertEqual({}, metals["ratios"])


if __name__ == "__main__":
    unittest.main()
