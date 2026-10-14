"""Offline research-only technical score; all inputs must share one contract."""
import csv
import json
import math
import re
import statistics
from datetime import date
from pathlib import Path


def load_rows(path):
    with path.open(encoding='utf-8-sig', newline='') as handle:
        return [dict(date=r['date'], **{k: float(r[k]) for k in
                ('open', 'high', 'low', 'close', 'volume', 'hold')})
                for r in csv.DictReader(handle)]


def clip(value):
    return max(-1.0, min(1.0, value))


def sign(value):
    return (value > 0) - (value < 0)


def calculate(source, as_of, trading_dates):
    rows = [r for r in source if r['date'] <= as_of]
    if len(rows) < 45:
        raise ValueError('Need 45 complete daily bars for 30-bar structure and lagged baselines')
    dates = [r['date'] for r in rows]
    if dates != sorted(set(dates)):
        raise ValueError('Daily dates must be unique and increasing')
    for r in rows:
        if not all(math.isfinite(r[k]) for k in ('open', 'high', 'low', 'close', 'volume', 'hold')):
            raise ValueError('Non-finite value')
        if (r['low'] <= 0 or r['low'] > min(r['open'], r['close'])
                or r['high'] < max(r['open'], r['close'])
                or r['low'] > r['high'] or r['volume'] < 0 or r['hold'] < 0):
            raise ValueError('Invalid OHLC / volume / open interest')

    if rows[-1]['date'] != as_of:
        raise ValueError('As-of daily bar is missing; never reuse a stale close')
    for day in trading_dates:
        date.fromisoformat(day)
    if trading_dates != sorted(set(trading_dates)):
        raise ValueError('Calendar must be unique and increasing')
    expected = [d for d in trading_dates if dates[-31] <= d <= as_of]
    if dates[-31:] != expected:
        raise ValueError('Missing or unexpected trading dates in the scoring window')

    last = rows[-1]
    closes = [r['close'] for r in rows]
    returns = {str(n): (closes[-1] / closes[-n-1] - 1) * 100 for n in (5, 10, 20, 30)}
    tr = [max(r['high'] - r['low'], abs(r['high'] - rows[i-1]['close']),
              abs(r['low'] - rows[i-1]['close'])) for i, r in enumerate(rows) if i]
    atr = statistics.mean(tr[-14:])

    pivots = []
    for i in range(len(rows)-30, len(rows)-2):
        neighbours = rows[i-2:i] + rows[i+1:i+3]
        for field, op in (('high', max), ('low', min)):
            value = rows[i][field]
            if (value > op(r[field] for r in neighbours) if field == 'high'
                    else value < op(r[field] for r in neighbours)):
                pivots.append({'type': field, 'date': rows[i]['date'],
                               'price': value, 'confirmedOn': rows[i+2]['date']})
    highs = [p for p in pivots if p['type'] == 'high']
    lows = [p for p in pivots if p['type'] == 'low']
    high_dir = sign(highs[-1]['price'] - highs[-2]['price']) if len(highs) >= 2 else None
    low_dir = sign(lows[-1]['price'] - lows[-2]['price']) if len(lows) >= 2 else None
    pivot_direction = (high_dir + low_dir) / 2 if high_dir is not None and low_dir is not None else None
    # Refuse an incomplete structural model rather than silently overweighting its remaining parts.
    if pivot_direction is None:
        raise ValueError('Two confirmed highs and two confirmed lows are required for this demo')
    high20, low20 = max(r['high'] for r in rows[-20:]), min(r['low'] for r in rows[-20:])
    channel = 2 * (last['close'] - low20) / (high20-low20) - 1 if high20 != low20 else 0
    distance = sum(abs(closes[i] - closes[i-1]) for i in range(len(rows)-20, len(rows)))
    efficiency = (closes[-1] - closes[-21]) / distance if distance else 0
    structure = 100 * (.5 * pivot_direction + .3 * channel + .2 * efficiency)

    efforts, results, locations = [], [], []
    for i in range(len(rows)-10, len(rows)):
        r = rows[i]
        base_volume = statistics.median(x['volume'] for x in rows[i-20:i])
        if base_volume <= 0:
            raise ValueError('Insufficient volume baseline')
        effort = min(r['volume'] / base_volume, 3)
        previous_atr = statistics.mean(tr[i-15:i-1])
        result = clip((r['close'] - rows[i-1]['close']) / previous_atr) if previous_atr else 0
        location = (2*r['close']-r['high']-r['low']) / (r['high']-r['low']) if r['high'] != r['low'] else 0
        efforts.append(effort)
        results.append(result)
        locations.append(location)
    directional_effort = sum(e*r for e, r in zip(efforts, results)) / sum(efforts)
    recent_location = sum(e*r for e, r in zip(efforts[-5:], locations[-5:])) / sum(efforts[-5:])
    volume = 100 * (.7 * directional_effort + .3 * recent_location)

    # OI is retained as evidence; without migration data it is not an independent directional vote.
    score = (.60 * structure + .25 * volume) / .85
    old = 50 * (math.tanh(returns['10']/6) + math.tanh(returns['20']/10))
    state = '偏空结构' if score <= -15 else '偏多结构' if score >= 15 else '方向不清晰'
    return {
        'asOf': last['date'], 'score': score, 'state': state, 'coverage': 85,
        'oldSameData': old, 'returns': returns, 'last': last, 'atr14': atr,
        'closeChange': (last['close']/rows[-2]['close']-1)*100,
        'volumeRatio': last['volume']/statistics.median(r['volume'] for r in rows[-21:-1]),
        'oi5': (last['hold']/rows[-6]['hold']-1)*100 if rows[-6]['hold'] else None,
        'oi20': (last['hold']/rows[-21]['hold']-1)*100 if rows[-21]['hold'] else None,
        'high20': high20, 'low20': low20, 'highDirection': high_dir, 'lowDirection': low_dir,
        'pivots': pivots, 'bars': rows[-30:],
        'components': {
            'structure': {'score': structure, 'weight': 60, 'actualWeight': 60/85*100,
                'parts': {'pivot': pivot_direction*100, 'channel': channel*100, 'efficiency': efficiency*100}},
            'volume': {'score': volume, 'weight': 25, 'actualWeight': 25/85*100,
                'parts': {'effort': directional_effort*100, 'closeLocation': recent_location*100}},
            'oi': {'score': None, 'weight': 15, 'actualWeight': 0,
                   'reason': '缺少全品种及新旧主力持仓对照，迁仓影响未排除；仅展示，不计分'}
        }
    }


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Offline research score for SC/AU/AG; no CTA writes')
    parser.add_argument('--csv', type=Path, required=True)
    parser.add_argument('--contract', required=True)
    parser.add_argument('--as-of', required=True, help='YYYY-MM-DD completed trading date')
    parser.add_argument('--calendar', type=Path, required=True, help='JSON array of exchange trading dates; not inferred from prices')
    args = parser.parse_args()
    contract = args.contract.upper()
    if not re.fullmatch(r'(SC|AU|AG)\d{4}', contract):
        parser.error('Only explicit SC/AU/AG monthly contracts are supported')
    date.fromisoformat(args.as_of)
    result = calculate(load_rows(args.csv), args.as_of, json.loads(args.calendar.read_text(encoding='utf-8-sig')))
    result.update(contract=contract, status='research_sample', sourceConflict=None,
                  notice='未核对跨源报价及截图，不写入正式CTA；不可由输入K线反推交易日历。')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
