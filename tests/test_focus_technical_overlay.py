import copy
import json
import sys
import unittest
import tempfile
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from focus_technical_overlay import apply_focus_scores, load_observations


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.data = load_observations()
        self.records = [o for o in self.data['observations'] if o['asOf']=='20261012']
        scores = {'AU':(20,-62,100,98,-45), 'AG':(-19,-82,38,29,-38), 'SC':(33,62,0,None,None)}
        self.snapshot={'date':'20261012','instruments':[],'cta':[],'untouched':{'test':'keep'}}
        for obs in self.records:
            s=obs['symbol']; score,trend,seat,position,carry=scores[s]
            self.snapshot['instruments'].append({'symbol':s,'quote':copy.deepcopy(obs['verifiedBaseline'])})
            self.snapshot['cta'].append({'symbol':s,'score':score,'signal':'原始','coverage':90,
                'factors':{'trend':trend,'seat':seat,'position':position,'carry':carry,'option':None},
                'evidence':{'trend':'原始趋势','seat':'保留'}})
        self.snapshot['cta'].append({'symbol':'TA','score':60,'factors':{'trend':73},'evidence':{'trend':'keep'}})

    def test_only_three_rows_change_and_total_is_recomputed(self):
        original=copy.deepcopy(self.snapshot)
        self.assertEqual(set(apply_focus_scores(self.snapshot,self.data)),{'AU','AG','SC'})
        scores={r['symbol']:r['score'] for r in self.snapshot['cta']}
        self.assertEqual(scores,{'AU':24,'AG':-8,'SC':-18,'TA':60})
        self.assertEqual(self.snapshot['instruments'],original['instruments'])
        for before in original['cta']:
            after=next(r for r in self.snapshot['cta'] if r['symbol']==before['symbol'])
            if before['symbol']=='TA': self.assertEqual(before,after)
            else:
                for key in ('seat','position','carry','option'):
                    self.assertEqual(before['factors'][key],after['factors'][key])

    def test_reapplication_is_idempotent(self):
        apply_focus_scores(self.snapshot,self.data)
        once=copy.deepcopy(self.snapshot)
        apply_focus_scores(self.snapshot,self.data)
        self.assertEqual(once,self.snapshot)

    def test_stale_or_wrong_contract_never_applies(self):
        self.snapshot['date']='20261013'
        self.assertEqual(apply_focus_scores(self.snapshot,self.data),[])
        self.snapshot['date']='20261012'
        for i in self.snapshot['instruments']: i['quote']['contract']='AG2612'
        self.assertEqual(apply_focus_scores(self.snapshot,self.data),[])

    def test_changed_baseline_and_source_conflict_block(self):
        self.snapshot['instruments'][0]['quote']['close']+=1
        with self.assertRaises(ValueError): apply_focus_scores(self.snapshot,self.data)
        self.setUp()
        self.records[0]['sourceConflict']=True
        with self.assertRaises(ValueError): apply_focus_scores(self.snapshot,self.data)

    def test_boolean_score_is_not_a_number(self):
        self.records[0]['score']=True
        with self.assertRaises(ValueError): apply_focus_scores(self.snapshot,self.data)

    def test_browser_data_matches_authoritative_records(self):
        text=(ROOT/'web/research_dashboard/focus-technical-data.js').read_text(encoding='utf-8')
        browser=json.loads(text.split('globalThis.FOCUS_TECHNICAL_DATA = ',1)[1].rstrip().rstrip(';'))
        self.assertEqual(browser,self.data)

    def test_rejected_rebuild_preserves_previous_snapshot_bytes(self):
        import build_research_dashboard as builder
        self.snapshot['instruments'][0]['quote']['close'] += 1
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'20261012.json'
            original=b'{"date":"20261012","cta":[{"score":20}]}'
            path.write_bytes(original)
            with patch.object(builder,'build_cta_rows',return_value=self.snapshot['cta']), \
                 patch.object(builder,'load_loss_rows',return_value={}), \
                 patch.object(builder,'load_option_rows',return_value={}), \
                 patch.object(builder,'load_observations',return_value=self.data):
                with self.assertRaises(ValueError):
                    builder.finalize_cta_snapshot(self.snapshot,[self.snapshot],path)
            self.assertEqual(path.read_bytes(),original)
            self.assertFalse(path.with_suffix('.json.tmp').exists())


if __name__=='__main__': unittest.main()
