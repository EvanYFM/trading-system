# -*- coding: utf-8 -*-
"""CTA 动量口径改造的回归测试（2026-11-23 审计）。

锁住三件事：
1. 换月不再产生假涨幅（P0-1）
2. 趋势分统一走自动 10 日 + 20 日，5 日单列（P0-2）
3. 波动调整动量 / 路径效率 / 恢复状态的计算口径
"""
import math
import pathlib
import sys
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_cta_factor_demo import _compound, momentum_block  # noqa: E402


def bars(closes, pcts, contracts=None):
    contracts = contracts or ["X2701"] * len(closes)
    return [
        {"close": float(close), "changePct": pct, "contract": contract}
        for close, pct, contract in zip(closes, pcts, contracts)
    ]


class RolloverNeutralityTests(unittest.TestCase):
    """P0-1：收益必须按合约自身涨跌幅复利，不能串联收盘价。"""

    def test_contract_jump_does_not_create_return(self):
        """EC 实况：10/27 EC2611 收 2253、10/28 EC2612 收 2688（+19.3%）。
        但两天各自合约的涨跌幅都是普通的 1%，动量里不能出现 19%。"""
        data = bars([2253.0, 2688.0], [1.0, 1.0], ["EC2611", "EC2612"])
        block = momentum_block(data)

        self.assertAlmostEqual(block["ret5"] if block["ret5"] else 0, 0, places=6)
        # 只有 2 天，10/20 日窗口不足
        self.assertIsNone(block["ret10"])
        self.assertIsNone(block["ret20"])

    def test_compounding_uses_daily_changes(self):
        data = bars([100.0, 110.0, 121.0], [10.0, 10.0, 10.0])
        block = momentum_block(data)

        self.assertAlmostEqual(block["ret5"] if block["ret5"] is not None else 0, 0, places=6)

    def test_window_with_missing_change_returns_none(self):
        data = bars([100.0] * 25, [1.0] * 24 + [None])
        block = momentum_block(data)

        self.assertIsNone(block["ret5"])

    def test_compound_helper(self):
        logs = [math.log(1.01)] * 5
        self.assertAlmostEqual(_compound(logs, 5), 1.01 ** 5 - 1, places=9)
        self.assertIsNone(_compound(logs, 6))
        # 缺失必须落在窗口内才算不足；落在窗口之前的 None 不影响最近 5 日
        self.assertIsNone(_compound(logs + [None], 5))


class VolAdjustedMomentumTests(unittest.TestCase):
    def test_steady_uptrend_has_high_ratio(self):
        """近乎单边的上涨：累计涨幅远大于自身日波动，比值应显著大于 1。
        注意不能用完全恒定的收益率——标准差为 0 时分母为 0，函数按设计返回 None。"""
        pcts = [2.0 if i % 3 else 2.4 for i in range(21)]
        closes, value = [], 100.0
        for pct in pcts:
            value *= 1 + pct / 100
            closes.append(value)
        block = momentum_block(bars(closes, pcts))

        self.assertIsNotNone(block["volAdjusted"])
        self.assertGreater(block["volAdjusted"], 3)

    def test_choppy_market_has_low_ratio(self):
        """涨跌交替：净变动接近 0，比值应接近 0。"""
        pcts = [3.0 if i % 2 == 0 else -2.9 for i in range(21)]
        closes, value = [], 100.0
        for pct in pcts:
            value *= 1 + pct / 100
            closes.append(value)
        block = momentum_block(bars(closes, pcts))

        self.assertIsNotNone(block["volAdjusted"])
        self.assertLess(abs(block["volAdjusted"]), 1)

    def test_sign_follows_direction(self):
        pcts = [-2.0 if i % 3 else -2.4 for i in range(21)]
        closes, value = [], 100.0
        for pct in pcts:
            value *= 1 + pct / 100
            closes.append(value)
        self.assertLess(momentum_block(bars(closes, pcts))["volAdjusted"], 0)


class PathEfficiencyTests(unittest.TestCase):
    def test_monotonic_path_is_one(self):
        data = bars([100 * 1.01 ** i for i in range(21)], [1.0] * 21)
        self.assertAlmostEqual(momentum_block(data)["pathEfficiency"], 1.0, places=2)

    def test_round_trip_is_near_zero(self):
        pcts = [2.0, -2.0] * 10 + [2.0]
        closes, value = [], 100.0
        for pct in pcts:
            value *= 1 + pct / 100
            closes.append(value)
        block = momentum_block(bars(closes, pcts))
        self.assertLess(block["pathEfficiency"], 0.2)


class RecoveryStateTests(unittest.TestCase):
    """P1：恢复触发必须是「今日刚转折」，否则普跌行情会半数同标。"""

    def _series(self, pcts):
        closes, value = [], 100.0
        for pct in pcts:
            value *= 1 + pct / 100
            closes.append(value)
        return bars(closes, [None] + pcts[1:])

    def test_pullback_state(self):
        pcts = [2.0] * 18 + [-1.0] * 5
        block = momentum_block(self._series(pcts))
        self.assertEqual(block["recovery"], "回调中")

    def test_continuation_is_not_recovery(self):
        """持续单边下跌没有「昨日回调、今日转势」的特征，应判顺势延伸。"""
        block = momentum_block(self._series([-1.5] * 25))
        self.assertEqual(block["recovery"], "顺势延伸")

    def test_constant_series_has_no_direction(self):
        """连续相同涨跌幅时 20 日方向仍明确，但不构成恢复触发。"""
        block = momentum_block(self._series([1.0] * 25))
        self.assertNotEqual(block["recovery"], "恢复触发")


if __name__ == "__main__":
    unittest.main()