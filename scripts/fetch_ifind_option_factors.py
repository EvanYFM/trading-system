# -*- coding: utf-8 -*-
"""同花顺 iFinD 期权隐波 → OpenVLab 期权因子替代（数据源迁移 2026-09-22）。

背景：CTA 因子 demo 的 option 维度（build_cta_factor_demo.load_option_rows）消费
data/openvlab_option_factors_<date>.csv（symbol,status,implied_vol,realized_vol,
skew,iv_percentile,skew_percentile）。该文件此前依赖 OpenVLab 截图手动转录，
data/ 下从未有成功入库记录（option 维度长期缺失）。iFinD 可查期权合约隐含波动率
的日频历史序列 → 本脚本替代截图链路。

上游：Agent 在会话中对每个期权品种调用 get_security_indicators（market=期货期权）：
    1) ATM 看涨期权合约 60 日隐含波动率序列 → 落盘 call 键
    2) ATM 看跌期权合约 60 日隐含波动率序列 → 落盘 put 键
    3) 标的主力/主连 60 日收盘序列 → 落盘 underlying 键
存为 data/ifind_raw/option_iv/<SYM>_<date>.json：
    {"call": {"rows": [{"日期": ..., "隐含波动率": ...}, ...]},
     "put": {"rows": [...]}, "underlying": {"rows": [{"日期": ..., "收盘价": ...}]}}

计算口径：
    implied_vol = 当日 ATM call/put IV 均值（小数 → 百分比 ×100）
    realized_vol = 标的 20 日对数收益 std × sqrt(252) × 100
    skew = ATM call IV − ATM put IV（平值偏度；若与 OpenVLab 截图历史口径符号
           相反，会在首次对比时暴露——handoff 记录了校验步骤）
    iv_percentile / skew_percentile = 当日值在其 60 日经验分布中的百分位

用法：
    REPORT_DATE=20260921 python scripts/fetch_ifind_option_factors.py
"""
from __future__ import annotations

import csv
import json
import math
import os
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
RUN_DATE = os.environ.get("REPORT_DATE", "").strip()
RAW_DIR = ROOT / "data" / "ifind_raw" / "option_iv"

CSV_COLUMNS = [
    "symbol", "status", "implied_vol", "realized_vol", "skew",
    "iv_percentile", "skew_percentile", "source", "source_date",
]


def to_float(value: object) -> float | None:
    text = str(value).replace(",", "").replace("%", "").strip()
    if text in ("", "\t", "--", "None"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def norm_key(key: str) -> str:
    return re.sub(r"[_\s]", "", str(key)).upper()


def extract_rows(payload: object) -> list[dict]:
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        for key in ("rows", "data", "list", "records", "table", "answer"):
            inner = payload.get(key)
            if isinstance(inner, list):
                return [r for r in inner if isinstance(r, dict)]
            if isinstance(inner, dict):
                result = extract_rows(inner)
                if result:
                    return result
            if isinstance(inner, str) and key == "answer" and "|" in inner:
                return parse_markdown_table(inner)
    return []


def parse_markdown_table(text: str) -> list[dict]:
    rows: list[dict] = []
    header: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        if not header:
            header = cells
            continue
        if len(cells) == len(header):
            rows.append(dict(zip(header, cells)))
    return rows


def day_of(row: dict) -> str:
    flat = {norm_key(k): v for k, v in row.items()}
    for cand in ("日期", "DATETIME", "DATE", "TRADINGDAY", "时间", "DATA_DATE"):
        if cand in flat:
            day = re.sub(r"[^\d]", "", str(flat[cand]))[:8]
            if len(day) == 8:
                return day
    return ""


def iv_series(rows: list[dict]) -> list[tuple[str, float]]:
    """[(day, iv_percent)]，非交易日（空值）剔除。"""
    series: list[tuple[str, float]] = []
    for row in rows:
        day = day_of(row)
        flat = {norm_key(k): v for k, v in row.items()}
        raw = None
        for cand in ("隐含波动率", "IMPLIEDVOLATILITY", "IV", "IMPLIEDVOL"):
            if cand in flat:
                raw = to_float(flat[cand])
                break
        if len(day) == 8 and raw is not None:
            # iFinD 返回小数（0.1496 = 14.96%）或百分比数值，>1 视为已是百分比
            series.append((day, raw * 100 if raw < 1 else raw))
    series.sort(key=lambda item: item[0])
    return series


def close_series(rows: list[dict]) -> list[tuple[str, float]]:
    series: list[tuple[str, float]] = []
    for row in rows:
        day = day_of(row)
        flat = {norm_key(k): v for k, v in row.items()}
        raw = None
        for cand in ("收盘价", "CLOSE", "CLOSEPRICE", "SPJ"):
            if cand in flat:
                raw = to_float(flat[cand])
                break
        if len(day) == 8 and raw is not None:
            series.append((day, raw))
    series.sort(key=lambda item: item[0])
    return series


def percentile_of(value: float, history: list[float]) -> float | None:
    """当日值在历史分布中的经验百分位（含当日，与常见分位定义一致）。"""
    if len(history) < 10:
        return None
    below = sum(1 for x in history if x <= value)
    return round(below / len(history) * 100)


def realized_vol_percent(closes: list[float], window: int = 20) -> float | None:
    if len(closes) <= window:
        return None
    returns = [
        math.log(closes[i] / closes[i - 1])
        for i in range(len(closes) - window, len(closes))
        if closes[i - 1] > 0
    ]
    if len(returns) < window:
        return None
    mean = sum(returns) / len(returns)
    var = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    return round(math.sqrt(var) * math.sqrt(252) * 100, 2)


def main() -> None:
    global RUN_DATE
    if not RAW_DIR.is_dir():
        print(f"[error] 未找到原始目录 {RAW_DIR}")
        print("        请先在会话中调用 ifind get_security_indicators 拉取 ATM 期权 IV 序列")
        print("        并落盘为 data/ifind_raw/option_iv/<SYM>_<date>.json（call/put/underlying 三键）")
        sys.exit(2)
    files = sorted(RAW_DIR.glob(f"*_{RUN_DATE}.json")) or sorted(RAW_DIR.glob("*.json"))
    if not files:
        print("[error] 原始目录为空")
        sys.exit(2)

    out_rows: list[dict] = []
    for path in files:
        match = re.match(r"([A-Za-z0-9]+)_\d{8}", path.stem)
        symbol = match.group(1).upper() if match else path.stem.upper()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[warn] {path.name} 解析失败: {exc}")
            continue

        call_series = iv_series(extract_rows(payload.get("call")))
        put_series = iv_series(extract_rows(payload.get("put")))
        under_series = close_series(extract_rows(payload.get("underlying")))
        if not call_series or not put_series:
            print(f"[warn] {symbol}: call/put IV 序列缺失，跳过")
            continue

        call_map = dict(call_series)
        put_map = dict(put_series)
        common_days = sorted(set(call_map) & set(put_map))
        if not common_days:
            print(f"[warn] {symbol}: call/put 无共同交易日")
            continue
        last_day = common_days[-1]

        # skew 历史序列（平值偏度：call IV − put IV）
        skew_history = [round(call_map[d] - put_map[d], 4) for d in common_days]
        iv_call_history = [call_map[d] for d in common_days]
        iv_put_history = [put_map[d] for d in common_days]
        # IV 均值序列（近似平值 IV 历史）
        iv_avg_history = [(c + p) / 2 for c, p in zip(iv_call_history, iv_put_history)]

        implied_vol = round((call_map[last_day] + put_map[last_day]) / 2, 2)
        skew = round(skew_history[-1], 2)
        realized = realized_vol_percent([c for _, c in under_series]) if under_series else None
        iv_pct = percentile_of(iv_avg_history[-1], iv_avg_history)
        skew_pct = percentile_of(skew_history[-1], skew_history)

        status = "OK" if (skew_pct is not None) else "PARTIAL"
        out_rows.append({
            "symbol": symbol,
            "status": status,
            "implied_vol": implied_vol,
            "realized_vol": realized if realized is not None else "",
            "skew": skew,
            "iv_percentile": iv_pct if iv_pct is not None else "",
            "skew_percentile": skew_pct if skew_pct is not None else "",
            "source": "同花顺iFinD期权隐波序列（ATM平值口径）",
            "source_date": f"{last_day[:4]}-{last_day[4:6]}-{last_day[6:]}",
        })

    if not out_rows:
        print("[error] 未生成任何期权因子行")
        sys.exit(2)
    out_path = ROOT / "data" / f"openvlab_option_factors_{RUN_DATE}.csv"
    with out_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(out_rows)
    print(f"out={out_path} | 品种 {len(out_rows)}（OK {sum(1 for r in out_rows if r['status']=='OK')}）")


if __name__ == "__main__":
    main()
