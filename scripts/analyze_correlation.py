# -*- coding: utf-8 -*-
"""品种间日涨跌幅相关性分析。

用法
----
    python scripts/analyze_correlation.py                    # 默认 SC vs P/RU/NR，近 30 日
    python scripts/analyze_correlation.py --days 60 --base SC --peers P,RU,NR,BU

口径说明（读结果前必须知道）
--------------------------
1. 收益 = 快照 quote.close 的日对数收益。同一窗口内若主力合约切换，跨月价差
   会被算成收益，因此脚本会统计窗口内的合约变化并在结果里标注。
2. 相关系数默认用 Pearson（线性相关，受极端值影响大），同时给 Spearman
   （秩相关，抗异常值）与 R²（可解释方差比例）。
3. p 值为双尾 t 检验；n=30 时 |r| > 0.361 才在 5% 水平显著。
4. 相关系数只描述「同向变动的紧密程度」，不构成因果或可交易性结论。
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SNAPSHOT_DIRS = [
    ROOT / "output" / "research_dashboard" / "data" / "snapshots",
    ROOT.parent / "futures-workstation-deploy2" / "data" / "snapshots",
]


def snapshot_dir() -> pathlib.Path:
    for candidate in SNAPSHOT_DIRS:
        if candidate.is_dir() and list(candidate.glob("*.json")):
            return candidate
    raise SystemExit("找不到快照目录")


def load(days: int) -> tuple[list[str], dict[str, dict[str, tuple[float, str]]]]:
    """返回 (日期升序列表, {symbol: {date: (close, contract)}})，只取最后 days+1 个快照。"""
    files = sorted(snapshot_dir().glob("*.json"))[-(days + 1):]
    dates: list[str] = []
    table: dict[str, dict[str, tuple[float, str]]] = {}
    for path in files:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        date = str(snapshot.get("date") or path.stem)
        dates.append(date)
        for item in snapshot.get("instruments", []):
            quote = item.get("quote") or {}
            close = quote.get("close")
            if close is None:
                continue
            table.setdefault(item["symbol"], {})[date] = (float(close), str(quote.get("contract") or ""))
    return dates, table


def log_returns(dates: list[str], series: dict[str, tuple[float, str]]) -> tuple[list[float], list[str], list[str]]:
    values: list[float] = []
    used_dates: list[str] = []
    contracts: set[str] = set()
    for previous, current in zip(dates, dates[1:]):
        if previous not in series or current not in series:
            continue
        left, _ = series[previous]
        right, contract = series[current]
        if left <= 0 or right <= 0:
            continue
        values.append(math.log(right / left))
        used_dates.append(current)
        contracts.add(contract)
    return values, used_dates, sorted(contracts)


def pearson(x: list[float], y: list[float]) -> float:
    n = len(x)
    mean_x, mean_y = sum(x) / n, sum(y) / n
    cov = sum((a - mean_x) * (b - mean_y) for a, b in zip(x, y))
    var_x = sum((a - mean_x) ** 2 for a in x)
    var_y = sum((b - mean_y) ** 2 for b in y)
    if var_x <= 0 or var_y <= 0:
        return float("nan")
    return cov / math.sqrt(var_x * var_y)


def ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda index: values[index])
    result = [0.0] * len(values)
    index = 0
    while index < len(order):
        end = index
        while end + 1 < len(order) and values[order[end + 1]] == values[order[index]]:
            end += 1
        average = (index + end) / 2 + 1
        for position in range(index, end + 1):
            result[order[position]] = average
        index = end + 1
    return result


def spearman(x: list[float], y: list[float]) -> float:
    return pearson(ranks(x), ranks(y))


def betacf(a: float, b: float, x: float) -> float:
    tiny = 1e-30
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 200):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-12:
            break
    return h


def betai(a: float, b: float, x: float) -> float:
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x))
    if x < (a + 1) / (a + b + 2):
        return front * betacf(a, b, x) / a
    return 1.0 - front * betacf(b, a, 1 - x) / b


def p_value(r: float, n: int) -> float:
    """双尾 t 检验。"""
    if n < 3 or not math.isfinite(r) or abs(r) >= 1:
        return 0.0
    df = n - 2
    t = r * math.sqrt(df / (1 - r * r))
    return betai(df / 2, 0.5, df / (df + t * t))


def std(values: list[float]) -> float:
    n = len(values)
    mean = sum(values) / n
    return math.sqrt(sum((value - mean) ** 2 for value in values) / (n - 1))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--base", default="SC")
    parser.add_argument("--peers", default="P,RU,NR")
    args = parser.parse_args()

    dates, table = load(args.days)
    base_series = table.get(args.base)
    if not base_series:
        raise SystemExit(f"快照里没有 {args.base}")
    base_returns, base_dates, base_contracts = log_returns(dates, base_series)
    print(f"基准 {args.base}：{base_dates[0]} → {base_dates[-1]}，{len(base_returns)} 个日收益，"
          f"合约 {','.join(base_contracts) or '未知'}")
    print(f"基准日波动 {std(base_returns) * 100:.2f}%，累计 {sum(base_returns) * 100:+.2f}%")
    print()
    header = f"{'品种':<6}{'n':>4}{'Pearson':>10}{'Spearman':>10}{'R²':>8}{'beta':>8}{'p值':>9}{'累计':>9}{'合约':>14}"
    print(header)
    print("-" * 78)
    rows = []
    for symbol in [item.strip().upper() for item in args.peers.split(",") if item.strip()]:
        series = table.get(symbol)
        if not series:
            print(f"{symbol:<6}  快照缺失")
            continue
        values, used_dates, contracts = log_returns(dates, series)
        # 只保留两边都有的日期
        paired_base, paired_peer = [], []
        peer_map = dict(zip(used_dates, values))
        for date, value in zip(base_dates, base_returns):
            if date in peer_map:
                paired_base.append(value)
                paired_peer.append(peer_map[date])
        n = len(paired_base)
        r = pearson(paired_base, paired_peer)
        rho = spearman(paired_base, paired_peer)
        var_base = sum((v - sum(paired_base) / n) ** 2 for v in paired_base)
        beta = (sum((a - sum(paired_base) / n) * (b - sum(paired_peer) / n) for a, b in zip(paired_base, paired_peer)) / var_base) if var_base else float("nan")
        cumulative = sum(paired_peer) * 100
        print(f"{symbol:<6}{n:>4}{r:>10.4f}{rho:>10.4f}{r * r:>8.4f}{beta:>8.3f}"
              f"{p_value(r, n):>9.5f}{cumulative:>8.2f}%{','.join(contracts)[:14]:>14}")
        rows.append({"symbol": symbol, "n": n, "pearson": round(r, 4), "spearman": round(rho, 4),
                     "r2": round(r * r, 4), "beta": round(beta, 3), "p": round(p_value(r, n), 5),
                     "cumulativePct": round(cumulative, 2), "contracts": contracts})
    print()
    threshold = 0.361
    print(f"参考：n=30 时 |r| ≥ {threshold:.3f} 才是 5% 显著（双尾）。")
    out = ROOT / "output" / "research_notes" / f"correlation_{args.base.lower()}_{args.days}d.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"base": args.base, "days": args.days, "window": [base_dates[0], base_dates[-1]],
                               "baseContracts": base_contracts, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"out={out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())