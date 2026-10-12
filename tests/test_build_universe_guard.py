# -*- coding: utf-8 -*-
"""宇宙规模回归护栏测试（2026-10-12 事故）。

当日 16:21 席位源只覆盖上期所（19 品种），大商所/郑商所未发布，
两份日报的品种集整体缩小为 21——留下来的品种证据完整，逐品种门禁
validate_seat_evidence 全部通过，降级快照被静默发布。
validate_universe_not_shrunk 用于拦住这种情况。
"""
import json
import pathlib
import sys
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_research_dashboard as build  # noqa: E402


def snapshot_with(symbols):
    return {"instruments": [{"symbol": s} for s in symbols]}


class UniverseGuardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.snap_dir = pathlib.Path(self._tmp.name)
        self._orig = build.SNAPSHOT_DIR
        build.SNAPSHOT_DIR = self.snap_dir

    def tearDown(self):
        build.SNAPSHOT_DIR = self._orig
        self._tmp.cleanup()

    def _write_history(self, date, symbols):
        (self.snap_dir / f"{date}.json").write_text(
            json.dumps(snapshot_with(symbols), ensure_ascii=False), encoding="utf-8"
        )

    def test_equal_universe_passes(self):
        self._write_history("20261009", [f"S{i}" for i in range(58)])

        build.validate_universe_not_shrunk(snapshot_with([f"S{i}" for i in range(58)]), "20261012")

    def test_shrunk_universe_raises_with_missing_symbols(self):
        self._write_history("20261009", [f"S{i}" for i in range(58)])

        with self.assertRaises(RuntimeError) as ctx:
            build.validate_universe_not_shrunk(snapshot_with([f"S{i}" for i in range(21)]), "20261012")

        message = str(ctx.exception)
        self.assertIn("21 instruments vs baseline 58", message)
        self.assertIn("ALLOW_UNIVERSE_SHRINK", message)
        self.assertIn("S57", message)

    def test_allow_env_permits_intentional_shrink(self):
        self._write_history("20261009", [f"S{i}" for i in range(58)])
        build.os.environ["ALLOW_UNIVERSE_SHRINK"] = "37"
        try:
            build.validate_universe_not_shrunk(snapshot_with([f"S{i}" for i in range(21)]), "20261012")
        finally:
            build.os.environ.pop("ALLOW_UNIVERSE_SHRINK", None)

    def test_target_date_excluded_from_baseline(self):
        """目标日自己的旧快照不算基线，否则重跑会与自己比较。"""
        self._write_history("20261009", [f"S{i}" for i in range(58)])
        self._write_history("20261012", [f"S{i}" for i in range(21)])

        with self.assertRaises(RuntimeError):
            build.validate_universe_not_shrunk(snapshot_with([f"S{i}" for i in range(21)]), "20261012")

    def test_distant_legacy_universe_not_used_as_baseline(self):
        """股指取消前的老宇宙（更大）不应成为基线——只看最近 BASELINE_LOOKBACK 个。"""
        old = [f"S{i}" for i in range(62)]
        self._write_history("20260625", old)
        recent = [f"S{i}" for i in range(58)]
        for offset in range(build.BASELINE_LOOKBACK):
            self._write_history(f"2026100{offset + 1}" if offset < 9 else "20260918", recent)

        build.validate_universe_not_shrunk(snapshot_with(recent), "20261012")

    def test_no_history_is_noop(self):
        build.validate_universe_not_shrunk(snapshot_with(["A", "B"]), "20261012")


if __name__ == "__main__":
    unittest.main()