# -*- coding: utf-8 -*-
"""2026-12-09 补的两个洞：部署仓路径解析、席位输入缺失时显式失败。

背景：清理 output/ 时发现这些目录同时承担「日期索引」（discover_dates 用目录名）
和「回填输入」（build_snapshot 用目录内容）两个职责。只清内容不清目录，
会生成看起来正常、实则零席位的快照，而且不报错。
"""
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

from build_research_dashboard import require_seat_inputs, resolve_deploy_snapshots  # noqa: E402
from envutil import env_vars  # noqa: E402


def make_snapshots(directory: pathlib.Path, count: int) -> None:
    target = directory / "data" / "snapshots"
    target.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        (target / f"2026{index:04d}.json").write_text("{}", encoding="utf-8")


class ResolveDeployTests(unittest.TestCase):
    def setUp(self):
        self.tree = pathlib.Path(tempfile.mkdtemp())
        self.repo = self.tree / "trading-system-fresh"
        self.repo.mkdir()

    def test_env_override_wins(self):
        custom = self.tree / "custom-deploy"
        make_snapshots(custom, 3)
        with env_vars(PUBLIC_REPO_DIR=str(custom)):
            found = resolve_deploy_snapshots(self.repo)

        self.assertEqual(custom / "data" / "snapshots", found)

    def test_auto_detects_sibling_with_suffix(self):
        """旧默认写死 futures-workstation，本机实际叫 futures-workstation-deploy2。"""
        make_snapshots(self.tree / "futures-workstation-deploy2", 5)
        with env_vars(PUBLIC_REPO_DIR=""):
            found = resolve_deploy_snapshots(self.repo)

        self.assertEqual(self.tree / "futures-workstation-deploy2" / "data" / "snapshots", found)

    def test_picks_repo_with_most_snapshots(self):
        make_snapshots(self.tree / "futures-workstation", 2)
        make_snapshots(self.tree / "futures-workstation-deploy2", 7)
        with env_vars(PUBLIC_REPO_DIR=""):
            found = resolve_deploy_snapshots(self.repo)

        self.assertEqual(self.tree / "futures-workstation-deploy2" / "data" / "snapshots", found)

    def test_returns_none_when_nothing_found(self):
        with env_vars(PUBLIC_REPO_DIR=""):
            self.assertIsNone(resolve_deploy_snapshots(self.repo))

    def test_ignores_directories_without_snapshots(self):
        (self.tree / "futures-workstation-empty").mkdir()
        with env_vars(PUBLIC_REPO_DIR=""):
            self.assertIsNone(resolve_deploy_snapshots(self.repo))


class RequireSeatInputsTests(unittest.TestCase):
    def setUp(self):
        self.directory = pathlib.Path(tempfile.mkdtemp())
        (self.directory / "institutional_resonance.csv").write_text("symbol,value\nCU,1\n", encoding="utf-8")
        (self.directory / "institutional_amount_resonance.csv").write_text("symbol,value\nCU,1\n", encoding="utf-8")

    def test_passes_when_both_present(self):
        require_seat_inputs("20261208", self.directory, self.directory)

    def test_raises_when_file_missing(self):
        (self.directory / "institutional_resonance.csv").unlink()
        with self.assertRaises(SystemExit) as caught:
            require_seat_inputs("20261208", self.directory, self.directory)

        message = str(caught.exception)
        self.assertIn("institutional_resonance.csv", message)
        self.assertIn("make seats REPORT_DATE=20261208", message)

    def test_raises_when_file_empty(self):
        """空文件同样是「读空表」，不能放过。"""
        (self.directory / "institutional_amount_resonance.csv").write_text("", encoding="utf-8")
        with self.assertRaises(SystemExit) as caught:
            require_seat_inputs("20261208", self.directory, self.directory)

        self.assertIn("institutional_amount_resonance.csv", str(caught.exception))

    def test_message_explains_how_to_exclude_a_date(self):
        (self.directory / "institutional_resonance.csv").unlink()
        with self.assertRaises(SystemExit) as caught:
            require_seat_inputs("20261208", self.directory, self.directory)

        self.assertIn("discover_dates", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
