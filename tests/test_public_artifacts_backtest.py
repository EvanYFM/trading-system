"""check_public_artifacts 对 backtest.json 的硬门禁：存在性 + span.to 新鲜度。"""
import importlib.util
import json
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('public_artifacts', ROOT / 'scripts/check_public_artifacts.py')
artifacts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(artifacts)

DATES = ['20260901', '20260902', '20260903']


def make_root(temp, bt_to='20260902', with_backtest=True):
    """构造一套最小合法公开产物；bt_to=None 表示不写 backtest.json。"""
    root = pathlib.Path(temp)
    (root / 'data/snapshots').mkdir(parents=True)
    for d in DATES:
        (root / 'data/snapshots' / f'{d}.json').write_text(json.dumps({'date': d}), encoding='utf-8')
    (root / 'data/dashboard-meta.json').write_text(
        json.dumps({'dates': DATES, 'latestDate': DATES[-1]}), encoding='utf-8')
    (root / 'run-manifest.json').write_text(json.dumps(
        {'latestDate': DATES[-1], 'snapshotDates': DATES, 'snapshotCount': len(DATES)}), encoding='utf-8')
    if with_backtest:
        (root / 'data/backtest.json').write_text(
            json.dumps({'windows': {'full': {'span': {'to': bt_to}}}}), encoding='utf-8')
    return root


class BacktestArtifactGate(unittest.TestCase):
    def test_one_day_lag_passes(self):
        """backtest 排在 dashboard 之前，滞后 1 期是设计行为，必须放行。"""
        with tempfile.TemporaryDirectory() as temp:
            artifacts.validate(make_root(temp, bt_to='20260902'))

    def test_same_day_passes(self):
        with tempfile.TemporaryDirectory() as temp:
            artifacts.validate(make_root(temp, bt_to='20260903'))

    def test_missing_backtest_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(AssertionError, 'backtest.json missing'):
                artifacts.validate(make_root(temp, with_backtest=False))

    def test_stale_backtest_is_rejected_with_fix_command(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(AssertionError, r'stale.*make backtest REPORT_DATE=20260903'):
                artifacts.validate(make_root(temp, bt_to='20260901'))

    def test_span_to_outside_dates_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(AssertionError, 'not a retained snapshot date'):
                artifacts.validate(make_root(temp, bt_to='20260831'))

    def test_missing_span_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = make_root(temp)
            (root / 'data/backtest.json').write_text(json.dumps({'windows': {'full': {}}}), encoding='utf-8')
            with self.assertRaisesRegex(AssertionError, 'missing windows.full.span.to'):
                artifacts.validate(root)


if __name__ == '__main__':
    unittest.main()
