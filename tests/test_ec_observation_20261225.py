# -*- coding: utf-8 -*-
"""欧线观察与 EC 风险引擎 + 主力行情标签错位守卫测试（2026-12-25）。class EcUniverseFilterTests(unittest.TestCase):
    def full_pool_raw(self):
        raw = base_raw()
        raw["contracts"].extend([
            make_contract("EC2705", 2248.5, "2027-05-31", turnover=404.05),
            make_contract("EC2706", 2619.5, "2027-06-28", turnover=4105.76),
            make_contract("EC2709", 2087.5, "2027-09-27", turnover=521.13),
        ])
        raw["contracts"][0]["bars"][-1]["turnover"] = 315.14  # EC2612
        raw["live"]["rows"] = [
            {"contract": "EC2703", "price": 2384.0, "changePct": -7.29},
            {"contract": "EC2612", "price": 2860.0, "changePct": -0.2},
        ]
        return raw

    def test_only_01_03_04_kept_with_reasons(self):
        out = build_ec_observation(self.full_pool_raw(), "20261224")
        self.assertEqual([c["contract"] for c in out["curve"]], ["EC2701", "EC2703", "EC2704"])
        excl = {c["contract"]: c for c in out["excludedContracts"]}
        self.assertEqual(set(excl), {"EC2612", "EC2705", "EC2706", "EC2709"})
        # EC2612：同时触发临交割与成交额两条
        self.assertTrue(any("距最后交易日仅 4 天" in r for r in excl["EC2612"]["excludeReasons"]))
        self.assertTrue(any("成交额" in r for r in excl["EC2612"]["excludeReasons"]))
        # EC2705 / EC2709：非传统主力月 + 成交额不足
        self.assertTrue(any("非传统主力" in r for r in excl["EC2705"]["excludeReasons"]))
        self.assertTrue(any("非传统主力" in r for r in excl["EC2709"]["excludeReasons"]))
        # EC2706：偶数月不在非传统月名单里，但因成交额 4105.76 万 < 5000 万被剔除
        self.assertFalse(any("非传统主力" in r for r in excl["EC2706"]["excludeReasons"]))
        self.assertTrue(any("4,106 万元" in r for r in excl["EC2706"]["excludeReasons"]))
        # 价差只含观察池合约对（01-03、03-04）
        pairs = [sp["pair"] for sp in out["spreads"]]
        self.assertIn("EC2701-EC2703", pairs)
        self.assertIn("EC2703-EC2704", pairs)
        self.assertTrue(all("2612" not in p and "2705" not in p and "2706" not in p for p in pairs))
        # 被剔除合约不进入风险汇总主力判定与成交额字段
        self.assertEqual(out["riskSummary"]["mainContract"], "EC2703")
        c1 = next(c for c in out["curve"] if c["contract"] == "EC2701")
        self.assertEqual(c1["turnoverYi"], 2.0)
        self.assertEqual(c1["turnoverWan"], 20000.0)
        # 盘中 chips 也只留观察池（若 live 未因日期被整体丢弃）
        if out["live"]:
            self.assertEqual([r["contract"] for r in out["live"]["rows"]], ["EC2703"])

    def test_boundaries_exact_10_days_and_5000_wan_kept(self):
        raw = base_raw()
        # EC2612 最后交易日 2027-01-03：距 2026-12-24 恰 10 个自然日；成交额恰 5,000 万 → 保留
        raw["contracts"][0]["lastTradingDate"] = "2027-01-03"
        for b in raw["contracts"][0]["bars"]:
            b["turnover"] = 5000.0
        out = build_ec_observation(raw, "20261224")
        self.assertIn("EC2612", [c["contract"] for c in out["curve"]])

    def test_missing_turnover_not_excluded_and_noted(self):
        raw = base_raw()
        for b in raw["contracts"][1]["bars"]:  # EC2701
            b["turnover"] = None
        out = build_ec_observation(raw, "20261224")
        self.assertIn("EC2701", [c["contract"] for c in out["curve"]])
        self.assertTrue(any("缺少「成交额」字段" in q for q in out["dataQuality"]))

    def test_turnover_recovers_to_5000_wan_06_can_reenter(self):
        raw = self.full_pool_raw()
        for b in raw["contracts"][-2]["bars"]:  # EC2706
            b["turnover"] = 18000.0  # 1.8 亿成交额放大后重新入池
        out = build_ec_observation(raw, "20261224")
        self.assertIn("EC2706", [c["contract"] for c in out["curve"]])




全部用合成数据，不访问网络、不依赖本机 data/ 文件，可在 CI 独立运行。
"""
import pathlib
import sys
import unittest
from datetime import date, timedelta


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from ec_observation import (  # noqa: E402
    build_ec_observation,
    build_spring_samples,
    parse_drewry_cancelled,
    parse_drewry_redsea,
    parse_sse_gcspi,
    parse_sse_scfis,
    settlement_window_dates,
)
from fetch_ec_observation import parse_ifind_file  # noqa: E402
from fetch_fiona_market_quotes import fix_mismatched_series_rows  # noqa: E402


def make_scfis_series(n=12, last_value=2900.68, last_wow_pct=10.0, start="2026-09-21", wow_step=1.0):
    """构造 n 周 SCFIS 序列：最后一期 wowPct=last_wow_pct，其余每周递增 wow_step%。"""
    d = date.fromisoformat(start)
    series = []
    price = 2000.0
    for i in range(n):
        if i == 0:
            val = price
        elif i == n - 1:
            val = last_value
        else:
            price = price * (1 + wow_step / 100)
            val = round(price, 2)
        series.append({"date": d.isoformat(), "value": val, "wowPct": last_wow_pct if i == n - 1 else wow_step})
        d += timedelta(days=7)
    # 若最后一期必须对齐到特定周一（2026-12-21 等），调用方传 start 对齐
    return series


def make_scfi_series(n=60, last_value=3049.0, last_wow_pct=2.7):
    d = date.fromisoformat("2025-09-26")
    series = []
    price = 1500.0
    for i in range(n):
        if i == n - 2:
            val = last_value / (1 + last_wow_pct / 100)
        elif i == n - 1:
            val = last_value
        else:
            price *= 1.01
            val = round(price, 2)
        series.append({"date": d.isoformat(), "value": round(val, 2)})
        d += timedelta(days=7)
    return series


def make_contract(code, close, ltd, prev_close=None, ret_series=None, turnover=20000.0):
    bars = []
    d = date.fromisoformat("2026-11-01")
    closes = ret_series or [close]
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        bars.append({"date": d.isoformat(), "close": c, "prevSettle": (prev_close or c), "volume": 10000, "turnover": turnover, "openInterest": 20000})
        d += timedelta(days=1)
    # 保证最后一根落在 report_date 2026-12-24
    if bars:
        bars[-1]["date"] = "2026-12-24"
    return {"contract": code, "lastTradingDate": ltd, "deliveryDate": ltd, "bars": bars}


def base_raw():
    return {
        "scfisSeries": [
            {"date": "2026-12-14", "value": 2497.00},
            {"date": "2026-12-21", "value": 2900.68, "wowPct": 16.2},
        ],
        "scfiSeries": [
            {"date": "2026-12-11", "value": 2969.0},
            {"date": "2026-12-18", "value": 3049.0},
        ],
        "gcspi": {"period": "2026-11", "euArrival": 15.85, "euArrivalChange": -3.46, "euCargo": 22.10, "euCargoChange": -9.47},
        "drewryCancelled": {"date": "2026-12-18", "pct": 7.0, "windowLabel": "wk52 ~ wk3", "text": "t", "url": "https://example.test/c"},
        "drewryRedSea": {"updated": "2026-12-08", "suezAvg3w": 62.0, "suezChange3wPct": 15.0, "capeTransits3w": 110, "capeChange3wPct": -20.0, "text": "x", "url": "https://example.test/r"},
        "contracts": [
            make_contract("EC2612", 2864.5, "2026-12-28", ret_series=[2800, 2810, 2820, 2850, 2862, 2864.5]),
            make_contract("EC2701", 3769.5, "2027-01-25", ret_series=[3700, 3720, 3780, 3790, 3850, 3769.5]),
            make_contract("EC2703", 2422.5, "2027-03-29", ret_series=[2300, 2320, 2450, 2560, 2580, 2422.5]),
            make_contract("EC2704", 2060.5, "2027-04-26", ret_series=[2000, 2010, 2100, 2150, 2160, 2060.5]),
        ],
        "live": {"date": "2026-12-25", "quoteTime": "2026-12-25T14:00", "rows": [{"contract": "EC2703", "price": 2384.0, "changePct": -7.29}]},
        "fetchNotes": [],
    }


# ---------------------------------------------------------------- 解析器测试


class ParserTests(unittest.TestCase):
    def test_parse_sse_scfis(self):
        html = """
        <table><tr><th>航线</th><th>单位</th><th>本期2026-12-21</th><th>与上期比涨跌(%)</th></tr>
        <tr><td>欧洲航线（基本港）Europe (Base port)</td><td>点</td><td>2,900.68</td><td>16.2</td></tr>
        <tr><td>美西航线（基本港）USWC (Base port)</td><td>点</td><td>3841.11</td><td>8.0</td></tr></table>
        """
        r = parse_sse_scfis(html)
        self.assertEqual(r["date"], "2026-12-21")
        self.assertEqual(r["eu"]["value"], 2900.68)
        self.assertEqual(r["eu"]["wowPct"], 16.2)
        self.assertEqual(r["uswc"]["value"], 3841.11)

    def test_parse_sse_scfis_fails_loud_when_no_date(self):
        with self.assertRaises(ValueError):
            parse_sse_scfis("<table><tr><td>欧洲航线</td><td>点</td><td>2900</td><td>10</td></tr></table>")

    def test_parse_gcspi(self):
        html = """
        <div class="title2">2026-11全球主干航线综合准班率指数</div>
        <table><tr><td>综合准班率指数(%)</td><td>27.27</td><td>-1.91</td></tr></table>
        <div class="title2">2026-11全球主干航线到离港/收发货准班率指数</div>
        <table><tr><td>亚洲-欧洲</td><td>15.85</td><td>-3.46</td><td>22.10</td><td>-9.47</td></tr></table>
        """
        r = parse_sse_gcspi(html)
        self.assertEqual(r["period"], "2026-11")
        self.assertEqual(r["euArrival"], 15.85)
        self.assertEqual(r["euArrivalChange"], -3.46)
        self.assertEqual(r["euCargo"], 22.10)

    def test_parse_drewry_real_snippets(self):
        c_html = "<p>18 Dec 2026: 7% of planned sailings across major East–West trades are expected to be cancelled between wk 52 (21–27 Dec) and wk 3 (18–24 Jan)</p>"
        c = parse_drewry_cancelled(c_html)
        self.assertEqual(c["pct"], 7.0)
        self.assertEqual(c["date"], "2026-12-18")
        self.assertIn("wk 52", c["windowLabel"])
        # 不匹配时返回 None，不编造
        self.assertIsNone(parse_drewry_cancelled("<p>暂无数据</p>"))

        r_html = """
        <p>Red Sea Diversion Tracker - 08 Dec</p>
        <p>Transit traffic via Suez highest for a year</p>
        <p>During the week ended 6 Dec, a one-year record total of 68 containerships transited the Suez Canal (in either direction), up 162% when compared with the number in the same week of 2025, as the momentum of carriers going back to the Suez route continues.</p>
        <p>The average number of transits via Suez was 62 in the latest 3 weeks, up 15% over the previous 3 weeks, showing the continued trend of switching routes. By contrast, the number of transits around the Cape of Good Hope in the latest 3 weeks decreased to 110, down 20% from the previous 3-week period.</p>
        <p>Weekly insight and recommendations for shippers</p>
        """
        r = parse_drewry_redsea(r_html)
        self.assertEqual(r["updated"], "2026-12-08")
        self.assertEqual(r["weekEnded"], "2026-12-06")
        self.assertEqual(r["suezWeekly"], 68.0)
        self.assertEqual(r["suezAvg3w"], 62.0)
        self.assertEqual(r["suezChange3wPct"], 15.0)
        self.assertEqual(r["capeTransits3w"], 110.0)
        self.assertEqual(r["capeChange3wPct"], -20.0)

    def test_parse_ifind_file_formats(self):
        p_md = ROOT / "tmp" / "_test_ifind_md.txt"
        p_md.parent.mkdir(parents=True, exist_ok=True)
        try:
            p_md.write_text("|2026-12-18|3049|\n|2026-12-11|2969|\n", encoding="utf-8")
            self.assertEqual(len(parse_ifind_file(p_md)), 2)
            p_md.write_text("2026-12-18,3049\n2026-12-11,2969\n", encoding="utf-8")
            parsed_csv = parse_ifind_file(p_md)
            self.assertEqual(parsed_csv[0]["value"], 3049)
            self.assertEqual(parsed_csv[1]["value"], 2969)
        finally:
            p_md.unlink(missing_ok=True)


# ---------------------------------------------------------------- 规则与窗口测试


class RuleTests(unittest.TestCase):
    def test_settlement_window_matches_official_ec2404_example(self):
        self.assertEqual(settlement_window_dates("2024-04-29"), ["2024-04-15", "2024-04-22", "2024-04-29"])
        self.assertEqual(settlement_window_dates("2026-12-28"), ["2026-12-14", "2026-12-21", "2026-12-28"])
        self.assertEqual(settlement_window_dates("2027-03-29"), ["2027-03-15", "2027-03-22", "2027-03-29"])

    def test_implied_remaining_settlement(self):
        out = build_ec_observation(base_raw(), "20261224")
        self.assertNotIn("EC2612", [c["contract"] for c in out["curve"]])  # 12-28 交割，剩 4 天 <10 天，已剔除
        c2612 = next(c for c in out["excludedContracts"] if c["contract"] == "EC2612")
        self.assertEqual(c2612["knownCount"], 2)
        self.assertEqual(c2612["pendingCount"], 1)
        self.assertAlmostEqual(c2612["impliedRemainingMean"], round(3 * 2864.5 - 2497.00 - 2900.68, 1), places=1)
        self.assertAlmostEqual(c2612["impliedRemainingMean"], 3195.8, places=1)
        self.assertEqual(out["live"], None)  # 12-25 盘中快照不得混入 12-24 快照

    def test_point_in_time_no_future_data(self):
        raw = base_raw()
        raw["scfisSeries"].append({"date": "2026-12-28", "value": 3100.0})  # 未来期
        raw["contracts"][0]["bars"].append({"date": "2026-12-25", "close": 9999.0, "volume": 5, "openInterest": 5})
        out = build_ec_observation(raw, "20261224")
        self.assertEqual(out["scfis"]["date"], "2026-12-21")
        c2612 = next(c for c in out["excludedContracts"] if c["contract"] == "EC2612")
        self.assertEqual(c2612["close"], 2864.5)

    def test_two_way_risks_and_falsify(self):
        # 现货大涨 → 空头风险上升（逆势摸顶风险）；同时手动录入开舱打折 → 多头风险证据也上升
        out = build_ec_observation(base_raw(), "20261224")
        c3 = next(c for c in out["curve"] if c["contract"] == "EC2703")
        self.assertIn(c3["shortRisk"]["level"], ("中", "高"))
        self.assertTrue(any("SCFIS 周环比大涨" in t for t in c3["shortRisk"]["evidence"]))
        self.assertTrue(c3["shortRisk"]["falsify"])

        manual = {
            "fitFactor": 0.7,
            "entries": [
                {"date": "2026-12-24", "carrier": "MSK", "openPrice": 4800, "announcedPrice": 6000, "followCarriers": 1, "remainingCapacity": "宽松"},
            ],
        }
        out2 = build_ec_observation(base_raw(), "20261224", manual)
        c3b = next(c for c in out2["curve"] if c["contract"] == "EC2703")
        self.assertGreater(c3b["longRisk"]["score"], c3["longRisk"]["score"])
        self.assertTrue(any("落地率 80.0%" in t for t in c3b["longRisk"]["evidence"]))
        self.assertAlmostEqual(out2["manual"]["fitAnchor"], 3360.0, places=1)

    def test_stale_manual_entry_not_triggering(self):
        manual = {"entries": [{"date": "2026-11-01", "openPrice": 3000, "announcedPrice": 6000}]}
        out = build_ec_observation(base_raw(), "20261224", manual)
        self.assertFalse(out["manual"]["isFresh"])
        self.assertFalse(any("落地率" in t for c in out["curve"] for t in c["longRisk"]["evidence"]))

    def test_policy_window_applies_to_post_window_contracts_only(self):
        # 报告日取 12-18（距 12-28 最后交易日 10 天，仍在观察池内；且 12-28 早于 12-31 窗口截止）
        raw = base_raw()
        raw["contracts"][0]["bars"][-1]["date"] = "2026-12-18"
        out = build_ec_observation(raw, "20261218")
        self.assertIn("EC2612", [c["contract"] for c in out["curve"]])
        c2612 = next(c for c in out["curve"] if c["contract"] == "EC2612")
        c4 = next(c for c in out["curve"] if c["contract"] == "EC2704")   # 4-26 交割，晚于窗口
        self.assertFalse(any("需求前置窗口风险" in t for t in c2612["longRisk"]["evidence"]))
        self.assertTrue(any("需求前置窗口风险" in t for t in c4["longRisk"]["evidence"]))

    def test_spring_samples_all_three_years_no_cherry_pick(self):
        # 2025 春节样本刻意做成「春节前下跌、春节后才见最高点」，验证不被规则剔除
        series = []
        for y, start_d in [(2024, "2023-12-29"), (2025, "2024-12-13"), (2026, "2026-01-02")]:
            cny = {"2024": date(2024, 2, 10), "2025": date(2025, 1, 29), "2026": date(2026, 2, 17)}[str(y)]
            d = date.fromisoformat(start_d)
            # 生成 20 个周点
            pts = []
            for i in range(20):
                val = 2000.0 + (i * 150 if i < 5 else (20 - i) * 40)
                pts.append((d + timedelta(days=7 * i), val))
            if y == 2025:
                # 把最高点挪到春节当周（节后第 0 周）
                idx_peak = next(i for i, (dd, _) in enumerate(pts) if (dd - cny).days >= 0)
                old_peak = max(p[1] for p in pts)
                pts[idx_peak] = (pts[idx_peak][0], old_peak + 500)
            for dd, val in pts:
                series.append({"date": dd.isoformat(), "value": val})
        res = build_spring_samples(series)
        self.assertEqual(res["summary"]["sampleCount"], 3)
        s25 = next(s for s in res["samples"] if s["year"] == 2025)
        self.assertGreaterEqual(s25["peakWeeksVsCny"], 0)  # 非节前峰值也如实保留
        self.assertIsNotNone(res["summary"]["post4wMinPct"])
        self.assertLessEqual(res["summary"]["post4wMinPct"], res["summary"]["post4wMaxPct"])


# ---------------------------------------------------------------- Fiona 主力标签错位守卫测试


class FionaLabelGuardTests(unittest.TestCase):
    def test_fixes_mismatched_close_and_presettle_and_keeps_other_contract_days(self):
        series = {"EC": [("20261222", 3700.0), ("20261223", 3870.0), ("20261224", 2422.5)], "CU": [("20261224", 80000.0)]}
        day_rows = {
            ("EC", "20261222"): {"dominant_id": "EC2701", "close": 3700.0},
            ("EC", "20261223"): {"dominant_id": "EC2701", "close": 3800.0},  # 换月序列里残留的错位点
            ("EC", "20261224"): {"dominant_id": "EC2701", "close": 2422.5, "prev_settlement": 2538.5, "volume": 11979},
            ("CU", "20261224"): {"dominant_id": "CU2701", "close": 80000.0},
        }

        def fake_fetch(symbol, contract):
            self.assertEqual(symbol, "EC")  # 只有不一致/或全部候选？CU 也会被拉，见下
            return {
                "20261222": {"open": 3690.0, "high": 3710.0, "low": 3680.0, "close": 3695.0, "prev_settlement": 3688.0, "volume": 10001},
                "20261223": {"open": 3800.0, "high": 3880.0, "low": 3780.0, "close": 3870.0, "prev_settlement": 3754.0, "volume": 14445},
                "20261224": {"open": 3850.5, "high": 3868.5, "low": 3764.5, "close": 3769.5, "prev_settlement": 3832.5, "volume": 11979},
            }

        def fake_all(symbol, contract):
            if symbol != "EC":
                return {"20261224": {"close": 80000.0}}
            return fake_fetch(symbol, contract)

        fixes = fix_mismatched_series_rows(["EC", "CU"], series, day_rows, "20261224", fetch_contract_fn=fake_all)
        self.assertEqual(len(fixes), 1)
        self.assertEqual(fixes[0]["symbol"], "EC")
        r = day_rows[("EC", "20261224")]
        self.assertEqual(r["close"], 3769.5)
        self.assertEqual(r["prev_settlement"], 3832.5)  # 前结算价同步，避免算出 +48% 假涨幅
        self.assertAlmostEqual((r["close"] - r["prev_settlement"]) / r["prev_settlement"] * 100, -1.64, places=2)
        # 序列里同为 EC2701 主导日的错位点一起修正
        self.assertEqual(dict(series["EC"])["20261223"], 3870.0)
        self.assertEqual(dict(series["EC"])["20261222"], 3695.0)
        # 未错位的 CU 原封不动
        self.assertEqual(day_rows[("CU", "20261224")]["close"], 80000.0)
        self.assertEqual(series["CU"], [("20261224", 80000.0)])

    def test_no_mismatch_leaves_unchanged(self):
        series = {"EC": [("20261224", 3769.5)]}
        day_rows = {("EC", "20261224"): {"dominant_id": "EC2701", "close": 3769.5}}
        fixes = fix_mismatched_series_rows(["EC"], series, day_rows, "20261224", fetch_contract_fn=lambda s, c: {"20261224": {"close": 3769.5}})
        self.assertEqual(fixes, [])
        self.assertEqual(series["EC"], [("20261224", 3769.5)])


if __name__ == "__main__":
    unittest.main()
