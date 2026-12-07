import importlib.util,pathlib,tempfile,unittest,os
from unittest.mock import patch

import os
from contextlib import contextmanager


@contextmanager
def env_vars(**values):
    """只改这几个键，退出时按原值恢复（不触碰其余环境变量）。

    不用 patch.dict(os.environ, ...)：它会快照整份环境，在 Windows 上
    遇到超过 32767 字符的变量（如宿主注入的 MCP 配置）会在恢复时报错。
    """
    saved = {key: os.environ.get(key) for key in values}
    os.environ.update({key: str(value) for key, value in values.items()})
    try:
        yield
    finally:
        for key, original in saved.items():
            if original is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = original


ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('history_dashboard',ROOT/'scripts/build_research_dashboard.py')
dashboard=importlib.util.module_from_spec(spec);spec.loader.exec_module(dashboard)
class HistoryPreservation(unittest.TestCase):
    def test_existing_snapshot_is_not_overwritten_without_explicit_rebuild(self):
        with tempfile.TemporaryDirectory() as temp:
            snapshots=pathlib.Path(temp)/'snapshots';snapshots.mkdir();target=snapshots/'20260911.json';target.write_text('{"evidence":"original"}')
            with env_vars(REPORT_DATE='20260911',REBUILD_SNAPSHOT='',PUBLIC_REPO_DIR=temp),patch.object(dashboard,'SNAPSHOT_DIR',snapshots),patch.object(dashboard,'discover_dates',return_value={'20260911'}),patch.object(dashboard,'build_snapshot',return_value={}),patch.object(dashboard,'validate_seat_evidence'),patch.object(dashboard,'read_csv',return_value=[]):
                with self.assertRaisesRegex(SystemExit,'Snapshot already exists'):dashboard.main()
            self.assertEqual(target.read_text(),'{"evidence":"original"}')
