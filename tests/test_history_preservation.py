import importlib.util,pathlib,tempfile,unittest,os
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('history_dashboard',ROOT/'scripts/build_research_dashboard.py')
dashboard=importlib.util.module_from_spec(spec);spec.loader.exec_module(dashboard)
class HistoryPreservation(unittest.TestCase):
    def test_existing_snapshot_is_not_overwritten_without_explicit_rebuild(self):
        with tempfile.TemporaryDirectory() as temp:
            snapshots=pathlib.Path(temp)/'snapshots';snapshots.mkdir();target=snapshots/'20260911.json';target.write_text('{"evidence":"original"}')
            with patch.dict(os.environ,{'REPORT_DATE':'20260911','REBUILD_SNAPSHOT':'','PUBLIC_REPO_DIR':temp}),patch.object(dashboard,'SNAPSHOT_DIR',snapshots),patch.object(dashboard,'discover_dates',return_value={'20260911'}),patch.object(dashboard,'build_snapshot',return_value={}),patch.object(dashboard,'validate_seat_evidence'),patch.object(dashboard,'read_csv',return_value=[]):
                with self.assertRaisesRegex(SystemExit,'Snapshot already exists'):dashboard.main()
            self.assertEqual(target.read_text(),'{"evidence":"original"}')
