# -*- coding: utf-8 -*-
"""样本口径回归护栏（2026-11-20，审计 P1-4）。

背景两条：
  1. 离散度池随取数清单漂移——57（10-22~11-09）→ 58（11-10）→ 64（11-18，加入 9 只
     ETF 比值标的）。跨断点的 z≥2 计数与横截面标准差不能直接解释为分化变化。
  2. 「AI 等权 − 市值加权 SPX」同时含行业、大小盘、权重方法与选股四类差异。
     AI 篮子 19 只里 16 只属 XLK、3 只属 XLU（VST/CEG/GEV 是电力），
     故需拆出 vs_xlk（科技风格）与 vs_sector_matched（剥离行业后的选股效应）。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402


def mk(ret_pct: float, days: int = 21) -> list[tuple[str, float]]:
    """构造一条「前段持平、最后一日涨跌 ret_pct%」的序列，供 d1/d20 计算。"""
    out = [(f"2026-10-{i:02d}", 100.0) for i in range(1, days)]
    out.append(("2026-11-20", round(100.0 * (1 + ret_pct / 100), 6)))
    return out


class DispersionPoolTests(unittest.TestCase):
    def test_pool_is_versioned(self):
        self.assertTrue(us.DISPERSION_POOL_KEY.startswith("fixed-v1"))
        self.assertGreater(len(us.DISPERSION_POOL), 40)

    def test_pool_excludes_ratio_only_tickers(self):
        # IBIT/MAGS/GDX/KRE/XBI 只在 ETF 比值里出现，衡量的是比价而非横截面分化
        for sym in ("IBIT", "MAGS", "GDX", "KRE", "XBI"):
            self.assertNotIn(sym, us.DISPERSION_POOL)

    def test_pool_excludes_indices_and_liquidity_proxies(self):
        for sym in ("^GSPC", "^VIX", "DX-Y.NYB", "^TNX"):
            self.assertNotIn(sym, us.DISPERSION_POOL)

    def test_pool_keeps_watchlist_style_etfs(self):
        # SMH/SOXX/MTUM 是用户盯盘的风格标的，属观察池，应保留
        for sym in ("SMH", "SOXX", "MTUM", "RSP"):
            self.assertIn(sym, us.DISPERSION_POOL)

    def test_pool_is_deterministic(self):
        again = sorted(
            {s for s, _ in us.MAG7}
            | {s for _, m in us.AI_THEMES.values() for s, _ in m}
            | {t for _, m in us.WATCHLIST.values() for t, _ in m}
            | {s for s, _ in us.SECTORS}
        )
        self.assertEqual(again, us.DISPERSION_POOL)


class AiThreeLayerTests(unittest.TestCase):
    def setUp(self):
        ai = sorted({s for _, m in us.AI_THEMES.values() for s, _ in m})
        self.ai = ai
        series = {"^GSPC": mk(0.5), "RSP": mk(0.3), "SPY": mk(0.5)}
        for s in ai:
            series[s] = mk(2.0)
        for s in us.NON_AI_SECTORS:
            series[s] = mk(0.2)
        # XLU 同时是「非AI 8 行业」成员与「AI 电力股（VST/CEG/GEV）的行业基准」，
        # 上一步会把它写成 0.2，这里必须按行业基准的取值显式覆盖
        series["XLU"] = mk(0.5)
        series["XLK"] = mk(1.0)
        for s, _ in us.SECTORS:
            series.setdefault(s, mk(0.4))
        self.block = us.build_structure(series, adv_ratio=55.0)

    def test_power_names_are_subset_of_ai_basket(self):
        self.assertTrue(us.AI_POWER_NAMES <= set(self.ai))

    def test_industry_mix_is_count_based(self):
        mix = self.block["ai_chain"]["industry_mix"]
        self.assertAlmostEqual(mix["XLU"], 3 / 19, places=4)
        self.assertAlmostEqual(mix["XLK"], 16 / 19, places=4)

    def test_three_layers_separate_industry_from_selection(self):
        a = self.block["ai_chain"]
        self.assertAlmostEqual(a["basket_d1"], 2.00, places=2)
        self.assertAlmostEqual(a["vs_spx_d1"], 1.50, places=2)     # 市场比较
        self.assertAlmostEqual(a["vs_xlk_d1"], 1.00, places=2)     # 科技风格
        # 行业匹配 = 3/19×XLU + 16/19×XLK = 0.1579×0.5 + 0.8421×1.0 = 0.9211
        self.assertAlmostEqual(a["sector_matched_d1"], 0.92, places=2)
        self.assertAlmostEqual(a["vs_sector_matched_d1"], 1.08, places=2)  # 纯选股

    def test_d20_layer_uses_same_weighting(self):
        a = self.block["ai_chain"]
        self.assertAlmostEqual(a["basket_d20"], 2.00, places=2)
        self.assertAlmostEqual(a["vs_xlk_d20"], 1.00, places=2)
        self.assertAlmostEqual(a["sector_matched_d20"], 0.92, places=2)

    def test_dispersion_reports_pool_identity(self):
        d = self.block["dispersion"]
        self.assertEqual(d["pool_key"], us.DISPERSION_POOL_KEY)
        self.assertEqual(d["pool_expected"], len(us.DISPERSION_POOL))
        # 测试序列只提供了部分标的，缺的必须显式列出而不是静默缩小分母
        self.assertGreater(len(d["pool_missing"]), 0)
        self.assertEqual(d["universe"] + len(d["pool_missing"]), d["pool_expected"])


class BreadthCrossDayTests(unittest.TestCase):
    def test_same_universe_is_comparable(self):
        b = us.mark_breadth_cross_day({"universe_key": "sp500"}, {"universe_key": "sp500"}, "20261118")
        self.assertTrue(b["cross_day"]["comparable"])
        self.assertEqual(b["cross_day"]["note"], "")

    def test_switch_from_sp100_flags_not_comparable(self):
        # 10-30（sp100，95 只）→ 11-02（sp500，502 只）：广度跳变不能解释为市场改善
        b = us.mark_breadth_cross_day({"universe_key": "sp500"}, {"universe_key": "sp100"}, "20261030")
        self.assertFalse(b["cross_day"]["comparable"])
        self.assertIn("不可直接比较", b["cross_day"]["note"])
        self.assertEqual(b["cross_day"]["prev_universe_key"], "sp100")

    def test_missing_prev_leaves_block_untouched(self):
        b = us.mark_breadth_cross_day({"universe_key": "sp500"}, None, None)
        self.assertNotIn("cross_day", b)

    def test_missing_key_is_not_comparable(self):
        b = us.mark_breadth_cross_day({"universe_key": None}, {"universe_key": "sp500"}, "20261118")
        self.assertFalse(b["cross_day"]["comparable"])


class CreditEquityCompareTests(unittest.TestCase):
    """审计 P1-5：HY OAS 与 SPX 必须同窗口对比，且分别标注数据日。"""

    def test_pairs_same_window_and_labels_dates(self):
        hy = [("2026-11-13", 3.23), ("2026-11-16", 3.34), ("2026-11-17", 3.43), ("2026-11-18", 3.47)]
        spx = [("2026-11-13", 7400.0), ("2026-11-16", 7320.0), ("2026-11-17", 7330.0), ("2026-11-18", 7175.83)]
        r = us.compute_credit_equity_compare(hy, spx, windows=(1, 5))
        self.assertEqual(len(r["windows"]), 1)          # 5 日窗口数据不足，不输出半截
        w = r["windows"][0]
        self.assertEqual(w["n"], 1)
        self.assertAlmostEqual(w["hy_bp"], 4.0, places=1)
        self.assertAlmostEqual(w["spx_pct"], -2.10, places=2)
        self.assertTrue(w["same_dates"])
        self.assertIn("不得直接相减", r["note"])

    def test_flags_lagged_dates(self):
        # FRED 的 HY OAS 常滞后 SPX 一日：日期不同必须显式标出，不能当成同日对比
        hy = [("2026-11-17", 3.43), ("2026-11-18", 3.47)]
        spx = [("2026-11-18", 7330.0), ("2026-11-19", 7175.83)]
        w = us.compute_credit_equity_compare(hy, spx, windows=(1,))["windows"][0]
        self.assertFalse(w["same_dates"])
        self.assertEqual(w["hy_window"], ["2026-11-17", "2026-11-18"])
        self.assertEqual(w["spx_window"], ["2026-11-18", "2026-11-19"])

    def test_empty_series_yields_no_windows(self):
        r = us.compute_credit_equity_compare([], [], windows=(1, 5, 20))
        self.assertEqual(r["windows"], [])


class OilFlowSeriesTests(unittest.TestCase):
    """审计 P2-6：库存分不出「供应过剩」与「需求走弱」，需要开工率与隐含需求。"""

    def test_flow_series_configured(self):
        self.assertEqual(set(us.EIA_FLOW_SERIES),
                         {"utilization", "gasoline_supplied", "distillate_supplied"})
        for k, (code, _name, _unit) in us.EIA_FLOW_SERIES.items():
            self.assertTrue(code.endswith("w"), f"{k} 应为周度序列（文件名带 w）")
        self.assertEqual(us.EIA_FLOW_SERIES["utilization"][2], "%")

    def test_all_codes_resolvable(self):
        for k in list(us.EIA_SERIES) + list(us.EIA_FLOW_SERIES):
            self.assertIn(k, us.EIA_ALL)


class AiDisplayStocksTests(unittest.TestCase):
    """2026-12-23：恢复展示全部 19 只 AI 成员（按主题分节，lead 只标首只）。"""

    def setUp(self):
        syms = [s for _, m in us.AI_THEMES.values() for s, _ in m]
        series = {s: mk(1.0, days=61) for s in syms}
        self.rows = us.build_ai_stocks(series, 0.0)

    def test_all_members_listed_once(self):
        self.assertEqual(len(self.rows), 19)
        expected = [s for _, m in us.AI_THEMES.values() for s, _ in m]
        self.assertEqual([r["ticker"] for r in self.rows], expected)
        self.assertEqual(len({r["ticker"] for r in self.rows}), 19)

    def test_lead_marks_first_member_of_each_theme(self):
        leads = [r["ticker"] for r in self.rows if r["lead"]]
        self.assertEqual(leads, ["NVDA", "MSFT", "ANET"])
        for theme, (_, members) in us.AI_THEMES.items():
            first = next(r for r in self.rows if r["theme"] == theme)
            self.assertEqual(first["ticker"], members[0][0])
            self.assertTrue(first["lead"])
            self.assertEqual(sum(1 for r in self.rows if r["theme"] == theme and r["lead"]), 1)

    def test_rows_carry_theme_and_quote_fields(self):
        for r in self.rows:
            self.assertIn(r["theme"], us.AI_THEMES)
            for k in ("d1", "d5", "d20", "d60", "rs20", "price"):
                self.assertIn(k, r)


if __name__ == "__main__":
    unittest.main()
