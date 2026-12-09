# -*- coding: utf-8 -*-
"""发布门禁的兜底逻辑（只读穿透配套，2026-12-09）。

只读穿透后本地 data/snapshots 只有当期一份，但 meta 仍列全部日期。
门禁必须能接受「从部署仓解析」，同时不能因此放松：
兜底目录也拿不到时，仍然报错。
"""
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_public_artifacts import validate  # noqa: E402

DATES = ["20261201", "20261202", "20261203"]


def write_snapshot(directory: pathlib.Path, date: str) -> None:
    target = directory / "data" / "snapshots" / f"{date}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"date": date}), encoding="utf-8")


class FallbackTests(unittest.TestCase):
    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp())
        self.output = self.base / "output"
        self.deploy = self.base / "deploy"
        # 本地只有当期一份
        write_snapshot(self.output, "20261203")
        (self.output / "data").mkdir(parents=True, exist_ok=True)
        (self.output / "data" / "dashboard-meta.json").write_text(
            json.dumps({"generatedAt": "x", "dates": DATES, "latestDate": "20261203"}), encoding="utf-8")
        (self.output / "run-manifest.json").write_text(
            json.dumps({"latestDate": "20261203", "snapshotDates": DATES, "snapshotCount": 3}), encoding="utf-8")
        (self.output / "data" / "backtest.json").write_text(
            json.dumps({"windows": {"full": {"span": {"to": "20261202"}}}}), encoding="utf-8")
        for date in DATES[:2]:
            write_snapshot(self.deploy, date)

    def test_passes_with_fallback(self):
        validate(self.output, None, self.deploy)

    def test_fails_without_fallback(self):
        with self.assertRaises(AssertionError):
            validate(self.output, None, None)

    def test_fails_when_fallback_lacks_dates(self):
        empty = self.base / "empty"
        (empty / "data" / "snapshots").mkdir(parents=True)
        with self.assertRaises(AssertionError):
            validate(self.output, None, empty)

    def test_still_rejects_missing_history_removal(self):
        """兜底不能掩盖「历史被删」：previous 里有、解析不到的日期必须报错。"""
        previous = {"dates": ["20261130"] + DATES}
        with self.assertRaises(AssertionError):
            validate(self.output, previous, self.deploy)


if __name__ == "__main__":
    unittest.main()
