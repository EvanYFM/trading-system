# -*- coding: utf-8 -*-
"""欧线集运（EC）观察与多空风险引擎（2026-12-25）。

本模块只放纯函数与常量：不写文件、不发网络请求，便于单元测试与快照回溯。
数据来源与边界见 build_ec_observation 输出里的 sources / gaps / dataQuality。

框架来源（用户提供的两篇思路）：
1) 李腾《集运的做空机会》（2026-12-25）：期货领先现货约 4 周定价；定价围绕未来 SCFIS 预期；
   五阶段「宣涨定价—开舱验证—成交验证—装载验证—指数兑现」；马士基开舱价 × 0.7 ≈ SCFIS 的经验拟合；
   旺淡季切换近月走交割逻辑、远月跟随现货；现货尖顶 + 春节前约 4 周见顶（作为经验假设检验，不当铁律）。
2) 用户补充的六组观测：宣涨兑现率（折扣/周变化/跟涨船司数/剩余舱位）、春节全样本对比（不挑样本）、
   有效运力（计划运力/空班/装载/准班率/苏伊士）、需求前置（政策窗口，滚装≠集装箱、不换算需求）、
   盘面验证（逐合约收盘/成交/持仓/跨期价差/主力切换）、逐合约多空双向风险与推翻条件。

官方规则（上期能源/上期所公开合约文本）：
- EC 现金交割，无仓单；合约乘数 50 元/点，最小变动价位 0.5 点（2026-05-11 起）。
- 交割结算价 = 最后交易日发布的 + 最后交易日前第 1、第 2 个指数发布日发布的 3 期 SCFIS(欧线) 算术平均值。
- SCFIS 由上海航运交易所每周一 15:05（北京时间）发布。
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from html import unescape

CNY_DATES = {
    2023: "2023-01-22",
    2024: "2024-02-10",
    2025: "2025-01-29",
    2026: "2026-02-17",
    2027: "2027-02-06",
    2028: "2028-01-26",
    2029: "2029-02-13",
    2030: "2030-02-03",
}

STAGE_LABELS = ["宣涨定价", "开舱验证", "成交验证", "装载验证", "指数兑现"]
CAPACITY_LEVELS = {"宽松", "正常", "紧张"}

SSE_SCFIS_URL = "https://www.sse.net.cn/index/singleIndex?indexType=scfis"

# 观察池合约过滤规则（2026-12-25 用户指定）
EC_MIN_DAYS_TO_LTD = 10          # 距最后交易日 < 10 个自然日剔除（现金交割末段价格向已锁定指数收敛，噪音大）
EC_MIN_TURNOVER_WAN = 5000.0     # 报告日成交额 < 5,000 万元（0.5 亿元）剔除（成交额字段单位为万元）
EC_NON_CORE_MONTHS = {5, 7, 9, 11}  # 05/07/09/11 非传统主力月份（传统主力在 01 与偶数月，重点看 01/03/04）
SSE_SCFI_URL = "https://www.sse.net.cn/index/singleIndex?indexType=scfi"
SSE_GCSP_URL = "https://www.sse.net.cn/index/singleIndex?indexType=gcspi"
DREWRY_CANCELLED_URL = (
    "https://www.drewry.co.uk/trackers-and-indices/latest-trackers-and-indices/cancelled-sailings-tracker"
)
DREWRY_REDSEA_URL = "https://www.drewry.co.uk/supply-chain-advisors/red-sea-diversion-tracker"

# 政策时间线：只收录已核对官方原文的事实；影响解读单列并标注「推断」。
POLICY_EVENTS = [
    {
        "key": "batteryRebate",
        "title": "电池产品出口退税退坡 → 取消",
        "sourceName": "财政部 税务总局公告 2026 年第 2 号",
        "url": "https://szs.mof.gov.cn/zhengcefabu/202601/t20260109_3981637.htm",
        "windowStart": "2026-04-01",
        "windowEnd": "2026-12-31",
        "rule": "2026-04-01 至 2026-12-31 电池出口退税率由 9% 下调至 6%；2027-01-01 起取消出口退税；按报关单注明的出口日期界定。",
        "deadlineDate": "2026-12-31",
        "deadlineLabel": "6% 退税适用截止报关日（2027-01-01 取消）",
        "impactNote": "推断：按文章逻辑，12-31 前的报关抢运对近月有尾段支撑；跨年后该抢运动力消失，需求前置后的回落压力更偏向远月（03/04 等）。",
        "modeNote": "锂电等电池产品部分走集装箱、部分走滚装/特种箱，比例无公开权威周度数据，不换算 TEU。",
        "riskWindowEnd": "2026-12-31",
    },
    {
        "key": "nevRebate",
        "title": "新能源汽车出口退税率下调",
        "sourceName": "财政部 税务总局公告 2026 年第 29 号",
        "url": "https://szs.mof.gov.cn/zhengcefabu/202610/t20261012_4002592.htm",
        "windowStart": None,
        "windowEnd": "2027-04-01",
        "rule": "2027-04-01 起新能源汽车出口退税率由 13% 下调至 9%；按报关单注明的出口日期界定。",
        "deadlineDate": "2027-03-31",
        "deadlineLabel": "13% 退税适用最后报关日（2027-04-01 起降 9%）",
        "impactNote": "推断：2027-03-31 前存在为保住退税差额的报关抢运窗口；跨 4-01 后对远月需求预期偏空（文章观点，非确定性）。",
        "modeNote": "整车出口以滚装船（Ro-Ro）为主，集装箱装载为补充；汽车辆数不能直接折算 EC 有效需求。",
        "riskWindowEnd": "2027-03-31",
    },
    {
        "key": "hybridQuota",
        "title": "欧盟混动乘用车临时配额（(EU) 2026/2614）",
        "sourceName": "欧盟委员会实施条例 (EU) 2026/2614（2026-11-24 官方公报）",
        "url": "https://eur-lex.europa.eu/eli/reg_impl/2026/2614/oj",
        "windowStart": "2026-12-01",
        "windowEnd": "2027-06-18",
        "rule": "2026-12-01 生效，至 2027-06-18（200 天）；超配额进口禁止。中国配额三期：86,301 辆（2026-12-01~2027-02-28）、88,219 辆（2027-03-01~05-31）、17,260 辆（2027-06-01~06-18），合计 191,780 辆；中国原产须 CCCME 配额证书，按非优惠原产地认定。",
        "deadlineDate": "2027-02-28",
        "deadlineLabel": "中国首期配额窗口结束（3-01 开启第二期）",
        "impactNote": "推断：11-24 公布至 12-01 生效仅 7 天，海运约 30 天，对近端报关抢运已无明显窗口；对远期配额硬顶构成数量约束，尤其第三期大幅缩量至 17,260 辆。",
        "modeNote": "覆盖 HEV/PHEV/MHEV 乘用车，按辆配额；滚装船与集装箱均可能承运，辆数不换算 TEU，不直接计入 EC 需求。",
        "riskWindowEnd": "2027-02-28",
    },
    {
        "key": "diversifyEu",
        "title": "欧盟 DiversifyEU 供应链多元化一揽子提案",
        "sourceName": "欧盟委员会新闻（2026-12-09 通过方案，2026-12-11 发布，item 971320）",
        "url": "https://ec.europa.eu/newsroom/growth/items/971320/en",
        "windowStart": None,
        "windowEnd": None,
        "rule": "提案含三项：贸易多元化工具（Diversification Instrument）、贸易救济提速（反倾销/反补贴调查可提前最多两个月）、ReadyEU 反制工具。",
        "deadlineDate": None,
        "deadlineLabel": "立法提案阶段（尚未生效）",
        "impactNote": "推断：处于立法提案阶段，生效时间与最终覆盖范围待欧洲议会/理事会程序，当前对 EC 现货运价无直接量化影响（与原文「暂对运价没啥影响」一致）。",
        "modeNote": "政策工具级事件，不做货量换算。",
        "riskWindowEnd": None,
    },
]


# ---------------------------------------------------------------- 解析工具


def to_float(value: object) -> float | None:
    text = str(value if value is not None else "").replace(",", "").replace("%", "").strip()
    if text in ("", "-", "--", "None", "nan", "null"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def iso_date(value: object) -> str | None:
    digits = re.sub(r"[^\d]", "", str(value or ""))
    if len(digits) >= 8 and digits[:4].isdigit():
        s = digits[:8]
        try:
            datetime.strptime(s, "%Y%m%d")
            return f"{s[:4]}-{s[4:6]}-{s[6:]}"
        except ValueError:
            return None
    return None


def _plain_text(html_text: str) -> str:
    s = re.sub(r"<script.*?</script>", " ", html_text, flags=re.S)
    s = re.sub(r"<style.*?</style>", " ", s, flags=re.S)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", unescape(s)).strip()


def _table_rows(html_text: str) -> list[list[str]]:
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, flags=re.S):
        cells = []
        for td in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S):
            cells.append(re.sub(r"\s+", " ", _plain_text(td)).strip())
        if any(cells):
            rows.append(cells)
    return rows


def parse_sse_scfis(html_text: str) -> dict:
    """解析航交所官网 SCFIS 单期页：返回欧洲/美西当期精确值与周环比%。

    未登录只能看当期；历史由本地 CSV 逐期沉淀。解析不到时抛出 ValueError（该源为硬来源，
    缺当期必须显式失败，不能静默写 0）。
    """
    rows = _table_rows(html_text)
    header = next((r for r in rows if any("航线" == c for c in r) and any("涨跌" in c for c in r)), None)
    date_str = None
    if header:
        for cell in header:
            m = re.search(r"20\d{2}-\d{2}-\d{2}", cell)
            if m:
                date_str = m.group(0)
                break
    out = {"date": date_str, "eu": None, "uswc": None}
    for r in rows:
        joined = " ".join(r)
        m_line = None
        if "欧洲航线" in joined:
            m_line = "eu"
        elif "美西航线" in joined:
            m_line = "uswc"
        if not m_line:
            continue
        # 标准行：[航线名, 单位, 本期值, 涨跌%]
        nums = [to_float(c) for c in r[1:]]
        nums = [n for n in nums if n is not None]
        if len(nums) >= 2:
            out[m_line] = {"value": nums[0], "wowPct": nums[1]}
        elif len(nums) == 1:
            out[m_line] = {"value": nums[0], "wowPct": None}
    if not date_str or not out.get("eu") or out["eu"].get("value") is None:
        raise ValueError("SSE SCFIS 页面未解析到有效日期与欧洲航线数值")
    return out


def parse_sse_gcspi(html_text: str) -> dict:
    """解析 GCSP 主干航线准班率页（月度）。"""
    text = _plain_text(html_text)
    period = None
    m = re.search(r"(20\d{2}-\d{2})全球主干航线综合准班率指数", text)
    if m:
        period = m.group(1)
    rows = _table_rows(html_text)
    out = {"period": period, "overallArrival": None, "overallArrivalChange": None, "euArrival": None, "euArrivalChange": None, "euCargo": None, "euCargoChange": None}
    for i, r in enumerate(rows):
        joined = " ".join(r)
        nums = [to_float(c) for c in r]
        if "综合准班率指数" in joined:
            vals = [n for n in nums if n is not None]
            if vals:
                out["overallArrival"] = vals[0]
                if len(vals) > 1:
                    out["overallArrivalChange"] = vals[1]
        # 航线数据行结构：['亚洲-欧洲', '15.85', '-3.46', '22.10', '-9.47']
        # 但在 HTML 里首格可能是 本期/上期 子表头，按数字位置取：前4个数依次为本期到离港、涨跌、本期收发货、涨跌
        if r and r[0].startswith("亚洲-欧洲"):
            vals = [n for n in nums if n is not None]
            if len(vals) >= 4:
                out["euArrival"], out["euArrivalChange"], out["euCargo"], out["euCargoChange"] = vals[:4]
            elif len(vals) == 2:
                # 若每期四列拆开为两行，用下一行合并
                vals2 = [n for n in [to_float(c) for c in (rows[i + 1] if i + 1 < len(rows) else [])] if n is not None]
                combined = vals + vals2
                if len(combined) >= 4:
                    out["euArrival"], out["euArrivalChange"], out["euCargo"], out["euCargoChange"] = combined[:4]
    return out


_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1
)}


def _dmy_to_iso(day: str, month: str, year: str | None, ref_year: int) -> str | None:
    m = _MONTHS.get(month[:3].title())
    if not m:
        return None
    y = int(year) if year else ref_year
    try:
        d = date(y, m, int(day))
    except ValueError:
        return None
    return d.isoformat()


def parse_drewry_cancelled(html_text: str) -> dict | None:
    """提取 Drewry 空班追踪器公开摘要（东西干线整体口径，非欧线单独口径）。"""
    text = _plain_text(html_text)
    m = re.search(
        r"(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4}):\s*([\d.]+)%\s+of planned sailings across major East[–—-]West trades "
        r"are expected to be cancelled between (wk\s*\d+\s*\([^)]+\))\s+and\s+(wk\s*\d+\s*\([^)]+\))",
        text,
    )
    if not m:
        return None
    d_str = _dmy_to_iso(m.group(1), m.group(2), m.group(3), int(m.group(3)))
    snippet = m.group(0)
    win_start = re.sub(r"\s+", " ", m.group(5))
    win_end = re.sub(r"\s+", " ", m.group(6))
    return {
        "date": d_str,
        "pct": float(m.group(4)),
        "windowLabel": f"{win_start} ~ {win_end}",
        "text": snippet,
        "url": DREWRY_CANCELLED_URL,
        "scopeNote": "Drewry 公开摘要为东西向干线合计空班占比，非亚洲—北欧单航线口径；单航线空班数需登录 Drewry，未自动接入。",
    }


def parse_drewry_redsea(html_text: str) -> dict | None:
    """提取 Drewry 红海绕行追踪公开评论（页面标称隔周更新）。"""
    text = _plain_text(html_text)
    # 页面更新日期形如「Red Sea Diversion Tracker - 08 Dec」（无年份，按当前年推）
    now_year = date.today().year
    upd = re.search(r"Red Sea Diversion Tracker - (\d{1,2})\s+([A-Za-z]{3})(?:\s+(\d{4}))?", text)
    updated = None
    if upd:
        ref_y = int(upd.group(3)) if upd.group(3) else now_year
        updated = _dmy_to_iso(upd.group(1), upd.group(2), upd.group(3), ref_y)
    # 正文段落从「Transit traffic」标题后到「Weekly insight」前
    start = text.find("Transit traffic via Suez")
    if start < 0:
        start = text.find("During the week ended")
    end = text.find("Weekly insight and recommendations", start) if start >= 0 else -1
    if start < 0:
        return None
    body = text[start:end if end > start else start + 1500].strip()
    week_ended = None
    mw = re.search(r"During the week ended (\d{1,2})\s+([A-Za-z]{3})(?:\s+(\d{4}))?", body)
    if mw:
        ref_y = int(mw.group(3)) if mw.group(3) else int((updated or "2026-01-01")[:4])
        w_iso = _dmy_to_iso(mw.group(1), mw.group(2), mw.group(3), ref_y)
        if w_iso and updated and w_iso > updated:
            # 无年份时跨年回退（如 1 月更新页面回顾 12 月）
            w_iso = date(int(w_iso[:4]) - 1, int(w_iso[5:7]), int(w_iso[8:10])).isoformat()
        week_ended = w_iso
    suez_weekly = None
    ms = re.search(r"([\d,]+)\s+containerships transited the Suez Canal", body)
    if ms:
        suez_weekly = float(ms.group(1).replace(",", ""))
    suez_avg3 = None
    suez_chg3 = None
    ma = re.search(r"average number of transits via Suez was ([\d.]+) in the latest 3 weeks, (up|down) ([\d.]+)%", body, re.I)
    if ma:
        suez_avg3 = float(ma.group(1))
        sign = 1 if ma.group(2).lower() == "up" else -1
        suez_chg3 = round(sign * float(ma.group(3)), 1)
    cape3 = None
    cape_chg3 = None
    mc = re.search(r"around the Cape of Good Hope in the latest 3 weeks (?:decreased|increased|rose|fell|was) to ([\d.]+), (up|down) ([\d.]+)%", body, re.I)
    if mc:
        cape3 = float(mc.group(1))
        sign = 1 if mc.group(2).lower() == "up" else -1
        cape_chg3 = round(sign * float(mc.group(3)), 1)
    return {
        "updated": updated,
        "weekEnded": week_ended,
        "suezWeekly": suez_weekly,
        "suezAvg3w": suez_avg3,
        "suezChange3wPct": suez_chg3,
        "capeTransits3w": cape3,
        "capeChange3wPct": cape_chg3,
        "text": body[:700],
        "url": DREWRY_REDSEA_URL,
    }


# ---------------------------------------------------------------- 计算辅助


def settlement_window_dates(last_trading_date_iso: str | None) -> list[str]:
    """按官方规则取 3 个指数发布日：最后交易日当天（若为周一）及前两个周一。

    实现：取不晚于最后交易日的最近一个周一 d0，返回 [d0-14d, d0-7d, d0]。
    当最后交易日是周一时，恰好等于官方示例（如 EC2404 的 4/15、4/22、4/29）。
    """
    if not last_trading_date_iso:
        return []
    try:
        d = date.fromisoformat(last_trading_date_iso)
    except ValueError:
        return []
    # weekday(): Mon=0
    d0 = d - timedelta(days=d.weekday())
    return [(d0 - timedelta(days=14)).isoformat(), (d0 - timedelta(days=7)).isoformat(), d0.isoformat()]


def _filter_series(series: list[dict], report_iso: str) -> list[dict]:
    """只保留发布日 <= 报告日的数据，防止快照穿越未来信息。"""
    out = [s for s in (series or []) if s.get("date") and s["date"] <= report_iso and s.get("value") is not None]
    out.sort(key=lambda s: s["date"])
    dedup = {}
    for s in out:
        dedup[s["date"]] = s
    return [dedup[k] for k in sorted(dedup)]


def _pct_change(cur: float | None, base: float | None) -> float | None:
    if cur is None or base is None or base == 0:
        return None
    return round((cur - base) / base * 100, 2)


def _bar_close(bar: dict) -> float | None:
    return to_float(bar.get("close"))


def _ret_over_bars(bars: list[dict], n: int) -> float | None:
    if len(bars) < n + 1:
        return None
    return _pct_change(_bar_close(bars[-1]), _bar_close(bars[-1 - n]))


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    vs = sorted(values)
    n = len(vs)
    return vs[n // 2] if n % 2 else round((vs[n // 2 - 1] + vs[n // 2]) / 2, 2)


def _risk_level(score: int) -> str:
    return "高" if score >= 5 else "中" if score >= 2 else "低"


def _next_spring(report_d: date) -> date:
    for year in sorted(CNY_DATES):
        cny = date.fromisoformat(CNY_DATES[year])
        if cny >= report_d:
            return cny
    return date.fromisoformat(CNY_DATES[max(CNY_DATES)]) + timedelta(days=365)


def build_spring_samples(series: list[dict]) -> list[dict]:
    """用完整历史序列计算每个春节的全样本（节前6周至节后12周，不挑选有利样本）。"""
    samples = []
    for year in sorted(CNY_DATES):
        cny = date.fromisoformat(CNY_DATES[year])
        # 窗口：节前 42 天至节后 84 天（要求节前至少覆盖 5 期、节后至少覆盖 8 期才计入）
        win = []
        for s in series:
            sd = date.fromisoformat(s["date"])
            delta = (sd - cny).days
            if -42 <= delta <= 84:
                win.append((sd, float(s["value"])))
        win.sort(key=lambda x: x[0])
        before = [p for p in win if p[0] < cny]
        after = [p for p in win if p[0] > cny]
        if len(before) < 5 or len(after) < 8:
            continue  # 数据未覆盖完整窗口的春节不硬凑（若覆盖全 3 个春节则样本数为 3）
        # 峰值在节前 6 周~春节后 1 周内搜索（顶部在节前形成，包含春节当周最近期）
        peak_candidates = [p for p in win if (p[0] - cny).days <= 7]
        peak_d, peak_v = max(peak_candidates, key=lambda p: p[1])
        after_peak = [p for p in win if p[0] > peak_d]
        def at_offset(weeks: int):
            target = peak_d + timedelta(days=weeks * 7)
            # 取不早于目标日期且最接近的一期（节假日顺延）
            candidates = [p for p in after_peak if p[0] >= target - timedelta(days=3)]
            return candidates[0] if candidates else None
        p4 = at_offset(4)
        p8 = at_offset(8)
        trough_v = min(p[1] for p in after_peak) if after_peak else peak_v
        max_dd = round((trough_v - peak_v) / peak_v * 100, 1) if peak_v else None
        post4_pct = _pct_change(p4[1], peak_v) if p4 else None
        post8_pct = _pct_change(p8[1], peak_v) if p8 else None
        weeks_speed = round(post4_pct / 4, 2) if post4_pct is not None else None
        samples.append({
            "year": year,
            "cnyDate": cny.isoformat(),
            "peakDate": peak_d.isoformat(),
            "peakWeeksVsCny": round((peak_d - cny).days / 7, 1),
            "peakValue": round(peak_v, 2),
            "post4wChangePct": post4_pct,
            "post8wChangePct": post8_pct,
            "weeklySpeedPct": weeks_speed,
            "maxDrawdownPct": max_dd,
            "pointsUsed": len(win),
        })
    summary = {
        "sampleCount": len(samples),
        "peakWeeksMedian": _median([s["peakWeeksVsCny"] for s in samples]),
        "peakWeeksMin": min([s["peakWeeksVsCny"] for s in samples], default=None),
        "peakWeeksMax": max([s["peakWeeksVsCny"] for s in samples], default=None),
        "post4wMedianPct": _median([s["post4wChangePct"] for s in samples if s["post4wChangePct"] is not None]),
        "post4wMinPct": min([s["post4wChangePct"] for s in samples if s["post4wChangePct"] is not None], default=None),
        "post4wMaxPct": max([s["post4wChangePct"] for s in samples if s["post4wChangePct"] is not None], default=None),
        "post8wMedianPct": _median([s["post8wChangePct"] for s in samples if s["post8wChangePct"] is not None]),
        "maxDrawdownMedianPct": _median([s["maxDrawdownPct"] for s in samples if s["maxDrawdownPct"] is not None]),
    }
    return {"samples": samples, "summary": summary}


# ---------------------------------------------------------------- 主入口


def _contract_month(contract: str) -> int | None:
    digits = "".join(ch for ch in (contract or "") if ch.isdigit())
    if len(digits) >= 4:
        return int(digits[-2:])
    return None


def ec_contract_exclusion_reasons(row: dict) -> list[str]:
    """返回该合约被剔除的全部原因；空列表表示进入观察池。

    成交额缺失（None）时不在成交额维度误杀合约（防上游字段抖动剔除活跃合约），由上层写入 dataQuality。
    """
    reasons: list[str] = []
    days = row.get("daysToDelivery")
    if days is not None and days < EC_MIN_DAYS_TO_LTD:
        reasons.append(f"距最后交易日仅 {days} 天（<{EC_MIN_DAYS_TO_LTD} 个自然日）")
    month = _contract_month(row.get("contract"))
    if month in EC_NON_CORE_MONTHS:
        reasons.append(f"{month:02d} 月为非传统主力合约月份（剔除 05/07/09/11，主看 01/03/04）")
    turnover = row.get("turnoverWan")
    if turnover is not None and turnover < EC_MIN_TURNOVER_WAN:
        reasons.append(f"报告日成交额 {turnover:,.0f} 万元（<{EC_MIN_TURNOVER_WAN:,.0f} 万元）")
    return reasons


def latest_expected_scfi_release(report_date: str) -> str | None:
    """Known end-2026 and official 2027 release calendar; no inferred holiday releases."""
    day = iso_date(report_date)
    if not day or not "2026-12-18" <= day <= "2027-12-31":
        return None
    dates = ["2026-12-18", "2026-12-25", "2026-12-31"]
    # SSE 2026-11-24 announcement; 02-12 omitted, 01-01/02-05/10-01 moved to Thursday.
    month_days = {1:(8,15,22,29),2:(4,19,26),3:(5,12,19,26),4:(2,9,16,23,30),
                  5:(7,14,21,28),6:(4,11,18,25),7:(2,9,16,23,30),8:(6,13,20,27),
                  9:(3,10,17,24,30),10:(8,15,22,29),11:(5,12,19,26),12:(3,10,17,24,31)}
    dates.extend(f"2027-{m:02d}-{d:02d}" for m, ds in month_days.items() for d in ds)
    return max((d for d in dates if d <= day), default=None)


def public_evidence_rows(manual: dict, report_date: str) -> list[dict]:
    """Public source ledger, never drives scoring; as-of release date prevents look-ahead."""
    report_iso = iso_date(report_date)
    if not report_iso:
        return []
    accepted = {}
    for row in manual.get("publicEvidence") or []:
        if not isinstance(row, dict):
            continue
        day = iso_date(row.get("publishedDate"))
        if not day or day > report_iso or not all(row.get(k) for k in ("id", "kind", "subject", "period", "scope", "level", "source", "url")):
            continue
        if not str(row["url"]).startswith("https://"):
            continue
        lo, hi = to_float(row.get("min")), to_float(row.get("max"))
        if (lo is None) != (hi is None) or (lo is not None and (hi < lo or not row.get("unit"))):
            continue
        accepted[str(row["id"])] = {
            **{k: str(row.get(k) or "") for k in ("id", "kind", "subject", "period", "scope", "unit", "level", "source", "url", "note")},
            "publishedDate": day, "min": lo, "max": hi,
        }
    return sorted(accepted.values(), key=lambda r: (r["publishedDate"], r["id"]), reverse=True)


def annotate_public_evidence(chain: dict, rows: list[dict], report_date: str, load_factor=None) -> None:
    """Show evidence coverage without turning proxy readings into verified stage outcomes."""
    asof = date.fromisoformat(iso_date(report_date))
    recent = [r for r in rows if (asof - date.fromisoformat(r["publishedDate"])).days <= 30]
    by_kind = {k: [r for r in recent if r["kind"] == k] for k in ("宣涨", "开舱", "港口等待")}
    for st in chain.get("stages", []):
        key = st.get("key")
        if key in ("announce", "open") and st.get("status") == "empty":
            k = "宣涨" if key == "announce" else "开舱"
            count = len(by_kind[k])
            if count:
                st.update(value=f"{count} 条", unit="近30日公开记录", status="warn",
                          detail="见第七节公开证据：分船司、适用周与原始来源；非实际成交。" if key == "announce"
                          else "见第七节公开报价线索；实际可订舱位、统一附加费及成交未全部核实。")
        elif key == "deal":
            st["status"] = "warn"
            st["label"] = "③ 成交验证（代理）"
            st["detail"] += "；SCFI 是报价/订舱代理，不等于实际离港成交。"
        elif key == "load" and load_factor is None:
            st["label"] = "④ 装载验证（缺实绩）"
            st["value"] = "—"
            st["unit"] = "实际装载率未核实"
            st["status"] = "empty"
            st["detail"] += f"；另有港口待泊样本 {len(by_kind['港口等待'])} 条（见第七节），不替代装载率。"


def build_ec_observation(raw: dict, report_date: str, manual: dict | None = None) -> dict:
    """由原料数据与手录配置生成当日 EC 观察块（全部规则确定、可追溯、不写未来信息）。"""
    raw = raw or {}
    manual = manual or {}
    report_iso = iso_date(report_date) or str(report_date)
    report_d = date.fromisoformat(report_iso)
    data_quality: list[str] = [str(n) for n in (raw.get("fetchNotes") or [])]

    scfis_series = _filter_series(raw.get("scfisSeries") or [], report_iso)
    scfi_series = _filter_series(raw.get("scfiSeries") or [], report_iso)
    uswc_series = _filter_series(raw.get("uswcSeries") or [], report_iso)

    # ---------------- SCFIS 指标 ----------------
    scfis_latest = scfis_series[-1] if scfis_series else None
    scfis_prev = scfis_series[-2] if len(scfis_series) >= 2 else None
    scfis_value = scfis_latest["value"] if scfis_latest else None
    # 周环比优先由序列相邻两期计算，保证与历史窗口自洽
    scfis_wow = _pct_change(scfis_value, scfis_prev["value"] if scfis_prev else None)
    if scfis_latest and scfis_latest.get("wowPct") is not None and scfis_wow is None:
        scfis_wow = round(scfis_latest["wowPct"], 2)
    scfis_dates = [date.fromisoformat(s["date"]) for s in scfis_series]
    streak_up = 0
    for i in range(len(scfis_series) - 1, 0, -1):
        if scfis_series[i]["value"] > scfis_series[i - 1]["value"]:
            streak_up += 1
        else:
            break
    tail8 = scfis_series[-8:]
    high8 = max((s["value"] for s in tail8), default=None)
    off_high8 = _pct_change(scfis_value, high8)
    ret2w = _pct_change(scfis_value, scfis_series[-3]["value"]) if len(scfis_series) >= 3 else None
    ret4w = _pct_change(scfis_value, scfis_series[-5]["value"]) if len(scfis_series) >= 5 else None
    days_since_scfis = (report_d - date.fromisoformat(scfis_latest["date"])).days if scfis_latest else None
    if scfis_wow is None:
        scfis_turn = "数据不足"
    elif scfis_wow < 0:
        scfis_turn = "已转跌（拐点信号）"
    elif scfis_wow >= 10 and streak_up >= 2:
        scfis_turn = "加速上行"
    else:
        scfis_turn = "上行中"
    scfis_block = {
        "date": scfis_latest["date"] if scfis_latest else None,
        "value": scfis_value,
        "wowPct": scfis_wow,
        "streakUp": streak_up,
        "ret2wPct": ret2w,
        "ret4wPct": ret4w,
        "offHigh8wPct": off_high8,
        "daysSinceRelease": days_since_scfis,
        "turning": scfis_turn,
        "history": [[s["date"], s["value"]] for s in scfis_series[-26:]],
    }

    # ---------------- SCFI 指标（订舱先行） ----------------
    scfi_latest = scfi_series[-1] if scfi_series else None
    scfi_prev = scfi_series[-2] if len(scfi_series) >= 2 else None
    scfi_wow = _pct_change(scfi_latest["value"], scfi_prev["value"]) if (scfi_latest and scfi_prev) else None
    days_since_scfi = (report_d - date.fromisoformat(scfi_latest["date"])).days if scfi_latest else None
    expected_scfi = latest_expected_scfi_release(report_iso)
    scfi_block = {
        "date": scfi_latest["date"] if scfi_latest else None,
        "value": scfi_latest["value"] if scfi_latest else None,
        "unit": "USD/TEU",
        "wowPct": scfi_wow,
        "ret4wPct": _pct_change(scfi_latest["value"], scfi_series[-5]["value"]) if len(scfi_series) >= 5 else None,
        "daysSinceRelease": days_since_scfi,
        "expectedReleaseDate": expected_scfi,
        "stale": (not scfi_latest or scfi_latest["date"] < expected_scfi) if expected_scfi else (days_since_scfi is None or days_since_scfi > 10),
        "history": [[s["date"], s["value"]] for s in scfi_series[-26:]],
    }

    if scfi_block["stale"]:
        data_quality.append(f"SCFI 最新一期日期 {scfi_block['date'] or '缺失'}，距报告日 {days_since_scfi if days_since_scfi is not None else '—'} 天，应有最新发布期 {expected_scfi or '未核'}，未刷新则不参与方向判定。")

    if scfi_wow is not None and scfis_wow is not None and not scfi_block["stale"]:
        if scfi_wow < 0 and scfis_wow > 0:
            divergence = {
                "label": "先行背离：订舱价回落、结算指数仍涨",
                "tone": "warn-long",
                "detail": f"SCFI 周环比 {scfi_wow:+.2f}%，早于 SCFIS 发布，先于结算指数出现回落苗头；SCFIS 周环比仍 {scfis_wow:+.2f}%。若下周五 SCFI 继续回落，周一 SCFIS 拐头概率上升（文章规律 1/3）。",
            }
        elif scfi_wow > 0 and scfis_wow < 0:
            divergence = {
                "label": "背离：订舱价反弹、结算指数回落",
                "tone": "warn-short",
                "detail": f"SCFI 周环比 {scfi_wow:+.2f}% 而 SCFIS 周环比 {scfis_wow:+.2f}%，做空需防下一期结算指数被订舱价带回。",
            }
        else:
            direction = "上行" if scfi_wow > 0 else "回落" if scfi_wow < 0 else "持平"
            divergence = {
                "label": f"同向：订舱与结算均{direction}",
                "tone": "bull" if scfi_wow > 0 else "bear" if scfi_wow < 0 else "neutral",
                "detail": f"SCFI 周环比 {scfi_wow:+.2f}%，SCFIS 周环比 {scfis_wow:+.2f}%，两者方向一致。",
            }
    else:
        divergence = {"label": "SCFI 数据不足或滞后，暂不判背离", "tone": "neutral", "detail": "需更新 SCFI（iFinD EDB 集装箱市场运价:上海港-欧洲基本港）后再比较先行背离。"}

    # ---------------- 春节窗口 ----------------
    next_cny = _next_spring(report_d)
    days_to_cny = (next_cny - report_d).days
    weeks_to_cny = round(days_to_cny / 7, 1)
    if 21 <= days_to_cny <= 35:
        cny_window_label = "见顶敏感窗口（距春节 3–5 周，覆盖作者「约 4 周」）"
    elif 0 <= days_to_cny < 21:
        cny_window_label = "节前最后三周（旺季尾声/交割博弈）"
    elif days_to_cny > 35 and days_to_cny <= 70:
        cny_window_label = "节前备货/宣涨发酵窗口（约春节前 5–10 周）"
    else:
        cny_window_label = "非春节窗口"
    spring_raw = build_spring_samples(scfi_series)
    spring_block = {
        "nextCny": next_cny.isoformat(),
        "daysToCny": days_to_cny,
        "weeksToCny": weeks_to_cny,
        "windowLabel": cny_window_label,
        **spring_raw,
        "note": (
            "全样本规则：取 SCFI 上海—欧洲基本港（USD/TEU）每个春节「节前 6 周至节后 12 周」内全部期数（节前≥5 期且节后≥8 期才纳入，绝不挑选有利年份）；"
            "峰值取节前 6 周~节后 1 周最高值，后 4 周/8 周为峰值后对应日期之后最近一期。当前 SCFIS 本地历史自 2026-06 起逐周沉淀，暂不足覆盖历史春节，"
            "故用 SCFI 验证形态频率；SCFI 是订舱价（美元/TEU），不能直接当作 SCFIS 点位刻度。"
        ),
    }

    # ---------------- 有效运力 / 准班率 / 苏伊士 ----------------
    gcspi_raw = raw.get("gcspi") or {}
    drewry_cancelled = raw.get("drewryCancelled")
    drewry_redsea = raw.get("drewryRedSea")
    # 手录物流/装载字段
    cap_manual = manual.get("capacity") or {}
    manual_last_entry = None
    manual_prev_entry = None
    entries = []
    for e in manual.get("entries") or []:
        ed = iso_date(e.get("date"))
        if ed and ed <= report_iso and (to_float(e.get("openPrice")) is not None or to_float(e.get("announcedPrice")) is not None):
            item = {
                "date": ed,
                "carrier": str(e.get("carrier") or "船司未注"),
                "openPrice": to_float(e.get("openPrice")),
                "announcedPrice": to_float(e.get("announcedPrice")),
                "followCarriers": to_float(e.get("followCarriers")),
                "remainingCapacity": e.get("remainingCapacity") if e.get("remainingCapacity") in CAPACITY_LEVELS else None,
                "stage": e.get("stage") if e.get("stage") in STAGE_LABELS else None,
            }
            entries.append(item)
    entries.sort(key=lambda e: e["date"])
    if entries:
        manual_last_entry = entries[-1]
        # 前一条对比只取与最新一条不同的日期（同日多次修订不当作两周）
        others = [e for e in entries[:-1] if e["date"] < manual_last_entry["date"] and e["carrier"] == manual_last_entry["carrier"]]
        manual_prev_entry = others[-1] if others else None

    # 手录派生
    fit_factor = to_float(manual.get("fitFactor"))
    if fit_factor is None or fit_factor <= 0 or fit_factor > 2:
        fit_factor = 0.7
    open_price = manual_last_entry["openPrice"] if manual_last_entry else None
    announced_price = manual_last_entry["announcedPrice"] if manual_last_entry else None
    open_entry_age = (report_d - date.fromisoformat(manual_last_entry["date"])).days if manual_last_entry else None
    manual_fresh = open_entry_age is not None and open_entry_age <= 21
    landing_rate = (open_price / announced_price) if (open_price is not None and announced_price and announced_price > 0) else None
    fit_anchor = (open_price * fit_factor) if open_price is not None else None
    open_wow_pct = None
    if open_price is not None and manual_prev_entry and manual_prev_entry["openPrice"]:
        day_diff = (date.fromisoformat(manual_last_entry["date"]) - date.fromisoformat(manual_prev_entry["date"])).days
        if 4 <= day_diff <= 11:
            open_wow_pct = _pct_change(open_price, manual_prev_entry["openPrice"])

    manual_block = {
        "fitFactor": fit_factor,
        "latestEntry": manual_last_entry,
        "prevEntry": manual_prev_entry,
        "entryAgeDays": open_entry_age,
        "isFresh": manual_fresh,
        "landingRate": round(landing_rate, 4) if landing_rate is not None else None,
        "fitAnchor": round(fit_anchor, 2) if fit_anchor is not None else None,
        "openWowPct": open_wow_pct,
        "entries": entries[-12:],
        "stageOverride": manual.get("stageOverride") if manual.get("stageOverride") in STAGE_LABELS else (manual_last_entry.get("stage") if manual_last_entry else None),
        "note": "开舱价/宣涨价无免费自动接口，由手录日志提供；拟合系数 0.7 来自文章作者经验拟合（非官方换算），可在 config/ec_observation_manual.json 修改。",
    }

    # ---------------- 合约曲线（逐合约精确日线，不用拼接错位的 Fiona 主力接口） ----------------
    curve_raw = []
    for c in raw.get("contracts") or []:
        contract = str(c.get("contract") or "").upper()
        bars = [b for b in (c.get("bars") or []) if b.get("date") and b["date"] <= report_iso and to_float(b.get("close")) is not None]
        bars.sort(key=lambda b: b["date"])
        dedup_b = {}
        for b in bars:
            dedup_b[b["date"]] = b
        bars = [dedup_b[k] for k in sorted(dedup_b)]
        if not bars:
            continue
        last = bars[-1]
        close = to_float(last["close"])
        prev_close = to_float(bars[-2]["close"]) if len(bars) >= 2 else None
        ltd_iso = iso_date(c.get("lastTradingDate"))
        t_dates = settlement_window_dates(ltd_iso)
        known = []
        for td in t_dates:
            hit = next((s for s in scfis_series if s["date"] == td), None)
            if hit:
                known.append({"date": td, "value": hit["value"]})
        known_count = len(known)
        pending_count = max(0, len(t_dates) - known_count)
        known_sum = sum(k["value"] for k in known)
        implied_remaining = (3 * close - known_sum) / pending_count if (0 < pending_count <= 2 and t_dates and ltd_iso and ltd_iso >= report_iso) else None
        days_to_ltd = (date.fromisoformat(ltd_iso) - report_d).days if ltd_iso else None
        ret1 = _pct_change(close, prev_close)
        ret5 = _ret_over_bars(bars, 5)
        ret10 = _ret_over_bars(bars, 10)
        vol = to_float(last.get("volume"))
        turnover = to_float(last.get("turnover"))  # 万元（Fiona「成交额」原口径）
        turnovers_5 = [to_float(b.get("turnover")) for b in bars[-5:]]
        turnovers_5 = [t for t in turnovers_5 if t is not None]
        turnover_avg5 = sum(turnovers_5) / len(turnovers_5) if turnovers_5 else None
        oi = to_float(last.get("openInterest"))
        oi_prev = to_float(bars[-2].get("openInterest")) if len(bars) >= 2 else None
        curve_raw.append({
            "contract": contract,
            "lastTradingDate": ltd_iso,
            "deliveryDate": iso_date(c.get("deliveryDate")) or ltd_iso,
            "lastBarDate": last["date"],
            "daysToDelivery": days_to_ltd,
            "weeksToDelivery": round(days_to_ltd / 7, 1) if days_to_ltd is not None else None,
            "close": close,
            "prevClose": prev_close,
            "ret1Pct": ret1,
            "ret5Pct": ret5,
            "ret10Pct": ret10,
            "volume": vol,
            "turnoverWan": turnover,
            "turnoverYi": round(turnover / 10000.0, 2) if turnover is not None else None,
            "turnoverAvg5Wan": round(turnover_avg5, 1) if turnover_avg5 is not None else None,
            "openInterest": oi,
            "oiChange1d": (oi - oi_prev) if (oi is not None and oi_prev is not None) else None,
            "settlementDates": t_dates,
            "knownIndices": known,
            "knownCount": known_count,
            "pendingCount": pending_count if ltd_iso and ltd_iso >= report_iso else 0,
            "knownMean": round(known_sum / known_count, 2) if known_count else None,
            "impliedRemainingMean": round(implied_remaining, 1) if implied_remaining is not None else None,
            "impliedVsLatestScfisPct": _pct_change(implied_remaining, scfis_value) if implied_remaining is not None else None,
        })

    curve_raw.sort(key=lambda x: x["contract"])
    for row in curve_raw:
        row["excludeReasons"] = ec_contract_exclusion_reasons(row)
    curve = [r for r in curve_raw if not r["excludeReasons"]]
    excluded_contracts = [r for r in curve_raw if r["excludeReasons"]]

    main_by_oi = max((x for x in curve if x["openInterest"]), key=lambda x: x["openInterest"], default=None)
    main_by_vol = max((x for x in curve if x["volume"]), key=lambda x: x["volume"], default=None)
    main_contract = (main_by_oi or main_by_vol or {}).get("contract")
    front = curve[0] if curve else None
    front_ret5 = front["ret5Pct"] if front else None

    if any(r.get("turnoverWan") is None for r in curve):
        data_quality.append("观察池部分合约缺少「成交额」字段，本次未对这些合约执行 5,000 万元成交额门槛，显示为 —。")

    for row in curve:
        row["isMain"] = row["contract"] == main_contract
        row["mainByOi"] = row["isMain"]
        row["mainByVolume"] = bool(main_by_vol and row["contract"] == main_by_vol["contract"])
        row["basisVsScfis"] = round(row["close"] - scfis_value, 2) if scfis_value is not None else None
        row["premiumVsScfisPct"] = _pct_change(row["close"], scfis_value)
        row["relStrength5dVsFront"] = round(row["ret5Pct"] - front_ret5, 2) if (row["ret5Pct"] is not None and front_ret5 is not None) else None
        row["devVsFitAnchorPct"] = _pct_change(row["close"], fit_anchor) if fit_anchor else None

    # 跨期价差：首两组相邻主力候选（如 01-03、03-04）+ 近月减最远活跃月
    spreads = []
    focus_pairs = []
    # 观察池相邻合约价差（当前即 01-03、03-04）+ 首合约对主力/远月
    for i in range(min(len(curve), 4) - 1):
        focus_pairs.append((curve[i], curve[i + 1]))
    if front and main_by_oi and front["contract"] != main_by_oi["contract"]:
        focus_pairs.insert(0, (front, main_by_oi))
    seen_pair = set()
    bars_map = {}
    for c in raw.get("contracts") or []:
        cs = str(c.get("contract") or "").upper()
        bs = [b for b in (c.get("bars") or []) if b.get("date") and b["date"] <= report_iso and to_float(b.get("close")) is not None]
        bs.sort(key=lambda b: b["date"])
        bars_map[cs] = {b["date"]: to_float(b["close"]) for b in bs}
    for left, right in focus_pairs:
        key = f"{left['contract']}-{right['contract']}"
        if key in seen_pair:
            continue
        seen_pair.add(key)
        val = round(left["close"] - right["close"], 1)
        # 5 日前的价差：取两合约共同交易日对齐
        common_days = sorted(set(bars_map.get(left["contract"], {})) & set(bars_map.get(right["contract"], {})))
        spread_5d_ago = None
        if len(common_days) >= 6:
            d5 = common_days[-6]
            spread_5d_ago = round(bars_map[left["contract"]][d5] - bars_map[right["contract"]][d5], 1)
        spreads.append({
            "pair": key,
            "left": left["contract"],
            "right": right["contract"],
            "value": val,
            "change5d": round(val - spread_5d_ago, 1) if spread_5d_ago is not None else None,
            "note": "正值=近月升水远月（Back）；价差 5 日变化为正值表示近月相对走强/远月相对走弱。",
        })

    # 市场级风险因子（规则统一放这里，分合约再加各自基差/交割/结构因子）
    # 每条：{side: "long"|"short", weight: int, text: str, falsify: str, scope: "all"|"near"|"far"}
    rules = []

    def add_rule(side, weight, text, falsify, scope="all"):
        rules.append({"side": side, "weight": weight, "text": text, "falsify": falsify, "scope": scope})

    # A. SCFIS 现货方向（文章：期货围绕 SCFIS 预期定价，拟合跟随现货）
    if scfis_wow is not None and days_since_scfis is not None and days_since_scfis <= 10:
        if scfis_wow <= -5:
            add_rule("long", 3, f"SCFIS 周环比急跌 {scfis_wow:+.1f}%（{scfis_latest['date']} 发布 {scfis_value:.2f} 点）：现货快速回落，直接压价", "下一期 SCFIS 止跌并回到正值区间")
        elif scfis_wow < 0:
            add_rule("long", 2, f"SCFIS 周环比转负 {scfis_wow:+.1f}%：结算现货出现拐点信号", "下一期 SCFIS 重新上涨")
        elif scfis_wow >= 10:
            add_rule("short", 3, f"SCFIS 周环比大涨 {scfis_wow:+.1f}%（连续 {streak_up} 周上行）：现货加速上行，期货按最新开舱价静态外推时远月易被动追高", "下一期 SCFIS 环比降至 +3% 以下或转负")
        elif scfis_wow > 0:
            add_rule("short", 1, f"SCFIS 周环比仍上涨 {scfis_wow:+.1f}%，现货尚未出现拐点", "下一期 SCFIS 环比转负")
        if off_high8 is not None and off_high8 <= -5 and scfis_wow < 0:
            add_rule("long", 1, f"SCFIS 已较 8 周高点回落 {abs(off_high8):.1f}%：尖顶后下行通道雏形", "SCFIS 再创新高或收复回落幅度一半")

    # B. SCFI 先行订舱价
    if scfi_wow is not None and not scfi_block["stale"]:
        if scfi_wow < 0 and (scfis_wow is None or scfis_wow >= 0):
            add_rule("long", 2, f"SCFI（先行订舱价）周环比 {scfi_wow:+.2f}% 回落，早于 SCFIS（{scfis_wow if scfis_wow is not None else '—'}%）转向", "周五新一期的 SCFI 环比转正")
        if scfi_wow >= 5:
            add_rule("short", 1, f"SCFI 订舱价周环比仍上涨 {scfi_wow:+.2f}%：即期订舱端支撑未破", "新一期 SCFI 环比转跌")

    # C. 春节季节性窗口（结合全样本结论写事实）
    post4_med = spring_block["summary"]["post4wMedianPct"]
    sample_cnt = spring_block["summary"]["sampleCount"]
    if 21 <= days_to_cny <= 35:
        add_rule(
            "long", 2,
            f"距春节（{next_cny.isoformat()}）{days_to_cny} 天（{weeks_to_cny} 周），进入文章「春节前约 4 周见顶」敏感窗口"
            + (f"；本地 {sample_cnt} 个春节全样本 SCFI 峰值后 4 周中位变动 {post4_med:+.1f}%" if post4_med is not None and sample_cnt else ""),
            "在窗口内后续 2–3 期 SCFI 与 SCFIS 仍同步创新高",
        )
    elif 0 <= days_to_cny < 21:
        add_rule("long", 1, f"距春节仅 {days_to_cny} 天：节前旺季尾段，近月交割逻辑主导后远月易受节后淡季预期压制", "长协/节前出货持续超预期且 SCFIS 保持上行")

    # D. 政策需求窗口（区分报关日期与海运到达；只作用于窗口截止日之后交割的合约）
    policy_block = []
    demand_rules = []
    for p in POLICY_EVENTS:
        item = dict(p)
        if p["deadlineDate"]:
            dd = date.fromisoformat(p["deadlineDate"])
            days_left = (dd - report_d).days
            item["daysToDeadline"] = days_left
            item["statusLabel"] = f"距截止 {days_left} 天" if days_left >= 0 else f"窗口已于 {abs(days_left)} 天前结束"
            if p.get("riskWindowEnd"):
                # 风险窗口结束日（如 12-31）：合约最后交易日须在该日 +14 天之后，才算承接「需求前置后的远月」
                risk_end = date.fromisoformat(p["riskWindowEnd"])
                item["_riskEndIso"] = p["riskWindowEnd"]
                if -30 <= days_left <= 30:
                    demand_rules.append((p["key"], p["riskWindowEnd"], p["title"], p["impactNote"]))
        else:
            item["daysToDeadline"] = None
            item["statusLabel"] = item["deadlineLabel"]
        policy_block.append(item)
    # 电池与新能源车两项抢运叠加时只取最接近的未到期窗口，避免重复计分

    # E. 宣涨兑现率（手录，规则严格以最新一条手录日志为源，过期则只作展示不触发）
    if manual_fresh and manual_last_entry:
        if landing_rate is not None:
            if landing_rate < 0.95:
                add_rule("long", 3, f"开舱落地不足：手录开舱 {open_price:.0f} vs 宣涨 {announced_price:.0f}（{manual_last_entry['carrier']}，{manual_last_entry['date']}），落地率 {landing_rate*100:.1f}%——宣涨打折揽货", "下一开舱价回升至宣涨价 98% 以上")
            elif landing_rate < 1.0:
                add_rule("long", 2, f"开舱价 {open_price:.0f} 略低于宣涨 {announced_price:.0f}（落地率 {landing_rate*100:.1f}%）：宣涨未完全兑现", "实际开舱价上调至宣涨价水平")
            elif landing_rate >= 1.02:
                add_rule("short", 2, f"开舱价 {open_price:.0f} 高于宣涨价 {announced_price:.0f}（{landing_rate*100:.1f}%）：船司实际开舱超预期挺价", "后续成交或下一周开舱价回落")
        if open_wow_pct is not None:
            if open_wow_pct <= -3:
                add_rule("long", 2, f"开舱价前后周变化 {open_wow_pct:+.1f}%：船司开舱下调、抢货迹象", "下周开舱价止跌回升")
            elif open_wow_pct >= 3:
                add_rule("short", 2, f"开舱价前后周变化 {open_wow_pct:+.1f}%：船司连续上调开舱报价", "下一周开舱价持平或下调")
        fc = manual_last_entry["followCarriers"]
        if fc is not None:
            if fc >= 4:
                add_rule("short", 1, f"手录跟涨船司 {int(fc)} 家：宣涨非单一船司行为，协同挺价面较宽（手录计数）", "跟涨船司退出或报价回撤")
            elif fc <= 1:
                add_rule("long", 1, f"手录跟涨船司仅 {int(fc)} 家：宣涨缺乏同业跟随（手录计数）", "新增多家船司跟涨并实际开舱执行")
        rc = manual_last_entry["remainingCapacity"]
        if rc == "宽松":
            add_rule("long", 2, "手录剩余舱位「宽松」：舱位不紧，涨价落地阻力大（手录判断）", "舱位转为紧张/满载")
        elif rc == "紧张":
            add_rule("short", 2, "手录剩余舱位「紧张」：舱位偏紧，涨价函更易兑现（手录判断）", "剩余舱位明显释放")

    # F. 有效运力：准班率 + Drewry 空班 + 苏伊士周转
    eu_arr = to_float(gcspi_raw.get("euArrival"))
    eu_arr_chg = to_float(gcspi_raw.get("euArrivalChange"))
    gcspi_fresh = False
    if gcspi_raw.get("period"):
        try:
            p0 = date.fromisoformat(gcspi_raw["period"] + "-01")
            gcspi_fresh = 0 <= (report_d - p0).days <= 75
        except ValueError:
            gcspi_fresh = False
    if eu_arr is not None and eu_arr < 20 and gcspi_fresh:
        add_rule(
            "short", 1,
            f"航交所 GCSP（{gcspi_raw.get('period') or '期数未标'} 月度）亚洲—欧洲到离港准班率仅 {eu_arr:.2f}%"
            + (f"（环比 {eu_arr_chg:+.2f} 个百分点）" if eu_arr_chg is not None else "")
            + "：船期延误占用有效运力，对运价构成供给支撑（注意月度口径）",
            "亚洲—欧洲准班率回升至 30% 以上，周转瓶颈缓解",
        )
    dc_pct = to_float(drewry_cancelled.get("pct")) if (drewry_cancelled and (report_d - date.fromisoformat(drewry_cancelled["date"])).days <= 14 and date.fromisoformat(drewry_cancelled["date"]) <= report_d) else None
    if dc_pct is not None:
        if dc_pct < 5:
            add_rule("long", 1, f"Drewry 空班占比（东西干线整体，{drewry_cancelled['date']}）仅 {dc_pct:.1f}%：航司未大规模抽班，供给收缩支撑弱（非欧线单独口径）", "干线空班占比升至 8% 以上")
        elif dc_pct >= 10:
            add_rule("short", 1, f"Drewry 空班占比（东西干线整体，{drewry_cancelled['date']}）达 {dc_pct:.1f}%：空班抽离较多（非欧线单独口径）", "空班占比回落至 6% 以下")
    if drewry_redsea:
        # 只使用不晚于报告日的评论数据
        rd_upd = drewry_redsea.get("updated")
        if rd_upd:
            try:
                rd_age = (report_d - date.fromisoformat(rd_upd)).days
            except ValueError:
                rd_age = 999
        else:
            rd_age = 999
        if 0 <= rd_age <= 35:
            sc3 = to_float(drewry_redsea.get("suezChange3wPct"))
            if sc3 is not None and sc3 >= 10:
                add_rule("long", 1, f"Drewry 苏伊士近 3 周平均通行 {drewry_redsea.get('suezAvg3w')} 艘（较前 3 周 {sc3:+.1f}%）：复航分流加速，船舶周转效率提升、绕行占用运力减少（另一面：集中到港短期可能加重欧洲港口拥堵）", "苏伊士通行回落、绕行比例重新上升")

    # G. 手录物流指标（装载率/计划运力/拥堵天数）：只作展示与极值条件
    if to_float(cap_manual.get("loadFactorPct")) is not None:
        lf = to_float(cap_manual.get("loadFactorPct"))
        if lf < 85:
            add_rule("long", 2, f"手录欧线装载率 {lf:.0f}%（低于 85%）：实装偏弱，宣涨缺乏装载验证", "装载率回升至 92% 以上（手录更新）")
        elif lf >= 95:
            add_rule("short", 2, f"手录欧线装载率 {lf:.0f}%（满载水平）：装载环节配合涨价", "装载率跌破 90%（手录更新）")

    # 逐合约风险计算
    for row in curve:
        long_ev, short_ev, long_f, short_f = [], [], [], []
        lscore = sscore = 0
        is_near_delivery = row["weeksToDelivery"] is not None and row["weeksToDelivery"] <= 9
        is_far_after_cny = row["deliveryDate"] and row["deliveryDate"] > next_cny.isoformat()
        for r in rules:
            scope = r["scope"]
            if scope == "near" and not is_near_delivery:
                continue
            if scope == "far" and is_near_delivery:
                continue
            # 远月/近月差异化：现货急涨对「深贴水的远月」压制略小，但文章规律1期货按最新价外推→保留通用权重；
            # 若合约距交割很近且已贴水 SCFIS，现货未跌时不重复给多头高基差风险
            if r["side"] == "long":
                lscore += r["weight"]
                long_ev.append(r["text"])
                long_f.append(r["falsify"])
            else:
                sscore += r["weight"]
                short_ev.append(r["text"])
                short_f.append(r["falsify"])

        # 合约专属：交割期与基差
        prem = row["premiumVsScfisPct"]
        if is_near_delivery and prem is not None and scfis_value:
            if row["pendingCount"] > 0 and row["impliedVsLatestScfisPct"] is not None:
                imp = row["impliedVsLatestScfisPct"]
                if imp > 10:
                    lscore += 2
                    long_ev.append(f"盘面隐含交割预期偏高：EC 结算价取 {row['settlementDates'][0]} 起三期 SCFIS 均值，已公布 {row['knownCount']} 期（均值 {row['knownMean']:.0f}），未公布 {row['pendingCount']} 期需均值达 {row['impliedRemainingMean']:.0f}（较最新 SCFIS {imp:+.1f}%）才能兑现当前盘面 {row['close']:.1f}")
                    long_f.append(f"后续 {row['pendingCount']} 期实际公布的 SCFIS 达到或超过 {row['impliedRemainingMean']:.0f}")
                elif imp < -10:
                    sscore += 1
                    short_ev.append(f"近交割合约已部分透支下跌预期：未公布期隐含均值 {row['impliedRemainingMean']:.0f}，较最新 SCFIS {imp:+.1f}%（追空需防交割均值托底）")
                    short_f.append("后续 SCFIS 跌速超过隐含预期")
            elif prem > 15 and row["pendingCount"] == 0:
                lscore += 1
                long_ev.append(f"临近交割仍较 SCFIS 升水 {prem:.1f}%（现金交割回归 SCFIS 均值）")
                long_f.append("到期前 SCFIS 大涨覆盖升水")
        elif not is_near_delivery and prem is not None:
            # 远月升水结构 / 深贴水：结合季节切换提示
            if is_far_after_cny and prem > 15:
                lscore += 1
                long_ev.append(f"节后/远月合约较最新 SCFIS 升水 {prem:.1f}%，盘面已计入旺季后现货继续上行（静态外推依赖）")
                long_f.append("现货进入旺季后未回落、远月跟随现货创高")
            elif prem < -20 and row["weeksToDelivery"] is not None and row["weeksToDelivery"] <= 20:
                sscore += 1
                short_ev.append(f"合约较最新 SCFIS 贴水 {abs(prem):.1f}%，盘面已深跌定价预期：继续做空的安全冗余变薄（作者强调留安全冗余）")
                short_f.append("现货与远月同步跌破当前低点（深贴水兑现）")

        # 跨期相对强弱（规律4：近月走交割横盘，远月先跟随现货见顶）
        if not row["isMain"] and row is not front and row["relStrength5dVsFront"] is not None and row["relStrength5dVsFront"] <= -3:
            lscore += 1
            long_ev.append(f"跨期结构走弱：5 日涨跌 {row['ret5Pct']:+.1f}%，弱于近月 {front['contract']}（{front['ret5Pct']:+.1f}%）{row['relStrength5dVsFront']:+.1f} 个百分点——远月先于近月走弱")
            long_f.append("远月重新跑赢近月且现货同步走强")

        # 盘面急跌与抢跑
        if row["ret1Pct"] is not None and row["ret1Pct"] <= -4:
            lscore += 2
            long_ev.append(f"单日急跌 {row['ret1Pct']:+.2f}%（{row['lastBarDate']} 收 {row['close']}）：强转折点盘面敏感，多头分歧加大")
            long_f.append("随后 2 个交易日完全收复该阴线跌幅")
            sscore += 1
            short_ev.append(f"单日大阴 {row['ret1Pct']:+.2f}% 后追空需注意波动放大与反抽（多空移仓切换期振幅大）")
            short_f.append("盘面反弹收复阴线一半以上且 SCFIS 继续上行")
        if row["ret5Pct"] is not None and row["ret5Pct"] <= -10:
            sscore += 1
            short_ev.append(f"近 5 日已下跌 {row['ret5Pct']:+.1f}%，空头逻辑部分兑现（追空需控制仓位与止损）")
            short_f.append("周线止跌且 SCFIS 未跟随转跌")

        # 拟合现货锚偏离（手录开舱有效时）
        if manual_fresh and fit_anchor and fit_anchor > 0 and not is_near_delivery:
            dev = row["devVsFitAnchorPct"]
            if dev is not None and dev > 10:
                lscore += 1
                long_ev.append(f"盘面较「开舱×{fit_factor}」拟合现货锚（{fit_anchor:.0f}）偏高 {dev:.1f}%：高于作者静态外推锚")
                long_f.append("新一期开舱价继续上调抬高拟合锚")
            elif dev is not None and dev < -10:
                sscore += 1
                short_ev.append(f"盘面较拟合现货锚（{fit_anchor:.0f}）低 {abs(dev):.1f}%：已计入现货下调预期")
                short_f.append("开舱价维持或上调使盘面估值重新贴近锚")

        # 政策需求窗口（按合约交割日落在窗口到期日之后判定）
        counted_policy = set()
        for pkey, risk_end, ptitle, _impact in demand_rules:
            if row["lastTradingDate"] and row["lastTradingDate"] > risk_end and (date.fromisoformat(row["lastTradingDate"]) - date.fromisoformat(risk_end)).days >= 14:
                # 电池与新能源车窗口若相近，避免同一合约被多条政策重复加同等权重（按规则去重 key）
                group_key = "demand-front"
                if group_key not in counted_policy:
                    counted_policy.add(group_key)
                    lscore += 1
                    long_ev.append(f"需求前置窗口风险（{ptitle}）：本合约交割日 {row['lastTradingDate']} 在抢运报关窗口截止 {risk_end} 之后 ≥2 周，抢运前置后远月更易承接淡季回落（文章推断，非确定事件）")
                    long_f.append("窗口后实际出口量/订舱量未回落，SCFIS 与 SCFI 持续上行")

        row["longRisk"] = {
            "level": _risk_level(lscore),
            "score": lscore,
            "evidence": long_ev,
            "falsify": list(dict.fromkeys(long_f)),
        }
        row["shortRisk"] = {
            "level": _risk_level(sscore),
            "score": sscore,
            "evidence": short_ev,
            "falsify": list(dict.fromkeys(short_f)),
        }

    # 五阶段链条卡
    lrate_txt = f"{landing_rate*100:.1f}%" if landing_rate is not None else "—（未录开舱/宣涨）"
    stages = [
        {
            "key": "announce",
            "label": "① 宣涨定价",
            "value": f"{announced_price:.0f}" if announced_price is not None else "—",
            "unit": "USD/FEU（手录）",
            "status": "filled" if announced_price is not None else "empty",
            "detail": f"{manual_last_entry['carrier']}，手录日 {manual_last_entry['date']}" if manual_last_entry and announced_price is not None else "未手录涨价函目标价；无免费自动源",
        },
        {
            "key": "open",
            "label": "② 开舱验证",
            "value": f"{open_price:.0f}" if open_price is not None else "—",
            "unit": f"落地率 {lrate_txt}" + (f" · 环比 {open_wow_pct:+.1f}%" if open_wow_pct is not None else ""),
            "status": ("warn" if (landing_rate is not None and manual_fresh and landing_rate < 1.0) else "filled") if open_price is not None else "empty",
            "detail": f"周变化 {open_wow_pct:+.1f}%" if open_wow_pct is not None else (f"开舱价相对拟合锚系数 {fit_factor} → 折算现货锚 {fit_anchor:.0f}" if fit_anchor else "未手录开舱价，无法计算落地率与拟合锚"),
        },
        {
            "key": "deal",
            "label": "③ 成交验证",
            "value": f"{scfi_block['value']:.0f}" if scfi_block["value"] is not None else "—",
            "unit": f"SCFI 周环比 {scfi_wow:+.2f}%" if scfi_wow is not None else "SCFI 未更新",
            "status": "filled" if (scfi_wow is not None and scfi_wow > 0 and not scfi_block["stale"]) else "warn",
            "detail": f"{scfi_block['date']} · SCFI 欧洲基本港（USD/TEU，订舱/成交端代理）" + ("（滞后，未参与判定）" if scfi_block["stale"] else ""),
        },
        {
            "key": "load",
            "label": "④ 装载验证",
            "value": f"{eu_arr:.2f}%" if eu_arr is not None else "—",
            "unit": "GCSP 到离港准班率" + (f"（{gcspi_raw.get('period')}）" if gcspi_raw.get("period") else ""),
            "status": "filled",
            "detail": (
                f"Drewry 干线空班占比 {dc_pct:.0f}%" if dc_pct is not None else "Drewry 空班摘要未取到"
            ) + f"；装载率手录 {cap_manual.get('loadFactorPct') if cap_manual.get('loadFactorPct') is not None else '—'}%（真实装载率无公开源）",
        },
        {
            "key": "index",
            "label": "⑤ 指数兑现",
            "value": f"{scfis_value:.2f}" if scfis_value is not None else "—",
            "unit": f"SCFIS 周环比 {scfis_wow:+.2f}%" if scfis_wow is not None else "SCFIS 未取到",
            "status": "filled" if (scfis_wow is not None and scfis_wow > 0) else "warn",
            "detail": f"{scfis_block['date']} · 欧洲航线结算指数（点），连续上行 {streak_up} 周",
        },
    ]
    # 链条一致性（客观描述，非买卖指令）
    link_notes = []
    if scfis_wow is not None and scfis_wow >= 10 and scfi_wow is not None and not scfi_block["stale"]:
        if scfi_wow < scfis_wow - 5:
            link_notes.append(f"第⑤环结算指数（{scfis_wow:+.1f}%）涨幅明显快于第③环订舱价（{scfi_wow:+.2f}%），领先指标增速低于结算端，斜率边际收敛观察中")
    if landing_rate is not None and manual_fresh and landing_rate < 1:
        link_notes.append(f"第①→②环未完全打通：宣涨 {announced_price:.0f}，实际开舱 {open_price:.0f}（落地率 {landing_rate*100:.1f}%）")
    elif landing_rate is not None and manual_fresh and landing_rate >= 1:
        link_notes.append(f"第①→②环兑现良好：开舱 {open_price:.0f} ≥ 宣涨 {announced_price:.0f}（落地率 {landing_rate*100:.1f}%）")
    if scfis_wow is not None and scfis_wow < 0:
        link_notes.append(f"第⑤环 SCFIS 已环比转跌（{scfis_wow:+.2f}%），进入「指数兑现回落」确认段")
    if not link_notes:
        link_notes.append("各环数据部分手录缺失；当前客观链条：SCFIS 环比 " + (f"{scfis_wow:+.1f}%" if scfis_wow is not None else "—") + "，SCFI 环比 " + (f"{scfi_wow:+.1f}%" if scfi_wow is not None else "—"))
    stage_block = {
        "stages": stages,
        "coherenceNotes": link_notes,
        "stageOverride": manual_block["stageOverride"],
        "stageOverrideLabel": f"人工指定当前阶段：{manual_block['stageOverride']}" if manual_block["stageOverride"] else None,
    }

    public_rows = public_evidence_rows(manual, report_iso)
    annotate_public_evidence(stage_block, public_rows, report_iso, to_float(cap_manual.get("loadFactorPct")))

    # 汇总风险：取各合约最大分与主力合约读数
    main_row = next((r for r in curve if r["isMain"]), curve[0] if curve else None)
    overall_l = max((r["longRisk"]["score"] for r in curve), default=0)
    overall_s = max((r["shortRisk"]["score"] for r in curve), default=0)
    risk_summary = {
        "longLevel": _risk_level(overall_l),
        "shortLevel": _risk_level(overall_s),
        "mainContract": main_row["contract"] if main_row else None,
        "mainLongLevel": main_row["longRisk"]["level"] if main_row else None,
        "mainShortLevel": main_row["shortRisk"]["level"] if main_row else None,
        "scfisWowPct": scfis_wow,
        "headline": (
            f"现货 SCFIS 周环比 {scfis_wow:+.1f}%" if scfis_wow is not None else "SCFIS 未取到"
        ) + f"；主力（持仓量口径）{main_contract or '—'} 多头风险 {main_row['longRisk']['level'] if main_row else '—'} / 空头风险 {main_row['shortRisk']['level'] if main_row else '—'}",
    }

    # 盘中实时快照：只保留交易日期 <= 报告日的（避免历史日混入未来盘中）
    live_block = None
    live_raw = raw.get("live") or {}
    live_date_iso = iso_date(live_raw.get("date"))
    if live_date_iso and live_date_iso <= report_iso and live_raw.get("rows"):
        kept_codes = {r["contract"] for r in curve}
        live_block = {**live_raw, "rows": [r for r in live_raw["rows"] if r.get("contract") in kept_codes]}

    # 与主站行情字段交叉核对（抓取 Fiona 主力接口拼接错误）
    main_check = raw.get("mainQuoteCrossCheck")
    if main_check and main_check.get("mismatch"):
        data_quality.append(
            f"主站行情列核对：fiona_main_quotes 对 {main_check.get('reportContract')} 记收盘 {main_check.get('mainSiteClose')}，"
            f"逐合约精确接口同合约收盘 {main_check.get('verifiedClose')}（源端主力接口标签与价格错位）。本板块一律用逐合约精确行情计算。"
        )

    sources = [
        {"name": "上海航运交易所 SCFIS（官网当期精确值）", "url": SSE_SCFIS_URL, "note": f"最新已纳入期 {scfis_block['date']}"},
        {"name": "上海航运交易所 SCFI（iFinD EDB S019819263 转录/手刷）", "url": SSE_SCFI_URL, "note": f"最新期 {scfi_block['date']}"},
        {"name": "上海航运交易所 GCSP 班轮准班率", "url": SSE_GCSP_URL, "note": f"期数 {gcspi_raw.get('period') or '—'}"},
        {"name": "Drewry 空班追踪器（公开摘要）", "url": DREWRY_CANCELLED_URL, "note": drewry_cancelled["date"] if drewry_cancelled else "未取到"},
        {"name": "Drewry 红海绕行追踪（公开摘要）", "url": DREWRY_REDSEA_URL, "note": f"更新 {drewry_redsea.get('updated')}" if drewry_redsea else "未取到"},
        {"name": "Fiona 期货行情（逐合约日线/快照/合约信息，公开 MCP）", "url": "https://track.finoview.com.cn/fiona/mcp/futures_market_data", "note": "逐合约时序已与 Neodata 交叉核对一致"},
        {"name": "官方政策原文（财政部 2026 第2/29号、EUR-Lex 2026/2614、欧委会 DiversifyEU）", "url": "https://szs.mof.gov.cn/zhengcefabu/202601/t20260109_3981637.htm", "note": "均已核对原文日期与税率/配额"},
        {"name": "框架参考：李腾《集运的做空机会》（2026-12-25）", "url": "https://mp.weixin.qq.com/s/65jfbeK1ea2RyU7h9qaz5g", "note": "经验规律只作假设与风险提示，不当必然规律；0.7 为作者经验系数"},
    ]

    gaps = [
        {"label": "船司开舱价 / 涨价函自动抓取", "reason": "马士基等官网开舱价无免费公开 API，由手录日志提供（未录显示 —）"},
        {"label": "欧线单独周度计划运力（TEU/周）", "reason": "Drewry 分航线计划运力表需登录订阅；公开摘要只有东西干线整体空班占比"},
        {"label": "实际装载率", "reason": "船司内部装载率无公开结构化源，用 SCFI/SCFIS 成交兑现 + 准班率代理，并支持手录"},
        {"label": "跟涨船司数量 / 剩余舱位", "reason": "无公开标准化接口，由手录日志填（未填不触发方向权重，只展示）"},
        {"label": "北欧港口实时拥堵天数", "reason": "港口 AIS 周度数据无免费公开接口，未接入"},
    ]

    uswc_block = None
    if uswc_series:
        u_last = uswc_series[-1]
        u_prev = uswc_series[-2] if len(uswc_series) >= 2 else None
        uswc_block = {
            "date": u_last["date"],
            "value": u_last["value"],
            "wowPct": u_last.get("wowPct") if u_last.get("wowPct") is not None else _pct_change(u_last["value"], u_prev["value"] if u_prev else None),
        }

    return {
        "asOf": report_iso,
        "asOfCompact": report_date,
        "scfis": scfis_block,
        "scfi": scfi_block,
        "scfisUswc": uswc_block,
        "divergence": divergence,
        "springFestival": spring_block,
        "policy": policy_block,
        "chain": stage_block,
        "capacity": {
            "gcspi": {
                "period": gcspi_raw.get("period"),
                "overallArrival": gcspi_raw.get("overallArrival"),
                "overallArrivalChange": gcspi_raw.get("overallArrivalChange"),
                "euArrival": gcspi_raw.get("euArrival"),
                "euArrivalChange": gcspi_raw.get("euArrivalChange"),
                "euCargo": gcspi_raw.get("euCargo"),
                "euCargoChange": gcspi_raw.get("euCargoChange"),
            },
            "drewryCancelled": drewry_cancelled,
            "drewryRedSea": drewry_redsea,
            "manual": {
                "plannedCapacityTeu": to_float(cap_manual.get("plannedCapacityTeu")),
                "loadFactorPct": to_float(cap_manual.get("loadFactorPct")),
                "portCongestionDays": to_float(cap_manual.get("portCongestionDays")),
                "updatedAt": cap_manual.get("updatedAt"),
            },
        },
        "curve": curve,
        "excludedContracts": excluded_contracts,
        "universeFilter": {
            "minDaysToLtd": EC_MIN_DAYS_TO_LTD,
            "minTurnoverWan": EC_MIN_TURNOVER_WAN,
            "excludedMonths": sorted(EC_NON_CORE_MONTHS),
            "label": "观察池口径：距最后交易日 ≥ 10 个自然日；报告日成交额 ≥ 5,000 万元；月份限 01/02/03/04/06/08/10/12（剔除 05/07/09/11 非传统主力月）；重点观察 01 / 03 / 04。",
        },
        "spreads": spreads,
        "live": live_block,
        "manual": manual_block,
        "publicEvidence": public_rows,
        "riskSummary": risk_summary,
        "dataQuality": data_quality,
        "gaps": gaps,
        "sources": sources,
        "note": (
            "风险提示而非买卖建议：分值只是命中规则的加权汇总（高≥5分、中2–4分、低<2分），表示该类风险证据的多寡，"
            "不是涨跌概率；每条证据附推翻条件。EC 为现金交割品种（结算价=最后3期 SCFIS 均值），无仓单、不参与席位模型。"
        ),
    }
