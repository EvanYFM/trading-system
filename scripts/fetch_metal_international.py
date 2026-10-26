# -*- coding: utf-8 -*-
"""取黄金、白银的内外盘价差，写入基本面事实表。

为什么只做外盘价差、不做期限结构
--------------------------------
2026-10-26 审计建议给贵金属补「内外盘价差、期限结构、实际利率与美元背景」。
逐项核对现有数据管线后：
- 内外盘价差：可取（Yahoo COMEX 主力 + 中行美元折算价 + 本站沪金/沪银收盘）
- 期限结构：**不可取**。Fiona 原始留档每品种只返回一个合约（87 行 / 87 品种，
  无一品种有两个以上合约），现有管线没有多合约价差来源。不臆造。
- 实际利率与美元：属于宏观站口径，本站不重复取数。

口径说明
--------
外盘折算按 1 金衡盎司 = 31.1035 克。
沪金报价 元/克，沪银报价 元/千克。
价差 = 沪金（沪银）收盘 − 外盘折算价，正值表示内盘升水。

输出
----
data/metal_international_<YYYYMMDD>.csv，列与 mysteel 事实表对齐，
dimension 固定为 international，供 build 侧的 fundamental_fact_index 读取。

任一步失败都不阻断日更：整段 try/except，失败时打印原因并写空表。
"""
from __future__ import annotations

import csv
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
BEIJING = ZoneInfo("Asia/Shanghai")
OUNCE_GRAMS = 31.1035
UA = {"User-Agent": "Mozilla/5.0"}

PRODUCTS = (
    # symbol, yahoo ticker, 名称, 内盘单位换算到 元/克 的系数, 增值税说明
    ("AU", "GC=F", "COMEX 黄金", 1.0, "沪金标准交割品免增值税"),
    ("AG", "SI=F", "COMEX 白银", 1000.0, "沪银含 13% 增值税，价差含税差成分"),  # 元/千克
)


def latest_close(ticker: str) -> float | None:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=5d&interval=1d"
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as response:
        payload = json.load(response)
    closes = payload["chart"]["result"][0]["indicators"]["quote"][0]["close"]
    values = [value for value in closes if value is not None]
    return float(values[-1]) if values else None


def usd_cny() -> tuple[float, str] | None:
    """中行折算价（100 外币兑人民币）。"""
    try:
        import akshare as ak
    except ImportError:
        return None
    today = datetime.now(BEIJING).strftime("%Y%m%d")
    frame = ak.currency_boc_sina(symbol="美元", start_date=today, end_date=today)
    if frame is None or frame.empty:
        return None
    row = frame.iloc[-1]
    rate = row.get("中行折算价")
    if rate is None or rate != rate:      # NaN
        return None
    return float(rate) / 100.0, str(row.get("日期"))


def shfe_close(report_date: str, symbol: str) -> float | None:
    path = DATA_DIR / f"fiona_main_quotes_{report_date}.csv"
    if not path.is_file():
        return None
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if str(row.get("symbol", "")).upper() == symbol:
                try:
                    return float(row.get("close", ""))
                except (TypeError, ValueError):
                    return None
    return None


def main() -> None:
    report_date = os.environ.get("REPORT_DATE", "").strip() or datetime.now(BEIJING).strftime("%Y%m%d")
    iso = f"{report_date[:4]}-{report_date[4:6]}-{report_date[6:]}"
    out = DATA_DIR / f"metal_international_{report_date}.csv"
    fields = ["symbol", "dimension", "metric", "value", "unit", "source_date", "status", "frequency", "source", "source_url"]

    fx = None
    try:
        fx = usd_cny()
    except Exception as exc:                      # noqa: BLE001 — 取数失败不应阻断日更
        print(f"[warn] 汇率获取失败：{type(exc).__name__}: {exc}")

    rows: list[dict[str, str]] = []
    if fx is None:
        print("[warn] 无汇率，跳过内外盘价差")
    else:
        rate, fx_date = fx
        for symbol, ticker, name, scale, vat_note in PRODUCTS:
            try:
                outer_usd = latest_close(ticker)
            except Exception as exc:              # noqa: BLE001
                print(f"[warn] {name} 取价失败：{type(exc).__name__}")
                continue
            inner = shfe_close(report_date, symbol)
            if outer_usd is None or inner is None:
                print(f"[warn] {symbol} 缺价，跳过（外盘 {outer_usd} / 内盘 {inner}）")
                continue
            implied = outer_usd * rate / OUNCE_GRAMS * scale
            spread = inner - implied
            rows.append({
                "symbol": symbol,
                "dimension": "international",
                "metric": f"内外盘价差（内盘收盘 − 外盘折算）；{vat_note}",
                "value": f"{spread:.2f}",
                "unit": "元/克" if symbol == "AU" else "元/千克",
                "source_date": iso,
                "status": "OK",
                "frequency": "日",
                "source": f"{name} {outer_usd:.2f} 美元/盎司 × 中行折算价 {rate:.4f}（{fx_date}）",
                "source_url": f"https://finance.yahoo.com/quote/{ticker}",
            })
            print(f"[info] {symbol} 内盘 {inner:.2f} / 外盘折算 {implied:.2f} → 价差 {spread:+.2f}（{spread / inner * 100:+.2f}%）| {vat_note}")

    with out.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print(f"out={out} | 行 {len(rows)}")


if __name__ == "__main__":
    sys.exit(main())