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
from build_cta_factor_demo import build_rows as _build  # noqa: E402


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
        return {row["symbol"]: row for row in _build(snapshots, {}, {})}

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


_item = make_item


if __name__ == "__main__":
    unittest.main()

class CtaDirectionTests(unittest.TestCase):
    """审计第六节第 2 点：总分把「趋势强空 + 席位强多」平均成中性，掩盖冲突。"""

    def test_direction_thresholds(self):
        from build_cta_factor_demo import direction_label

        self.assertEqual(direction_label(0.94), "偏多")
        self.assertEqual(direction_label(-0.94), "偏空")
        self.assertEqual(direction_label(0.05), "中性")
        self.assertEqual(direction_label(0.0), "中性")
        self.assertEqual(direction_label(None), "未覆盖")

    def test_consistency_detects_conflict(self):
        """沪银 10/23：趋势 −94 / 席位 +50 —— 必须判为背离，不能因总分中性就消失。"""
        from build_cta_factor_demo import consistency_label

        self.assertEqual(consistency_label(-0.94, 0.50), "背离")
        self.assertEqual(consistency_label(0.60, 0.40), "同向")
        self.assertEqual(consistency_label(-0.60, -0.40), "同向")

    def test_consistency_marks_incomplete_evidence(self):
        from build_cta_factor_demo import consistency_label

        self.assertEqual(consistency_label(None, 0.5), "证据不全")
        self.assertEqual(consistency_label(0.5, None), "证据不全")
        self.assertEqual(consistency_label(0.02, 0.5), "证据不全")

    def test_rows_expose_direction(self):
        items = [_item("CU", 70000, True), _item("SC", 500, False)]
        snapshots = [{"date": 20261000 + i, "instruments": items} for i in range(21)]
        rows = {r["symbol"]: r for r in _build(snapshots, {}, {})}

        for symbol in ("CU", "SC"):
            self.assertIn("direction", rows[symbol])
            self.assertIn("consistency", rows[symbol]["direction"])
        self.assertEqual(rows["SC"]["direction"]["seat"], "未覆盖")
        self.assertEqual(rows["SC"]["direction"]["consistency"], "证据不全")


class TideQuadrantTests(unittest.TestCase):
    """审计第三节：潮汐应表达「价格变化 × 席位方向变化」四象限。"""

    def _tide(self):
        import build_research_dashboard as build

        instruments = []
        for symbol, change, amount in (
            ("A", 2.0, 5.0), ("B", -1.0, 3.0), ("C", 1.5, -4.0), ("D", -2.5, -6.0),
        ):
            instruments.append({
                "symbol": symbol, "variety": symbol,
                "quote": {"changePct": change},
                "amountSignal": amount,
                "marginalStructure": "多空同增",
            })
        # 2026-11-20 起 build_tide 返回 {buckets, exceptions, meta}，象限在 buckets 内
        return build.build_tide(instruments)["buckets"]

    def test_quadrant_labels_use_seat_wording(self):
        labels = [b["label"] for b in self._tide()]

        self.assertEqual(labels, ["合成偏多 · 价涨", "合成偏多 · 价跌", "合成偏空 · 价涨", "合成偏空 · 价跌"])

    def test_each_bucket_explains_confirm_or_diverge(self):
        for bucket in self._tide():
            self.assertIn(bucket["meaning"][:2], ("同向", "背离"))

    def test_buckets_route_correctly(self):
        buckets = {b["label"]: b for b in self._tide()}

        self.assertEqual(buckets["合成偏多 · 价涨"]["count"], 1)
        self.assertEqual(buckets["合成偏多 · 价跌"]["count"], 1)
        self.assertEqual(buckets["合成偏空 · 价涨"]["count"], 1)
        self.assertEqual(buckets["合成偏空 · 价跌"]["count"], 1)


class RolloverAwareReturnTests(unittest.TestCase):
    """审计第二节第 4 点：历史收益应使用固定或明确定义的连续合约。"""

    @staticmethod
    def _series(n=40):
        return [(f"202610{day:02d}", 100.0 + day) for day in range(1, n + 1)]

    def test_same_contract_computes_returns(self):
        from fetch_fiona_market_quotes import build_returns

        series = self._series()
        contracts = {day: "AU2612" for day, _ in series}
        result = build_returns(series, contracts)

        self.assertIsNotNone(result["return_10d"])
        self.assertEqual(result["returns_rollover"], "")

    def test_rollover_nulls_contaminated_horizon(self):
        """起点与终点合约不同 → 该期收益置空并记录，不能把跨月价差当涨跌幅。"""
        from fetch_fiona_market_quotes import build_returns

        series = self._series()
        contracts = {day: "AU2612" for day, _ in series}
        # 最近 10 个交易日已是新合约 AU2701，而 10 日窗口的锚点（−11）仍是 AU2612，
        # 该期跨越了换月 → 必须置空。
        for day, _ in series[-10:]:
            contracts[day] = "AU2701"
        result = build_returns(series, contracts)

        self.assertIsNone(result["return_10d"])
        self.assertIn("10d", result["returns_rollover"])

    def test_unknown_contract_does_not_assume_rollover(self):
        """合约未知时按可比处理，而不是臆断为换月。"""
        from fetch_fiona_market_quotes import build_returns

        result = build_returns(self._series(), {})

        self.assertIsNotNone(result["return_10d"])
        self.assertEqual(result["returns_rollover"], "")

    def test_missing_contract_for_anchor_is_not_assumed(self):
        from fetch_fiona_market_quotes import build_returns

        series = self._series()
        contracts = {series[-1][0]: "AU2701"}
        result = build_returns(series, contracts)

        self.assertIsNotNone(result["return_10d"])


class ModelVersionTests(unittest.TestCase):
    def test_snapshot_carries_model_version(self):
        import build_research_dashboard as build

        self.assertTrue(build.MODEL_VERSION)
        self.assertRegex(build.MODEL_VERSION, r"^\w.*\d")
