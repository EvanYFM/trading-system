"""Apply reviewed, same-date/same-contract technical factors without rebuilding market data."""
import json
import math
from pathlib import Path

try:
    from build_cta_factor_demo import WEIGHTS
except ModuleNotFoundError:
    from scripts.build_cta_factor_demo import WEIGHTS

FOCUS = {'SC', 'AU', 'AG'}
DEFAULT_DATA = Path(__file__).resolve().parents[1] / 'config/focus_technical_observations.json'


def load_observations(path=DEFAULT_DATA):
    return json.loads(Path(path).read_text(encoding='utf-8')) if Path(path).exists() else {'version':'0.1', 'observations':[]}


def apply_focus_scores(snapshot, data):
    """Only reviewed status=applied records may alter a factor. Mutates this snapshot only."""
    instruments = {item['symbol']: item for item in snapshot.get('instruments', [])}
    changed = []
    for row in snapshot.get('cta', []):
        symbol = row.get('symbol')
        if symbol not in FOCUS:
            continue
        instrument = instruments.get(symbol, {})
        quote = instrument.get('quote') or {}
        contract = str(quote.get('contract') or '').upper()
        matches = [o for o in data.get('observations', []) if o.get('symbol') == symbol
                   and o.get('asOf') == snapshot.get('date') and o.get('contract') == contract
                   and o.get('status') == 'applied']
        if len(matches) > 1:
            raise ValueError('Duplicate reviewed observation: ' + symbol)
        if not matches:
            continue
        obs = matches[0]
        score = obs.get('score')
        if (type(score) not in (int, float) or not math.isfinite(score)
                or not -100 <= score <= 100 or obs.get('sourceConflict') is not False):
            raise ValueError('Unverified technical factor: ' + symbol)
        baseline = obs.get('verifiedBaseline') or {}
        for key in ('close', 'contract', 'sourceDate'):
            if quote.get(key) != baseline.get(key):
                raise ValueError('Quote changed after verification: ' + symbol + '/' + key)
        factors = row.get('factors') or {}
        available = {key: value for key, value in factors.items() if key in WEIGHTS and value is not None}
        if any(type(v) not in (int, float) or not math.isfinite(v) or not -100 <= v <= 100 for v in available.values()):
            raise ValueError('Invalid published CTA factors: ' + symbol)
        previous = row.get('technicalEnhancement', {}).get('previous') or {
            'score': row.get('score'), 'signal': row.get('signal'),
            'trend': factors.get('trend'), 'evidence': (row.get('evidence') or {}).get('trend')}
        factors['trend'] = round(score)
        available['trend'] = factors['trend']
        denominator = sum(WEIGHTS[key] for key in available)
        total = round(sum(WEIGHTS[key] * value for key, value in available.items()) / denominator)
        row['score'] = total
        row['signal'] = '强多' if total >= 35 else '偏多' if total >= 15 else '强空' if total <= -35 else '偏空' if total <= -15 else '中性'
        row['coverage'] = round(100 * denominator / sum(WEIGHTS.values()))
        row.setdefault('evidence', {})['trend'] = (
            f"{contract} {snapshot['date']}已完成日线；结构 {obs['structureScore']:+.1f} / 量价 {obs['volumeScore']:+.1f}；"
            f"增强技术 {score:+.1f}，内部权重覆盖85%；持仓未计分；夜盘截图单列")
        row['technicalEnhancement'] = {
            'version': 'focus-0.1', 'contract': contract, 'asOf': snapshot['date'],
            'score': score, 'coverage': 85, 'previous': previous,
            'source': obs.get('source'), 'rounding': '按已发布整数因子和原外层权重重算，保留非趋势因子'}
        changed.append(symbol)
    if changed:
        snapshot['cta'].sort(key=lambda row: row['score'], reverse=True)
    return changed


def write_browser_data(path, data):
    text = json.dumps(data, ensure_ascii=False, indent=2).replace('<', '\\u003c')
    Path(path).write_text('// Generated from config/focus_technical_observations.json.\n'
                         'globalThis.FOCUS_TECHNICAL_DATA = ' + text + ';\n', encoding='utf-8')
