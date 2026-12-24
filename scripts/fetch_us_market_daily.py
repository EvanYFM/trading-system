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
  - 当日快照已存在 → 幂等跳过（--force 强制重建，但只能重建最近交易日，见下）
  - 前视防护：任何标的最末日线晚于美东交易日，一律按交易日截断后再计算（2026-12-08）
依赖：仅标准库 + vendor/xlrd（ACM 期限溢价 .xls 解析）
用法：python scripts/fetch_us_market_daily.py [--force] [--date YYYYMMDD] [--out-dir PATH]
     --date 为历史日回放：按指定美东交易日重建快照（非交易日自动回退到之前最近交易日）。
     回放与实时共用同一套计算，差别只在「所有取数序列按 as-of 截断」。
     --force 硬校验：目标快照之后已存在更新的快照时直接 FATAL 退出，不得用实时数据重建历史时点；
     与 --date 回放互斥。修历史快照的正确路径是 git 回滚该文件后重跑 apply_us_market_calls.py。
"""
from __future__ import annotations

import argparse
import html as html_lib
import io
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = REPO_ROOT.parent
DEPLOY_DATA = WORKSPACE / "futures-workstation-deploy2" / "us-market" / "data"
SP500_CACHE = REPO_ROOT / "config" / "sp500_symbols.json"
VENDOR = Path(__file__).resolve().parent / "vendor"
if VENDOR.exists():
    sys.path.insert(0, str(VENDOR))

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) us-market-pipeline/1.0"}
CN_TZ = timezone(timedelta(hours=8))

# ---------------------------------------------------------------- as-of 回放
# 设计要点（2026-11-05）：脚本内所有下游计算都以「序列末点」为当期
# （ret_n 取 series[-1]，均线/新高新低取 closes[-n:]，分位取 pts[-1]，term 比 vix 与 vix3m 末点）。
# 因此历史日回放不必改任何计算函数，只需在**每个取数出口**按 as-of 截断，
# 下游自然回到指定交易日。这是最小改动面，也是唯一不会产生双份逻辑的实现方式。
AS_OF: str | None = None  # "YYYY-MM-DD"；None = 实时（最新交易日）


def as_of_truncate(series: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """截断到 AS_OF（含）为止；AS_OF 为空时原样返回。日期键恒为 YYYY-MM-DD。"""
    if not AS_OF or not series:
        return series
    return [x for x in series if x[0] <= AS_OF]


def as_of_anchor() -> datetime:
    """事件日历/交易日的基准时点：回放取 as-of 当日 00:00（+08:00），实时取当前时间。"""
    if AS_OF:
        return datetime.strptime(AS_OF, "%Y-%m-%d").replace(tzinfo=CN_TZ)
    return datetime.now(CN_TZ)


def drop_future_bars(series: dict[str, list[tuple[str, float]]],
                     trade_date: str) -> tuple[dict[str, list[tuple[str, float]]], list[tuple[str, str]]]:
    """剔除晚于美东交易日的日线，返回 (新序列字典, [(标的, 被剔除日期)])。

    起因（2026-12-08）：实时路径 AS_OF 为空、as_of_truncate 原样放行，而个别标的
    （商品/波动率/外盘）在下一时段开盘后即生成「更晚」的日线，末点会被下游当成当期。
    20261204 快照实测出现过 VIX 记成 12-07、WTI 记成 12-07 的混日重建。
    """
    leaked: list[tuple[str, str]] = []
    out: dict[str, list[tuple[str, float]]] = {}
    for sym, s in series.items():
        if s and s[-1][0] > trade_date:
            leaked.append((sym, s[-1][0]))
            out[sym] = [x for x in s if x[0] <= trade_date]
        else:
            out[sym] = s
    return out, sorted(leaked)


def events_drop_note(cur_count: int, prev_count: int | None) -> str | None:
    """事件日历断崖的降级提示：本期条数不足上一份的一半时返回说明，否则 None。

    起因（2026-12-08）：源站日历整段不可用时，`events.items` 会莫名从 40 条掉到 4 条，
    快照本身不报错、前端照常渲染，只能靠人工发现。基线门槛设 10 条，避免把本来就稀薄的
    交易日（节前、窗口刚滚动）误判为降级。
    """
    if prev_count is None or prev_count < 10:
        return None
    if cur_count * 2 < prev_count:
        return (f"事件日历降级：本期 {cur_count} 条，上一份 {prev_count} 条（不足一半）——"
                "多为源站（Nasdaq 经济/财报日历）整段不可用或窗口异常；"
                "本期事件密度不可按往期解读，催化类判断须以快照外来源另行核对")
    return None


def force_block_reason(date_key: str, existing_dates: list[str],
                       as_of: str | None, trade_date: str) -> str | None:
    """--force 硬校验：返回拒绝原因，允许重建时返回 None。

    规则（2026-12-08）：只允许重建「此后没有更新快照」的最近交易日；
    历史时点一旦用实时数据重建，就会把未来读数写进历史（前视污染），
    正确做法是 git 回滚该文件后重跑 apply_us_market_calls.py。
    """
    newer = sorted(d for d in existing_dates if d.isdigit() and d > date_key)
    if newer:
        return (f"--force 只能重建最近交易日；{date_key} 之后已存在 {len(newer)} 个更新快照"
                f"（最新 {newer[-1]}），历史时点不得用实时数据重建")
    if as_of and as_of != trade_date:
        return f"--date {as_of} 属历史回放（非交易日，已回退到 {trade_date}），不能与 --force 同时使用"
    return None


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
    ("HG=F", "COPPER", "COMEX铜"),
    ("CL=F", "WTI", "WTI原油"),
]
# 流动性/风险偏好模块所需 ETF 与指数
LIQ_TICKERS = ["SPHB", "SPLV", "XLY", "XLP", "XLK", "HYG", "IEF", "RSP", "SPY",
               "^VIX3M", "^MOVE", "HG=F", "JPY=X", "CNY=X"]  # HG=铜, JPY=X 即 USD/JPY, CNY=X 即 USD/CNY
RISK_RATIOS = [  # (分子, 分母, 键, 中文名, 含义) —— 只看比值变化，绝对水平无统一经济含义
    ("SPHB", "SPLV", "highbeta", "高β / 低波", "比值上行 = 风险偏好抬升"),
    ("XLY", "XLP", "discretionary", "可选消费 / 必需消费", "比值上行 = 消费端偏进攻"),
    ("XLK", "XLP", "tech_defensive", "科技 / 必需消费", "比值上行 = 资金偏科技"),
    ("HYG", "IEF", "credit", "高收益债 / 7-10年国债", "比值上行 = 信用风险偏好抬升"),
    ("RSP", "SPY", "breadth", "等权 / 市值权", "比值上行 = 等权相对占优（相对结构，非完整广度）"),
]
# ETF 结构比值（与上面 5 组互补，不重复）：用于把「情绪」拆成可观测的风险因子，
# 一律只看变化与 z-score，绝对水平无统一经济含义（沿用 2026-10-23 口径修正）。
ETF_RATIOS = [
    ("SMH", "SPY", "smh_spy", "半导体 / 标普", "上行 = AI 硬件风险偏好抬升"),
    ("IWM", "SPY", "iwm_spy", "小盘 / 标普", "上行 = 小盘与利率敏感板块占优"),
    ("KRE", "XLF", "kre_xlf", "区域银行 / 大行", "下行 = 信用体系局部承压"),
    ("LQD", "IEF", "lqd_ief", "投资级信用 / 7-10Y 国债", "下行 = IG 利差走扩（价格先于 OAS 反应）"),
    ("GDX", "GLD", "gdx_gld", "金矿股 / 金价", "下行 = 避险资产内部也在去风险"),
    ("MAGS", "SPY", "mags_spy", "Mag7 / 标普", "下行 = 权重抱团瓦解"),
    ("IBIT", "SPY", "ibit_spy", "比特币 ETF / 标普", "最高 β 的全球风险偏好"),
    ("XLE", "SPY", "xle_spy", "能源 / 标普", "上行 = 通胀交易占优"),
    ("XLU", "SPY", "xlu_spy", "公用事业 / 标普", "上行 = 防御占优"),
    ("XBI", "SPY", "xbi_spy", "生物科技 / 标普", "上行 = 高久期成长风险偏好"),
]
ETF_RATIO_TICKERS = sorted({s for a, b, *_ in ETF_RATIOS for s in (a, b)})
# EIA 周度序列（xls 静态文件，无需 API key；Data 1 表从第 4 行起为数据）
EIA_SERIES = {
    "crude": ("WCESTUS1w", "商业原油库存（除 SPR）", "千桶"),
    "gasoline": ("WGTSTUS1w", "汽油库存", "千桶"),
    "distillate": ("WDISTUS1w", "馏分油库存", "千桶"),
    "refinery": ("WCRRIUS2w", "炼厂原油净投入", "千桶/日"),
}
# 2026-11-20（审计 P2-6）：只看库存与投入无法区分「检修季结束」「供应恢复」「需求走弱」——
# 库存累积可能是供应过剩（需求稳），也可能是需求下滑。补两条直接证据：
#   开工率（供给端的复产程度）与 product supplied（EIA 口径的隐含需求）。
EIA_FLOW_SERIES = {
    "utilization": ("WPULEUS3w", "炼厂开工率", "%"),
    "gasoline_supplied": ("WGFUPUS2w", "汽油隐含需求", "千桶/日"),
    "distillate_supplied": ("WDIUPUS2w", "馏分油隐含需求", "千桶/日"),
}
EIA_ALL = {**EIA_SERIES, **EIA_FLOW_SERIES}
STYLE_GROUPS = {  # 风格三组（等权，成分来自 11 只 SPDR）
    "defensive": ("防御（必需消费/公用/医疗/地产）", ["XLP", "XLU", "XLV", "XLRE"]),
    "cyclical": ("周期（工业/材料/能源/金融）", ["XLI", "XLB", "XLE", "XLF"]),
    "growth": ("成长（科技/通信/可选消费）", ["XLK", "XLC", "XLY"]),
}
# 观察池（贴合用户实际盯盘清单：红利/价值/实物 vs 半导体/存储/动量）
WATCHLIST = {
    "breadth": ("宽度与基准", [("RSP", "标普等权"), ("IWM", "罗素2000"), ("SPY", "标普市值权")]),
    "defensive": ("防御 / 红利 / 价值", [("SCHD", "红利质量"), ("VTV", "价值"), ("XLU", "公用事业"),
                                     ("XLV", "医疗"), ("XLP", "必需消费"), ("IXJ", "全球医疗")]),
    "real_assets": ("实物 / 抗通胀", [("TIP", "TIPS 通胀债"), ("GSG", "商品"), ("PICK", "金属矿业")]),
    "ai_offense": ("AI / 进攻", [("SMH", "半导体 SMH"), ("SOXX", "半导体 SOXX"), ("DRAM", "存储 DRAM"),
                               ("MTUM", "动量"), ("SPHB", "高Beta"), ("XLK", "科技")]),
}
NON_AI_SECTORS = ["XLP", "XLU", "XLV", "XLRE", "XLI", "XLB", "XLE", "XLF"]  # 非AI链（8个防御+周期行业）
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
FRED_KEY_FILE = WORKSPACE / "macro-workstation" / "config" / "fred_api_key.txt"

# ---------------------------------------------------------------- 样本口径（2026-11-20 固定，审计 P1-4）
# AI 篮子横跨两个 GICS 一级行业：semis/cloud 全在 XLK，infra 里 VST/CEG/GEV 是电力（XLU）。
# 「AI 等权 − 市值加权 SPX」同时含行业、大小盘、权重方法与选股四类差异，
# 拆解方式：vs_xlk 看科技风格，vs_sector_matched 剥离行业配置后剩下的选股效应。
AI_POWER_NAMES = {"VST", "CEG", "GEV"}   # 属 XLU（公用事业/电力）

# ---------------------------------------------------------------- AI 产业链景气跟踪（2026-12-23）
# 学习《AI年度回顾与展望：从狂欢到算账》（Anan / 培风客）的框架，只落地可免费取数的维度：
#   需求结构（硬件⇄应用⇄网安轮动）· 成本（存储通胀代理 MU/SMH）· 资本开支（五大云厂 TTM
#   Capex/CFO/FCF，SEC XBRL）· 估值（价格回撤代理）· 融资（复用④ liquidity.ai_funding）。
# 不能数据化的维度写进 gaps，不造代理：ARR、GPU 租金、前瞻 EPS/PE、ROIC−WACC、并网/政策。
AI_CYBER = (("CRWD", "CrowdStrike"), ("PANW", "Palo Alto Networks"), ("FTNT", "Fortinet"),
            ("ZS", "Zscaler"), ("TENB", "Tenable"), ("QLYS", "Qualys"))
# 五大云厂。AMZN 的「购置不动产与设备」用 PaymentsToAcquireProductiveAssets 标签（其余用 PP&E）。
# ORCL 财年 6 月–5 月，报告期与其余四家（自然季度）错季，各自按最新已披季度计算。
CLOUD_CAPEX = (
    {"ticker": "MSFT", "name": "微软", "cik": "0000789019",
     "capex": "PaymentsToAcquirePropertyPlantAndEquipment"},
    {"ticker": "GOOGL", "name": "Alphabet", "cik": "0001652044",
     "capex": "PaymentsToAcquirePropertyPlantAndEquipment"},
    {"ticker": "AMZN", "name": "亚马逊", "cik": "0001018724",
     "capex": "PaymentsToAcquireProductiveAssets"},
    {"ticker": "META", "name": "Meta", "cik": "0001326801",
     "capex": "PaymentsToAcquirePropertyPlantAndEquipment"},
    {"ticker": "ORCL", "name": "甲骨文", "cik": "0001341439",
     "capex": "PaymentsToAcquirePropertyPlantAndEquipment"},
)
CFO_CONCEPT = "NetCashProvidedByUsedInOperatingActivities"
# SEC 对 UA 敏感：github 域邮箱或带冒号的写法实测 403，此 UA 实测 200（2026-12-23）
SEC_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) us-market-pipeline/1.0 contact@example.com"}
AI_CHAIN_GAPS = (
    "ARR（OpenAI/Anthropic 未披露，月频估算仅媒体口径）",
    "GPU 租金（Silicon Data / Ornn 付费，无免费日频源）",
    "前瞻 EPS/PE 与一致预期（无免费源）",
    "ROIC−WACC（需利息/税项/租赁资本化细节，季频且口径不一）",
    "数据中心并网队列与政策审批（新闻事件，非数据序列）",
)

# 离散度样本池：v1 只保留「个股 + 11 个 GICS 行业 ETF」。
# 旧实现遍历 series 里所有非指数标的，池随取数清单漂移——2026-11-10 由 57 增至 58、
# 11-18 加入 9 只 ETF 比值标的后增至 64，跨断点的 z2 计数与横截面标准差不可直接比较。
# 剔除项：流动性代理（VIX/DXY/铜金/油）与 ETF 比值工具（SMH/SPY 之类）衡量的是
# 比价或宏观变量，不是个股横截面分化，混进池会稀释离散度。
DISPERSION_POOL_KEY = "fixed-v1-2026-11-20"
DISPERSION_POOL = sorted(
    {s for s, _ in MAG7}
    | {s for _, members in AI_THEMES.values() for s, _ in members}
    | {t for _, members in WATCHLIST.values() for t, _ in members}
    | {s for s, _ in SECTORS}
)

# ---------------------------------------------------------------- HTTP
def http_get(url: str, timeout: int = 20, retries: int = 2, ua: bool = True,
             headers: dict | None = None) -> bytes:
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers or (UA if ua else {}))
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.2 * (attempt + 1))
    raise RuntimeError(f"GET failed after {retries + 1} tries: {url} :: {last}")

def http_json(url: str, ua: bool = True) -> dict:
    return json.loads(http_get(url, ua=ua).decode("utf-8", "replace"))

# ---------------------------------------------------------------- Yahoo 行情
ET_APPROX = timezone(timedelta(hours=-4))  # 美东近似（与全文件取日期口径一致）

def fill_trailing_close(ts: list, closes: list, meta: dict) -> list:
    """当日日线 close 为 null 时的兜底：用 meta 的收盘价补最后一条空棒。

    2026-11-11 实测：收盘后近 5 小时，Yahoo 对 ETF/个股仍返回 close=null 的当日空棒，
    而指数 ^GSPC 已有值。上游 `if c is None: continue` 会把这条空棒静默丢掉，令 d1/d5
    与整段广度退化为「昨天相对前天」，但快照 date 仍是今天 —— 属于最危险的一类静默错数。
    仅在 ① regularMarketPrice 有值 ② 该价与最后一条空棒属同一交易日 ③ 常规时段已收盘
    三项同时成立时才回填，避免把盘中未收盘价当成收盘价。
    回填值是 Yahoo 报价页的收盘价（最后成交价），非交易所官方结算价。
    """
    if not ts or not closes or closes[-1] is not None:
        return closes
    px = meta.get("regularMarketPrice")
    rmt = meta.get("regularMarketTime")
    if px is None or not rmt:
        return closes
    day = lambda t: datetime.fromtimestamp(t, tz=timezone.utc).astimezone(ET_APPROX).date()
    if day(rmt) != day(ts[-1]):
        return closes
    end = ((meta.get("currentTradingPeriod") or {}).get("regular") or {}).get("end")
    rmt_et = datetime.fromtimestamp(rmt, tz=timezone.utc).astimezone(ET_APPROX)
    if end:
        # 次日盘前（北京时间傍晚）Yahoo 会把 currentTradingPeriod.regular 指向下一交易日，
        # 此时 rmt 早于该 end 但上一场已收盘——加「同日且已过 16:00 ET」兜底（2026-12-23 实测）。
        closed = rmt >= end or rmt_et.hour >= 16
    else:
        closed = rmt_et.hour >= 16
    if not closed:
        return closes
    print(f"  [fill] 当日 close 为空，回填 {day(ts[-1])} = {px}（meta.regularMarketPrice）", flush=True)
    out = list(closes)
    out[-1] = float(px)
    return out

def yahoo_daily(symbol: str, rng: str = "1y") -> list[tuple[str, float]]:
    """返回 [(YYYY-MM-DD, close)] 升序；失败返回 []。"""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
           f"?range={rng}&interval=1d&includePrePost=false")
    try:
        d = http_json(url)
        res = d["chart"]["result"][0]
        ts = res["timestamp"]
        closes = fill_trailing_close(ts, res["indicators"]["quote"][0]["close"], res.get("meta") or {})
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
        return as_of_truncate(sorted(dedup.items()))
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


def build_ai_stocks(series: dict[str, list[tuple[str, float]]],
                    spx20: float | None) -> list[dict]:
    """AI 主题展示列表（2026-12-23 恢复全部 19 只成员）。

    12-04 曾精简为「每主题 1 只龙头」，但龙头不代表主题：12-22 半导体等权 20 日
    +4.72%，唯一展示的 NVDA 却是 −18.25%。恢复全部成员、按主题分节展示；
    lead 仍标 AI_THEMES 首只（前端显示 ★），仅作龙头标注，不再隐藏其余成员。
    """
    return [{"ticker": s, "name": n, "theme": theme_key, "lead": i == 0,
             **ticker_block(series.get(s, []), spx20)}
            for theme_key, (_, members) in AI_THEMES.items()
            for i, (s, n) in enumerate(members)]


# ---------------------------------------------------------------- AI 产业链景气跟踪（2026-12-23）
def quarterly_from_facts(doc: dict) -> dict[str, float]:
    """SEC XBRL companyconcept → 单季 USD 序列 {end: value}。

    10-Q/10-K 的现金流科目多为**年初至今累计**（Q1 3M、Q2 6M、Q3 9M、10-K 12M）：
    同一 start（财年起点）逐期相减得到单季；亦兼容直接披露单季的公司。
    同 (start, end) 多值取最新 filed；只接受约一季度长度（75–105 天）的区间，避免错拼。
    """
    best: dict[tuple[str, str], dict] = {}
    for x in (doc.get("units") or {}).get("USD", []):
        if x.get("form") not in ("10-Q", "10-K") or not x.get("start") or not x.get("end"):
            continue
        k = (x["start"], x["end"])
        if k not in best or x.get("filed", "") >= best[k].get("filed", ""):
            best[k] = x
    by_start: dict[str, list[dict]] = {}
    for x in best.values():
        by_start.setdefault(x["start"], []).append(x)
    q: dict[str, float] = {}
    for start, xs in by_start.items():
        xs.sort(key=lambda z: z["end"])
        prev_end, prev_val = None, 0
        for x in xs:
            if (date.fromisoformat(x["end"]) - date.fromisoformat(start)).days > 370:
                continue
            seg = (date.fromisoformat(x["end"]) - date.fromisoformat(prev_end or start)).days
            val = x["val"] - prev_val
            if 75 <= seg <= 105 and val is not None:
                q[x["end"]] = val
            prev_end, prev_val = x["end"], x["val"]
    return dict(sorted(q.items()))


def ttm_stats(q: dict[str, float], end: str | None = None) -> dict | None:
    """单季序列 → 以 end（默认最新季）结尾的 TTM 与同比（上年同季）。

    要求末 4 季连续（相邻 75–105 天）；缺季返回 None，不拼 3 季凑数。
    上年同季取距今 355–372 天内最近的季末（容忍财年 52/53 周与闰年）。
    """
    ends = sorted(q)
    if not ends:
        return None
    end = end or ends[-1]
    if end not in q:
        return None
    i = ends.index(end)
    if i < 3:
        return None
    last4 = ends[i - 3:i + 1]
    for a, b in zip(last4, last4[1:]):
        if not 75 <= (date.fromisoformat(b) - date.fromisoformat(a)).days <= 105:
            return None
    ttm = sum(q[e] for e in last4)
    d_end = date.fromisoformat(end)
    prev_end = next((e for e in reversed(ends[:i - 2])
                     if 355 <= (d_end - date.fromisoformat(e)).days <= 372), None)
    prev = ttm_stats(q, prev_end) if prev_end else None
    yoy = None
    if prev and prev["ttm"] and prev["ttm"] > 0:
        yoy = round((ttm / prev["ttm"] - 1) * 100, 1)
    return {"end": end, "ttm": ttm, "prev_ttm": prev["ttm"] if prev else None, "yoy": yoy}


def sec_fetch_quarters(cik: str, concept: str) -> dict[str, float]:
    url = f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{concept}.json"
    doc = json.loads(http_get(url, headers=SEC_UA).decode("utf-8", "replace"))
    return quarterly_from_facts(doc)


def fetch_cloud_capex() -> dict:
    """五大云厂 TTM 资本开支 / 经营现金流 / 自由现金流（季频，SEC XBRL）。"""
    rows, errs = [], []
    capex_cur = capex_prev = cfo_cur = fcf_cur = fcf_prev = 0.0
    n_capex_prev = n_fcf_prev = n_fcf = 0
    for c in CLOUD_CAPEX:
        try:
            cq = sec_fetch_quarters(c["cik"], c["capex"])
            fq = sec_fetch_quarters(c["cik"], CFO_CONCEPT)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{c['ticker']}: {str(e)[:80]}")
            continue
        cs = ttm_stats(cq)
        if not cs:
            errs.append(f"{c['ticker']}: 资本开支季序列不足 4 季")
            continue
        fs = ttm_stats(fq, cs["end"])
        capex_bn = round(cs["ttm"] / 1e9, 1)
        capex_prev_bn = round(cs["prev_ttm"] / 1e9, 1) if cs.get("prev_ttm") is not None else None
        cfo_bn = round(fs["ttm"] / 1e9, 1) if fs else None
        fcf_bn = round((fs["ttm"] - cs["ttm"]) / 1e9, 1) if fs else None
        fcf_prev_bn = (round((fs["prev_ttm"] - cs["prev_ttm"]) / 1e9, 1)
                       if (fs and cs.get("prev_ttm") is not None and fs.get("prev_ttm") is not None) else None)
        # FCF 用绝对变化（$bn）而非同比%：基数小或由正转负时百分比会失真（AMZN 曾算成 −542%）
        fcf_chg_bn = (round(fcf_bn - fcf_prev_bn, 1)
                      if (fcf_bn is not None and fcf_prev_bn is not None) else None)
        rows.append({"ticker": c["ticker"], "name": c["name"], "period": cs["end"],
                     "capex_bn": capex_bn, "capex_yoy_pct": cs["yoy"],
                     "cfo_bn": cfo_bn, "fcf_bn": fcf_bn, "fcf_chg_bn": fcf_chg_bn})
        capex_cur += capex_bn
        cfo_cur += cfo_bn or 0.0
        if capex_prev_bn is not None:
            capex_prev += capex_prev_bn
            n_capex_prev += 1
        if fcf_bn is not None:
            fcf_cur += fcf_bn
            n_fcf += 1
        if fcf_bn is not None and fcf_prev_bn is not None:
            fcf_prev += fcf_prev_bn
            n_fcf_prev += 1
    total = {
        "n": len(rows), "n_yoy": n_capex_prev,
        "capex_bn": round(capex_cur, 1),
        "capex_yoy_pct": (round((capex_cur / capex_prev - 1) * 100, 1)
                          if n_capex_prev and capex_prev > 0 else None),
        "cfo_bn": round(cfo_cur, 1) if rows else None,
        "fcf_bn": round(fcf_cur, 1) if n_fcf else None,
        "fcf_chg_bn": (round(fcf_cur - fcf_prev, 1)
                       if n_fcf_prev and n_fcf_prev == n_fcf else None),
        "negative_fcf_count": sum(1 for r in rows if r.get("fcf_bn") is not None and r["fcf_bn"] < 0),
    }
    return {"as_of": max((r["period"] for r in rows), default=None),
            "companies": rows, "total": total, "errors": errs}


def _basket_stats(series: dict[str, list[tuple[str, float]]], tickers: list[str],
                  spx20: float | None) -> dict:
    blocks = [ticker_block(series.get(s, []), spx20) for s in tickers]

    def avg(k: str):
        vs = [b[k] for b in blocks if b.get(k) is not None]
        return round(sum(vs) / len(vs), 2) if vs else None

    return {"n": len(tickers), "d5": avg("d5"), "d20": avg("d20"), "rs20": avg("rs20")}


def drawdown_from_high(series: list[tuple[str, float]], lookback: int = 252) -> dict | None:
    if not series:
        return None
    hi_d, hi = max(series[-lookback:], key=lambda x: x[1])
    last = series[-1][1]
    return {"last": round(last, 2), "high": round(hi, 2), "high_date": hi_d,
            "dd_pct": round((last / hi - 1) * 100, 1) if hi else None}


def build_ai_value_chain(series: dict[str, list[tuple[str, float]]], spx20: float | None,
                         cloud_capex: dict | None = None) -> dict:
    """AI 产业链景气跟踪（《AI年度回顾与展望：从狂欢到算账》的可数据化部分）。

    只组合已取到的价格与已抓取的 SEC 季频数据，不发请求，便于测试。
    """
    semis = [s for s, _ in AI_THEMES["semis"][1]]
    infra = [s for s, _ in AI_THEMES["infra"][1]]
    apps = [s for s, _ in AI_THEMES["cloud"][1]]
    hw = _basket_stats(series, semis + infra, spx20)
    ap = _basket_stats(series, apps, spx20)
    cy = _basket_stats(series, [s for s, _ in AI_CYBER], spx20)

    def diff(a, b):
        return round(a - b, 2) if (a is not None and b is not None) else None

    cyber_members = []
    for s, n in AI_CYBER:
        b = ticker_block(series.get(s, []), spx20)
        cyber_members.append({"ticker": s, "name": n, "d5": b["d5"], "d20": b["d20"], "rs20": b["rs20"]})
    mu = ticker_block(series.get("MU", []), spx20)
    smh = ticker_block(series.get("SMH", []), spx20)

    return {
        "rotation": {
            "hardware": hw, "apps": ap, "cyber": cy,
            "apps_minus_hardware_20": diff(ap["d20"], hw["d20"]),
            "cyber_minus_apps_20": diff(cy["d20"], ap["d20"]),
            "cyber_members": cyber_members,
            "note": "硬件 = AI半导体 7 + 基建电力 6 等权；应用 = AI云与软件 6 等权；网安 6 只等权。"
                    "差值按 20 日涨跌相减（= RS20 差），正值 = 前者跑赢后者。",
        },
        "cost": {
            "mu": {"d5": mu["d5"], "d20": mu["d20"], "rs20": mu["rs20"], "d60": mu["d60"]},
            "smh": {"d5": smh["d5"], "d20": smh["d20"], "rs20": smh["rs20"], "d60": smh["d60"]},
            "mu_minus_smh_20": diff(mu["d20"], smh["d20"]),
            "note": "存储通胀代理：MU 相对 SMH 的 20 日收益差。无免费 DRAM 现货价，"
                    "不能量化「存储涨价占资本开支增量比例」；存储毛利率需季报另算。",
        },
        "drawdown": {k: drawdown_from_high(series.get(s, []))
                     for k, s in (("sox", "^SOX"), ("smh", "SMH"), ("nvda", "NVDA"))},
        "capex": cloud_capex,
        "gaps": list(AI_CHAIN_GAPS),
    }

# ---------------------------------------------------------------- 财政部
# 2026-12-04：CSV 导出端点（daily-treasury-rates.csv/{year}/all?type=...）整体 404，
# 但同一站点的 **XML feed 仍可用**（年度 357KB / 月度 5.3KB，实测 200）。
# XML 的期限字段名与 CSV 完全不同（BC_10YEAR vs "10 Yr"），这里做映射，
# 让下游零改动——它只认 "10 Yr" 这类键。
_TREASURY_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "m": "http://schemas.microsoft.com/ado/2007/08/dataservices/metadata",
    "d": "http://schemas.microsoft.com/ado/2007/08/dataservices",
}
_XML_NOM_TENOR = {
    "BC_1MONTH": "1 Mo", "BC_2MONTH": "2 Mo", "BC_3MONTH": "3 Mo", "BC_4MONTH": "4 Mo",
    "BC_6MONTH": "6 Mo", "BC_1YEAR": "1 Yr", "BC_2YEAR": "2 Yr", "BC_3YEAR": "3 Yr",
    "BC_5YEAR": "5 Yr", "BC_7YEAR": "7 Yr", "BC_10YEAR": "10 Yr",
    "BC_20YEAR": "20 Yr", "BC_30YEAR": "30 Yr",
}
_XML_REAL_TENOR = {
    "TC_5YEAR": "5 Yr", "TC_7YEAR": "7 Yr", "TC_10YEAR": "10 Yr",
    "TC_20YEAR": "20 Yr", "TC_30YEAR": "30 Yr",
}

def treasury_curve_xml(year: int, real: bool = False) -> dict[str, dict]:
    """财政部 XML feed → { 'MM/DD/YYYY': {tenor: float} }，键名与 CSV 版一致。"""
    kind = "daily_treasury_real_yield_curve" if real else "daily_treasury_yield_curve"
    url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
           f"?data={kind}&field_tdr_date_value={year}")
    raw = http_get(url)
    root = ET.fromstring(raw)
    tmap = _XML_REAL_TENOR if real else _XML_NOM_TENOR
    out: dict[str, dict] = {}
    for entry in root.findall(".//a:entry", _TREASURY_NS):
        props = entry.find(".//m:properties", _TREASURY_NS)
        if props is None:
            continue
        dnode = props.find("d:NEW_DATE", _TREASURY_NS)
        if dnode is None or not (dnode.text or "").strip():
            continue
        rec: dict[str, float | None] = {}
        for child in props:
            key = tmap.get(child.tag.split("}")[-1])
            if not key:
                continue
            try:
                rec[key] = float(child.text)
            except (TypeError, ValueError):
                rec[key] = None
        try:
            day = datetime.strptime(dnode.text[:10], "%Y-%m-%d")
        except ValueError:
            continue
        out[day.strftime("%m/%d/%Y")] = rec
    if AS_OF:
        cut = datetime.strptime(AS_OF, "%Y-%m-%d")
        out = {k: v for k, v in out.items() if datetime.strptime(k, "%m/%d/%Y") <= cut}
    return out

def treasury_curve(year: int, real: bool = False) -> dict[str, dict]:
    """优先 XML，失败回退 CSV（CSV 端点大概率 404，仅作保险）。"""
    try:
        got = treasury_curve_xml(year, real)
        if got:
            return got
        print(f"  [warn] treasury xml {year}@{'real' if real else 'nom'}: empty", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] treasury xml {year}@{'real' if real else 'nom'}: {e}", flush=True)
    try:
        return treasury_curve_csv(year, real)
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] treasury csv {year}: {e}", flush=True)
        return {}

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
    if AS_OF:
        cut = datetime.strptime(AS_OF, "%Y-%m-%d")
        out = {k: v for k, v in out.items() if datetime.strptime(k, "%m/%d/%Y") <= cut}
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

# ---------------------------------------------------------------- FRED / 流动性
def fred_series(series_id: str, limit: int = 30) -> list[tuple[str, float]]:
    """FRED 单序列 → [(YYYY-MM-DD, value)] 升序；失败返回 []。

    回放时放大取数条数再截断：limit 是「最近 N 条」，若 as-of 距今天较远，
    原 limit 会把窗口整个落在 as-of 之后，导致 series 为空或 chg20 失真。
    """
    try:
        key = FRED_KEY_FILE.read_text(encoding="utf-8").strip()
        if AS_OF:
            limit = min(max(limit * 4, 120), 1200)
        url = (f"https://api.stlouisfed.org/fred/series/observations?series_id={series_id}"
               f"&api_key={key}&file_type=json&sort_order=desc&limit={limit}")
        # 2026-11-13 实测：走本机代理（HTTP(S)_PROXY=127.0.0.1:7890）时，凡带浏览器式 UA 的
        # FRED 请求整段失败（TimeoutError / RemoteDisconnected，3 次重试全废），换默认 UA 即 0.5s 返回；
        # curl 带同一个 pipeline UA 也复现 http=000（schannel: server closed abruptly）。
        # FRED 是纯 JSON API，无 UA 无副作用，故此处不发 UA。
        obs = http_json(url, ua=False).get("observations", [])
        out = [(o["date"], float(o["value"])) for o in obs if o["value"] not in (".", "")]
        return as_of_truncate(sorted(out))
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] FRED {series_id}: {e}", flush=True)
        return []

def fred_multi(series_ids: list[str]) -> dict[str, list[tuple[str, float]]]:
    """FRED 多序列一次下载 → {id: [(YYYY-MM-DD, value)]}；失败返回 {}。

    走 fredgraph.csv（不需要 API key）而非 observations API：后者一次只能一个 series_id，
    13 条序列要 13 次往返。fredgraph 支持逗号分隔的多 id，一次返回同等数据。
    同样不发 UA（原因见 fred_series；本机代理对浏览器式 UA 会整段断连）。
    """
    try:
        url = ("https://fred.stlouisfed.org/graph/fredgraph.csv?id="
               + ",".join(series_ids))
        text = http_get(url, timeout=60, ua=False).decode("utf-8", "replace")
        rows = [ln.split(",") for ln in text.strip().splitlines()]
        if not rows or len(rows[0]) < 2:
            return {}
        header = rows[0]
        out: dict[str, list[tuple[str, float]]] = {sid: [] for sid in header[1:]}
        for r in rows[1:]:
            if len(r) < len(header):
                continue
            d = r[0]
            for sid, v in zip(header[1:], r[1:]):
                if v in (".", ""):
                    continue
                try:
                    out[sid].append((d, float(v)))
                except ValueError:
                    continue
        return {k: as_of_truncate(sorted(v)) for k, v in out.items() if v}
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] FRED 多序列: {e}", flush=True)
        return {}

def last_v(s: list[tuple[str, float]]) -> float | None:
    return s[-1][1] if s else None

def chg_v(s: list[tuple[str, float]], n: int) -> float | None:
    return round(s[-1][1] - s[-1 - n][1], 4) if len(s) > n else None

def value_on_or_before(s: list[tuple[str, float]], date: str) -> float | None:
    v = None
    for d, x in s:
        if d <= date:
            v = x
        else:
            break
    return v

# ---------------------------------------------------------------- 利率影子序列（FRED 口径）
SHADOW_TENORS = [
    ("1 Mo", "DGS1MO"), ("3 Mo", "DGS3MO"), ("6 Mo", "DGS6MO"), ("1 Yr", "DGS1"),
    ("2 Yr", "DGS2"), ("3 Yr", "DGS3"), ("5 Yr", "DGS5"), ("7 Yr", "DGS7"),
    ("10 Yr", "DGS10"), ("20 Yr", "DGS20"), ("30 Yr", "DGS30"),
]

def build_rates_shadow(rates_block: dict | None = None, hist_len: int = 260) -> dict | None:
    """FRED 口径的利率影子序列，与财政部 rates 段并行存在、互不覆盖。

    背景（2026-12-03，C 方案）：财政部 daily-treasury-rates.csv 导出端点整体失效
    （全类型·全年份 404），rates 段整段为 null。FRED 的 DGS* / DFII10 直接转录同一张
    Treasury par curve（同源），但发布滞后一个交易日。先并行一期、量化两源差值，
    确认可切换后再改主源，避免 hist_10y / factor_hist 出现口径断点。

    纪律：本段**不进入** hist_10y、factor_hist、估值利差与任何阈值判定，
    只作为可审查的对照序列；前端不展示。
    """
    ids = [sid for _, sid in SHADOW_TENORS] + ["DFII10", "T10YIE"]
    # 2026-12-03 实测：13 条 id 一次性请求时 fredgraph 静默丢掉最后一列（T10YIE 不在表头，
    # 返回 12 列且无报错），故拆成两次：11 个名义期限 + 实际利率/盈亏平衡。
    s: dict[str, list[tuple[str, float]]] = {}
    s.update(fred_multi([sid for _, sid in SHADOW_TENORS]))
    s.update(fred_multi(["DFII10", "T10YIE"]))
    if not s or not s.get("DGS10"):
        return None

    def dt_of(sid: str) -> str | None:
        x = s.get(sid) or []
        return x[-1][0] if x else None

    ref = dt_of("DGS10")  # 以 10Y 的观测日为主锚，其余期限取该日或之前最近值
    curve = {}
    for tenor, sid in SHADOW_TENORS:
        v = value_on_or_before(s.get(sid) or [], ref)
        if v is not None:
            curve[tenor] = v
    nom10 = curve.get("10 Yr")
    real10 = value_on_or_before(s.get("DFII10") or [], ref)
    be10_mkt = value_on_or_before(s.get("T10YIE") or [], ref)
    be10_imp = round(nom10 - real10, 3) if (nom10 is not None and real10 is not None) else None

    diffs = None
    if rates_block and (rates_block.get("curve") or {}).get("date"):
        tdate = datetime.strptime(rates_block["curve"]["date"], "%m/%d/%Y").strftime("%Y-%m-%d")
        if tdate == ref:
            cv = rates_block.get("curve") or {}
            tmap = dict(zip(cv.get("tenors") or [], cv.get("values") or []))
            def bp(a, b):
                return None if (a is None or b is None) else round((a - b) * 100, 1)
            diffs = {
                "date": ref,
                "nom10_bp": bp(nom10, tmap.get("10 Yr")),
                "real10_bp": bp(real10, rates_block.get("real10")),
                "be10_bp": bp(be10_imp, rates_block.get("breakeven10")),
                "note": "影子值减财政部值，单位 bp；同日同期限才有意义",
            }

    return {
        "source": "FRED DGS1MO…DGS30 / DFII10 / T10YIE",
        "transport": "fredgraph.csv 合并下载",
        "as_of": {sid: dt_of(sid) for _, sid in SHADOW_TENORS} | {
            "DFII10": dt_of("DFII10"), "T10YIE": dt_of("T10YIE")},
        "curve_date": ref,
        "curve": curve,
        "nom10": nom10,
        "real10": real10,
        "be10_market": be10_mkt,
        "be10_implied": be10_imp,
        "s2s10": (round(nom10 - curve["2 Yr"], 3)
                  if nom10 is not None and curve.get("2 Yr") is not None else None),
        "s3m10": (round(nom10 - curve["3 Mo"], 3)
                  if nom10 is not None and curve.get("3 Mo") is not None else None),
        "s20s30": (round(curve["20 Yr"] - curve["30 Yr"], 3)
                   if curve.get("20 Yr") is not None and curve.get("30 Yr") is not None else None),
        "hist_10y": [[d, v] for d, v in (s.get("DGS10") or [])[-hist_len:]],
        "diff_vs_rates_bp": diffs,
        "note": ("并行对照序列：与财政部 H.15 同源（FRED 的 DGS 直接转录 par curve），"
                 "但发布滞后一个交易日。不进入 hist_10y / factor_hist / 估值利差 / 阈值判定，"
                 "前端不展示；累计对照确认两源差值后再切换主源。"),
    }

def pctile_rank(vals: list[float], cur: float | None) -> float | None:
    """当前值在历史样本中的分位：0 = 样本最小值，100 = 最大值。
    用于「净流动性 5,825bn 到底算紧还是松」这类跨周期比较——
    绝对规模随美联储资产负债表扩张而抬升，只有分位能跨年份读。
    """
    if not vals or cur is None:
        return None
    return round(sum(1 for v in vals if v <= cur) / len(vals) * 100, 1)

def build_liquidity_outlook(net: list[list], horizons: tuple[int, ...] = (4, 13)) -> dict:
    """净流动性外推（2026-11-23）。

    只做机械外推、不给单点预测：用最近 4 周与 13 周的平均周变化各推一条路径，
    区间由两条路径包住（一快一慢）。财政收支有季节性（税期、发债、债务上限），
    线性外推必然偏，故输出区间并注明「不含财政事件冲击」。

    `net` 为 [[date, value_bn], ...] 升序，长度需 ≥14。
    """
    if len(net) < 14:
        return {}
    vals = [v for _, v in net]

    def rate(n: int) -> float | None:
        if len(net) <= n:
            return None
        return round((net[-1][1] - net[-1 - n][1]) / n, 2)

    r4, r13 = rate(4), rate(13)
    rates = [r for r in (r4, r13) if r is not None]
    if not rates:
        return {}
    base = net[-1][1]
    paths = []
    for w in horizons:
        ends = [round(base + r * w, 1) for r in rates]
        lo, hi = min(ends), max(ends)
        paths.append({
            "weeks": w,
            "low_bn": lo, "high_bn": hi,
            "pctile_low": pctile_rank(vals, lo),
            "pctile_high": pctile_rank(vals, hi),
        })
    return {
        "as_of": net[-1][0],
        "base_bn": base,
        "base_pctile": pctile_rank(vals, base),
        "rate_per_week": {"w4": r4, "w13": r13},
        "paths": paths,
        "note": ("机械外推，不是预测：用最近 4 周与 13 周的平均周变化各推一条，区间由两者包住。"
                 "不含税期、发债、债务上限等财政事件冲击，实际路径会偏离。"
                 "分位基于同一历史样本，用于回答「按这个速度，一个月/一季度的位置大概在哪」。"),
    }

# 信用分层（2026-11-25）：单看 HY OAS 只有水平，看不出「质量利差压缩 / 低质量恶化」的结构。
# ICE BofA 分级 OAS，FRED 仅提供近 3 年滚动窗口（实测起点 2023-11-27，792 个日频观测），
# 故分位只能标 3 年口径——不能用来验证 2002 年以来的历史极值。
# 注意 ID 易错：BAMLH0A1HYBB = BB，BAMLH0A2HYB = Single-B（不是 BB）。
# 2026-12-03 修正：AA 原写 BAMLC0A3CA，FRED 标题实为 **Single-A**（IG 分层是
# AAA=BAMLC0A1CAAA / AA=BAMLC0A2CAA / A=BAMLC0A3CA / BBB=BAMLC0A4CBBB），
# 导致 11-25 起 8 个快照把「BBB−A」标成「BBB−AA」（水平差约 11bp、分位一并失真）。
# 现改用真 AA 序列；水平较此前高约 11bp，历史快照为旧口径，跨 12-03 比较时须认断点。
DEFAULT_TIER_IDS = {"AA": "BAMLC0A2CAA", "BBB": "BAMLC0A4CBBB",
                    "BB": "BAMLH0A1HYBB", "CCC": "BAMLH0A3HYC"}

def build_credit_tiers(tier_ids: dict | None = None, window: int = 800) -> dict | None:
    """信用分层利差（AA/BBB/BB/CCC 的 OAS 与两个差值），失败返回 None。

    抽成模块级函数：主流程与 refresh_rates_shadow.py 共用同一实现，
    避免回填脚本复制一份分位/差值逻辑后与主流程悄悄分叉。
    """
    tier_ids = tier_ids or DEFAULT_TIER_IDS
    tiers = {k: fred_series(v, window) for k, v in tier_ids.items()}
    if not all(tiers.get(k) for k in tier_ids):
        return None
    d1, d2 = spread_bp(tiers["BBB"], tiers["AA"]), spread_bp(tiers["CCC"], tiers["BB"])
    if len(d1) <= 21 or len(d2) <= 21:
        return None
    return {
        "bbb_aa_bp": d1[-1][1],
        "ccc_bb_bp": d2[-1][1],
        "bbb_aa_pctile": pctile_rank([x[1] for x in d1], d1[-1][1]),
        "ccc_bb_pctile": pctile_rank([x[1] for x in d2], d2[-1][1]),
        "bbb_aa_5d": round(d1[-1][1] - d1[-6][1], 1),
        "ccc_bb_5d": round(d2[-1][1] - d2[-6][1], 1),
        "levels": {k: last_v(tiers[k]) for k in tier_ids},
        "date": d1[-1][0],
        # 全量日频序列（近 3 年约 784 点，~14KB）：单个数字看不出「什么时候开始恶化」，
        # 时间线要能回答「从哪个月起变成单边上行」。
        "hist": [[d, v] for d, v in d2],
        "window": f"{d1[0][0]} 起（{len(d1)} 个日频观测）",
        "note": ("ICE BofA 分级 OAS 的差值。FRED 只提供近 3 年滚动窗口，"
                 "分位为 3 年口径，不能用于验证 2002 年以来的历史极值。"
                 "BBB−AA 走高=质量利差走阔（风险偏好下降）；CCC−BB 走高=低质量内部恶化。"
                 "2026-12-03 口径修正：AA 此前误取 Single-A（BAMLC0A3CA），现已改用 "
                 "BAMLC0A2CAA；本字段水平较 12-02 及更早快照高约 11bp，跨日比较须认此断点。"),
    }

def spread_bp(a: list[tuple[str, float]], b: list[tuple[str, float]],
              scale: float = 100.0) -> list[tuple[str, float]]:
    """两条同单位序列逐日相减（默认换算成 bp），只保留同日都有值的点。

    信用分层利差的正确性全在这个「同日对齐」上：若各自用自己的最新值相减，
    遇到一天的数据延迟就会造出并不存在的走阔/收窄。
    """
    mb = dict(b)
    return [(d, round((v - mb[d]) * scale, 1)) for d, v in a
            if d in mb and v is not None and mb[d] is not None]

def ratio_series(a: list[tuple[str, float]], b: list[tuple[str, float]]) -> list[tuple[str, float]]:
    ma, mb = dict(a), dict(b)
    return [(d, ma[d] / mb[d]) for d in sorted(set(ma) & set(mb)) if mb[d]]

REGIME_LABELS = {
    "structural-deai": ("结构性去AI", "指数下跌但等权上涨——抛压集中在权重/AI 链，多数个股在涨"),
    "mixed-pullback": ("分化回落", "指数与等权同跌，但 AI 链或部分板块逆势——不是全市场同向失血"),
    "broad-riskoff": ("全面避险", "指数与等权同跌且逆势板块稀少——抛压接近全市场"),
    "broad-riskon": ("全面风险偏好回升", "指数与宽度同涨——上涨扩散"),
    "narrow-rally": ("窄幅抱团上涨", "指数上涨但等权落后——少数权重股拉动"),
}

def classify_regime(spx_d1: float | None, rsp_d1: float | None, spread: float | None,
                    ai_vs_spx: float | None, sector_up: int | None,
                    adv_ratio: float | None = None) -> dict:
    """结构判别（纯函数，便于自检）。

    2026-11-02 修正：原实现用 `spread > 0.2` 单独触发 structural-deai，把「等权相对抗跌
    0.2pp」也算成该标签，且 desc 会写出与事实相反的「多数个股在涨」——10-30 实例：
    RSP −0.79%（下跌）、全成分股仅 45.3% 上涨，却被判为「结构性去AI」。
    现按文档 §4b 规则 6 收紧：该标签要求等权**实际上涨**；等权下跌时改判
    分化回落（有 AI 链或 ≥3 板块逆势）或全面避险（逆势稀少）。

    同一逻辑对称应用于上行分支：broad-riskon（desc「指数与宽度同涨」）要求
    `spread > 0.2` **且** 等权实际上涨；等权下跌时落 narrow-rally。
    `spread` 仅在 rsp_d1 与 spy_d1 均非空时才计算（见 build_structure），
    故 `(rsp_d1 or 0) > 0` 不会把「缺数据」误当「下跌」——缺数据时 spread 为 None，
    已在函数入口返回 unknown。

    2026-11-10 修正（上行分支以广度裁决）：原实现的 `narrow-rally` 是 `spread ≤ 0.2` 的
    **兜底分支**，于是 2026-11-09 的 SPX +2.35 / RSP +2.27（spread −0.10，纯噪声）被判
    「窄幅抱团上涨」，而其 desc 写「少数权重股拉动」——当日全成分股 84.3% 上涨、11/11 板块
    上涨，desc 与事实相反。现改为：`adv_ratio ≥ 60%` 直接判 `broad-riskon`（多数个股在涨就是
    扩散）；`adv_ratio < 45%` 且价差未显著为正判 `narrow-rally`（少数个股拉动）；45–60% 的
    模糊带仍用价差仲裁。`adv_ratio` 缺失（如无成分股数据）时退回原价差规则，保持向后兼容。
    """
    if spx_d1 is None or spread is None:
        return {"code": "unknown", "label": "数据不足", "desc": ""}
    if spx_d1 < 0:
        if rsp_d1 is not None and rsp_d1 > 0:
            code = "structural-deai" if spread > 0.2 else "mixed-pullback"
        elif rsp_d1 is None:
            code = "mixed-pullback"
        elif (ai_vs_spx or 0) > 0.3 or (sector_up or 0) >= 3:
            code = "mixed-pullback"
        else:
            code = "broad-riskoff"
    elif adv_ratio is not None and adv_ratio >= 60 and (rsp_d1 is None or rsp_d1 > 0):
        # 广度裁决（2026-11-10）：多数个股上涨即「上涨扩散」，不因价差落在 ±0.2pp 噪声区而翻成抱团
        code = "broad-riskon"
    elif adv_ratio is not None and adv_ratio < 45 and not (spread > 0.2 and (rsp_d1 or 0) > 0):
        # 少数个股上涨且价差未显著为正 → 抱团；若价差显著为正（等权领涨）仍算扩散
        code = "narrow-rally"
    elif spread > 0.2 and (rsp_d1 or 0) > 0:
        # 对称收紧（2026-11-02 二次修正）：broad-riskon 的 desc 是「指数与宽度同涨」，
        # 与 structural-deai 一样必须要求等权**实际上涨**。原实现只看 spread>0.2，
        # 理论上 SPX +0.02 / SPY −0.30 / RSP −0.05 会被判成「等权也涨」（等权其实在跌）。
        # 该情形落 narrow-rally：指数涨而等权跌，本属权重拉动。
        code = "broad-riskon"
    else:
        code = "narrow-rally"
    label, desc = REGIME_LABELS[code]
    return {"code": code, "label": label, "desc": desc}

def mark_breadth_cross_day(cur_b: dict, prev_b: dict | None, base_date: str | None) -> dict:
    """标注广度口径是否跨日可比（2026-11-20，审计 P1-4）。

    universe_key 变化（sp100 ↔ sp500）时，adv_ratio 与均线上方比例的跨日变化
    不能解释为市场改善/恶化——95 只近似口径会高估广度约 5pp。
    无可比基准时不动 cur_b，避免写出无意义的 comparable 字段。
    """
    if not prev_b:
        return cur_b
    pk, ck = prev_b.get("universe_key"), cur_b.get("universe_key")
    same = bool(pk and ck and pk == ck)
    cur_b["cross_day"] = {
        "base_date": base_date,
        "prev_universe_key": pk,
        "cur_universe_key": ck,
        "comparable": same,
        "note": "" if same else f"口径由 {pk or '—'} 切换为 {ck or '—'}，广度读数的跨日变化不可直接比较",
    }
    return cur_b

def build_structure(series: dict[str, list[tuple[str, float]]],
                    adv_ratio: float | None = None) -> dict:
    """结构判别：指数层 vs 宽度层，回答「全面避险」还是「结构性去AI」。
    口径：RSP−SPY 当日差 = 宽度；AI 链等权 vs 非AI 8行业等权；z≥2 个股数（跟踪池口径）。
    `adv_ratio` 为全成分股上涨占比，仅在 regime 上行分支做参与度裁决（见 classify_regime）；
    缺失时退回纯价差规则。调用方必须在 build_breadth 之后调用本函数。"""
    spx = series.get("^GSPC", [])
    spx_d1 = ret_n(spx, 1)
    spx20 = ret_n(spx, 20)
    rsp_d1 = ret_n(series.get("RSP", []), 1)
    spy_d1 = ret_n(series.get("SPY", []), 1)
    spread = round(rsp_d1 - spy_d1, 2) if (rsp_d1 is not None and spy_d1 is not None) else None

    ai_members = sorted({s for _, members in AI_THEMES.values() for s, _ in members})
    ai_d1s = [ret_n(series.get(s, []), 1) for s in ai_members]
    ai_d1s = [x for x in ai_d1s if x is not None]
    ai_d1 = round(sum(ai_d1s) / len(ai_d1s), 2) if ai_d1s else None

    def basket_ret(members: list[str], n: int) -> float | None:
        xs = [ret_n(series.get(s, []), n) for s in members]
        xs = [x for x in xs if x is not None]
        return round(sum(xs) / len(xs), 2) if xs else None

    # 三层拆解（2026-11-20，审计 P1-4）：
    #   vs_spx          市场比较（含行业、大小盘、权重方法、选股四类差异）
    #   vs_xlk          科技风格基准
    #   vs_sector_matched  按 AI 篮子的行业权重持有 XLK/XLU，剩下的才是选股效应
    xlk_d1, xlu_d1 = ret_n(series.get("XLK", []), 1), ret_n(series.get("XLU", []), 1)
    power = [s for s in ai_members if s in AI_POWER_NAMES]
    w_power = round(len(power) / len(ai_members), 4) if ai_members else 0.0
    sector_matched_d1 = (round(w_power * (xlu_d1 or 0) + (1 - w_power) * (xlk_d1 or 0), 2)
                         if (xlk_d1 is not None and xlu_d1 is not None and ai_members) else None)
    ai_d20 = basket_ret(ai_members, 20)
    xlk_d20, xlu_d20 = ret_n(series.get("XLK", []), 20), ret_n(series.get("XLU", []), 20)
    sector_matched_d20 = (round(w_power * (xlu_d20 or 0) + (1 - w_power) * (xlk_d20 or 0), 2)
                          if (xlk_d20 is not None and xlu_d20 is not None and ai_members) else None)

    non_ai_d1s = [ret_n(series.get(s, []), 1) for s in NON_AI_SECTORS]
    non_ai_d1s = [x for x in non_ai_d1s if x is not None]
    non_ai_d1 = round(sum(non_ai_d1s) / len(non_ai_d1s), 2) if non_ai_d1s else None

    # 离散度：各标的当日涨跌 / 近20日日收益标准差 → z；统计 |z|≥2
    # 2026-11-20：改为固定池（DISPERSION_POOL），不再遍历 series，避免池随取数清单漂移
    universe, z2, d1s, pool_missing = [], 0, [], []
    for sym in DISPERSION_POOL:
        ser = series.get(sym) or []
        if len(ser) < 22:
            pool_missing.append(sym)
            continue
        rets = [pct(ser[i][1], ser[i - 1][1]) for i in range(len(ser) - 20, len(ser))]
        rets = [r for r in rets if r is not None]
        if len(rets) < 15:
            pool_missing.append(sym)
            continue
        mean = sum(rets) / len(rets)
        sd = (sum((r - mean) ** 2 for r in rets) / max(len(rets) - 1, 1)) ** 0.5
        d1 = ret_n(ser, 1)
        if not sd or d1 is None:
            pool_missing.append(sym)
            continue
        universe.append(sym)
        d1s.append(d1)
        if abs((d1 - mean) / sd) >= 2:
            z2 += 1
    cs_std = None
    if len(d1s) > 2:
        m = sum(d1s) / len(d1s)
        cs_std = round((sum((x - m) ** 2 for x in d1s) / (len(d1s) - 1)) ** 0.5, 2)

    sector_up = sum(1 for s, _ in SECTORS
                    if (ret_n(series.get(s, []), 1) or 0) > 0)
    ai_vs_spx = round(ai_d1 - spx_d1, 2) if (ai_d1 is not None and spx_d1 is not None) else None

    # 判定顺序与阈值见 classify_regime()；RSP/SPY 只是「相对结构」线索，不等于市场广度，
    # 故上行分支的参与度由 adv_ratio（全成分股口径）裁决，见 2026-11-10 修正
    regime = classify_regime(spx_d1, rsp_d1, spread, ai_vs_spx, sector_up, adv_ratio)

    watch = []
    for gkey, (gname, members) in WATCHLIST.items():
        for t, n in members:
            ser = series.get(t, [])
            if not ser:
                continue
            block = ticker_block(ser, ret_n(spx, 20), spark=20)
            watch.append({"group": gkey, "group_name": gname, "ticker": t, "name": n, **block})

    return {
        "as_of": spx[-1][0] if spx else None,
        "index": {"spx_d1": spx_d1, "rsp_d1": rsp_d1, "spy_d1": spy_d1, "spread": spread,
                  "sector_up": sector_up, "sector_total": len(SECTORS)},
        "ai_chain": {
            "basket_d1": ai_d1, "vs_spx_d1": ai_vs_spx,
            "vs_xlk_d1": (round(ai_d1 - xlk_d1, 2) if (ai_d1 is not None and xlk_d1 is not None) else None),
            "sector_matched_d1": sector_matched_d1,
            "vs_sector_matched_d1": (round(ai_d1 - sector_matched_d1, 2)
                                     if (ai_d1 is not None and sector_matched_d1 is not None) else None),
            "basket_d20": ai_d20,
            "sector_matched_d20": sector_matched_d20,
            "vs_spx_d20": (round(ai_d20 - spx20, 2)
                           if (ai_d20 is not None and spx20 is not None) else None),
            "vs_xlk_d20": (round(ai_d20 - xlk_d20, 2)
                           if (ai_d20 is not None and xlk_d20 is not None) else None),
            "vs_sector_matched_d20": (round(ai_d20 - sector_matched_d20, 2)
                                      if (ai_d20 is not None and sector_matched_d20 is not None) else None),
            "industry_mix": {"XLK": round(1 - w_power, 4) if ai_members else None,
                             "XLU": w_power if ai_members else None},
            "note": ("三层拆解：vs_spx 是市场比较（同时含行业、大小盘、权重方法与选股差异）；"
                     "vs_xlk 是科技风格基准；vs_sector_matched 按 AI 篮子行业权重持有 XLK/XLU，"
                     "剩下的才是选股效应。篮子等权、指数市值加权，20 日收益为成员收益均值（未做再平衡）"),
        },
        "non_ai": {"basket_d1": non_ai_d1},
        "dispersion": {
            "cs_std": cs_std, "z2_count": z2, "universe": len(universe),
            "pool_key": DISPERSION_POOL_KEY,
            "pool_expected": len(DISPERSION_POOL),
            "pool_missing": pool_missing,
            "note": (f"z≥2 与横截面标准差基于固定池 {DISPERSION_POOL_KEY}"
                     f"（{len(universe)}/{len(DISPERSION_POOL)} 只：MAG7 + AI 篮子 + 观察池 + 11 个 GICS 行业 ETF）。"
                     "池版本固定后跨日可比；此前 57→58→64 的变动来自取数清单扩充（11-18 加入 9 只 ETF 比值标的），"
                     "旧读数的跨日差异不可直接解释为分化变化"),
        },
        "breadth_note": "RSP−SPY 仅为相对结构线索；个股广度见 breadth 段（涨跌家数、20/50/200 日均线上方占比、52 周新高新低），口径以其中 universe_label 为准",
        "regime": regime,
        "watchlist": watch,
    }

# ---------------------------------------------------------------- 广度 / 估值 / 事件
# 广度口径（2026-11-02 起默认全成分股）：
#   sp500 = 维基官方成分约 502 只（默认，约 80s）——口径唯一，跨日可比，判断「权重拖累 vs 广泛下跌」才成立
#   sp100 = 自维护蓝筹近似 95 只（约 15s）——仅用于快速手工复盘，**会高估广度**
#   环境变量 US_BREADTH_UNIVERSE 或 --breadth-universe 覆盖
# 实测反例（2026-10-30）：sp100 近似 48/47=50.5% 上涨，全成分股 228/275=45.3% 上涨，差 5.2pp。
SP100_LIST = """AAPL MSFT NVDA GOOGL AMZN META TSLA AVGO ORCL CRM ADBE AMD INTC QCOM TXN MU AMAT
LRCX KLAC ADI NOW INTU IBM CSCO ACN NFLX DIS CMCSA TMUS VZ T BRK-B JPM V MA BAC WFC GS MS
AXP BLK SPGI C SCHW CB PGR USB LLY UNH JNJ ABBV MRK PFE TMO ABT DHR AMGN GILD VRTX REGN
ISRG MDT SYK BMY WMT COST PG KO PEP PM MO MCD SBUX NKE HD LOW TGT TJX CAT DE HON UPS RTX
LMT GE BA UNP XOM CVX COP SLB LIN NEE DUK SO""".split()
BREADTH_UNIVERSE = os.environ.get("US_BREADTH_UNIVERSE", "sp500").strip().lower()

def fetch_sp100_symbols() -> list[str]:
    return sorted(set(SP100_LIST))

def pick_universe(kind: str) -> tuple[list[str], str, str]:
    """返回 (成分列表, 口径标签, 口径键)。

    sp500 取数失败时**降级为 sp100 并同步改写标签/键**——不能拿 95 只的读数冒充全成分股。
    """
    if kind == "sp500":
        syms = fetch_sp500_symbols()
        if syms and len(syms) >= 450:
            return syms, "S&P 500（全成分股）", "sp500"
        print("  [warn] S&P500 成分股列表不可用，广度降级为 S&P100 近似口径", flush=True)
    return fetch_sp100_symbols(), "S&P 100（OEX 近似，季度复核）", "sp100"

def fetch_sp500_symbols() -> list[str] | None:
    """S&P 500 成分股：维基 wikitext → 本地缓存 → None（由 pick_universe 降级）。

    维基不可用时读 config/sp500_symbols.json（上次成功抓取的快照），避免一次外部站点抖动
    就把全成分股口径打回 95 只近似口径。
    """
    try:
        url = ("https://en.wikipedia.org/w/api.php?action=parse&page=List_of_S%26P_500_companies"
               "&prop=wikitext&format=json&formatversion=2")
        wt = json.loads(http_get(url))["parse"]["wikitext"]
        syms = re.findall(r"\{\{(?:NyseSymbol|NasdaqSymbol)\|([A-Z.\-]+)\}\}", wt)
        syms = sorted({s.replace(".", "-") for s in syms})
        if len(syms) >= 450:
            try:
                SP500_CACHE.parent.mkdir(parents=True, exist_ok=True)
                SP500_CACHE.write_text(json.dumps(
                    {"as_of": datetime.now(CN_TZ).strftime("%Y-%m-%d"),
                     "source": "wikipedia", "symbols": syms}, ensure_ascii=False), encoding="utf-8")
            except OSError as e:  # noqa: BLE001
                print(f"  [warn] S&P500 缓存写入失败: {e}", flush=True)
            return syms
        print(f"  [warn] S&P500 列表条数异常（{len(syms)} 只），改用本地缓存", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] S&P500 列表: {e}；改用本地缓存", flush=True)
    try:
        cache = json.loads(SP500_CACHE.read_text(encoding="utf-8"))
        syms = [s for s in cache.get("symbols", []) if isinstance(s, str)]
        if len(syms) >= 450:
            print(f"  [info] 使用本地成分股缓存 {cache.get('as_of')}（{len(syms)} 只）", flush=True)
            return syms
    except (OSError, ValueError):
        pass
    return None

def yahoo_batch(symbols: list[str], workers: int = 8) -> dict[str, list[tuple[str, float]]]:
    """并发抓 1 年日线，单 symbol 失败隔离。"""
    import urllib.parse as up
    UA_H = UA

    def one(sym: str):
        for attempt in range(2):
            try:
                url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{up.quote(sym)}"
                       "?range=1y&interval=1d&includePrePost=false")
                d = json.loads(http_get(url))
                res = d["chart"]["result"][0]
                ts, closes = res["timestamp"], res["indicators"]["quote"][0]["close"]
                closes = fill_trailing_close(ts, closes, res.get("meta") or {})
                out = {}
                for t, c in zip(ts, closes):
                    if c is None:
                        continue
                    dstr = datetime.fromtimestamp(t, tz=timezone.utc).astimezone(
                        timezone(timedelta(hours=-4))).strftime("%Y-%m-%d")
                    out[dstr] = float(c)
                return sym, as_of_truncate(sorted(out.items()))
            except Exception:  # noqa: BLE001
                if attempt:
                    return sym, []
                time.sleep(0.4)
        return sym, []

    with ThreadPoolExecutor(max_workers=workers) as ex:
        return dict(ex.map(one, symbols))

def build_breadth(symbols: list[str], series: dict[str, list[tuple[str, float]]],
                  spx: list[tuple[str, float]], universe_label: str = "",
                  universe_key: str = "sp500") -> dict:
    """真实广度：全成分股口径的涨跌家数与均线/新高新低。"""
    if not spx:
        return {"error": "no spx"}
    ref_date = spx[-1][0]
    adv = dec = flat = 0
    a20 = a50 = a200 = n20 = n50 = n200 = 0
    hi52 = lo52 = 0
    used = 0
    stale = 0
    for sym in symbols:
        ser = series.get(sym) or []
        if ser and ser[-1][0] != ref_date:
            # 末根日线不是基准日（停牌／取数滞后）：若照旧计算会把「前一日涨跌」当成当日涨跌
            stale += 1
            continue
        closes = [c for d, c in ser if d <= ref_date]
        if len(closes) < 2:
            continue
        used += 1
        last, prev = closes[-1], closes[-2]
        if last > prev:
            adv += 1
        elif last < prev:
            dec += 1
        else:
            flat += 1
        for n, name in ((20, "20"), (50, "50"), (200, "200")):
            if len(closes) >= n:
                ma = sum(closes[-n:]) / n
                if name == "20":
                    n20 += 1; a20 += 1 if last > ma else 0
                elif name == "50":
                    n50 += 1; a50 += 1 if last > ma else 0
                else:
                    n200 += 1; a200 += 1 if last > ma else 0
        window = closes[-252:]
        if len(window) >= 200:
            if last >= max(window):
                hi52 += 1
            if last <= min(window):
                lo52 += 1
    pct = lambda a, n: round(a / n * 100, 1) if n else None
    return {
        "date": ref_date, "universe": len(symbols), "covered": used,
        "adv": adv, "dec": dec, "flat": flat,
        "adv_ratio": pct(adv, used),
        "pct_above_20": pct(a20, n20), "pct_above_50": pct(a50, n50), "pct_above_200": pct(a200, n200),
        "hi_52w": hi52, "lo_52w": lo52,
        "universe_key": universe_key,
        "universe_label": universe_label or "S&P 500（全成分股）",
        "note": (f"口径：{universe_label or 'S&P500'} {used}/{len(symbols)} 只（近1年日线）；停牌/退市/取数失败自动剔除"
                 + (f"；{stale} 只末根日线早于 {ref_date}（停牌或取数滞后）已剔除" if stale else "")),
        "upgrade": ("当前为 S&P100 近似口径（95 只蓝筹，会高估广度）；全成分股：--breadth-universe sp500（约 80 秒）")
                    if universe_key != "sp500" else "全成分股口径；如需加速可 --breadth-universe sp100（约 15 秒，会高估广度）",
    }

MULTPL_URL = "https://www.multpl.com/s-p-500-pe-ratio/table/by-month"
# 文本代理只换传输通道，取回的仍是 multpl 同一张表。2026-11-25 实测：multpl 直连超时、
# 走本地代理 TLS 握手被拒（schannel 35 / python UNEXPECTED_EOF），而 r.jina.ai 可 200 取回，
# 且最新一期「Nov 23, 2026 †24.69」与 20261123 快照的 PE 24.69 逐位一致 —— 同源同序列，
# 因此 10 年分位与 hist 连续，不构成口径变更。
READER_PREFIX = "https://r.jina.ai/"
_DATE_RE = r"([A-Za-z]{3}) (\d{1,2}), (\d{4})"
# 10 年分位需要至少 120 个月度点；解析结果少于该数即视为取到残页，必须换通道而不是照算，
# 否则「10 年分位」会被静默算成短窗口分位（一类不易察觉的错数）。
MIN_PE_POINTS = 120


def _is_estimate(raw_cell: str) -> bool:
    return "†" in raw_cell


def _multpl_points_html(html: str) -> list[tuple[str, float, bool]]:
    """解析 multpl 月表 HTML。值单元格含 &#x2002; 等实体，取最后一个数字才是 PE。"""
    pts = []
    for r in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)
        if len(cells) < 2:
            continue
        date_txt = html_lib.unescape(re.sub(r"<[^>]+>", "", cells[0])).strip()
        val_txt = html_lib.unescape(re.sub(r"<[^>]+>", "", cells[1])).strip()
        m = re.match(_DATE_RE, date_txt)
        nums = re.findall(r"\d+(?:\.\d+)?", val_txt)
        if not (m and nums):
            continue
        dt = datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%b %d %Y")
        pts.append((dt.strftime("%Y-%m-%d"), float(nums[-1]), _is_estimate(val_txt)))
    return pts


def _multpl_points_markdown(text: str) -> list[tuple[str, float, bool]]:
    """解析 r.jina.ai 返回的同一张月表（Markdown 表格行）。非表格行与表头自动跳过。"""
    pts = []
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        m = re.match(_DATE_RE, cells[0])
        nums = re.findall(r"\d+(?:\.\d+)?", cells[1])
        if not (m and nums):
            continue
        dt = datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%b %d %Y")
        pts.append((dt.strftime("%Y-%m-%d"), float(nums[-1]), _is_estimate(cells[1])))
    return pts


def _is_estimate(raw_cell: str) -> bool:
    return "†" in raw_cell


def build_valuation(real10: float | None) -> dict | None:
    """估值：标普500 滚动 PE（multpl 月度）+ 10年分位 + 盈利收益率/实际利率差。

    主通道为 multpl 直连；失败时回退到文本代理读同一张表，`transport` 字段记录实际通道，
    估值 note 与顶层 notes 都会带出，便于事后区分「真降级」与「换通道但数据同源」。
    两条通道都失败才返回 None（此时前端显示「—」，由调用方写 notes）。
    """
    pts, transport, errs = [], None, []
    try:
        html = http_get(MULTPL_URL).decode("utf-8", "replace")
        got = _multpl_points_html(html)
        if len(got) >= MIN_PE_POINTS:
            pts, transport = got, "direct"
        else:
            errs.append(f"direct: 仅解析出 {len(got)} 个月度点（< {MIN_PE_POINTS}），疑残页")
    except Exception as e:  # noqa: BLE001
        errs.append(f"direct: {e}")
    if not pts:
        try:
            txt = http_get(READER_PREFIX + MULTPL_URL, timeout=45, retries=1).decode("utf-8", "replace")
            got = _multpl_points_markdown(txt)
            if len(got) >= MIN_PE_POINTS:
                pts, transport = got, "reader"
            else:
                errs.append(f"reader: 仅解析出 {len(got)} 个月度点（< {MIN_PE_POINTS}），疑残页")
        except Exception as e:  # noqa: BLE001
            errs.append(f"reader: {e}")
    if not pts:
        print(f"  [warn] valuation: {'; '.join(errs)}", flush=True)
        return None
    if AS_OF:
        pts = [p for p in pts if p[0] <= AS_OF]
    if not pts:
        return None
    pts.sort()
    pe, pe_date, est = pts[-1][1], pts[-1][0], pts[-1][2]
    hist = [v for _, v, _ in pts[-120:]]
    pctl = round(sum(1 for x in hist if x <= pe) / len(hist) * 100, 0)
    ey = round(100 / pe, 2)
    erp = round(ey - real10, 2) if real10 is not None else None
    note = ("标普500 滚动 PE（multpl 月度，含 † 标注为估算值）；"
            "估值利差 = 盈利收益率 − 10Y 实际利率（按公式命名，非预期超额回报；十年分位主要来自月度 PE）")
    if transport == "reader":
        note += "；本日 multpl 直连不可用，经文本代理取回同一张表（同源同序列，口径未变）"
    if est:
        note += "；最新一期带 † 为估算值"
    return {"pe": round(pe, 2), "pe_date": pe_date, "pe_pct10y": pctl,
            "earnings_yield": ey, "real10": real10, "erp_vs_real": erp,
            "source": "multpl", "transport": transport,
            "hist": [{"date": d, "pe": round(v, 2)} for d, v, _ in pts[-120:]],
            "note": note}

# 只保留对定价有直接影响的一类数据，过滤地区联储调查/资产负债表等噪声
MACRO_KEYWORDS = ("CPI", "Core PCE", "PCE Price", "Nonfarm", "Unemployment Rate", "GDP",
                  "Retail Sales", "ISM Manufacturing", "ISM Services", "Consumer Confidence",
                  "Consumer Sentiment", "Inflation Expectations", "PPI", "Jobless Claims",
                  "Durable Goods", "ADP Employment", "Housing Starts", "FOMC",
                  "Fed Interest Rate Decision", "Fed Chair",
                  "Chicago PMI", "Philly Fed", "Empire State")

def _clean_econ(v) -> str | None:
    """清理 Nasdaq 的经济数据单元格：`&nbsp;` / 不换行空格 / 占位符一律视为缺失。"""
    s = (v or "").replace("&nbsp;", " ").replace("\xa0", " ").strip()
    return s or None

def _parse_econ_value(v) -> tuple[float | None, str]:
    """把 Nasdaq 的经济数据字符串（'4.089B' / '0.80%' / '1,253'）拆成数值与单位。"""
    s = (v or "").strip().replace(",", "")
    if not s or s in ("--", "N/A", "-"):
        return None, ""
    for suf, mult in (("B", 1e9), ("M", 1e6), ("K", 1e3), ("%", 1.0)):
        if s.endswith(suf):
            try:
                return float(s[:-len(suf)]) * mult, suf
            except ValueError:
                return None, ""
    try:
        return float(s), ""
    except ValueError:
        return None, ""

def _econ_surprise(actual, consensus) -> tuple[float | None, str | None]:
    """预期差 = 实际 − 预期，仅在两者单位一致时给出。

    单位不一致（如实际 4.089B、预期 16.6B 却一个是存量一个是流量）宁可不给，
    也不做量级换算——换算出来的「预期差」比没有更危险。
    """
    a_v, a_u = _parse_econ_value(actual)
    c_v, c_u = _parse_econ_value(consensus)
    if a_v is None or c_v is None or a_u != c_u:
        return None, None
    return round(a_v - c_v, 4), a_u

def fetch_macro_events(days: int = 7, past_days: int = 3) -> list[dict]:
    """美国宏观事件日历。

    2026-11-25（A1）：窗口由「未来 days 天」扩为「过去 past_days 天 + 未来 days 天」。
    过去的日期 Nasdaq 会返回 `actual`，这是判断「今天有没有新数据」的唯一硬来源——
    没有它，日报只能凭记忆写「今天无数据」，无法核对。
    注意 consensus 覆盖率仅约 27%（实测 2026-11-20：美国 22 条中 6 条），
    故 `surprise` 只在两者同单位可算时给出，其余为 null，不得当 0 处理。

    另一处坑（2026-11-25 实测）：Nasdaq 对「当天及未来」的条目也会填 `actual`，
    例如 2026-11-25 10:00 ET 的 CB Consumer Confidence 在美东尚未发生时就已带 103.3。
    无法区分那是本期值还是预填值，故 **只对严格早于今天的日期取 actual**，
    当天及未来一律置 None。自动化在美东收盘后（北京 07:00）运行，不受影响。
    """
    out = []
    base = as_of_anchor()
    today = base.strftime("%Y-%m-%d")
    for i in range(-past_days, days):
        d = (base + timedelta(days=i)).strftime("%Y-%m-%d")
        try:
            data = json.loads(http_get(f"https://api.nasdaq.com/api/calendar/economicevents?date={d}"))
            rows = ((data.get("data") or {}).get("events")
                    or (data.get("data") or {}).get("rows") or [])
            for r in rows:
                if (r.get("country") or "") != "United States":
                    continue
                name = (r.get("eventName") or "").strip()
                if not any(k.lower() in name.lower() for k in MACRO_KEYWORDS):
                    continue
                if any(k in name for k in ("Balance Sheet", "FOMC Statement",
                                           "FOMC Press Conference", "Fed Interest Rate Decision")):
                    continue  # FOMC 已有独立行，避免重复
                if any(x["date"] == d and x["label"] == name for x in out):
                    continue
                actual = _clean_econ(r.get("actual")) if d < today else None
                consensus = _clean_econ(r.get("consensus"))
                previous = _clean_econ(r.get("previous"))
                surprise, s_unit = _econ_surprise(actual, consensus)
                detail = (f"公布 {actual} · 预期 {consensus or '—'} · 前值 {previous or '—'}"
                          if actual else f"预期 {consensus or '—'} · 前值 {previous or '—'}")
                out.append({"date": d, "type": "macro", "label": name,
                            "actual": actual, "consensus": consensus, "previous": previous,
                            "surprise": surprise, "surprise_unit": s_unit,
                            "detail": detail, "time": r.get("gmt")})
        except Exception as e:  # noqa: BLE001
            print(f"  [warn] macro {d}: {e}", flush=True)
    return out

def fetch_treasury_auctions(days: int = 14) -> list[dict]:
    out = []
    try:
        data = json.loads(http_get(
            f"https://www.treasurydirect.gov/TA_WS/securities/upcoming?format=json&days={days}"))
        seen = set()
        for r in data:
            st = r.get("securityType") or ""
            if st not in ("Note", "Bond", "TIPS"):
                continue
            auction = (r.get("auctionDate") or "")[:10]
            issue = (r.get("issueDate") or "")[:10]
            when = auction or issue
            label = f"{st} {r.get('securityTerm') or ''} " + ("拍卖" if auction else "发行")
            key = (label, when)
            if key in seen:
                continue
            seen.add(key)
            amt = r.get("offeringAmount")
            amt_bn = round(float(amt) / 1e9, 1) if amt else None
            out.append({"date": when, "type": "auction", "label": label,
                        "amount_bn": amt_bn,
                        "detail": (f"发行 {amt_bn}B · " if amt_bn else "") +
                                  (f"结算 {issue}" if auction else f"拍卖日未公布 · 结算 {issue}"),
                        "time": None})
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] auctions: {e}", flush=True)
    return out

def fetch_fomc_dates() -> list[dict]:
    """美联储 FOMC 日历（抓取当年会议区间）。"""
    out = []
    try:
        html = http_get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm").decode("utf-8", "replace")
        year = as_of_anchor().year
        blocks = re.split(r"(\d{4}) FOMC Meetings", html)
        for i in range(1, len(blocks) - 1, 2):
            y = int(blocks[i]); block = blocks[i + 1]
            if y != year:
                continue
            for mm in re.finditer(
                    r'fomc-meeting__month[^>]*><strong>(\w+)</strong></div>.*?'
                    r'fomc-meeting__date[^>]*>(\d{1,2})(?:-(\d{1,2}))?', block, re.S):
                mon, d1, d2 = mm.group(1), mm.group(2), mm.group(3)
                day = int(d2 or d1)
                try:
                    dt = datetime.strptime(f"{mon} {day} {y}", "%B %d %Y")
                except ValueError:
                    continue
                out.append({"date": dt.strftime("%Y-%m-%d"), "type": "fomc",
                            "label": "FOMC 利率决议", "detail": f"会议 {mon} {d1}{'-' + d2 if d2 else ''}", "time": "14:00 ET"})
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] fomc: {e}", flush=True)
    return out

def fetch_earnings_events(days: int = 10, watch: set[str] | None = None) -> list[dict]:
    watch = watch or set()
    out = []
    base = as_of_anchor()
    for i in range(days):
        d = (base + timedelta(days=i)).strftime("%Y-%m-%d")
        try:
            data = json.loads(http_get(f"https://api.nasdaq.com/api/calendar/earnings?date={d}"))
            rows = ((data.get("data") or {}).get("rows") or [])
            for r in rows:
                sym = (r.get("symbol") or "").upper()
                if sym not in watch:
                    continue
                out.append({"date": d, "type": "earnings", "label": f"{sym} 财报",
                            "detail": f"{r.get('name') or ''} · {('盘前' if 'pre' in (r.get('time') or '') else '盘后')} · EPS 预期 {r.get('epsForecast') or '—'}",
                            "time": r.get("time")})
        except Exception as e:  # noqa: BLE001
            print(f"  [warn] earnings {d}: {e}", flush=True)
    return out

def _weekly(series: list[tuple[str, float]], max_points: int = 300) -> list[list]:
    """日频 → 周频（取每周最后一个观测），并截断到 max_points。"""
    if not series:
        return []
    by_week: dict[str, tuple[str, float]] = {}
    for d, v in series:
        try:
            iso = datetime.strptime(d, "%Y-%m-%d").isocalendar()
        except ValueError:
            continue
        by_week[f"{iso[0]}-W{iso[1]:02d}"] = (d, v)
    out = [[d, round(v, 4)] for _, (d, v) in sorted(by_week.items())]
    return out[-max_points:]

def align_rate_triplet(be: list[tuple[str, float]], real: list[tuple[str, float]],
                       nom: list[tuple[str, float]]) -> tuple[str | None, dict]:
    """把名义/实际/盈亏平衡三个 10Y 序列对齐到「三者共同最新日」。

    FRED 的 T10YIE 常比 DFII10/DGS10 提前一个交易日更新，各自取末点会拼出跨日组合，
    例如 2026-11-09：实际 2.63(11-06) + 盈亏平衡 2.22(11-09) = 4.85 ≠ 名义 4.86(11-06)。
    统一取交集最大日期可保证 ternary 恒等式闭合。无交集（极端缺数）时退回各自末点，
    返回 common=None 由调用方在 note 中声明不可相减。
    """
    be_map, real_map, nom_map = dict(be), dict(real), dict(nom)
    common = max((d for d in be_map if d in real_map and d in nom_map), default=None)
    if common:
        return common, {"be10": be_map[common], "real10": real_map[common], "nom10": nom_map[common]}
    return None, {"be10": last_v(be), "real10": last_v(real), "nom10": last_v(nom)}


def build_inflation_block() -> dict | None:
    """通胀预期与现实利率：盈亏平衡、实际利率、油/金、CPI 同比。
    数据：FRED T10YIE / DFII10 / DGS10 / CPIAUCSL；Yahoo CL=F / GC=F / ^GSPC（5 年）。"""
    try:
        be = fred_series("T10YIE", 1500)
        real = fred_series("DFII10", 1500)
        nom = fred_series("DGS10", 1500)
        cpi = fred_series("CPIAUCSL", 40)
        wti = yahoo_daily("CL=F", "5y")
        gold = yahoo_daily("GC=F", "5y")
        spx = yahoo_daily("^GSPC", "5y")
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] inflation: {e}", flush=True)
        return None
    if not (be and real and gold and wti):
        return None

    # CPI 同比（月度）
    cpi_yoy = []
    for i in range(12, len(cpi)):
        base = cpi[i - 12][1]
        if base:
            cpi_yoy.append([cpi[i][0][:7], round((cpi[i][1] / base - 1) * 100, 2)])

    gold_map = dict(gold)
    go = [[d, round(gold_map[d] / w, 4)] for d, w in wti if d in gold_map and w]
    go_w = _weekly(go)

    # 归一化（首点=100），用于比较相对表现
    def indexed(rows: list[list]) -> list[list]:
        if not rows:
            return []
        base = rows[0][1]
        return [[d, round(v / base * 100, 1)] for d, v in rows] if base else []

    spx_w = _weekly(spx)
    go_idx = indexed(go_w)
    spx_idx = indexed(spx_w)

    # 利率三件套必须落在同一天（详见 align_rate_triplet）。研判做恒等式拆解另有硬要求：
    # 用 rates 段的 real10 / breakeven10（与快照同日的财政部曲线），不要用本块 latest。
    rate_dates = {"be10": be[-1][0] if be else None,
                  "real10": real[-1][0] if real else None,
                  "nom10": nom[-1][0] if nom else None}
    common, trio = align_rate_triplet(be, real, nom)

    latest = {
        "be10": trio["be10"], "real10": trio["real10"], "nom10": trio["nom10"],
        "wti": wti[-1][1] if wti else None, "gold": gold[-1][1] if gold else None,
        "gold_oil": round(gold[-1][1] / wti[-1][1], 2) if (wti and gold and wti[-1][1]) else None,
        "cpi_yoy": cpi_yoy[-1][1] if cpi_yoy else None,
        "cpi_month": cpi_yoy[-1][0] if cpi_yoy else None,
    }
    return {
        "as_of": be[-1][0] if be else None,
        "rates_as_of": common,
        "rate_dates": rate_dates,
        "latest": latest,
        "series": {
            "be10": _weekly(be), "real10": _weekly(real), "nom10": _weekly(nom),
            "wti": _weekly(wti), "gold": _weekly(gold),
            "gold_oil": go_w, "spx_idx": spx_idx, "gold_oil_idx": go_idx,
            "cpi_yoy": cpi_yoy,
        },
        "note": ("盈亏平衡=名义−实际，含通胀风险溢价与流动性因素，不等于纯粹的通胀预期；"
                 "latest 的 be10/real10/nom10 统一取三者共同最新日（rates_as_of），可相减闭合；"
                 "各序列真实末点见 rate_dates（T10YIE 通常比 DFII10/DGS10 早一日）。"
                 "研判做恒等式拆解请用 rates 段的 real10 / breakeven10（与快照同日的财政部曲线）。"
                 "油价→通胀预期为经验关系而非因果；黄金与实际利率为机会成本关系，近年相关性有漂移。"),
        "source": "FRED T10YIE/DFII10/DGS10/CPIAUCSL · Yahoo CL=F/GC=F/^GSPC（周频抽样，CPI 为同比）",
    }

# ---------------------------------------------------------------- ETF 比值矩阵
def _zscore(vals: list[float], n: int = 60) -> float | None:
    """当前值相对过去 n 个观测的标准化偏离；样本不足 30 返回 None。"""
    w = [v for v in vals[-n:] if v is not None]
    if len(w) < 30:
        return None
    m = sum(w) / len(w)
    var = sum((x - m) ** 2 for x in w) / (len(w) - 1)
    sd = var ** 0.5
    if not sd:
        return None
    return round((vals[-1] - m) / sd, 2)

def build_etf_ratios(series: dict[str, list[tuple[str, float]]]) -> dict | None:
    """9 组 ETF 结构比值：5/20 日变化 + 60 日 z-score。

    只输出变化与标准化偏离，不赋予「比值 > 1」任何绝对含义。
    """
    rows, missing, as_of = [], [], ""
    for num, den, key, name, meaning in ETF_RATIOS:
        a, b = dict(series.get(num) or []), dict(series.get(den) or [])
        dates = sorted(set(a) & set(b))
        if len(dates) < 31:
            missing.append(f"{num}/{den}（共同交易日 {len(dates)}）")
            rows.append({"key": key, "name": name, "num": num, "den": den,
                         "meaning": meaning, "last": None, "d5": None, "d20": None,
                         "z60": None, "spark": []})
            continue
        ratio = [a[d] / b[d] for d in dates if b[d]]
        rser = list(zip(dates, ratio))
        as_of = as_of or dates[-1]
        rows.append({
            "key": key, "name": name, "num": num, "den": den, "meaning": meaning,
            "last": round(ratio[-1], 4),
            "d5": ret_n(rser, 5), "d20": ret_n(rser, 20),
            "z60": _zscore(ratio),
            "spark": [round(v, 4) for v in ratio[-20:]],
        })
    if not rows:
        return None
    return {
        "as_of": as_of,
        "rows": rows,
        "note": ("比值只用于比较变化：d5/d20 为比值本身的百分比变化；z60 为当前比值相对过去 60 个"
                 "交易日的标准化偏离（|z|≥1.5 视为极端）。绝对水平无统一经济含义。"),
        "missing": missing,
    }

# ---------------------------------------------------------------- 原油与成品油
def _eia_weekly(key: str) -> list[tuple[str, float]]:
    """EIA 周度 xls → [(YYYY-MM-DD, value)] 升序；失败返回 []。

    走 eia.gov 的 hist_xls 静态文件（无需 API key）。FRED 已不再分发这些库存序列
    （2026-11-19 实测 WCESTUS1/WGTSTUS1 返回 series does not exist）。
    """
    code = EIA_ALL[key][0]
    try:
        raw = http_get(f"https://www.eia.gov/dnav/pet/hist_xls/{code}.xls")
        import xlrd  # vendor
        book = xlrd.open_workbook(file_contents=raw)
        sh = book.sheet_by_name("Data 1")
        out = []
        for r in range(3, sh.nrows):
            d, v = sh.cell_value(r, 0), sh.cell_value(r, 1)
            if not isinstance(d, (int, float)) or not isinstance(v, (int, float)):
                continue
            day = (datetime(1899, 12, 30) + timedelta(days=int(d))).strftime("%Y-%m-%d")
            out.append((day, float(v)))
        if AS_OF:
            out = [x for x in out if x[0] <= AS_OF]
        return out
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] EIA {code}: {e}", flush=True)
        return []

def _seasonal_dev(ser: list[tuple[str, float]]) -> float | None:
    """最新值相对前 5 年同周（±21 天）均值的偏离 %，用于剔除季节性。"""
    if len(ser) < 60:
        return None
    latest_d, latest_v = ser[-1]
    base = datetime.strptime(latest_d, "%Y-%m-%d")
    picks = []
    for k in range(1, 6):
        target = base - timedelta(days=365 * k)
        best = min(ser, key=lambda x: abs((datetime.strptime(x[0], "%Y-%m-%d") - target).days))
        if abs((datetime.strptime(best[0], "%Y-%m-%d") - target).days) <= 21:
            picks.append(best[1])
    if len(picks) < 3:
        return None
    avg = sum(picks) / len(picks)
    return round((latest_v / avg - 1) * 100, 1) if avg else None

def _pctile(hist: list[float], v: float | None) -> float | None:
    if not hist or v is None:
        return None
    return round(sum(1 for x in hist if x <= v) / len(hist) * 100, 1)

def build_oil_block(series: dict[str, list[tuple[str, float]]] | None = None) -> dict | None:
    """原油与成品油：价格/跨区价差、裂解价差（含 5 年分位）、EIA 周度库存与炼厂投入、
    三情形状态判别、以及明确的数据缺口。

    免费口径只覆盖美国：ICE 欧洲柴油、新加坡 MOPS 柴油、Dubai 月差、中东装船到港均不可得，
    故「亚洲受影响最大」在本站不可验证，只列为缺口。
    """
    def merge(local: list[tuple[str, float]], sym: str) -> list[tuple[str, float]]:
        """用主流程 series 的当日收盘覆盖 5y 序列的重叠日，避免两次请求的报价漂移
        造成「速览 WTI −4.29% / 原油板块 −4.24%」这类跨模块不一致。"""
        cur = dict((series or {}).get(sym) or [])
        return [(d, cur.get(d, v)) for d, v in local] if cur else local

    wti = merge(yahoo_daily("CL=F", "5y"), "CL=F")
    if not wti:
        return None
    brent = merge(yahoo_daily("BZ=F", "5y"), "BZ=F")
    rb = merge(yahoo_daily("RB=F", "5y"), "RB=F")
    ho = merge(yahoo_daily("HO=F", "5y"), "HO=F")

    def crack_series(prod: list[tuple[str, float]], mult: float) -> list[tuple[str, float]]:
        pm, wm = dict(prod), dict(wti)
        return [(d, pm[d] * mult - wm[d]) for d in sorted(set(pm) & set(wm))]

    gas_c, dist_c = crack_series(rb, 42.0), crack_series(ho, 42.0)
    gas_v = gas_c[-1][1] if gas_c else None
    dist_v = dist_c[-1][1] if dist_c else None

    bw_ser = [(d, dict(brent)[d] - dict(wti)[d]) for d in sorted(set(dict(brent)) & set(dict(wti)))]

    wti_d1, wti_d5, wti_d20 = ret_n(wti, 1), ret_n(wti, 5), ret_n(wti, 20)
    price = {
        "wti": round(wti[-1][1], 2), "wti_date": wti[-1][0],
        "wti_d1": wti_d1, "wti_d5": wti_d5, "wti_d20": wti_d20,
        "brent": round(brent[-1][1], 2) if brent else None,
        "brent_wti": round(bw_ser[-1][1], 2) if bw_ser else None,
        "brent_wti_d20": ret_n(bw_ser, 20) if bw_ser else None,
        "wti_spark": [round(v, 2) for _, v in wti[-20:]],
        "brent_wti_spark": [round(v, 2) for _, v in bw_ser[-20:]],
    }
    crack = {
        "gasoline": {"name": "汽油（RBOB×42 − WTI）", "value": round(gas_v, 2) if gas_v is not None else None,
                     "d5": ret_n(gas_c, 5), "d20": ret_n(gas_c, 20),
                     "pct5y": _pctile([v for _, v in gas_c], gas_v),
                     "spark": [round(v, 2) for _, v in gas_c[-20:]]},
        "distillate": {"name": "馏分油（HO×42 − WTI）", "value": round(dist_v, 2) if dist_v is not None else None,
                       "d5": ret_n(dist_c, 5), "d20": ret_n(dist_c, 20),
                       "pct5y": _pctile([v for _, v in dist_c], dist_v),
                       "spark": [round(v, 2) for _, v in dist_c[-20:]]},
        "note": ("美国口径：汽油 RB×42−WTI、馏分油 HO×42−WTI（美元/桶）；与 ICE 欧洲柴油裂解"
                 "（Gasoil/Brent）不可直接比较。分位基于近 5 年日线。"),
    }

    inv, raw = [], {}
    for key, (code, name, unit) in EIA_SERIES.items():
        ser = _eia_weekly(key)
        raw[key] = ser
        if not ser:
            continue
        last_d, last_v = ser[-1]
        prev4 = ser[-5][1] if len(ser) >= 5 else None
        year_ago = ser[-53][1] if len(ser) >= 53 else None
        scale = 1000.0 if unit == "千桶" else 1.0
        inv.append({
            "key": key, "name": name, "date": last_d,
            "unit": "百万桶" if unit == "千桶" else unit,
            "value": round(last_v / scale, 1),
            "m4": pct(last_v, prev4), "yoy": pct(last_v, year_ago),
            "dev5y": _seasonal_dev(ser),
            "spark": [round(v / scale, 1) for _, v in ser[-20:]],
        })

    # 炼厂运行与隐含需求（2026-11-20，审计 P2-6）：库存无法区分「供应过剩」与「需求走弱」，
    # 这两组数据才行——开工率看供给端复产程度，product supplied 看终端消费。
    flow = []
    for key, (code, name, unit) in EIA_FLOW_SERIES.items():
        ser = _eia_weekly(key)
        if not ser:
            continue
        last_d, last_v = ser[-1]
        prev4 = ser[-5][1] if len(ser) >= 5 else None
        year_ago = ser[-53][1] if len(ser) >= 53 else None
        per_day = unit == "千桶/日"
        flow.append({
            "key": key, "name": name, "date": last_d,
            "unit": "百万桶/日" if per_day else unit,
            "value": round(last_v / 1000, 2) if per_day else round(last_v, 1),
            "m4": pct(last_v, prev4), "yoy": pct(last_v, year_ago),
            "dev5y": _seasonal_dev(ser),
            "spark": [round(v / 1000, 2) if per_day else round(v, 1) for _, v in ser[-20:]],
        })

    def g(key: str, field: str):
        for x in inv:
            if x["key"] == key:
                return x.get(field)
        return None

    def g2(key: str, field: str):
        for x in flow:
            if x["key"] == key:
                return x.get(field)
        return None

    dist_d20 = crack["distillate"]["d20"]
    gas_m4, dist_m4 = g("gasoline", "m4"), g("distillate", "m4")
    crude_m4, crude_yoy, ref_m4 = g("crude", "m4"), g("crude", "yoy"), g("refinery", "m4")
    util_m4 = g2("utilization", "m4")
    _sup = [x for x in (g2("gasoline_supplied", "m4"), g2("distillate_supplied", "m4")) if x is not None]
    supply_m4 = round(sum(_sup) / len(_sup), 1) if _sup else None

    def scored(name: str, desc: str, items: list[tuple[str, str, str, bool]]) -> dict:
        return {"name": name, "desc": desc, "score": sum(1 for *_, hit in items if hit),
                "items": [{"label": l, "value": v, "threshold": th, "hit": bool(hit)}
                          for l, v, th, hit in items]}

    scenarios = [
        scored("炼厂复产", "成品油供应恢复；复产炼厂会多买原油，对油价偏中性甚至偏多",
               [("馏分油裂解 20 日", f"{dist_d20:+.1f} 美元" if dist_d20 is not None else "—",
                 "< 0（裂解收窄）", dist_d20 is not None and dist_d20 < 0),
                ("馏分油库存 4 周", f"{dist_m4:+.1f}%" if dist_m4 is not None else "—",
                 "> 0（累库）", dist_m4 is not None and dist_m4 > 0),
                ("炼厂投入 4 周", f"{ref_m4:+.1f}%" if ref_m4 is not None else "—",
                 "> 0（多投料）", ref_m4 is not None and ref_m4 > 0),
                ("炼厂开工率 4 周", f"{util_m4:+.1f}%" if util_m4 is not None else "—",
                 "> 0（复产）", util_m4 is not None and util_m4 > 0)]),
        scored("原油供应增加", "近端宽松：库存累积而炼厂未同步多买",
               [("商业原油库存 4 周", f"{crude_m4:+.1f}%" if crude_m4 is not None else "—",
                 "> 0（累库）", crude_m4 is not None and crude_m4 > 0),
                ("商业原油库存 同比", f"{crude_yoy:+.1f}%" if crude_yoy is not None else "—",
                 "> 0（高于去年）", crude_yoy is not None and crude_yoy > 0),
                ("炼厂投入 4 周", f"{ref_m4:+.1f}%" if ref_m4 is not None else "—",
                 "≤ 0（需求没跟上）", ref_m4 is not None and ref_m4 <= 0)]),
        scored("终端需求转弱", "成品油累库 + 裂解走弱 + 炼厂降负，压力向上游传导",
               [("汽油库存 4 周", f"{gas_m4:+.1f}%" if gas_m4 is not None else "—",
                 "> 0（累库）", gas_m4 is not None and gas_m4 > 0),
                ("馏分油库存 4 周", f"{dist_m4:+.1f}%" if dist_m4 is not None else "—",
                 "> 0（累库）", dist_m4 is not None and dist_m4 > 0),
                ("炼厂投入 4 周", f"{ref_m4:+.1f}%" if ref_m4 is not None else "—",
                 "< 0（降负）", ref_m4 is not None and ref_m4 < 0),
                ("成品油隐含需求 4 周", f"{supply_m4:+.1f}%" if supply_m4 is not None else "—",
                 "< 0（需求走弱）", supply_m4 is not None and supply_m4 < 0)]),
    ]
    # 各情形条件数不同（4/3/4），统一要求「≥2 条且占该情形 ≥60%」，
    # 避免 2/4 与 2/3 被当成同等证据强度
    ranked = sorted(scenarios, key=lambda x: -x["score"] / len(x["items"]))
    top = ranked[0]
    if (top["score"] >= 2 and top["score"] / len(top["items"]) >= 0.6
            and (len(ranked) == 1 or top["score"] / len(top["items"]) > ranked[1]["score"] / len(ranked[1]["items"]))):
        verdict = {"code": top["name"], "label": top["name"] + "（多数条件成立）",
                   "desc": top["desc"]}
    else:
        verdict = {"code": "mixed", "label": "信号混合或不足",
                   "desc": "三类情形均未达到「≥2 条且占 60%」，按「只观察」处理；不要用单一价格变化替代实物验证。"}

    return {
        "as_of": wti[-1][0],
        "price": price,
        "crack": crack,
        "inventories": inv,
        "refinery_ops": flow,
        "inventory_dates": {k: (v[-1][0] if v else None) for k, v in raw.items()},
        "scenarios": scenarios,
        "verdict": verdict,
        "gaps": [
            "新加坡 10ppm 柴油对 Dubai 裂解：无免费源（Platts/MOPS 付费）",
            "Dubai 近月−次月月差：需分月期货曲线，免费源只有连续合约",
            "中东对亚洲装船/到港量：Kpler/Vortexa 付费，EIA 仅覆盖美国口径",
            "ICE 欧洲低硫柴油裂解：需 ICE 授权，本站以美国 HO 裂解近似，不可直接对比",
            "战争险保费与霍尔木兹通行量：无公开日频序列",
        ],
        "note": ("价格与裂解为日频（Yahoo 连续合约，判断当日涨跌用 d1，不用相邻快照价格相减）；"
                 "库存/炼厂投入/开工率/隐含需求为 EIA 周度（周三或周四发布，滞后于价格 5–9 天）。"
                 "三情形为「把文字假设转成可观测字段」的规则，不是预测：各情形条件数 4/3/4，"
                 "判定要求「≥2 条且占该情形 ≥60%」。"
                 "库存累积本身区分不了「供应过剩」与「需求走弱」，必须同时看 refinery_ops："
                 "开工率升=复产（供给端），隐含需求降=需求走弱（消费端）。"),
    }

def classify_structural(spx_d1: float | None, ai_rel: float | None, spread: float | None,
                        non_ai_d1: float | None, hy_oas: float | None) -> dict:
    """结构性去AI 判定（2026-11-20 重写，审计 P0-1）。

    旧实现把 4 项等权计分，其中「非AI 未同步崩」「HY OAS 未确认」是否定性**背景条件**，
    与「抛压集中在 AI/权重」没有识别力：市场只要温和下跌、信用稳定就自动满足 2 项，
    2/4 = 0.5 越过 0.4 阈值后被标为「多数确认」。实测 2026-11-06 至 11-19 连续 11 份
    快照都输出该标签，其中 11-09（广度 84.3%）、11-11（AI 链跑赢 4.00pp）是上涨日。

    新规则：直接证据计分，背景条件只作约束，上涨日不参评。
      D1 AI 链 − 标普 ≤ −2.0pp        （抛压落在 AI 链）
      D2 等权 − 标普 ≥ +0.5pp          （抛压落在权重，多数个股抗跌）
      C1 非AI 链当日 ≥ −3%             （跌的不是全市场）
      C2 HY OAS < 3.6%                 （信用未确认衰退）
    直接证据 0 项 → 不参评（na）；背景 0 项 → 不参评（应由全面避险/衰退处理）。
    """
    if spx_d1 is None:
        return {"code": "na", "direct": 0, "context": 0, "reason": "缺指数收益，不参评"}
    if spx_d1 >= 0:
        return {"code": "na", "direct": 0, "context": 0,
                "reason": f"指数当日 {spx_d1:+.2f}%（非下跌日），结构性去AI 不参评"}
    direct = int(ai_rel is not None and ai_rel <= -2.0) + int(spread is not None and spread >= 0.5)
    context = int(non_ai_d1 is not None and non_ai_d1 >= -3.0) + int(hy_oas is not None and hy_oas < 3.6)
    if direct == 0:
        return {"code": "na", "direct": 0, "context": context,
                "reason": "AI 链未跑输、等权未显著抗跌——两项直接证据均不成立"}
    if context == 0:
        return {"code": "na", "direct": direct, "context": 0,
                "reason": "AI/权重领跌但非AI 与信用同步恶化，应按全面避险或衰退处理"}
    if direct == 2 and context == 2:
        return {"code": "structural", "direct": 2, "context": 2,
                "label": "结构性去AI（直接证据充分）",
                "desc": "AI 链跑输且等权抗跌，同时非AI 与信用未同步恶化"}
    return {"code": "structural-partial", "direct": direct, "context": context,
            "label": "结构性去AI（部分证据）",
            "desc": f"直接证据 {direct}/2、背景 {context}/2——方向成立但未同时满足，不称「多数确认」"}

def compose_shock_verdict(score: dict, struct: dict, breadth_shape: str) -> dict:
    """把三类证据合成为最终标签（纯函数，2026-11-20 从 build_shock_block 抽出）。

    抽出原因：历史快照的 shock 需要按同一套规则回放修复，若逻辑只写在取数流程里，
    回放脚本就得复制一遍判定，两处会漂移。
    """
    total = {"recession": 5, "panic": 5}
    cands = []
    for k in ("recession", "panic"):
        r = score.get(k, 0) / total[k]
        if r >= 0.6:
            cands.append((k, r, 2))
        elif r >= 0.4:
            cands.append((k, r, 1))
    if struct.get("code") == "structural":
        cands.append(("structural", 0.9, 3))
    elif struct.get("code") == "structural-partial":
        cands.append(("structural", 0.5, 1))
    cands.sort(key=lambda x: (x[2], x[1]), reverse=True)
    if not cands:
        return {"code": "unclear", "label": "无明确冲击签名",
                "desc": f"衰退/恐慌/结构性三类模板均无足够证据；当日广度形态：{breadth_shape}"}
    if cands[0][0] == "recession":
        ok = cands[0][2] == 2
        return {"code": "recession", "label": f"衰退交易（{'多数确认' if ok else '部分证据'}）",
                "desc": f"利率、商品与信用 {score.get('recession', 0)}/5 项同向，"
                        f"需求转弱{'已获多数确认' if ok else '尚未获多数确认'}"}
    if cands[0][0] == "panic":
        ok = cands[0][2] == 2
        return {"code": "panic", "label": f"恐慌/流动性冲击（{'多数确认' if ok else '部分证据'}）",
                "desc": f"美元、黄金与资金价格 {score.get('panic', 0)}/5 项出现被迫平仓特征"}
    return {"code": "structural", "label": struct["label"], "desc": struct["desc"],
            "grade": "sufficient" if struct.get("code") == "structural" else "partial"}

def build_dual_checklist(snap: dict) -> dict:
    """双向确认清单（2026-11-21，借鉴外部看板的「风险升级 / 修复确认」并列结构）。

    与 shock 的分工：shock 回答「当前像哪一类冲击」，本清单回答「下行还在加速，还是已在修复」。
    两组同时高分意味着市场处在转折区，比单一 reduce 标签信息量大。

    条件全部取自快照已有字段，不引入新的数据依赖：
      风险（向全市场扩散）：相关性抬升 / 近端倒挂 / 波动率极端 / 广度断裂
      修复（止跌与反向 Vanna）：近端溢价收敛 / VVIX 回落 / 信用稳定 / 广度修复
    """
    S = snap.get("structure") or {}
    L = snap.get("liquidity") or {}
    B = snap.get("breadth") or {}
    ix, v, cr = S.get("index") or {}, L.get("vol") or {}, L.get("credit") or {}
    spx_d1, spread = ix.get("spx_d1"), ix.get("spread")
    vix, term, term9d = v.get("vix"), v.get("term"), v.get("vix9d_term")
    vvix, hy20 = v.get("vvix"), cr.get("hy_oas_chg20")
    adv, above200, sector_up = B.get("adv_ratio"), B.get("pct_above_200"), ix.get("sector_up")

    def f1(x, suffix="") -> str:
        return f"{x:.1f}{suffix}" if isinstance(x, (int, float)) else "—"

    def fs(x) -> str:
        return f"{x:+.2f}" if isinstance(x, (int, float)) else "—"

    risk = [
        ("相关性抬升（同跌无分化）", f"价差 {fs(spread)}pp", "|价差| < 0.3 且指数跌 > 1%",
         spx_d1 is not None and spread is not None and abs(spread) < 0.3 and spx_d1 < -1),
        ("近端倒挂（9D − 30D）", fs(term9d), "> +2",
         term9d is not None and term9d > 2),
        ("波动率极端", f"VIX {f1(vix)} / term {fs(term)}", "VIX ≥ 32 且 term ≥ +3",
         vix is not None and term is not None and vix >= 32 and term >= 3),
        ("广度断裂", f"上涨 {f1(adv, '%')} / 200DMA 上方 {f1(above200, '%')}",
         "上涨 < 25% 或 200DMA 上方 < 45%",
         (adv is not None and adv < 25) or (above200 is not None and above200 < 45)),
    ]
    repair = [
        ("近端溢价收敛", fs(term9d), "≤ 0（9D 不再贵于 30D）",
         term9d is not None and term9d <= 0),
        ("VVIX 回落", f1(vvix), "< 120", vvix is not None and vvix < 120),
        ("信用稳定", f"HY OAS 20日 {f1(hy20, 'bp')}", "≤ +10bp",
         hy20 is not None and hy20 <= 10),
        ("广度修复", f"上涨 {f1(adv, '%')} / 板块 {sector_up if sector_up is not None else '—'}/11",
         "上涨 ≥ 55% 且板块 ≥ 7",
         adv is not None and sector_up is not None and adv >= 55 and sector_up >= 7),
    ]

    def pack(items: list[tuple]) -> dict:
        return {"hits": sum(1 for *_, hit in items if hit), "total": len(items),
                "items": [{"label": l, "value": val, "threshold": th, "hit": bool(hit)}
                          for l, val, th, hit in items]}

    rp, fp = pack(risk), pack(repair)
    breadth_break = rp["items"][3]["hit"]
    breadth_fix = fp["items"][3]["hit"]
    if rp["hits"] >= 3 and fp["hits"] >= 3:
        state = "双向高分，转折区"
    elif rp["hits"] >= 3:
        state = "下行加速" if breadth_break else "下行加速（广度尚未断裂，仍属结构性）"
    elif fp["hits"] >= 3:
        # 措辞刻意保守：广度不修复就不叫「确认」——2026-11-18 实测该清单命中 3/4
        # （近端溢价收敛、VVIX 回落、信用稳定），两个交易日后 SPX −3.70%，
        # 说明「条件多数成立」不等于「已止跌」。
        state = "修复条件多数成立" if breadth_fix else "修复条件多数成立（广度未修复，不构成确认）"
    else:
        state = "双向均未确认"
    return {"risk": rp, "repair": fp, "state": state,
            "note": ("左侧看下行加速，右侧看止跌修复；两组同时 ≥3 项表示处在转折区。"
                     "条件全部来自快照现有字段，不含 Gamma / 做市商持仓等需付费源的变量。")}

def build_shock_block(snap: dict) -> dict | None:
    """冲击诊断：用跨资产签名区分「衰退交易 / 恐慌交易 / 结构性去AI」。
    评分是启发式阈值（来自历史冲击对照 + 理论方向），用于每日监控，不作预测。"""
    try:
        S = snap.get("structure") or {}
        L = snap.get("liquidity") or {}
        B = snap.get("breadth") or {}
        I = snap.get("inflation") or {}
        R = snap.get("rates") or {}
        ix, ai, nonai = S.get("index") or {}, S.get("ai_chain") or {}, S.get("non_ai") or {}
        v, cr, bal = L.get("vol") or {}, L.get("credit") or {}, L.get("balances") or {}
        series = I.get("series") or {}
        dgs2 = fred_series("DGS2", 12)
        dgs10 = fred_series("DGS10", 12)
        b2 = round((dgs2[-1][1] - dgs2[-6][1]) * 100, 0) if len(dgs2) > 6 else None
        b10 = round((dgs10[-1][1] - dgs10[-6][1]) * 100, 0) if len(dgs10) > 6 else None
        wti = [x[1] for x in (series.get("wti") or [])][-2:]
        gold = [x[1] for x in (series.get("gold") or [])][-2:]
        wti_1w = round((wti[-1] / wti[-2] - 1) * 100, 1) if len(wti) == 2 else None
        gold_1w = round((gold[-1] / gold[-2] - 1) * 100, 1) if len(gold) == 2 else None
        ai5 = round(ai.get("basket_d1") or 0, 2)  # 单日；5 日由历史快照另算，这里用单日与相对值
        items = []

        def add(group, name, value, threshold, ok, near):
            items.append({"group": group, "name": name, "value": value,
                          "threshold": threshold,
                          "status": "triggered" if ok else ("near" if near else "ok")})

        # 衰退交易（需要利率、商品、信用同时确认）
        add("recession", "2Y 5日变动", f"{b2:+.0f}bp" if b2 is not None else "—", "≤ −20bp", b2 is not None and b2 <= -20, b2 is not None and b2 <= -12)
        add("recession", "10Y 5日变动", f"{b10:+.0f}bp" if b10 is not None else "—", "≤ −15bp", b10 is not None and b10 <= -15, b10 is not None and b10 <= -8)
        add("recession", "WTI 近1周", f"{wti_1w:+.1f}%" if wti_1w is not None else "—", "≤ −8%", wti_1w is not None and wti_1w <= -8, wti_1w is not None and wti_1w <= -4)
        add("recession", "HY OAS", f"{cr.get('hy_oas')}%（20日 {cr.get('hy_oas_chg20'):+.0f}bp）" if cr.get("hy_oas") is not None else "—",
            "≥3.8% 或 20日 +50bp",
            (cr.get("hy_oas") or 0) >= 3.8 or (cr.get("hy_oas_chg20") or 0) >= 50,
            (cr.get("hy_oas") or 0) >= 3.6 or (cr.get("hy_oas_chg20") or 0) >= 30)
        add("recession", "200日均线上方", f"{B.get('pct_above_200')}%" if B.get("pct_above_200") is not None else "—", "<45%",
            (B.get("pct_above_200") or 100) < 45, (B.get("pct_above_200") or 100) < 52)

        # 恐慌 / 流动性冲击
        dxy = next((c.get("d1") for c in (snap.get("market", {}).get("cross") or []) if c.get("key") == "DXY"), None)
        goldd1 = next((c.get("d1") for c in (snap.get("market", {}).get("cross") or []) if c.get("key") == "GOLD"), None)
        add("panic", "美元指数当日", f"{dxy:+.2f}%" if dxy is not None else "—", "≥ +1.0%", dxy is not None and dxy >= 1.0, dxy is not None and dxy >= 0.6)
        add("panic", "黄金当日", f"{goldd1:+.2f}%" if goldd1 is not None else "—", "≤ −2%（被迫平仓）", goldd1 is not None and goldd1 <= -2, goldd1 is not None and goldd1 <= -1)
        add("panic", "VIX / 期限", f"{v.get('vix'):.2f} / {v.get('term'):+.2f}" if v.get("vix") is not None and v.get("term") is not None else "—",
            "VIX≥32 且 term≥+3", (v.get("vix") or 0) >= 32 and (v.get("term") or 0) >= 3,
            (v.get("vix") or 0) >= 28 and (v.get("term") or 0) >= 2)
        add("panic", "VVIX", f"{v.get('vvix')}" if v.get("vvix") is not None else "—", "≥140",
            (v.get("vvix") or 0) >= 140, (v.get("vvix") or 0) >= 125)
        fnd = L.get("funding") or {}
        sob = fnd.get("sofr_iorb_bp")
        sob_val = (f"{sob}bp" if sob is not None else
                   f"—（{fnd.get('sofr', {}).get('date')} / {fnd.get('iorb', {}).get('date')} 不同日，不作差）")
        add("panic", "SOFR−IORB", sob_val, "≥ +10bp（同日）",
            sob is not None and sob >= 10, sob is not None and sob >= 6)

        # 结构性去AI（2026-11-20 重写）：前两项是直接证据，后两项是背景约束、不计分
        ai_rel = ai.get("vs_spx_d1")
        add("structural", "AI 链 − 标普", f"{ai_rel:+.2f}pp" if ai_rel is not None else "—", "≤ −2pp（直接）",
            ai_rel is not None and ai_rel <= -2, ai_rel is not None and ai_rel <= -1)
        add("structural", "等权 − 标普", f"{(ix.get('spread') or 0):+.2f}pp", "≥ +0.5pp（直接）",
            (ix.get("spread") or 0) >= 0.5, (ix.get("spread") or 0) >= 0.2)
        add("structural", "非AI 链当日（背景）", f"{(nonai.get('basket_d1') or 0):+.2f}%", "≥ −3%（未同步崩）",
            (nonai.get("basket_d1") or -9) >= -3, (nonai.get("basket_d1") or -9) >= -4)
        add("structural", "HY OAS（背景）", f"{cr.get('hy_oas')}%", "<3.6%（信用未确认）",
            (cr.get("hy_oas") or 9) < 3.6, (cr.get("hy_oas") or 9) < 3.8)

        score = {"recession": 0, "panic": 0}
        for it in items:
            if it["status"] == "triggered" and it["group"] in score:
                score[it["group"]] += 1
        total = {"recession": 5, "panic": 5}
        struct = classify_structural(ix.get("spx_d1"), ai.get("vs_spx_d1"), ix.get("spread"),
                                     nonai.get("basket_d1"), cr.get("hy_oas"))
        score["structural"] = struct["direct"]
        total["structural"] = 2
        breadth_shape = (snap.get("structure") or {}).get("regime", {}).get("label") or "—"
        verdict = compose_shock_verdict(score, struct, breadth_shape)
        regime = (snap.get("structure") or {}).get("regime") or {}
        return {"scores": score, "totals": total, "verdict": verdict, "items": items,
                "evidence": {
                    "direct": struct["direct"], "context": struct["context"],
                    "scope": "structural 仅计直接证据（AI 相对收益 / 等权价差，满分 2）；"
                             "非AI 与信用为背景约束，不计分也不单独构成标签",
                    "reason": struct.get("reason", ""),
                },
                "breadth_shape": regime.get("label"),
                "note": "评分为启发式阈值，仅用于每日监控与升级判断，不构成预测；阈值来自历史冲击对照（2020 疫情、2023 SVB、2024 套息、2025 解放日、2011 降级）。"
                        "「多数确认」只用于 5 项中 ≥3 项的衰退/恐慌；结构性须有直接证据才成立。"}
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] shock: {e}", flush=True)
        return None

def rules_calls(snap: dict) -> dict:
    """规则版研判兜底：不依赖任何模型，仅用快照数字拼装，供 Actions 无人值守时使用。
    自动化 agent 之后会用 LLM 版覆盖（apply_us_market_calls.py），前端按 generated_by 标注。"""
    S = snap.get("structure") or {}
    B = snap.get("breadth") or {}
    L = snap.get("liquidity") or {}
    R = snap.get("rates") or {}
    ix = S.get("index") or {}
    ai = S.get("ai_chain") or {}
    rg = S.get("regime") or {}
    v = L.get("vol") or {}
    bal = L.get("balances") or {}
    cr = L.get("credit") or {}
    curve = dict(zip((R.get("curve") or {}).get("tenors", []), (R.get("curve") or {}).get("values", [])))
    y10 = curve.get("10 Yr"); y2 = curve.get("2 Yr")
    sp = (R.get("spreads") or {})

    def p(x, n=2):
        if x is None:
            return "—"
        s = f"{x:.{n}f}"
        return s.replace("-", "−")

    adv = B.get("adv"); dec = B.get("dec")
    cards = [
        {"tag": "结构", "cls": "watch", "h": "1D / 5D",
         "t": f"{rg.get('label') or '结构待判'}：指数 {p(ix.get('spx_d1'))}%、等权 {p(ix.get('rsp_d1'))}%",
         "b": (f"标普 {p(ix.get('spx_d1'))}%、等权 RSP {p(ix.get('rsp_d1'))}%（差 {p(ix.get('spread'))}pp）；"
               f"AI 链等权 {p(ai.get('basket_d1'))}%（超指数 {p(ai.get('vs_spx_d1'))}pp），"
               f"11 个板块中 {ix.get('sector_up', '—')} 个上涨。广度（{B.get('universe_label') or '成分股口径'}）："
               f"上涨 {adv if adv is not None else '—'} / 下跌 {dec if dec is not None else '—'}，"
               f"200 日均线上方 {p(B.get('pct_above_200'), 1)}%。"),
         "e": "确认扩散：等权转跌且上涨板块 ≤2、200 日均线上方跌破 50%；修复：等权重新跑赢且 AI 链转正。"},
        {"tag": "利率", "cls": "watch", "h": "5D",
         "t": f"10Y {p(y10)}%，2s10s {p(sp.get('s2s10'))}pp、3M10Y {p(sp.get('s3m10'))}pp",
         "b": (f"2Y {p(y2)}%、10Y {p(y10)}%；实际利率 {p(R.get('real10'))}%、盈亏平衡 {p(R.get('breakeven10'))}%（视角 A 恒等式）。"
               f"ACM 期限溢价 {p((R.get('term_premium10') or {}).get('value'))}%，属视角 B 的模型分解，与前两项不可相加。"),
         "e": "升级信号：10Y 上破前高且盈亏平衡同步上行；缓解：实际利率回落而盈亏平衡稳定。"},
        {"tag": "流动性", "cls": "watch", "h": "5D / 20D",
         "t": f"SOFR−IORB {p(L.get('funding', {}).get('sofr_iorb_bp'), 1)}bp，净流动性 {p((bal.get('net_liquidity_bn') or 0) / 1000)} 万亿",
         "b": (f"SOFR {p(L.get('funding', {}).get('sofr', {}).get('value'))}%、IORB {p(L.get('funding', {}).get('iorb', {}).get('value'))}%；"
               f"净流动性 {p((bal.get('net_liquidity_bn') or 0) / 1000)} 万亿（WALCL {(bal.get('dates') or {}).get('walcl') or '—'}、"
               f"TGA {(bal.get('dates') or {}).get('tga') or '—'}、RRP {(bal.get('dates') or {}).get('rrp') or '—'}，代理指标）。"
               f"HY OAS {p(cr.get('hy_oas'))}%、20 日 {p(cr.get('hy_oas_chg20'), 1)}bp；"
               f"VIX {p(v.get('vix'))} / VIX3M {p(v.get('vix3m'))}（{p(v.get('term'))}）。"),
         "e": "实质收紧：SOFR−IORB 转正超 +5bp 且 HY OAS 升破 3.6%；否则维持「价格不紧、缓冲变薄」。"},
    ]
    return {"generated_by": "rules-v1",
            "cards": cards,
            "sig": {"t": f"{rg.get('label') or '结构性判断'}（规则版）",
                    "b": (f"以上由规则模板从快照数字生成，未经模型判读；"
                          f"广度口径 {B.get('universe_label') or '—'}，"
                          f"上涨占比 {p(B.get('adv_ratio'), 1)}%、200 日均线上方 {p(B.get('pct_above_200'), 1)}%。"
                          "如需观点性研判，请在 WorkBuddy 在线时运行 apply_us_market_calls.py 覆盖。")}}

def fetch_cboe_history(name: str) -> list[tuple[str, float]]:
    """CBOE 指数全史 CSV（SKEW / VVIX / VIX9D / VIX）。DATE 为 MM/DD/YYYY。

    2026-11-21 修正：CBOE 的 CSV 有两种列式——
      SKEW/VVIX：`DATE,<VALUE>`（两列）
      VIX/VIX9D：`DATE,OPEN,HIGH,LOW,CLOSE`（五列）
    原实现硬取 `r[1]`，对五列文件取到的是 **OPEN** 而非收盘：
    2026-11-20 的 VIX9D 因此读成 31.36（开盘），真实收盘是 40.72。
    现按表头定位 CLOSE 列，无该列时退回第 2 列。
    """
    try:
        url = f"https://cdn.cboe.com/api/global/us_indices/daily_prices/{name}_History.csv"
        text = http_get(url).decode("utf-8-sig", "replace")
        lines = [l for l in text.strip().splitlines() if l.strip()]
        if not lines:
            return []
        header = [h.strip().upper() for h in lines[0].split(",")]
        ci = header.index("CLOSE") if "CLOSE" in header else 1
        out = []
        for r in (l.split(",") for l in lines[1:]):
            if len(r) <= ci:
                continue
            try:
                dt = datetime.strptime(r[0], "%m/%d/%Y").strftime("%Y-%m-%d")
                out.append((dt, float(r[ci])))
            except ValueError:
                continue
        return as_of_truncate(sorted(out))
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] CBOE {name}: {e}", flush=True)
        return []

def fetch_put_call() -> dict | None:
    """CBOE 每日市场统计页 → 总/指数/股票 Put-Call Ratio + 源日期 selectedDate。
    2026-12-24 修复：旧实现不读页面日期，07:00（美东 18:00）运行时经常拿到前一交易日缓存值
    却当作当日值写入快照（20261215/20261218 出现跨日重复、20261222 记到 0.76 实为 12-21 值）。
    现解析 SSR 内嵌 selectedDate，调用方据其标记 stale，不跨日冒充当日。
    回放模式保持原契约返回 None（宁缺不造）。"""
    if AS_OF and AS_OF != datetime.now(CN_TZ).strftime("%Y-%m-%d"):
        return None
    try:
        from build_us_pullback_desk import parse_cboe_pc_html
        html = http_get("https://www.cboe.com/us/options/market_statistics/daily/").decode("utf-8", "replace")
        pc = parse_cboe_pc_html(html)
        if pc.get("total") is None:
            return None
        return pc
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] CBOE put/call: {e}", flush=True)
        return None

def compute_credit_equity_compare(hy: list[tuple[str, float]],
                                  spx: list[tuple[str, float]],
                                  windows: tuple[int, ...] = (1, 5, 20)) -> dict:
    """同一窗口对比 HY OAS 与 SPX 的变动（2026-11-20，审计 P1-5）。

    背景：11-18 研判用「HY OAS 两日 +20bp」对「SPX 单日 −0.23%」并称背离——
    两者窗口不同，不构成背离。此处把两者按**同一窗口**成对输出，并分别标注数据日
    （HY OAS 来自 FRED，通常滞后 SPX 一个交易日）。
    """
    out = []
    for n in windows:
        if len(hy) <= n or len(spx) <= n:
            continue
        out.append({
            "n": n,
            "hy_bp": round((hy[-1][1] - hy[-1 - n][1]) * 100, 1),
            "spx_pct": pct(spx[-1][1], spx[-1 - n][1]),
            "hy_window": [hy[-1 - n][0], hy[-1][0]],
            "spx_window": [spx[-1 - n][0], spx[-1][0]],
            "same_dates": hy[-1][0] == spx[-1][0] and hy[-1 - n][0] == spx[-1 - n][0],
        })
    return {
        "windows": out,
        "note": ("成对同窗口对比；HY OAS 来自 FRED，通常滞后 SPX 一个交易日，两端日期已分别标注。"
                 "不同窗口（如 HY 两日 +20bp 对 SPX 单日 −0.23%）不得直接相减或称为背离。"),
    }

def ai_funding_stage(cp_bp: float | None, hy20_bp: float | None,
                     ccc_bb_bp: float | None, crwv_d60: float | None) -> dict:
    """资金链四阶段的二元判定（只标状态，不预测）。

    ③ 常规渠道用尽 = 短端变贵（CP 利差 > +10bp）**且** 信用 20 日明显走阔（> +25bp）——
    两者必须同向，单独一个只说明局部。
    ④ 非标/尾部 = 高收益内部极端（CCC−BB > 1100bp）**或** 新云股权腰斩（CRWV 60 日 < −30%）——
    任一成立即算，因为它们本来就局部。
    缺值一律判 False（不猜）。
    """
    c = bool(cp_bp is not None and cp_bp > 10
             and hy20_bp is not None and hy20_bp > 25)
    d = bool((ccc_bb_bp is not None and ccc_bb_bp > 1100)
             or (crwv_d60 is not None and crwv_d60 < -30))
    return {"c": c, "d": d}

def fetch_liquidity(sector_series: dict[str, list[tuple[str, float]]],
                    mkt: dict[str, list[tuple[str, float]]]) -> dict:
    """美元流动性与风险偏好：资金价格 / 数量 / 信用 / 波动 / 风格轮动。"""
    sofr = fred_series("SOFR", 30)
    effr = fred_series("EFFR", 30)
    iorb = fred_series("IORB", 30)
    rrp = fred_series("RRPONTSYD", 4000)     # 十亿美元（日频，2013 起）
    tga = fred_series("WTREGEN", 1300)       # 百万美元（周频，2002 起）
    res = fred_series("WRESBAL", 1300)       # 百万美元（准备金，2002 起）
    walcl = fred_series("WALCL", 1300)       # 百万美元（周频，2002 起）
    # 2026-11-23：加银行总资产（周频，1973 起），用于「准备金占银行总资产」及其历史分位。
    # 原实现只有准备金的绝对规模，读者看不出「2.98 万亿」在历史上算多还是少。
    bank_assets = fred_series("TLAACBW027SBOG", 3000)
    hy = fred_series("BAMLH0A0HYM2", 60)
    # 信用分层与默认 ID 见模块级 DEFAULT_TIER_IDS / build_credit_tiers（2026-12-03 抽出，
    # 供 refresh_rates_shadow.py 复用同一实现）。
    vix3m = fred_series("VXVCLS", 30)

    sofr_v, iorb_v = last_v(sofr), last_v(iorb)
    sofr_d = sofr[-1][0] if sofr else None
    iorb_d = iorb[-1][0] if iorb else None
    # 2026-11-20 修正（审计 P0-2）：SOFR 与 IORB 的发布节奏不同（SOFR 通常 T+1，
    # IORB 可领先到当日），各取末点会拼出**跨日利差**——实测 20261119 快照用
    # SOFR 11-18 对 IORB 11-20 仍输出 0.0bp，正文还写成「SOFR 3.90 对 IORB 3.90 为 0bp」。
    # 现仅在同一观测日计算；不同日一律置空并标 date_mismatch，正文不得写成一个数。
    same_day = bool(sofr_d and iorb_d and sofr_d == iorb_d)
    funding = {
        "sofr": {"value": sofr_v, "date": sofr_d,
                 "chg20_bp": None if chg_v(sofr, 20) is None else round(chg_v(sofr, 20) * 100, 1)},
        "effr": {"value": last_v(effr), "date": effr[-1][0] if effr else None},
        "iorb": {"value": iorb_v, "date": iorb_d},
        "sofr_iorb_bp": round((sofr_v - iorb_v) * 100, 1)
                        if (same_day and sofr_v is not None and iorb_v is not None) else None,
        "sofr_iorb_basis": {
            "same_day": same_day, "a_date": sofr_d, "b_date": iorb_d,
            "note": "" if same_day else f"SOFR {sofr_d} 与 IORB {iorb_d} 不同日，不作差",
        },
    }

    balances, net_hist = None, []
    if last_v(walcl) is not None:
        w_bn = last_v(walcl) / 1000
        t_bn = last_v(tga) / 1000 if tga else None
        r_bn = last_v(rrp) if rrp else None
        balances = {
            "walcl": {"value_bn": round(w_bn, 1), "date": walcl[-1][0]},
            "tga": {"value_bn": round(t_bn, 1), "date": tga[-1][0]} if t_bn is not None else None,
            "rrp": {"value_bn": round(r_bn, 2), "date": rrp[-1][0]} if r_bn is not None else None,
            "reserves": {"value_bn": round(last_v(res) / 1000, 1), "date": res[-1][0]} if res else None,
            "net_liquidity_bn": round(w_bn - (t_bn or 0) - (r_bn or 0), 1),
            "dates": {"walcl": walcl[-1][0], "tga": tga[-1][0] if tga else None,
                      "rrp": rrp[-1][0] if rrp else None,
                      "reserves": res[-1][0] if res else None},
            "note": "代理指标：净流动性≠银行准备金、≠流入股市的资金；WALCL/TGA 周频、RRP 日频，时点不完全对齐",
            "net_liquidity_hist": [],
        }
        full_net = []
        for d, w in walcl:
            t = value_on_or_before(tga, d)
            r = value_on_or_before(rrp, d)
            if t is None:
                continue
            full_net.append([d, round(w / 1000 - t / 1000 - (r or 0), 1)])

        # 历史分位（2026-11-23）：0 = 历史最紧，100 = 最松。
        # 用长序列算分位，但快照只存最近 80 点供画图，避免体积随历史长度膨胀。
        balances["net_liquidity_pctile"] = pctile_rank([x[1] for x in full_net],
                                                       balances["net_liquidity_bn"])
        balances["net_liquidity_hist"] = full_net[-80:]
        balances["pctile_window"] = {
            "net_liquidity": (f"{full_net[0][0]} 起（{len(full_net)} 个周度观测）" if full_net else None),
        }
        balances["pctile_note"] = "分位为当前值在历史全样本中的位置：0 = 历史最紧，100 = 最松"
        balances["outlook"] = build_liquidity_outlook(full_net)

        # 准备金占银行总资产（%）：比例比绝对规模更能跨周期比较
        if res and bank_assets:
            ratio_hist = []
            for d, rv in res:
                ta = value_on_or_before(bank_assets, d)
                if ta and ta > 0:
                    ratio_hist.append([d, round(rv / 1000 / ta * 100, 2)])
            if ratio_hist:
                cur_ratio = ratio_hist[-1][1]
                balances["reserves_ratio_pct"] = cur_ratio
                balances["reserves_ratio_date"] = ratio_hist[-1][0]
                balances["reserves_ratio_pctile"] = pctile_rank([x[1] for x in ratio_hist], cur_ratio)
                balances["reserves_ratio_hist"] = ratio_hist[-80:]
                balances["pctile_window"]["reserves_ratio"] = (
                    f"{ratio_hist[0][0]} 起（{len(ratio_hist)} 个周度观测）")

    ratios = []
    for num, den, key, name, meaning in RISK_RATIOS:
        rs = ratio_series(mkt.get(num, []), mkt.get(den, []))
        if not rs:
            ratios.append({"key": key, "name": name, "meaning": meaning,
                           "value": None, "d5": None, "d20": None, "spark": []})
            continue
        ratios.append({
            "key": key, "name": name, "meaning": meaning,
            "value": round(rs[-1][1], 4),
            "d5": pct(rs[-1][1], rs[-6][1]) if len(rs) > 6 else None,
            "d20": pct(rs[-1][1], rs[-21][1]) if len(rs) > 21 else None,
            "spark": [round(v, 4) for _, v in rs[-20:]],
        })

    styles = []
    for key, (name, members) in STYLE_GROUPS.items():
        d5s, d20s = [], []
        for s in members:
            ser = sector_series.get(s, [])
            a, b = ret_n(ser, 5), ret_n(ser, 20)
            if a is not None:
                d5s.append(a)
            if b is not None:
                d20s.append(b)
        styles.append({"key": key, "name": name, "members": members,
                       "d5": round(sum(d5s) / len(d5s), 2) if d5s else None,
                       "d20": round(sum(d20s) / len(d20s), 2) if d20s else None})

    smap = {x["key"]: x for x in styles}
    g5, d5v = smap.get("growth", {}).get("d5"), smap.get("defensive", {}).get("d5")
    g20, d20v = smap.get("growth", {}).get("d20"), smap.get("defensive", {}).get("d20")
    spread5 = round(g5 - d5v, 2) if (g5 is not None and d5v is not None) else None
    spread20 = round(g20 - d20v, 2) if (g20 is not None and d20v is not None) else None
    state = None
    if spread5 is not None:
        state = "risk-off" if spread5 < -0.3 else ("risk-on" if spread5 > 0.3 else "neutral")

    # VIX 期限结构：优先用 Yahoo 同日 VIX3M，日期不一致则不做判断（避免跨日误读）
    vix_ser = mkt.get("^VIX") or []
    vix3m_y = mkt.get("^VIX3M") or []
    vix_val = vix_ser[-1][1] if vix_ser else None
    vix_date = vix_ser[-1][0] if vix_ser else None
    if vix3m_y and vix_date and vix3m_y[-1][0] == vix_date:
        vix3m_val, vix3m_date, vix3m_src = vix3m_y[-1][1], vix3m_y[-1][0], "Yahoo ^VIX3M"
    else:
        vix3m_val = vix3m[-1][1] if vix3m else None
        vix3m_date = vix3m[-1][0] if vix3m else None
        vix3m_src = "FRED VXVCLS"
    term = (round(vix_val - vix3m_val, 2)
            if (vix_val is not None and vix3m_val is not None and vix_date == vix3m_date) else None)
    term_note = None if term is not None else "VIX 与 VIX3M 日期不一致，不做期限结构判断"

    # 尾部风险定价与期权情绪（CBOE）
    skew = fetch_cboe_history("SKEW")
    vvix = fetch_cboe_history("VVIX")
    # 2026-11-21：加 VIX9D（9 日）补齐期限结构的近端。
    # 原结构只有 30D（Yahoo ^VIX）与 3M（^VIX3M / FRED VXVCLS）两点，
    # 近端恐慌在 9D 端最陡——2026-11-20 实测 VIX9D 40.72 对 VIX 35.89，差 4.83 点，
    # 而前一日只差 0.82；只看 30D−3M 会把这个裂口平均掉。
    vix9d = fetch_cboe_history("VIX9D")
    vix9d_val = vix9d[-1][1] if vix9d else None
    vix9d_date = vix9d[-1][0] if vix9d else None
    term9d = (round(vix9d_val - vix_val, 2)
              if (vix9d_val is not None and vix_val is not None and vix9d_date == vix_date) else None)
    term9d_note = None if term9d is not None else "VIX9D 与 VIX 日期不一致，不做近端倒挂判断"
    put_call = fetch_put_call()

    # 跨资产确认：铜金比（增长 vs 避险）、USD/JPY（套息压力）
    cg = ratio_series(mkt.get("HG=F", []), mkt.get("GC=F", []))
    jpy = mkt.get("JPY=X", [])
    cny = mkt.get("CNY=X", [])
    cross_asset = [
        {"key": "copper_gold", "name": "铜金比（×1000）", "meaning": "上行=增长/再通胀，下行=避险",
         "value": round(cg[-1][1] * 1000, 2) if cg else None,
         "d5": pct(cg[-1][1], cg[-6][1]) if len(cg) > 6 else None,
         "d20": pct(cg[-1][1], cg[-21][1]) if len(cg) > 21 else None,
         "spark": [round(v * 1000, 2) for _, v in cg[-20:]] if cg else []},
        {"key": "usdjpy", "name": "USD/JPY", "meaning": "急跌=套息平仓/避险（日元升值）",
         "value": round(jpy[-1][1], 2) if jpy else None,
         "d5": ret_n(jpy, 5), "d20": ret_n(jpy, 20),
         "spark": [round(v, 2) for _, v in jpy[-20:]] if jpy else []},
        # 中国风险偏好代理：数值下行=人民币走强；仅作情绪温度，不是流动性指标（见 handoff §4d）
        {"key": "usdcny", "name": "USD/CNY", "dp": 4, "invert": True,
         "meaning": "上行=人民币走弱/中国风险偏好降温（非流动性指标）",
         "value": round(cny[-1][1], 4) if cny else None,
         "d5": ret_n(cny, 5), "d20": ret_n(cny, 20),
         "spark": [round(v, 4) for _, v in cny[-20:]] if cny else []},
    ]

    # 信用分层利差：比例与差值都只在同日有值时计算
    credit_tiers = build_credit_tiers()

    # AI 融资链（2026-12-09）：按《AI信贷：当六个钱包枯竭之后》的「资金链四阶段」标注状态。
    # 只做二元判定、写死判据，不预测；四个读数并列，方向由人判断。
    # CP 利差 = 3M AA 金融 CP − 3M 国库券，测短端批发融资（云厂商/基建大量依赖）；
    # BKLN = 杠杆贷款 ETF，是私募信贷唯一的公开代理；CRWV = 新云尾部标的。
    # **CRWV 是股权不是信用**，只作尾部温度计，不能当违约概率用。
    cp_f, cp_t = fred_series("DCPF3M", 300), fred_series("DTB3", 300)
    cp_sp = spread_bp(cp_f, cp_t)
    bkln = yahoo_daily("BKLN", "2y")
    crwv = yahoo_daily("CRWV", "2y")
    ai_funding = None
    if cp_sp and len(bkln) >= 60 and len(crwv) >= 60:
        cp_now = cp_sp[-1][1]
        cp_d20 = round(cp_now - cp_sp[-21][1], 1) if len(cp_sp) > 21 else None
        ma200 = sum(v for _, v in bkln[-200:]) / min(len(bkln), 200)
        hy20 = chg_v(hy, 20)
        hy20_bp = round(hy20 * 100, 1) if hy20 is not None else None
        ccc_bb = (credit_tiers or {}).get("ccc_bb_bp")
        crwv60 = ret_n(crwv, 60)
        # ③ 常规渠道用尽：短端变贵 + 信用 20 日明显走阔（两者同向才算）
        stage = ai_funding_stage(cp_now, hy20_bp, ccc_bb, crwv60)
        ai_funding = {
            "cp_spread_bp": cp_now, "cp_spread_d20": cp_d20,
            "bkln_vs_ma200": round((bkln[-1][1] / ma200 - 1) * 100, 2),
            "crwv_d20": ret_n(crwv, 20), "crwv_d60": crwv60,
            "ccc_bb_bp": ccc_bb, "hy_oas_d20_bp": hy20_bp,
            "stage": stage,
            "rule": ("③ 常规渠道用尽 = CP利差 > +10bp 且 HY OAS 20日 > +25bp；"
                     "④ 非标/尾部 = CCC−BB > 1100bp 或 CRWV 60日 < −30%"),
            "note": "CRWV 为股权、非信用，仅作尾部温度计；CP 序列为 FRED 近 1.5 年滚动窗口。",
            "date": cp_sp[-1][0],
        }

    return {
        "as_of": {"fred": max((x[-1][0] for x in (sofr, rrp, tga, walcl) if x), default=None),
                  "vix3m": vix3m[-1][0] if vix3m else None},
        "funding": funding,
        "balances": balances,
        "credit": {"hy_oas": last_v(hy),
                   "hy_oas_chg20": None if chg_v(hy, 20) is None else round(chg_v(hy, 20) * 100, 1),
                   "tiers": credit_tiers,
                   "date": hy[-1][0] if hy else None},
        "ai_funding": ai_funding,
        "credit_equity_compare": compute_credit_equity_compare(hy, mkt.get("^GSPC") or []),
        "vol": {"move": (mkt.get("^MOVE") or [(None, None)])[-1][1],
                "vix": vix_val, "vix_date": vix_date,
                "vix9d": vix9d_val, "vix9d_date": vix9d_date,
                "vix9d_term": term9d, "vix9d_term_note": term9d_note,
                "term_structure": {"d9": vix9d_val, "d30": vix_val, "d3m": vix3m_val,
                                   "d9_d30": term9d, "d30_d3m": term},
                "vix3m": vix3m_val, "vix3m_date": vix3m_date, "vix3m_src": vix3m_src,
                "term": term, "term_note": term_note,
                "skew": last_v(skew), "skew_date": skew[-1][0] if skew else None,
                "vvix": last_v(vvix), "vvix_date": vvix[-1][0] if vvix else None,
                "put_call": put_call},
        "cross_asset": cross_asset,
        "ratios": ratios,
        "styles": styles,
        "rotation": {"growth_minus_defensive_5d": spread5,
                     "growth_minus_defensive_20d": spread20, "state": state},
    }

# ---------------------------------------------------------------- ACM 期限溢价
def _acm_date(v) -> str | None:
    """ACM 日期单元格 → YYYY-MM-DD；兼容文本（03-Nov-2026 等）与 Excel 日期序列号。"""
    if isinstance(v, float):
        try:
            return (datetime(1899, 12, 30) + timedelta(days=v)).strftime("%Y-%m-%d")
        except (ValueError, OverflowError):
            return None
    s = str(v).strip()
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%m/%d/%Y", "%d-%b-%y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None

def fetch_acm_tp10() -> dict | None:
    """NY Fed ACM 日度表 → {date, value}；失败 → None。回放时取 as-of 当日或之前最近一条。"""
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
            if not isinstance(v, float):
                continue
            if AS_OF:
                d = _acm_date(sheet.cell_value(r, 0))
                if d is None or d > AS_OF:
                    continue
            return {"date": str(sheet.cell_value(r, 0)), "value": round(v, 4)}
        return None
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] ACM TP10: {e}", flush=True)
        return None

# ---------------------------------------------------------------- 主流程
def main() -> int:
    global AS_OF
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--date", default=None, metavar="YYYYMMDD",
                    help="历史日回放：按指定美东交易日重建快照（非交易日自动回退到之前最近交易日）")
    ap.add_argument("--breadth-universe", default=BREADTH_UNIVERSE, choices=["sp100", "sp500"],
                    help="广度口径：sp500（默认，全成分股约80s，跨日可比）或 sp100（近似95只约15s，会高估广度）")
    ap.add_argument("--calls-mode", default="fallback", choices=["fallback", "off"],
                    help="研判兜底：fallback=无 LLM 时写入规则版；off=留空（默认 fallback，供 Actions 无人值守）")
    ap.add_argument("--out-dir", default=str(DEPLOY_DATA))
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    snap_dir = out_dir / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)

    if args.date:
        try:
            req = datetime.strptime(args.date, "%Y%m%d")
        except ValueError:
            print("FATAL: --date 需为 YYYYMMDD（如 20261103）", flush=True)
            return 2
        if req.strftime("%Y-%m-%d") > datetime.now(CN_TZ).strftime("%Y-%m-%d"):
            print("FATAL: --date 不能晚于今天", flush=True)
            return 2
        AS_OF = req.strftime("%Y-%m-%d")
        print(f"  历史回放 as-of = {AS_OF}", flush=True)
        # --force 预检（联网前，2026-12-08）：显式指定历史日时，其后一旦已有更新快照就立刻拒绝，
        # 不让用户白等一遍全量下载。不指定 --date 时目标只能是「运行时的最近交易日」，此处不判。
        if args.force:
            reason = force_block_reason(args.date, [p.stem for p in snap_dir.glob("*.json") if p.is_file()],
                                        None, "")
            if reason:
                print(f"FATAL: {reason}。", flush=True)
                print("       修历史快照：git 回滚该快照文件 → 重跑 scripts/apply_us_market_calls.py。", flush=True)
                return 2

    notes: list[str] = []
    print("[1/6] Yahoo 行情采集…", flush=True)
    series: dict[str, list[tuple[str, float]]] = {}
    all_tickers = ([s for s, _, _ in INDICES] + [s for s, _, _ in CROSS]
                   + [s for s, _ in SECTORS] + [s for s, _ in MAG7] + LIQ_TICKERS
                   + [t for _, members in WATCHLIST.values() for t, _ in members]
                   + [s for _, members in AI_THEMES.values() for s, _ in members]
                   + [s for s, _ in AI_CYBER] + ["^SOX"]
                   + ETF_RATIO_TICKERS)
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
    if AS_OF:
        if trade_date != AS_OF:
            print(f"  [info] {AS_OF} 无交易数据（非交易日），回退到最近交易日 {trade_date}", flush=True)
            notes.append(f"历史回放：{AS_OF} 无交易数据（非交易日/休市），本快照按最近交易日 {trade_date} 重建")
        else:
            print("  回放口径：所有取数序列按 as-of 截断，计算与实时运行同源", flush=True)
        notes.append(f"历史回放（--date {AS_OF}）：取数序列按 as-of 截断重建；"
                     "期权情绪（CBOE Put/Call）与部分拍卖日历依赖实时接口，当日窗口可能缺失；"
                     "研判为规则模板版，事后不补观点性判断（避免前视污染）")

    meta_path = out_dir / "dashboard-meta.json"
    snap_path = snap_dir / f"{date_key}.json"

    # --force 硬校验（2026-12-08 固化，起因见 docs/us-market-data-pipeline-handoff.md 坑位 30）：
    # 实时运行时 AS_OF 为空、序列不做截断，用今天的读数去重建历史时点会把「未来」写进历史
    # （20261204 已实际发生：VIX/WTI 被换成晚两日的读数、events 由 40 条掉到 4 条）。
    if args.force:
        reason = force_block_reason(date_key, [p.stem for p in snap_dir.glob("*.json") if p.is_file()],
                                    AS_OF, trade_date)
        if reason:
            print(f"FATAL: {reason}。", flush=True)
            print("       修历史快照：git 回滚该快照文件 → 重跑 scripts/apply_us_market_calls.py。", flush=True)
            return 2

    if snap_path.exists() and not args.force:
        print(f"快照 {date_key} 已存在，幂等退出（--force 可重建）。", flush=True)
        return 0

    if args.force and snap_path.exists():
        print(f"  [warn] --force 覆盖同日既有快照 {date_key}：其中的人工研判会被规则版覆盖，须事后重跑 apply_us_market_calls.py", flush=True)
        notes.append("本期为 --force 重建，覆盖了同日既有快照；若原快照已有人工研判（calls.cards），"
                     "重建后必须重新 apply，否则会回退成 rules-v1 兜底版并被信号存档记错")

    # 前视污染防护（2026-12-08）：见 drop_future_bars 文档串
    series, leaked = drop_future_bars(series, trade_date)
    spx = series.get("^GSPC", spx)  # 截断后重新绑定，避免下游引用旧列表对象
    if leaked:
        detail = "、".join(f"{sym}@{d}" for sym, d in leaked[:6])
        more = f" 等共 {len(leaked)} 个" if len(leaked) > 6 else ""
        print(f"  [guard] 剔除晚于 {trade_date} 的日线：{detail}{more}", flush=True)
        notes.append(f"前视防护：{len(leaked)} 个标的的最新日线晚于美东交易日 {trade_date}"
                     f"（{detail}{more}），已按交易日截断后再计算，不把下一时段读数计入本期")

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
        # 5 日累计用复利，不用日涨跌简单相加（两者在波动大时排序会反转）
        cum = None
        if all(c is not None for c in cells):
            prod = 1.0
            for c in cells:
                prod *= (1 + c / 100)
            cum = round((prod - 1) * 100, 2)
        sector_roll["rows"].append({"ticker": s, "name": n, "cells": cells, "cum": cum})

    print("[4/6] 七巨头与 AI 科技股…", flush=True)
    mag7 = [{"ticker": s, "name": n, **ticker_block(series.get(s, []), spx20, spark=20)}
            for s, n in MAG7]
    # 2026-12-23：恢复展示全部 19 只（12-04 曾精简为每主题 1 只龙头）。
    # 前端按主题分四节显示，节头带主题等权读数；lead 仍标 AI_THEMES 首只（★），
    # 只作龙头标注，不隐藏成员。themes 等权与离散度池口径不变。
    ai_stocks = build_ai_stocks(series, spx20)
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

    # AI 产业链景气跟踪（2026-12-23）：SEC 季频抓取失败不阻塞主流程，降级为 capex=null
    cloud_capex = None
    try:
        cloud_capex = fetch_cloud_capex()
        if cloud_capex.get("errors"):
            notes.append("AI 产业链：SEC 部分云厂取数失败 → " + "；".join(cloud_capex["errors"]))
    except Exception as e:  # noqa: BLE001
        notes.append(f"AI 产业链：SEC 云厂资本开支抓取失败（{str(e)[:80]}）")
    ai_value_chain = build_ai_value_chain(series, spx20, cloud_capex)

    print("[5/6] 美元流动性 + 风险偏好…", flush=True)
    liquidity = fetch_liquidity(dict(series), series)
    if not liquidity.get("balances"):
        notes.append("流动性数量（净流动性）：FRED WALCL/TGA/RRP 序列不可用，显示「—」")
    if AS_OF and not (liquidity.get("vol") or {}).get("put_call"):
        notes.append("期权情绪（Put/Call）：CBOE 日度统计页仅提供当日读数，历史回放留空「—」")
    if liquidity.get("funding", {}).get("sofr") is None:
        notes.append("资金价格：FRED SOFR/IORB 不可用，显示「—」")

    print("[5b/6] 美债收益率曲线 + 三因子…", flush=True)
    curves, curves_real = {}, {}
    for yr in (as_of_anchor().year - 1, as_of_anchor().year):
        try:
            curves.update(treasury_curve(yr))
            curves_real.update(treasury_curve(yr, real=True))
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
            # 2026-12-04：原来写 "10 YR"（大写 R），财务部的键是 "10 Yr"——
            # 大小写不匹配导致 real10 恒为 None，实际利率与盈亏平衡从未有过值。
            real10 = curves_real[rd].get("10 Yr")
        breakeven = round(nom10 - real10, 2) if (nom10 is not None and real10 is not None) else None
        # 三因子 60 日历史（名义/实际/盈亏平衡）
        real_map = {datetime.strptime(k, "%m/%d/%Y").strftime("%Y-%m-%d"): v.get("10 Yr")
                    for k, v in curves_real.items() if v.get("10 Yr") is not None}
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

    # 利率影子序列（2026-12-03）：与 rates 段并行，独立键、不覆盖、不进 hist 与估值。
    rates_shadow = None
    try:
        rates_shadow = build_rates_shadow(rates_block)
        if rates_shadow:
            notes.append("利率影子序列：FRED（DGS*/DFII10/T10YIE）并行对照，存于 rates_shadow，"
                         "不进 hist_10y 与估值、前端不展示，滞后一个交易日；确认两源差值后再切换主源")
    except Exception as e:  # noqa: BLE001
        notes.append(f"利率影子序列：{e}")

    print("[5c/6] 真实广度 / 估值 / 事件日历…", flush=True)
    breadth, valuation = None, None
    try:
        sp_symbols, univ_label, univ_key = pick_universe(args.breadth_universe)
        print(f"  广度口径 = {univ_label}（{len(sp_symbols)} 只）", flush=True)
        # 降级必须落 notes：否则线上只看到 label 变化，读者无法判断是「口径选择」还是「取数失败降级」
        if args.breadth_universe == "sp500" and univ_key != "sp500":
            notes.append(f"真实广度：S&P500 成分股列表不可用且无本地缓存，已降级为 "
                         f"S&P100 近似口径（{len(sp_symbols)} 只，会高估广度），不得当作全成分股引用")
        breadth_series = yahoo_batch(sp_symbols, workers=10 if len(sp_symbols) <= 120 else 8)
        breadth = build_breadth(sp_symbols, breadth_series, spx,
                                univ_label, univ_key)
    except Exception as e:  # noqa: BLE001
        notes.append(f"真实广度：成分股批量取数失败（{e}），显示「—」")
    # 结构判别必须排在 breadth 之后：regime 上行分支要用 adv_ratio（全成分股口径）裁决参与度。
    # 2026-11-10 前此处位于 [5b] 之前，拿不到广度，narrow-rally 沦为价差兜底。
    structure = build_structure(series, (breadth or {}).get("adv_ratio"))
    notes.append("离散度口径：" + structure["dispersion"]["note"])
    try:
        valuation = build_valuation(rates_block.get("real10") if rates_block else None)
        if valuation is None:
            notes.append("估值：multpl PE 直连与文本代理均失败，显示「—」")
        elif valuation.get("transport") == "reader":
            # 换通道但同源：仍是 multpl 同一张月表，口径与 10 年分位连续，需与「真降级」区分
            notes.append("估值：multpl 直连不可用，已改经文本代理取回同一张表（同源同序列，"
                         "PE 口径与 10 年分位未变），非降级")
    except Exception as e:  # noqa: BLE001
        notes.append(f"估值：{e}")
    inflation = build_inflation_block()
    if inflation is None:
        notes.append("通胀与实际利率：FRED/Yahoo 序列不可用，显示「—」")
    etf_ratios = None
    try:
        etf_ratios = build_etf_ratios(series)
        if etf_ratios and etf_ratios.get("missing"):
            notes.append("ETF 比值：样本不足 " + "、".join(etf_ratios["missing"]))
    except Exception as e:  # noqa: BLE001
        notes.append(f"ETF 比值：{e}")
    oil = None
    try:
        oil = build_oil_block(series)
        if oil is None:
            notes.append("原油：WTI 序列不可用，原油板块显示「—」")
        elif len(oil.get("inventories") or []) < len(EIA_SERIES):
            got = [x["key"] for x in oil.get("inventories") or []]
            miss = [k for k in EIA_SERIES if k not in got]
            notes.append(f"原油：EIA 周度序列缺 {', '.join(miss)}，对应行留空")
    except Exception as e:  # noqa: BLE001
        notes.append(f"原油：{e}")

    watch_syms = ({s for s, _ in MAG7}
                  | {s for _, members in AI_THEMES.values() for s, _ in members}
                  | {t for _, members in WATCHLIST.values() for t, _ in members})
    events = []
    events += fetch_macro_events(7, past_days=7)
    events += fetch_treasury_auctions(14)
    events += fetch_fomc_dates()
    events += fetch_earnings_events(10, watch_syms)
    anchor = as_of_anchor()
    today = anchor.strftime("%Y-%m-%d")
    # 2026-12-04：下界由「前 3 天」放宽到「前 7 天」。催化模块用「周六锚点的 7 天窗口」，
    # 周五查看时要能显示上周六以来的全部事件；只留 3 天会让窗口前半段空掉。
    past_floor = (anchor - timedelta(days=7)).strftime("%Y-%m-%d")
    events = [e for e in events if e.get("date") and e["date"] >= past_floor]
    if AS_OF:
        # 回放时再设上界：拍卖/财报接口是「实时 future 窗口」，不设上界会把 as-of 之后
        # 较远日期的事件塞进当日快照。实时运行不加上界，保持原有行为（如远端 FOMC 仍保留）。
        horizon = (anchor + timedelta(days=14)).strftime("%Y-%m-%d")
        events = [e for e in events if e["date"] <= horizon]
    events.sort(key=lambda e: (e["date"], {"fomc": 0, "auction": 1, "macro": 2, "earnings": 3}.get(e["type"], 9)))
    events = events[:60]

    # 事件日历断崖降级（2026-12-08）：与上一份快照比对条数，异常时写 warn + notes，不阻塞发布。
    prev_count = None
    try:
        cands = [p for p in snap_dir.glob("*.json") if p.is_file() and p.stem.isdigit() and p.stem < date_key]
        if cands:
            prev_path = max(cands, key=lambda p: p.stem)
            prev_data = json.loads(prev_path.read_text(encoding="utf-8"))
            prev_count = len((prev_data.get("events") or {}).get("items") or [])
    except Exception as e:  # noqa: BLE001
        notes.append(f"事件日历基数：读取上一份快照失败（{e}），本期不做断崖比对")
    drop_note = events_drop_note(len(events), prev_count)
    if drop_note:
        print(f"  [warn] {drop_note}", flush=True)
        notes.append(drop_note)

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
        "ai_value_chain": ai_value_chain,
        "liquidity": liquidity,
        "structure": structure,
        "breadth": breadth,
        "valuation": valuation,
        "inflation": inflation,
        "etf_ratios": etf_ratios,
        "oil": oil,
        "events": {"window": [past_floor,
                              (anchor + timedelta(days=14)).strftime("%Y-%m-%d")],
                   "items": events,
                   "note": "来源：Nasdaq 经济/财报日历（含市场一致预期与已公布实际值）· TreasuryDirect 拍卖 · Federal Reserve FOMC。"
                           "窗口含前 3 天，用于核对「今天有没有新数据」；预期值覆盖率有限，缺失标「—」。"},
        "rates": rates_block,
        "rates_shadow": rates_shadow,
        "calls": None,  # 研判由后续流程补充，前端显示占位
    }
    # 冲击诊断（跨资产签名）+ 与上一交易日对比（标注新增/解除触发）
    snapshot["shock"] = build_shock_block(snapshot)
    # 双向确认清单（2026-11-21）：风险升级 vs 修复确认并列，回答「还在加速还是已修复」
    try:
        snapshot["checklist"] = build_dual_checklist(snapshot)
    except Exception as e:  # noqa: BLE001
        notes.append(f"双向清单：{e}")

    # 回调观察与信号验证（2026-12-24）：估值蛋卷独立口径、回撤/EMA/RSI、VXN、Put/Call 10 日均值与源日期校验、
    # 双条件观察规则与历史回测。失败只降级本模块子项并写 notes，不阻塞主快照。
    try:
        from build_us_pullback_desk import build_pullback_desk
        prev_for_pb = None
        try:
            cand = [p for p in snap_dir.glob("*.json") if p.is_file() and p.stem < date_key]
            if cand:
                prev_for_pb = json.loads(max(cand, key=lambda p: p.stem).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            prev_for_pb = None
        pb_blk, pb_notes = build_pullback_desk(
            trade_date=trade_date, breadth=breadth, rates_block=rates_block, liquidity=liquidity,
            prev_pullback=(prev_for_pb or {}).get("pullback"),
            live_pc=(liquidity.get("vol") or {}).get("put_call") if liquidity else None,
            http_get=http_get, http_json=http_json, yahoo_daily=yahoo_daily,
            fetch_cboe_history=fetch_cboe_history, as_of=AS_OF,
            pc_max_fetch=8, pc_lookback_days=90,
        )
        snapshot["pullback"] = pb_blk
        notes.extend(pb_notes)
        # 把源日期与 10 日均值同步挂到流动性页原 Put/Call 字段旁，不覆盖原 total/index/equity 读数
        live_pc_blk = (liquidity or {}).get("vol", {}).get("put_call")
        if isinstance(live_pc_blk, dict) and isinstance(pb_blk.get("put_call"), dict):
            pblock = pb_blk["put_call"]
            src_d = live_pc_blk.get("date")
            live_pc_blk["stale"] = bool(src_d and src_d < trade_date)
            live_pc_blk["ma10"] = pblock.get("ma10")
            live_pc_blk["ma10_as_of"] = pblock.get("ma10_as_of")
            live_pc_blk["zone"] = pblock.get("zone")
            if live_pc_blk["stale"]:
                notes.append(f"流动性 Put/Call：页面源日期 {src_d} 早于报告交易日 {trade_date}，"
                             "原页面读数已标 stale=true，10 日均值按真实日期序列另算")
    except Exception as e:  # noqa: BLE001
        notes.append(f"回调观察模块：构建失败（{str(e)[:100]}），本段显示「—」")

    # 未来 14 天国债拍卖密度（2026-11-23，前瞻的一部分）：
    # 毛发行额，不含到期与短期国库券——对流动性是抽水方向，但不能当净供给读。
    try:
        auc = [e for e in events if e.get("type") == "auction"]
        if auc:
            total = sum(e.get("amount_bn") or 0 for e in auc)
            blk = snapshot.setdefault("liquidity", {}).setdefault("outlook", {})
            blk["auction"] = {
                "window": (snapshot.get("events") or {}).get("window"),
                "count": len(auc),
                "amount_bn": round(total, 1) if total else None,
                "items": [{"date": e.get("date"), "label": e.get("label"),
                           "amount_bn": e.get("amount_bn")} for e in auc][:12],
                "note": ("未来 14 天中长期国债（Note/Bond/TIPS）发行的毛额，"
                         "不含到期与短期国库券；只是抽水方向的上界，不是净供给。"),
            }
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] outlook auction: {e}", flush=True)

    if snapshot["shock"] is None:
        notes.append("冲击诊断：序列不足，显示「—」")
    else:
        try:
            prev_files = [p for p in sorted(snap_dir.glob("*.json")) if p.stem < date_key]
            prev_snap = json.loads(prev_files[-1].read_text(encoding="utf-8")) if prev_files else None
            if prev_snap:
                prev_shock = prev_snap.get("shock") or build_shock_block(prev_snap)
                if prev_shock:
                    prev_map = {(i["group"], i["name"]): i["status"]
                                for i in prev_shock.get("items", [])}
                    for it in snapshot["shock"]["items"]:
                        it["prev_status"] = prev_map.get((it["group"], it["name"]))
                    newly = [it["name"] for it in snapshot["shock"]["items"]
                             if it["status"] == "triggered" and it.get("prev_status") != "triggered"]
                    cleared = [it["name"] for it in snapshot["shock"]["items"]
                               if it["status"] != "triggered" and it.get("prev_status") == "triggered"]
                    snapshot["shock"]["delta"] = {
                        "base_date": prev_snap.get("date"),
                        "newly_triggered": newly, "cleared": cleared,
                        "scores_prev": prev_shock.get("scores"),
                    }
        except Exception as e:  # noqa: BLE001
            print(f"  [warn] shock delta: {e}", flush=True)

    # 广度跨日可比性（2026-11-20，审计 P1-4）：universe_key 变化时（sp100 ↔ sp500），
    # adv_ratio 与均线上方比例的跨日变化不能解释为市场改善/恶化，必须显式标记。
    try:
        prev_files = [p for p in sorted(snap_dir.glob("*.json")) if p.stem < date_key]
        if prev_files and snapshot.get("breadth"):
            prev_b = (json.loads(prev_files[-1].read_text(encoding="utf-8")).get("breadth") or {})
            mark_breadth_cross_day(snapshot["breadth"], prev_b, prev_files[-1].stem)
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] breadth cross_day: {e}", flush=True)

    # 研判兜底：无人值守（如 GitHub Actions）时由规则模板生成，之后可被 LLM 版覆盖
    if args.calls_mode == "fallback" and not snapshot.get("calls"):
        try:
            snapshot["calls"] = rules_calls(snapshot)
        except Exception as e:  # noqa: BLE001
            print(f"  [warn] rules_calls: {e}", flush=True)

    # 2026-11-20（审计 P0-2）：冻结首次发布版本。同一交易日的快照会被重建（新增字段、
    # 修订收盘价），而研判正文可能仍引用旧值（实见 11-18 快照 10:48 重建后 WTI 由
    # −4.79% 修订为 −4.26%，正文未同步）。历史信号只能引用当时已发布的版本，
    # 故首次版单独存于 snapshots/first/，主文件只追加 revisions 记录、不覆盖冻结副本。
    snap_path = snap_dir / f"{date_key}.json"
    first_dir = snap_dir / "first"
    frozen = first_dir / f"{date_key}.json"
    revisions: list[dict] = []
    if snap_path.exists():
        prev_raw = snap_path.read_text(encoding="utf-8")
        if not frozen.exists():
            first_dir.mkdir(parents=True, exist_ok=True)
            frozen.write_text(prev_raw, encoding="utf-8")
        try:
            prev = json.loads(prev_raw)
        except Exception:  # noqa: BLE001
            prev = {}
        revisions = list(prev.get("revisions") or [])
        revisions.append({
            "at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
            "kind": "rebuild",
            "previous_generated_at": prev.get("generated_at"),
            "added_fields": sorted(set(snapshot) - set(prev)),
            "dropped_fields": sorted(set(prev) - set(snapshot)),
            "note": "首次发布版见 snapshots/first/；仅记录结构变化，不含逐字段 diff",
        })
        snapshot["first_published_at"] = prev.get("first_published_at") or prev.get("generated_at")
    else:
        snapshot["first_published_at"] = snapshot.get("generated_at")
    snapshot["revisions"] = revisions

    snap_path.write_text(
        json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    if not frozen.exists():
        first_dir.mkdir(parents=True, exist_ok=True)
        frozen.write_text(snap_path.read_text(encoding="utf-8"), encoding="utf-8")

    dates = sorted((p.stem for p in snap_dir.glob("*.json")), reverse=True)

    # 信号存档与结算（2026-11-20）：把当日研判与后续收益对齐，供 benchmark 检验（审计第三节）。
    # 只读快照里已发布的 calls，不用事后重算的判定，避免前视污染。
    sig_stats = None
    try:
        from build_us_market_signal_log import build_signal_log
        log = build_signal_log(snap_dir, out_dir / "signal-log.json")
        sig_stats = log.get("stats")
        st = sig_stats or {}
        print(f"  信号存档：{st.get('total_records')} 条（已结算 {st.get('settled_records')} 条）", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"  [warn] signal log: {e}", flush=True)

    # 统计随 meta 发布，前端不必为一个小表额外发请求；逐条明细仍在 signal-log.json
    meta_path.write_text(json.dumps(
        {"generatedAt": datetime.now(CN_TZ).isoformat(timespec="seconds"), "dates": dates,
         "signalStats": sig_stats},
        ensure_ascii=False), encoding="utf-8")

    print(json.dumps({"ok": True, "date": date_key, "dates": len(dates),
                      "notes": len(notes)}, ensure_ascii=False), flush=True)
    return 0

if __name__ == "__main__":
    sys.exit(main())
