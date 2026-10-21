# -*- coding: utf-8 -*-
"""美股与美债仪表盘 · 日频数据采集管线
=================================================================
调度：美股交易日收盘后（北京时间周二至周六 07:00，WorkBuddy 自动化）
产出：futures-workstation(部署仓)/us-market/data/snapshots/YYYYMMDD.json
      + dashboard-meta.json 日期索引
口径：快照日期 = 美东交易日（Yahoo 标普500 最近交易日）
纪律：
  - 全部 HTTP 20s 超时 + 2 次重试（对齐主站 fetchWithRetry 规范）
  - 缺失数据一律 None（前端显示「—」），绝不虚构；notes 写明口径来源
  - 当日快照已存在 → 幂等跳过（--force 强制重建）
依赖：仅标准库 + vendor/xlrd（ACM 期限溢价 .xls 解析）
用法：python scripts/fetch_us_market_daily.py [--force] [--out-dir PATH]
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = REPO_ROOT.parent
DEPLOY_DATA = WORKSPACE / "futures-workstation-deploy2" / "us-market" / "data"
VENDOR = Path(__file__).resolve().parent / "vendor"
if VENDOR.exists():
    sys.path.insert(0, str(VENDOR))

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) us-market-pipeline/1.0"}
CN_TZ = timezone(timedelta(hours=8))

# ---------------------------------------------------------------- 标的清单
INDICES = [  # (yahoo, key, 中文名)
    ("^GSPC", "SPX", "标普500"),
    ("^IXIC", "IXIC", "纳斯达克综指"),
    ("^NDX", "NDX", "纳斯达克100"),
    ("^DJI", "DJI", "道琼斯"),
    ("^RUT", "RUT", "罗素2000"),
]
CROSS = [
    ("^VIX", "VIX", "恐慌指数VIX"),
    ("DX-Y.NYB", "DXY", "美元指数"),
    ("GC=F", "GOLD", "COMEX黄金"),
    ("CL=F", "WTI", "WTI原油"),
]
SECTORS = [  # 11 只 SPDR（GICS 一级）
    ("XLK", "信息技术"), ("XLC", "通信服务"), ("XLY", "非必需消费"),
    ("XLP", "必需消费"), ("XLE", "能源"), ("XLV", "医疗保健"),
    ("XLF", "金融"), ("XLI", "工业"), ("XLB", "材料"),
    ("XLRE", "房地产"), ("XLU", "公用事业"),
]
MAG7 = [("AAPL", "苹果"), ("MSFT", "微软"), ("NVDA", "英伟达"), ("AMZN", "亚马逊"),
        ("GOOGL", "Alphabet"), ("META", "Meta"), ("TSLA", "特斯拉")]
AI_THEMES = {  # AI 科技子主题（等权篮子）
    "semis": ("AI半导体", [("NVDA", "英伟达"), ("AVGO", "博通"), ("AMD", "AMD"),
                          ("MRVL", "迈威尔"), ("MU", "美光"), ("TSM", "台积电"), ("ARM", "Arm")]),
    "cloud": ("AI云与软件", [("MSFT", "微软"), ("ORCL", "甲骨文"), ("PLTR", "Palantir"),
                           ("CRM", "Salesforce"), ("NOW", "ServiceNow"), ("SNOW", "Snowflake")]),
    "infra": ("AI基建与电力", [("ANET", "Arista网络"), ("DELL", "戴尔"), ("SMCI", "超微电脑"),
                             ("VST", "Vistra"), ("CEG", "Constellation能源"), ("GEV", "GE Vernova")]),
}
US_POPULATION = 347_000_000  # Census 2025 口径静态估算，note 中标注

# ---------------------------------------------------------------- HTTP
def http_get(url: str, timeout: int = 20, retries: int = 2) -> bytes:
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.2 * (attempt + 1))
    raise RuntimeError(f"GET failed after {retries + 1} tries: {url} :: {last}")

def http_json(url: str) -> dict:
    return json.loads(http_get(url).decode("utf-8", "replace"))

# ---------------------------------------------------------------- Yahoo 行情
def yahoo_daily(symbol: str, rng: str = "1y") -> list[tuple[str, float]]:
    """返回 [(YYYY-MM-DD, close)] 升序；失败返回 []。"""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
           f"?range={rng}&interval=1d&includePrePost=false")
    try:
        d = http_json(url)
        res = d["chart"]["result"][0]
        ts = res["timestamp"]
        closes = res["indicators"]["quote"][0]["close"]
        out = []
        for t, c in zip(ts, closes):
            if c is None:
                continue
            dt = datetime.fromtimestamp(t, tz=timezone.utc).astimezone(
                timezone(timedelta(hours=-4)))  # 美东夏令时近似；仅取日期
            out.append((dt.strftime("%Y-%m-%d"), float(c)))
        # 同日去重（保留最后一条）
        dedup = {}
        for k, v in out:
            dedup[k] = v
        return sorted(dedup.items())
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] yahoo {symbol}: {e}", flush=True)
        return []

def pct(now: float, then: float | None) -> float | None:
    if then is None or then == 0 or now is None:
        return None
    return round((now / then - 1) * 100, 2)

def ret_n(series: list[tuple[str, float]], n: int) -> float | None:
    if len(series) < n + 1:
        return None
    return pct(series[-1][1], series[-1 - n][1])

def ticker_block(series: list[tuple[str, float]], spx20: float | None, spark: int = 0) -> dict:
    if not series:
        return {"price": None, "d1": None, "d5": None, "d20": None, "d60": None, "rs20": None}
    d20 = ret_n(series, 20)
    block = {
        "price": round(series[-1][1], 2),
        "d1": ret_n(series, 1),
        "d5": ret_n(series, 5),
        "d20": d20,
        "d60": ret_n(series, 60),
        "rs20": round(d20 - spx20, 2) if (d20 is not None and spx20 is not None) else None,
    }
    if spark:
        block["spark"] = [round(v, 2) for _, v in series[-spark:]]
    return block

# ---------------------------------------------------------------- 财政部
def treasury_curve_csv(year: int, real: bool = False) -> dict[str, dict]:
    """{ 'MM/DD/YYYY': {tenor: float} }"""
    kind = "daily_treasury_real_yield_curve" if real else "daily_treasury_yield_curve"
    url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
           f"daily-treasury-rates.csv/{year}/all?type={kind}"
           f"&field_tdr_date_value={year}&page&_format=csv")
    text = http_get(url).decode("utf-8-sig", "replace")
    lines = [l for l in text.strip().splitlines() if l.strip()]
    import csv as _csv
    rows = list(_csv.reader(io.StringIO("\n".join(lines))))
    header, out = rows[0], {}
    for row in rows[1:]:
        if len(row) != len(header):
            continue
        rec = {}
        for h, v in zip(header[1:], row[1:]):
            try:
                rec[h] = float(v)
            except ValueError:
                rec[h] = None
        out[row[0]] = rec
    return out

def curve_on_or_before(curves: dict[str, dict], target: datetime) -> tuple[str, dict] | tuple[None, None]:
    """找 target 当天或之前最近一条曲线。键 MM/DD/YYYY。"""
    best = None
    for k in curves:
        d = datetime.strptime(k, "%m/%d/%Y")
        if d <= target and (best is None or d > best[0]):
            best = (d, k)
    if not best:
        return None, None
    return best[1], curves[best[1]]

def fetch_debt_history() -> list[dict]:
    url = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/"
           "v2/accounting/od/debt_to_penny?sort=-record_date&page[size]=260")
    data = http_json(url).get("data", [])
    return [{"date": r["record_date"], "total": float(r["tot_pub_debt_out_amt"])}
            for r in data]

def fetch_interest_expense() -> dict | None:
    """财政部 Interest Expense on the Public Debt：最新记录日全部科目
    的 fytd_expense_amt（本财年累计）求和 ≈ 年化利息支出。失败 → None。"""
    try:
        url = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/"
               "v2/accounting/od/interest_expense?sort=-record_date&page[size]=60")
        rows = http_json(url).get("data", [])
        if not rows:
            return None
        latest_date = rows[0]["record_date"]
        fy = rows[0]["record_fiscal_year"]
        total = sum(float(r["fytd_expense_amt"]) for r in rows
                    if r["record_date"] == latest_date and r["record_fiscal_year"] == fy)
        return {"value": total if total > 0 else None, "as_of": latest_date,
                "note": f"FY{fy} 财年累计利息支出（Treasury interest_expense 全科目求和）"}
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] interest_expense: {e}", flush=True)
        return None

# ---------------------------------------------------------------- ACM 期限溢价
def fetch_acm_tp10() -> dict | None:
    """NY Fed ACM 日度表 → {date, value}；失败 → None。"""
    try:
        import xlrd  # vendor
        url = "https://www.newyorkfed.org/medialibrary/media/research/data_indicators/ACMTermPremium.xls"
        raw = http_get(url, timeout=60)
        book = xlrd.open_workbook(file_contents=raw)
        sheet = book.sheet_by_name("ACM Daily")
        header = [str(sheet.cell_value(0, c)).strip() for c in range(sheet.ncols)]
        col = header.index("ACMTP10")
        for r in range(sheet.nrows - 1, 0, -1):
            v = sheet.cell_value(r, col)
            if isinstance(v, float):
                return {"date": str(sheet.cell_value(r, 0)), "value": round(v, 4)}
        return None
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] ACM TP10: {e}", flush=True)
        return None

# ---------------------------------------------------------------- 主流程
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--out-dir", default=str(DEPLOY_DATA))
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    snap_dir = out_dir / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)

    notes: list[str] = []
    print("[1/6] Yahoo 行情采集…", flush=True)
    series: dict[str, list[tuple[str, float]]] = {}
    all_tickers = ([s for s, _, _ in INDICES] + [s for s, _, _ in CROSS]
                   + [s for s, _ in SECTORS] + [s for s, _ in MAG7]
                   + [s for _, members in AI_THEMES.values() for s, _ in members])
    for sym in sorted(set(all_tickers)):
        series[sym] = yahoo_daily(sym)
        time.sleep(0.25)
    spx = series.get("^GSPC", [])
    if not spx:
        print("FATAL: 标普500 无数据，无法确定美东交易日。", flush=True)
        return 2
    trade_date = spx[-1][0]  # 美东交易日
    date_key = trade_date.replace("-", "")
    print(f"  美东交易日 = {trade_date}", flush=True)

    meta_path = out_dir / "dashboard-meta.json"
    if (snap_dir / f"{date_key}.json").exists() and not args.force:
        print(f"快照 {date_key} 已存在，幂等退出（--force 可重建）。", flush=True)
        return 0

    spx20 = ret_n(spx, 20)

    print("[2/6] 指数与跨资产速览…", flush=True)
    indices = [{"key": k, "name": n, **ticker_block(series.get(s, []), spx20, spark=20)}
               for s, k, n in INDICES]
    cross = [{"key": k, "name": n, **ticker_block(series.get(s, []), None, spark=20)}
             for s, k, n in CROSS]

    print("[3/6] 板块热力与轮动…", flush=True)
    sector_grid = [{"ticker": s, "name": n, **ticker_block(series.get(s, []), spx20)}
                   for s, n in SECTORS]
    roll_dates = [d for d, _ in spx[-5:]]
    sector_roll = {"dates": roll_dates, "rows": []}
    for s, n in SECTORS:
        hist = dict(series.get(s, []))
        cells = []
        for i, d in enumerate(roll_dates):
            prev = hist.get(spx[-5:][i - 1][0]) if i > 0 else None
            # 5 日窗口之前的一日收盘作为首日基准
            if i == 0:
                idx = [j for j, (dd, _) in enumerate(series.get(s, [])) if dd == d]
                prev = series[s][idx[0] - 1][1] if idx and idx[0] > 0 else None
            cur = hist.get(d)
            cells.append(pct(cur, prev) if (cur and prev) else None)
        sector_roll["rows"].append({"ticker": s, "name": n, "cells": cells})

    print("[4/6] 七巨头与 AI 科技股…", flush=True)
    mag7 = [{"ticker": s, "name": n, **ticker_block(series.get(s, []), spx20, spark=20)}
            for s, n in MAG7]
    # ai_stocks 收录全部主题成员（含 NVDA/MSFT 等同时属七巨头者，前端按 ticker 合并）
    ai_stocks = [{"ticker": s, "name": n, "theme": theme_key,
                  **ticker_block(series.get(s, []), spx20)}
                 for theme_key, (_, members) in AI_THEMES.items() for s, n in members]
    themes = []
    for theme_key, (theme_name, members) in AI_THEMES.items():
        blocks = [ticker_block(series.get(s, []), spx20) for s, _ in members]
        d5s = [b["d5"] for b in blocks if b["d5"] is not None]
        d20s = [b["d20"] for b in blocks if b["d20"] is not None]
        up = sum(1 for b in blocks if b["d20"] is not None and b["d20"] > 0)
        themes.append({
            "key": theme_key, "name": theme_name,
            "members": [s for s, _ in members],
            "d5": round(sum(d5s) / len(d5s), 2) if d5s else None,
            "d20": round(sum(d20s) / len(d20s), 2) if d20s else None,
            "up20_count": up, "member_count": len(members),
        })
    themes.sort(key=lambda t: (t["d5"] is None, -(t["d5"] or 0)))

    print("[5/6] 美债：时钟 + 收益率曲线 + 三因子…", flush=True)
    debt_hist, interest, acm = [], None, None
    try:
        debt_hist = fetch_debt_history()
    except Exception as e:  # noqa: BLE001
        notes.append(f"债务时钟：Treasury Fiscal Data 获取失败（{e}），本日显示「—」")
    interest = fetch_interest_expense()
    if interest and interest.get("value") is None:
        interest = None
    if interest is None:
        notes.append("年净利息支出：Treasury interest_expense 端点不可用，显示「—」")

    debt_block = None
    if debt_hist:
        latest = debt_hist[0]
        recent = debt_hist[:30]
        per_day = (recent[0]["total"] - recent[-1]["total"]) / max(len(recent) - 1, 1)
        debt_block = {
            "total": latest["total"], "as_of": latest["date"],
            "per_second_rate": round(per_day / 86400, 2),
            "per_capita": round(latest["total"] / US_POPULATION, 0),
            "population_note": f"人口按 {US_POPULATION / 1e8:.2f} 亿静态估算（Census 2025 口径）",
            "interest_expense": interest,
            "history": [{"date": r["date"], "total": r["total"]} for r in reversed(debt_hist)],
        }
        notes.append("债务/GDP：GDP 需 FRED 季度序列，当前 FRED 维护中，显示「—」")

    curves, curves_real = {}, {}
    for yr in (datetime.now(CN_TZ).year - 1, datetime.now(CN_TZ).year):
        try:
            curves.update(treasury_curve_csv(yr))
            curves_real.update(treasury_curve_csv(yr, real=True))
        except Exception as e:  # noqa: BLE001
            notes.append(f"财政部收益率曲线 {yr}：获取失败（{e}）")
    if curves:
        latest_date = max(curves, key=lambda k: datetime.strptime(k, "%m/%d/%Y"))
        lt = datetime.strptime(latest_date, "%m/%d/%Y")
        d1w, c1w = curve_on_or_before(curves, lt - timedelta(days=7))
        d1m, c1m = curve_on_or_before(curves, lt - timedelta(days=30))
        d1y, c1y = curve_on_or_before(curves, lt - timedelta(days=365))
        acm = fetch_acm_tp10()
        if acm is None:
            notes.append("期限溢价：NY Fed ACM 获取失败，三因子中的期限溢价显示「—」")

        def curve_obj(dkey, c):
            if not c:
                return None
            tenors = [t for t in ("1 Mo", "2 Mo", "3 Mo", "4 Mo", "6 Mo", "1 Yr", "2 Yr",
                                  "3 Yr", "5 Yr", "7 Yr", "10 Yr", "20 Yr", "30 Yr") if t in c]
            return {"date": dkey, "tenors": tenors,
                    "values": [c.get(t) for t in tenors]}

        def series_of(tenor: str, days: int, src: dict | None = None) -> list[list]:
            src = src if src is not None else curves
            pts = sorted(((datetime.strptime(k, "%m/%d/%Y"), v.get(tenor))
                          for k, v in src.items() if v.get(tenor) is not None))
            return [[d.strftime("%Y-%m-%d"), v] for d, v in pts[-days:]]

        nom10 = curves[latest_date].get("10 Yr")
        nom2 = curves[latest_date].get("2 Yr")
        nom3m = curves[latest_date].get("3 Mo")
        real10 = None
        if curves_real:
            rd = max(curves_real, key=lambda k: datetime.strptime(k, "%m/%d/%Y"))
            real10 = curves_real[rd].get("10 YR")
        breakeven = round(nom10 - real10, 2) if (nom10 is not None and real10 is not None) else None
        # 三因子 60 日历史（名义/实际/盈亏平衡）
        real_map = {datetime.strptime(k, "%m/%d/%Y").strftime("%Y-%m-%d"): v.get("10 YR")
                    for k, v in curves_real.items() if v.get("10 YR") is not None}
        nom_hist = series_of("10 Yr", 60)
        factor_hist = {
            "nominal": nom_hist,
            "real": [[d, real_map[d]] for d, _ in nom_hist if d in real_map],
            "breakeven": [[d, round(v - real_map[d], 3)] for d, v in nom_hist if d in real_map],
        }
        rates_block = {
            "curve": curve_obj(latest_date, curves[latest_date]),
            "curve_1w": curve_obj(d1w, c1w), "curve_1m": curve_obj(d1m, c1m),
            "curve_1y": curve_obj(d1y, c1y),
            "spreads": {
                "s2s10": round(nom10 - nom2, 2) if (nom10 is not None and nom2 is not None) else None,
                "s3m10": round(nom10 - nom3m, 2) if (nom10 is not None and nom3m is not None) else None,
                "inverted": bool(nom10 is not None and nom2 is not None and nom10 < nom2),
            },
            "hist_10y": series_of("10 Yr", 260),
            "hist_2y": series_of("2 Yr", 260),
            "real10": real10, "breakeven10": breakeven,
            "term_premium10": acm,
            "factor_hist": factor_hist,
        }
    else:
        rates_block = None
        notes.append("财政部收益率曲线整体不可用，美债篇 B2/B3 显示「—」")

    print("[6/6] 组装快照…", flush=True)
    snapshot = {
        "date": date_key,
        "date_display": trade_date,
        "generated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "meta_chips": ["美股", "美债", "AI科技", "日频复盘"],
        "notes": notes,
        "market": {"indices": indices, "cross": cross},
        "sectors": {"grid": sector_grid, "roll": sector_roll},
        "ai_tech": {"mag7": mag7, "stocks": ai_stocks, "themes": themes},
        "debt": debt_block,
        "rates": rates_block,
        "calls": None,  # 研判由后续流程补充，前端显示占位
    }
    (snap_dir / f"{date_key}.json").write_text(
        json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    dates = sorted((p.stem for p in snap_dir.glob("*.json")), reverse=True)
    meta_path.write_text(json.dumps(
        {"generatedAt": datetime.now(CN_TZ).isoformat(timespec="seconds"), "dates": dates},
        ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"ok": True, "date": date_key, "dates": len(dates),
                      "notes": len(notes)}, ensure_ascii=False), flush=True)
    return 0

if __name__ == "__main__":
    sys.exit(main())
