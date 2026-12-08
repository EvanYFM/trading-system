# -*- coding: utf-8 -*-
"""--force 硬校验与前视截断的回归护栏（2026-12-08 新增）。

背景：2026-12-07 16:42 有人对 **20261204**（当时确为最近交易日）执行 --force 重建，
实时路径 AS_OF 为空所以序列不截断，结果 VIX/WTI 等按「下一时段已生成的新日线」取值，
被写进 12-04 的快照（vix_date 变成 12-07、wti 84.53 而当日收盘实为 83.07），
同时 calls 回退成 rules-v1。本测试锁住两条不变量：

  1. 任何晚于美东交易日的日线都不得进入当期计算（drop_future_bars）；
  2. --force 不得用于「目标之后已有更新快照」的历史时点，也不得与历史回放并存
     （force_block_reason）。

不联网：只测纯函数。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402


class DropFutureBarsTests(unittest.TestCase):
    def test_drops_bars_after_trade_date(self):
        series = {
            "^GSPC": [("2026-12-03", 100.0), ("2026-12-04", 101.0)],
            "^VIX": [("2026-12-03", 20.0), ("2026-12-04", 21.0), ("2026-12-07", 22.0)],
            "CL=F": [("2026-12-04", 83.0), ("2026-12-07", 84.53)],
            "QQQ": [("2026-12-04", 300.0)],
        }
        out, leaked = us.drop_future_bars(series, "2026-12-04")
        self.assertEqual(out["^VIX"][-1], ("2026-12-04", 21.0))
        self.assertEqual(out["CL=F"][-1], ("2026-12-04", 83.0))
        self.assertEqual(out["QQQ"], [("2026-12-04", 300.0)])
        self.assertEqual(leaked, [("CL=F", "2026-12-07"), ("^VIX", "2026-12-07")])

    def test_keeps_boundary_day(self):
        series = {"^VIX": [("2026-12-04", 21.67)]}
        out, leaked = us.drop_future_bars(series, "2026-12-04")
        self.assertEqual(out["^VIX"], [("2026-12-04", 21.67)])
        self.assertEqual(leaked, [])

    def test_noop_when_nothing_ahead(self):
        series = {"^GSPC": [("2026-12-04", 101.0)], "SPY": []}
        out, leaked = us.drop_future_bars(series, "2026-12-04")
        self.assertEqual(leaked, [])
        self.assertEqual(out["SPY"], [])


class ForceGuardTests(unittest.TestCase):
    def test_blocks_when_newer_snapshot_exists(self):
        reason = us.force_block_reason("20261204", ["20261201", "20261204", "20261207"],
                                       None, "2026-12-07")
        self.assertIsNotNone(reason)
        self.assertIn("只能重建最近交易日", reason)

    def test_allows_rebuilding_latest_snapshot(self):
        # 12-07 当天、磁盘上最新就是 12-07 —— 允许重建（这是合法的刷新场景）
        self.assertIsNone(us.force_block_reason("20261207", ["20261201", "20261204", "20261207"],
                                               None, "2026-12-07"))

    def test_allows_when_snapshot_not_yet_written(self):
        self.assertIsNone(us.force_block_reason("20261208", ["20261204"], None, "2026-12-08"))

    def test_ignores_non_date_files(self):
        reason = us.force_block_reason("20261204", ["20261204", "first", "signal-log", "dashboard-meta"],
                                       None, "2026-12-04")
        self.assertIsNone(reason)

    def test_blocks_force_with_replay_on_holiday(self):
        # --date 20260703（休市）回退到 07-02，不能再用 --force 覆盖
        reason = us.force_block_reason("20260702", [], "2026-07-03", "2026-07-02")
        self.assertIsNotNone(reason)
        self.assertIn("历史回放", reason)

    def test_replay_on_trading_day_is_allowed(self):
        self.assertIsNone(us.force_block_reason("20261103", [], "2026-11-03", "2026-11-03"))


class EventsDropTests(unittest.TestCase):
    """事件日历断崖降级（软告警）：只写 notes，不阻塞发布。"""

    def test_warns_on_halving(self):
        note = us.events_drop_note(4, 40)
        self.assertIsNotNone(note)
        self.assertIn("40 条", note)
        self.assertIn("不足一半", note)

    def test_no_warn_at_exact_half(self):
        # 20 对 40 恰好一半，属正常波动（窗口滚动/节前），不告警
        self.assertIsNone(us.events_drop_note(20, 40))

    def test_no_warn_for_small_baseline(self):
        # 基线本身只有 6 条（节前稀薄），掉到 2 条不判降级
        self.assertIsNone(us.events_drop_note(2, 6))

    def test_no_warn_without_baseline(self):
        self.assertIsNone(us.events_drop_note(4, None))

    def test_no_warn_when_events_grow(self):
        self.assertIsNone(us.events_drop_note(42, 29))


if __name__ == "__main__":
    unittest.main()
