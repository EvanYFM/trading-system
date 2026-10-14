import copy
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from score_focus_technical import calculate, load_rows


class FocusTechnicalScoreTests(unittest.TestCase):
    def setUp(self):
        self.rows = load_rows(ROOT / 'tests/fixtures/au2612_daily_sample.csv')
        # Independent exchange schedule for this frozen fixture, not inferred from price rows.
        day = date(2026, 7, 1)
        holidays = {'2026-09-25'} | {f'2026-10-{n:02}' for n in range(1, 8)}
        self.calendar = []
        while day <= date(2026, 10, 9):
            if day.weekday() < 5 and day.isoformat() not in holidays:
                self.calendar.append(day.isoformat())
            day += timedelta(days=1)

    def score(self, rows, cutoff='2026-10-09'):
        return calculate(rows, cutoff, self.calendar)

    def test_frozen_demo_and_weight_contributions(self):
        r = self.score(self.rows)
        self.assertAlmostEqual(r['score'], -51.7664154148431)
        self.assertEqual(r['coverage'], 85)
        self.assertIsNone(r['components']['oi']['score'])
        self.assertTrue(-100 <= r['score'] <= 100)

    def test_future_candles_never_change_historical_score(self):
        changed = copy.deepcopy(self.rows)
        for row in changed:
            if row['date'] > '2026-09-24':
                row['close'] = 999999
        self.assertEqual(self.score(self.rows, '2026-09-24'), self.score(changed, '2026-09-24'))

    def test_price_and_volume_unit_invariance(self):
        changed = copy.deepcopy(self.rows)
        for row in changed:
            for key in ('open', 'high', 'low', 'close'):
                row[key] *= 100
            row['volume'] *= 10000
        self.assertAlmostEqual(self.score(self.rows)['score'], self.score(changed)['score'])

    def test_missing_session_and_stale_asof_rejected(self):
        with self.assertRaises(ValueError):
            self.score([r for r in self.rows if r['date'] != '2026-09-24'])
        with self.assertRaises(ValueError):
            self.score(self.rows, '2026-10-12')

    def test_invalid_values_duplicates_short_history_rejected(self):
        bad = copy.deepcopy(self.rows)
        bad[-1]['close'] = float('nan')
        for rows in (bad, self.rows+self.rows[-1:], self.rows[-10:]):
            with self.assertRaises(ValueError):
                self.score(rows)


if __name__ == '__main__':
    unittest.main()
