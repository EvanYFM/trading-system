# -*- coding: utf-8 -*-
"""欧线观察数据抓取与历史沉淀（2026-12-25）。

无密钥纯 Python HTTP 抓取：
1. 上海航运交易所官网当期精确值：SCFIS（欧洲/美西，点）与 GCSP 班轮准班率（月度）。
   注：官网多期接口需登录，故 SCFIS 历史在本地 `data/ec_index_history.csv` 逐期追加沉淀；
   若官网当期值更新则自动并入 CSV（永不删除既有历史行，不以空值覆盖有效值）。
2. Drewry 公开页面摘要：东西干线空班占比（周更摘要）与红海/苏伊士通行评论（隔周公开摘要）。
   正则匹配不到时保留上次缓存并在 dataQuality 标注，绝不编数字。
3. Fiona 公开 HTTP MCP（https://track.finoview.com.cn/...）：
   - get_tradable_futures_contracts + get_futures_contract_info_table：合约列表与最后交易日
   - get_futures_timeseries_quotes(contract=...)：逐合约精确日线（避开 get_futures_dominant_quotes
     在 EC 上的标签与价格错位 bug）
   - get_futures_snapshot_quotes(contract=...)：盘中/最新实时快照（独立字段展示，不进历史收盘价）

可选 `--ifind-scfi-file <path>`：导入日更代理通过 iFinD MCP `fetch_edb` 拉取的 SCFI 欧洲序列
（支持 Markdown 表格文本 `|2026-12-18|3049|` 或 CSV `date,value`），用于周度刷新 SCFI 历史。

输出：`data/ec_observation.json`（原料，build 时由 scripts/ec_observation.py 纯函数转成 snapshot.ec）。

用法：
  REPORT_DATE=20261224 python scripts/fetch_ec_observation.py
  REPORT_DATE=20261225 python scripts/fetch_ec_observation.py --ifind-scfi-file tmp/ifind_scfi.md
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from ec_observation import (  # noqa: E402
    DREWRY_CANCELLED_URL,
    DREWRY_REDSEA_URL,
    SSE_GCSP_URL,
    SSE_SCFIS_URL,
    iso_date,
    parse_drewry_cancelled,
    parse_drewry_redsea,
    parse_sse_gcspi,
    parse_sse_scfis,
    to_float,
)

BEIJING = ZoneInfo("Asia/Shanghai")
DATA_DIR = ROOT / "data"
HISTORY_CSV = DATA_DIR / "ec_index_history.csv"
RAW_OUT = DATA_DIR / "ec_observation.json"
FIONA_MCP_URL = os.environ.get("FIONA_MCP_URL", "https://track.finoview.com.cn/fiona/mcp/futures_market_data")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

HISTORY_COLUMNS = ["index_code", "date", "value", "unit", "source", "source_url"]


def fetch_text(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def mcp_call(tool: str, arguments: dict, retries: int = 3) -> dict:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}).encode("utf-8")
    last_err = None
    for _ in range(retries):
        try:
            req = urllib.request.Request(
                FIONA_MCP_URL, data=body, method="POST",
                headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read().decode("utf-8", "replace")
            payload = None
            for line in raw.splitlines():
                if line.startswith("data: "):
                    try:
                        payload = json.loads(line[6:])
                    except json.JSONDecodeError:
                        continue
            if payload is None:
                payload = json.loads(raw)
            if "error" in payload:
                raise RuntimeError(str(payload["error"])[:160])
            result = payload.get("result", {})
            if "structuredContent" not in result:
                raise RuntimeError(f"{tool} 缺少 structuredContent")
            return result["structuredContent"]
        except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
            last_err = exc
    raise RuntimeError(f"{tool} 调用失败: {last_err}")


def rows_as_dicts(block: dict) -> list[dict]:
    cols = block.get("columns") or []
    return [dict(zip(cols, row)) for row in (block.get("rows") or [])]


def pick(item: dict, *keys: str):
    for k in keys:
        v = item.get(k)
        if v is not None and str(v).strip() != "":
            return v
    return None


# ---------------------------------------------------------------- 历史 CSV


def read_history() -> dict[tuple[str, str], dict]:
    out: dict[tuple[str, str], dict] = {}
    if HISTORY_CSV.exists():
        with HISTORY_CSV.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                code = str(row.get("index_code") or "").strip()
                d = iso_date(row.get("date"))
                val = to_float(row.get("value"))
                if code and d and val is not None:
                    out[(code, d)] = {
                        "index_code": code,
                        "date": d,
                        "value": val,
                        "unit": row.get("unit") or ("点" if code.startswith("SCFIS") else "USD/TEU"),
                        "source": row.get("source") or "",
                        "source_url": row.get("source_url") or "",
                    }
    return out


def write_history(index: dict[tuple[str, str], dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    rows = [index[k] for k in sorted(index)]
    tmp = HISTORY_CSV.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HISTORY_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(HISTORY_CSV)


def upsert_rows(index: dict, code: str, rows: list[dict], unit: str, source: str, url: str) -> int:
    added = 0
    for r in rows:
        d = iso_date(r.get("date"))
        val = to_float(r.get("value"))
        if not d or val is None:
            continue
        prev = index.get((code, d))
        if prev is not None and prev["value"] == val and prev["source"] == source:
            continue
        index[(code, d)] = {"index_code": code, "date": d, "value": val, "unit": unit, "source": source, "source_url": url}
        added += 1
    return added


def series_from_index(index: dict, code: str) -> list[dict]:
    rows = [v for (c, _), v in index.items() if c == code]
    rows.sort(key=lambda r: r["date"])
    return rows


def parse_ifind_file(path: Path) -> list[dict]:
    """兼容 Markdown 表格、CSV 行。"""
    text = path.read_text(encoding="utf-8")
    out = []
    for line in text.splitlines():
        line = line.strip()
        # markdown |2026-12-18|3049| 或 |2026-12-18|3049|...|
        m = re.match(r"^\|\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{8})\s*\|\s*([\d,.]+)\s*\|", line)
        if m:
            d = iso_date(m.group(1))
            v = to_float(m.group(2))
            if d and v is not None:
                out.append({"date": d, "value": v})
            continue
        m2 = re.match(r"^(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{8})\s*,\s*([\d.]+)$", line)
        if m2:
            d = iso_date(m2.group(1))
            v = to_float(m2.group(2))
            if d and v is not None:
                out.append({"date": d, "value": v})
    if not out:
        raise ValueError(f"{path} 未解析到有效日期/数值行")
    return out


# ---------------------------------------------------------------- 主流程


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ifind-scfi-file", default=os.environ.get("EC_SCFI_IFIND_FILE", ""))
    args = parser.parse_args()

    now = datetime.now(BEIJING)
    report_date = os.environ.get("REPORT_DATE", "").strip() or now.strftime("%Y%m%d")
    if len(report_date) != 8 or not report_date.isdigit():
        raise SystemExit(f"REPORT_DATE 格式错误: {report_date}")
    report_iso = f"{report_date[:4]}-{report_date[4:6]}-{report_date[6:]}"
    fetched_at = now.isoformat(timespec="seconds")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    index = read_history()
    cached = json.loads(RAW_OUT.read_text(encoding="utf-8")) if RAW_OUT.exists() else {}
    fetch_notes: list[str] = []

    # 1. SSE SCFIS 当期精确值
    sse_scfis_meta = None
    try:
        scfis_parsed = parse_sse_scfis(fetch_text(SSE_SCFIS_URL))
        sse_scfis_meta = scfis_parsed
        if scfis_parsed.get("eu"):
            upsert_rows(
                index, "SCFIS_EU", [{"date": scfis_parsed["date"], "value": scfis_parsed["eu"]["value"]}],
                "点", "上海航运交易所（官网当期精确值）", SSE_SCFIS_URL,
            )
        if scfis_parsed.get("uswc"):
            upsert_rows(
                index, "SCFIS_USWC", [{"date": scfis_parsed["date"], "value": scfis_parsed["uswc"]["value"]}],
                "点", "上海航运交易所（官网当期精确值）", SSE_SCFIS_URL,
            )
        print(f"[info] SSE SCFIS 当期 {scfis_parsed['date']}: EU={scfis_parsed['eu']}, USWC={scfis_parsed.get('uswc')}")
    except Exception as exc:
        fetch_notes.append(f"航交所 SCFIS 官网抓取失败（{str(exc)[:80]}），沿用本地已沉淀 CSV 序列（不伪造当期值）。")
        print(f"[warn] {fetch_notes[-1]}")

    # 2. GCSP 准班率（当期未登录可抓；失败回退缓存）
    gcspi = None
    try:
        gcspi = parse_sse_gcspi(fetch_text(SSE_GCSP_URL))
        if not gcspi.get("period") or gcspi.get("euArrival") is None:
            raise ValueError("GCSP 解析缺少期数或欧洲准班率")
        gcspi["fetchedAt"] = fetched_at
    except Exception as exc:
        gcspi = cached.get("gcspi")
        fetch_notes.append(f"GCSP 准班率抓取失败（{str(exc)[:60]}），沿用上次缓存（原期数见卡片标注）。")

    # 3. Drewry 公开摘要（失败/未匹配回退缓存，由风险引擎按日期新鲜度判定是否参与评分）
    drewry_cancelled = None
    try:
        drewry_cancelled = parse_drewry_cancelled(fetch_text(DREWRY_CANCELLED_URL))
        if not drewry_cancelled:
            raise ValueError("空班摘要正则不匹配（可能页面文案变化）")
        drewry_cancelled["fetchedAt"] = fetched_at
    except Exception as exc:
        drewry_cancelled = cached.get("drewryCancelled")
        fetch_notes.append(f"Drewry 空班公开摘要本次未更新（{str(exc)[:50]}），显示上次抓取版本并标注日期。")

    drewry_redsea = None
    try:
        drewry_redsea = parse_drewry_redsea(fetch_text(DREWRY_REDSEA_URL))
        if not drewry_redsea or not drewry_redsea.get("text"):
            raise ValueError("红海绕行评论未匹配")
        drewry_redsea["fetchedAt"] = fetched_at
    except Exception as exc:
        drewry_redsea = cached.get("drewryRedSea")
        fetch_notes.append(f"Drewry 红海评论本次未更新（{str(exc)[:50]}），沿用缓存并标注原更新日。")

    # 4. SCFI：iFinD 文件可选导入；未导入则用历史 CSV（含种子），过期由引擎判定 stale
    if args.ifind_scfi_file:
        p = Path(args.ifind_scfi_file)
        if p.exists():
            try:
                parsed = parse_ifind_file(p)
                n = upsert_rows(index, "SCFI_EU", parsed, "USD/TEU", "上海航运交易所（iFinD EDB S019819263 刷新）", "https://www.sse.net.cn/index/singleIndex?indexType=scfi")
                print(f"[info] iFinD SCFI 导入 {len(parsed)} 条（新增/更新 {n} 条）")
            except Exception as exc:
                fetch_notes.append(f"iFinD SCFI 文件导入失败（{str(exc)[:60]}），沿用既有 CSV。")
        else:
            fetch_notes.append(f"未找到 iFinD SCFI 文件 {p}，沿用既有 CSV。")

    # 保证没有超前的指数期混入（写入 CSV 时也不允许写未来日期，防止污染后续历史）
    index = {k: v for k, v in index.items() if v["date"] <= report_iso}
    write_history(index)

    # 5. Fiona 逐合约数据（报告日之后的合约不取；日线只保留 <= report_date）
    tradable = []
    for d_arg in (report_date, report_iso):
        try:
            block = mcp_call("get_tradable_futures_contracts", {"date": d_arg, "symbol": "EC", "limit": 50})
            tradable = rows_as_dicts(block)
            if tradable:
                break
        except Exception as exc:
            last_t_err = exc
    contracts_meta: list[dict] = []
    if tradable:
        for r in tradable:
            code = str(pick(r, "合约代码", "contract") or "").strip().upper()
            if not code.startswith("EC"):
                continue
            ltd = iso_date(pick(r, "退市日期", "最后交易日", "最后交割日"))
            deliv = iso_date(pick(r, "最后交割日", "退市日期"))
            contracts_meta.append({"contract": code, "lastTradingDate": ltd, "deliveryDate": deliv})
    if not contracts_meta:
        # 极端兜底：用上次缓存的合约元数据
        contracts_meta = cached.get("contractsMeta") or []
        fetch_notes.append("Fiona 可交易合约列表抓取失败，沿用上次合约清单（如已交割合约需留意）。")

    # 用 contract_info_table 覆盖精确的最后交易日（官方口径字段「最后交易日」）
    if contracts_meta:
        codes = [c["contract"] for c in contracts_meta]
        try:
            info_block = mcp_call("get_futures_contract_info_table", {"contract": ",".join(codes), "limit": 50})
            info_map = {}
            for r in rows_as_dicts(info_block):
                code = str(pick(r, "合约代码", "contract") or "").strip().upper()
                ltd = iso_date(pick(r, "最后交易日", "last_trading_date"))
                if code and ltd:
                    info_map[code] = ltd
            for c in contracts_meta:
                if c["contract"] in info_map:
                    c["lastTradingDate"] = info_map[c["contract"]]
                    c["deliveryDate"] = c["deliveryDate"] or info_map[c["contract"]]
        except Exception:
            fetch_notes.append("合约最后交易日精细接口未取到，使用合约列表中的交割/退市日。")

    start_iso = (date.fromisoformat(report_iso) - timedelta(days=90)).isoformat()
    start_compact = start_iso.replace("-", "")

    def fetch_contract_bars(cmeta: dict) -> tuple[str, list[dict], str | None]:
        code = cmeta["contract"]
        try:
            block = mcp_call("get_futures_timeseries_quotes", {
                "start_date": start_compact, "end_date": report_date,
                "symbol": "EC", "contract": code,
            })
            bars = []
            for r in rows_as_dicts(block):
                d = iso_date(pick(r, "交易日期", "date"))
                close = to_float(pick(r, "收盘价", "close"))
                if not d or d > report_iso or close is None:
                    continue
                bars.append({
                    "date": d,
                    "close": close,
                    "settle": to_float(pick(r, "结算价", "settlement")),
                    "prevSettle": to_float(pick(r, "前结算价", "prev_settlement")),
                    "volume": to_float(pick(r, "成交量", "volume")),
                    "turnover": to_float(pick(r, "成交额", "total_turnover", "turnover")),
                    "openInterest": to_float(pick(r, "持仓量", "open_interest")),
                })
            bars.sort(key=lambda b: b["date"])
            if not bars:
                return code, [], f"{code} 无 <= {report_iso} 日线"
            return code, bars, None
        except Exception as exc:
            return code, [], f"{code} 日线失败: {str(exc)[:60]}"

    contracts_out = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        for code, bars, err in pool.map(fetch_contract_bars, contracts_meta):
            meta = next(c for c in contracts_meta if c["contract"] == code)
            if err:
                fetch_notes.append(err)
            if bars:
                contracts_out.append({**meta, "bars": bars})
            # 合约上市前允许为空，不报为错误噪音：去掉「无 <= 日期日线」若确为尚未上市

    # 5b. 实时快照（合约列表一次批量拉）
    live_block = {"date": None, "quoteTime": None, "rows": []}
    if contracts_meta:
        codes = [c["contract"] for c in contracts_meta]
        try:
            snap_block = mcp_call("get_futures_snapshot_quotes", {"contract": ",".join(codes), "limit": 50})
            rows = []
            for r in rows_as_dicts(snap_block):
                rows.append({
                    "contract": str(pick(r, "合约代码", "contract") or "").strip().upper(),
                    "price": to_float(pick(r, "收盘价", "最新价", "last")),
                    "changePct": to_float(pick(r, "涨跌幅", "change_pct")),
                    "volume": to_float(pick(r, "成交量", "volume")),
                    "openInterest": to_float(pick(r, "持仓量", "open_interest")),
                    "preSettle": to_float(pick(r, "前结算价", "prev_settlement")),
                })
            if rows:
                first = rows_as_dicts(snap_block)[0]
                live_block = {
                    "date": iso_date(pick(first, "交易日期", "date")),
                    "quoteTime": str(pick(first, "行情时间") or ""),
                    "rows": rows,
                    "note": "Fiona 实时快照；交易时段内「价格」为最新价而非收盘结算价，日线风险模型不使用此字段。",
                }
        except Exception as exc:
            fetch_notes.append(f"EC 实时快照未取到（{str(exc)[:60]}）。")

    # 6. 主站行情交叉核对（捕捉 Fiona 主力接口标签错位）
    main_check = None
    main_quote_csv = DATA_DIR / f"fiona_main_quotes_{report_date}.csv"
    if main_quote_csv.exists():
        with main_quote_csv.open("r", encoding="utf-8-sig", newline="") as f:
            ec_rows = [r for r in csv.DictReader(f) if str(r.get("symbol", "")).strip().upper() == "EC"]
        if ec_rows:
            q_row = ec_rows[-1]
            q_contract = str(q_row.get("contract") or "").strip().upper()
            q_close = to_float(q_row.get("close"))
            match_curve = next((c for c in contracts_out if c["contract"] == q_contract), None)
            verified_close = None
            if match_curve:
                exact_bar = next((b for b in match_curve["bars"] if b["date"] == report_iso), None)
                if exact_bar:
                    verified_close = exact_bar["close"]
            if q_close is not None and verified_close is not None:
                main_check = {
                    "reportContract": q_contract,
                    "mainSiteClose": q_close,
                    "verifiedClose": verified_close,
                    "mismatch": abs(q_close - verified_close) > 1e-6,
                }

    raw = {
        "reportDate": report_iso,
        "fetchedAt": fetched_at,
        "scfisSeries": series_from_index(index, "SCFIS_EU"),
        "scfiSeries": series_from_index(index, "SCFI_EU"),
        "uswcSeries": series_from_index(index, "SCFIS_USWC"),
        "gcspi": gcspi,
        "drewryCancelled": drewry_cancelled,
        "drewryRedSea": drewry_redsea,
        "contracts": contracts_out,
        "contractsMeta": contracts_meta,
        "live": live_block,
        "mainQuoteCrossCheck": main_check,
        "fetchNotes": fetch_notes,
        "sseLatest": sse_scfis_meta,
    }
    tmp = RAW_OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(raw, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(RAW_OUT)
    print(f"[ok] EC 原料已写入 {RAW_OUT}：合约 {len(contracts_out)} 个，SCFIS {len(raw['scfisSeries'])} 期，SCFI {len(raw['scfiSeries'])} 期，备注 {len(fetch_notes)} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
