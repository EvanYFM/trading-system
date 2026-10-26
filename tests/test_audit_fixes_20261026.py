# -*- coding: utf-8 -*-
"""2026-10-26 审计修复的回归测试。

对应审计报告第五、六节：
- 持仓变化率分母应为「前期持仓」，不是当前持仓（沪金 −138% vs −58%）
- 席位未覆盖的品种（SC/EC 等行情型）不得把缺失因子当 0 分参与打分，
  缺失应体现在 coverage 下降上
"""
import pathlib
import sys
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_research_dashboard import derive_oi_change_pct  # noqa: E402
from build_cta_factor_demo import build_rows  # noqa: E402


class OiChangePctTests(unittest.TestCase):
    def test_denominator_is_prior_open_interest(self):
        """审计案例：沪金 当前持仓 6968、变化 −9623。
        ÷当前 = −138.1%（错），÷前期 = −58.0%（对）。"""
        self.assertEqual(derive_oi_change_pct(6968, -9623), -58.0)

    def test_zero_change(self):
        self.assertEqual(derive_oi_change_pct(1000, 0), 0.0)

    def test_missing_inputs(self):
        self.assertIsNone(derive_oi_change_pct(None, -10))
        self.assertIsNone(derive_oi_change_pct(1000, None))

    def test_prior_zero_returns_none(self):
        """前期持仓为 0（新挂牌）时不产出变化率，不拿当前持仓兜底。"""
        self.assertIsNone(derive_oi_change_pct(500, 500))

    def test_falls_back_to_none_not_current(self):
        """反例守门：任何情况下都不能退化成 ÷当前持仓。"""
        self.assertNotEqual(derive_oi_change_pct(6968, -9623), -138.1)


def make_item(symbol, close, seat=True):
    item = {
        "symbol": symbol,
        "variety": symbol,
        "sector": "测试",
        "quote": {"close": close, "changePct": 0.5},
        "margin": {"perLot": 10000.0},
        "marketFlow": {"return10d": 1.0, "return20d": 2.0},
        "fundamentals": {},
        "resonance": {},
        "brokerRanking": {"netLong": [], "netShort": []},
    }
    if seat:
        item["brokerRanking"] = {
            "netLong": [{"broker": "A", "netPosition": 100, "netChange": 10}],
            "netShort": [{"broker": "B", "netPosition": 50, "netChange": -5}],
        }
    return item


class CtaMissingSeatTests(unittest.TestCase):
    def _rows(self, items, days=21):
        snapshots = [
            {"date": 20261000 + index, "instruments": items}
            for index in range(days)
        ]
        return {row["symbol"]: row for row in build_rows(snapshots, {}, {})}

    def test_missing_seat_factor_is_null_not_zero(self):
        rows = self._rows([make_item("CU", 70000, seat=True), make_item("SC", 500, seat=False)])

        self.assertIsNone(rows["SC"]["factors"]["seat"], "缺席位不得把 seat 算成 0")
        self.assertIsNotNone(rows["CU"]["factors"]["seat"], "有席位数据的品种应正常计算")

    def test_missing_seat_lowers_coverage(self):
        rows = self._rows([make_item("CU", 70000, seat=True), make_item("SC", 500, seat=False)])

        self.assertLess(rows["SC"]["coverage"], rows["CU"]["coverage"])
        self.assertLessEqual(rows["SC"]["coverage"], 40)

    def test_seat_present_keeps_factor(self):
        rows = self._rows([make_item("CU", 70000, seat=True), make_item("AG", 8000, seat=True)])

        for symbol in ("CU", "AG"):
            self.assertIsNotNone(rows[symbol]["factors"]["seat"])


if __name__ == "__main__":
    unittest.main()