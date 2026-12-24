# -*- coding: utf-8 -*-
"""pullback 模块纯函数与离线组装回归测试（2026-12-24）。

不使用 patch.dict(os.environ)（宿主 CODEBUDDY_MCP_CONFIG 过大，撞 Windows 环境块上限）；
网络全部通过注入桩函数，测试离线确定性执行。
"""
import pathlib
import sys
import unittest
from datetime import date, timedelta

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_us_pullback_desk as pb  # noqa: E402


def biz_dates(start: str, n: int) -> list[str]:
    d = date.fromisoformat(start)
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


class IndicatorMathTests(unittest.TestCase):
    def test_ema_seed_and_recursion(self):
        out = pb.ema_series([1, 2, 3, 4, 5], 3)
        self.assertIsNone(out[0])
        self.assertIsNone(out[1])
        self.assertAlmostEqual(out[2], 2.0)
        self.assertAlmostEqual(out[3], 3.0)
        self.assertAlmostEqual(out[4], 4.0)

    def test_ema_constant_series(self):
        out = pb.ema_series([100.0] * 500, 200)
        self.assertTrue(all(x is None for x in out[:199]))
        self.assertTrue(all(abs(x - 100.0) < 1e-9 for x in out[199:] if x is not None))

    def test_rsi_wilder_directions(self):
        up = pb.rsi_wilder([float(i) for i in range(40)], 14)
        self.assertTrue(all(x is None for x in up[:14]))
        self.assertAlmostEqual(up[14], 100.0)
        self.assertAlmostEqual(up[-1], 100.0)
        down = pb.rsi_wilder([float(40 - i) for i in range(40)], 14)
        self.assertAlmostEqual(down[14], 0.0)
        self.assertAlmostEqual(down[-1], 0.0)
        flat = pb.rsi_wilder([50.0] * 30, 14)
        self.assertAlmostEqual(flat[-1], 50.0)

    def test_rsi_cross_only_on_cross_event(self):
        row = {"rsi": 31.0, "rsi_prev": 28.0}
        val, st = pb.eval_item({"id": "rsi_cross", "level": 30}, row)
        self.assertEqual(st, "met")
        self.assertEqual(val, 31.0)
        # 已在 30 上方继续上涨 ≠ 上穿事件
        _, st2 = pb.eval_item({"id": "rsi_cross", "level": 30}, {"rsi": 32.0, "rsi_prev": 31.0})
        self.assertEqual(st2, "unmet")
        # 从下方未穿越
        _, st3 = pb.eval_item({"id": "rsi_cross", "level": 30}, {"rsi": 29.0, "rsi_prev": 27.0})
        self.assertEqual(st3, "unmet")
        _, st4 = pb.eval_item({"id": "rsi_cross", "level": 30}, {"rsi": 31.0, "rsi_prev": None})
        self.assertEqual(st4, "no_data")

    def test_weekly_ema_no_lookahead_and_causal_rows(self):
        ds = biz_dates("2022-01-03", 1600)
        daily = [(d, 100.0 + (i % 37) * 1.5) for i, d in enumerate(ds)]
        full_w = pb.weekly_ema_aligned(daily, 200)
        for k in (700, 1050, 1300):
            part_w = pb.weekly_ema_aligned(daily[:k], 200)
            self.assertAlmostEqual(part_w[-1], full_w[k - 1], places=8,
                                   msg=f"prefix {k} 周 EMA 应只依赖 <= 当日收盘")
        vol = [(d, 15.0 + (i % 23) * 0.5) for i, d in enumerate(ds)]
        rows_full, _ = pb.build_asset_daily(daily, vol, vol, vol)
        for k in (800, 1200):
            rows_part, _ = pb.build_asset_daily(daily[:k], vol[:k], vol[:k], vol[:k])
            for key in ("dd52", "ddsample", "rsi", "ema_d", "ema_w", "vol_rank"):
                a, b = rows_part[-1][key], rows_full[k - 1][key]
                if a is None or b is None:
                    self.assertIs(a, b)
                else:
                    self.assertAlmostEqual(a, b, places=6)

    def test_drawdown_and_vol_rank_and_tiers(self):
        self.assertAlmostEqual(pb.drawdown_pct(90.0, 100.0), 10.0)
        self.assertIsNone(pb.drawdown_pct(90.0, 0))
        vals = list(range(1, 1301))
        r = pb.rolling_vol_rank(vals, 1260, 1260)
        self.assertAlmostEqual(r, 100.0 * 1260 / 1260)
        self.assertIsNone(pb.rolling_vol_rank(vals, 1000, 1260))
        self.assertEqual(pb.tier_info(15.68, pb.VIX_TIERS)[0], 1)
        self.assertEqual(pb.tier_info(20.0, pb.VIX_TIERS)[0], 2)
        self.assertEqual(pb.tier_info(30.0, pb.VIX_TIERS)[0], 4)
        self.assertEqual(pb.tier_info(25.0, pb.VXN_TIERS)[0], 2)

    def test_pe_band_uses_percent_scale(self):
        self.assertEqual(pb.pe_band(22.52), "较低")
        self.assertEqual(pb.pe_band(37.44), "适中")
        self.assertEqual(pb.pe_band(5.0), "极低")
        self.assertEqual(pb.pe_band(80.0), "较高")
        self.assertEqual(pb.pe_band(95.0), "极高")
        self.assertEqual(pb.pe_band(10.0), "较低")
        self.assertIsNone(pb.pe_band(None))


class WatchAndSignalStateTests(unittest.TestCase):
    def test_watch_rule_double_condition_and_missing(self):
        self.assertEqual(pb.eval_watch_rule(90.0, 10.0, 90, 10)["status"], "met")
        self.assertEqual(pb.eval_watch_rule(90.0, 9.99, 90, 10)["status"], "unmet")
        self.assertEqual(pb.eval_watch_rule(None, 15.0, 90, 10)["status"], "no_data")
        self.assertEqual(pb.eval_watch_rule(98.0, None, 97, 20)["status"], "no_data")
        # 同一组读数对恐慌达标、对深度恐慌未达标
        self.assertEqual(pb.eval_watch_rule(95.0, 15.0, 90, 10)["status"], "met")
        self.assertEqual(pb.eval_watch_rule(95.0, 15.0, 97, 20)["status"], "unmet")

    def test_combine_states_missing_pauses_signal(self):
        self.assertEqual(pb.combine_states(["met", "no_data", "unmet"], "all", 2), "no_data")
        self.assertEqual(pb.combine_states(["met", "unmet"], "all", 2), "unmet")
        self.assertEqual(pb.combine_states(["met", "met"], "all", 2), "met")
        self.assertEqual(pb.combine_states(["met", "met", "unmet"], "any", 2), "met")
        self.assertEqual(pb.combine_states(["met", "unmet", "unmet"], "any", 2), "unmet")

    def test_dedup_and_missing_day_does_not_break_run(self):
        states = ["met", "met", "no_data", "met", "unmet", "met"]
        self.assertEqual(pb.dedup_trigger_indices(states), [0, 5])

    def test_backtest_exact_math_and_maturity_and_maxdd(self):
        ds = [f"2026-01-{i:02d}" for i in range(1, 16)]
        prices = [100.0, 100.0, 110.0, 105.0, 95.0] + [100.0] * 10
        states = ["met", "met", "unmet"] + ["no_data"] * 12
        # 触发只在第 0 天（第 0、1 天连续合并为一次）
        res = pb.backtest_events(ds, prices, states, horizons=(2,), max_dd_horizon=3)
        self.assertEqual(res["n_triggers"], 1)
        h = res["horizons"]["2"]
        # 第 0 天入场 100，2 日后价格 110 -> +10%
        self.assertEqual(h["n"], 1)
        self.assertEqual(h["win_pct"], 100.0)
        self.assertEqual(h["avg_pct"], 10.0)
        # 最大续跌窗口（3 日）满期：第 1..3 日最低 105 -> 跌幅 0%
        self.assertEqual(res["max_dd_1y"]["n"], 1)
        self.assertAlmostEqual(res["max_dd_1y"]["avg_pct"], 0.0)

        # 末端触发：2 日窗口未满 -> pending，不进 n，n + pending + invalid == n_triggers
        states2 = ["no_data"] * 14 + ["met"]
        res2 = pb.backtest_events(ds, prices, states2, horizons=(2, 10), max_dd_horizon=3)
        self.assertEqual(res2["n_triggers"], 1)
        self.assertEqual(res2["horizons"]["2"]["n"], 0)
        self.assertEqual(res2["horizons"]["2"]["pending_n"], 1)
        self.assertIsNone(res2["horizons"]["2"]["win_pct"])
        self.assertEqual(res2["horizons"]["10"]["pending_n"], 1)
        self.assertEqual(res2["max_dd_1y"]["n"], 0)
        self.assertEqual(res2["max_dd_1y"]["pending_n"], 1)

    def test_backtest_negative_return_loss(self):
        ds = [f"2026-01-{i:02d}" for i in range(1, 10)]
        prices = [100.0, 100.0, 90.0] + [100.0] * 6
        states = ["met"] + ["no_data"] * 8
        res = pb.backtest_events(ds, prices, states, horizons=(2,), max_dd_horizon=2)
        h = res["horizons"]["2"]
        self.assertEqual(h["n"], 1)
        self.assertEqual(h["win_pct"], 0.0)
        self.assertAlmostEqual(h["avg_pct"], -10.0)
        # 第 1..2 日最低 90 -> 最大续跌 10%（正数幅度）
        self.assertAlmostEqual(res["max_dd_1y"]["avg_pct"], 10.0)


class CboeParsingAndSafetyTests(unittest.TestCase):
    RSC_HTML = (
        '<script>self.__next_f.push([1,"{\\"optionsData\\":{\\"ratios\\":['
        '{\\"name\\":\\"TOTAL PUT/CALL RATIO\\",\\"value\\":\\"0.72\\"},'
        '{\\"name\\":\\"INDEX PUT/CALL RATIO\\",\\"value\\":\\"0.74\\"},'
        '{\\"name\\":\\"EQUITY PUT/CALL RATIO\\",\\"value\\":\\"0.53\\"}]},'
        '\\"selectedDate\\":\\"2026-12-23\\"}"])</script>'
        "<table><tr><td>TOTAL PUT/CALL RATIO</td><td>0.71</td></tr></table>"
    )

    def test_parse_cboe_html_prefers_table_and_reads_selected_date(self):
        pc = pb.parse_cboe_pc_html(self.RSC_HTML)
        # 表格优先解析到 0.71，日期取自 selectedDate
        self.assertEqual(pc["date"], "2026-12-23")
        self.assertIn(pc["total"], (0.71, 0.72))
        self.assertEqual(pc["index"], 0.74)
        self.assertEqual(pc["equity"], 0.53)

    def test_fetch_by_date_rejects_mismatched_selected_date(self):
        def fake_get(url, **kw):
            return self.RSC_HTML.encode("utf-8")

        # 请求 12-22，但页面 selectedDate=12-23 -> 必须返回 None，不得把 12-23 写进 12-22
        self.assertIsNone(pb.fetch_cboe_pc_by_date(fake_get, "2026-12-22"))
        ok = pb.fetch_cboe_pc_by_date(fake_get, "2026-12-23")
        self.assertIsNotNone(ok)
        self.assertEqual(ok["date"], "2026-12-23")

    def test_put_call_zone(self):
        self.assertEqual(pb.put_call_zone(None), "数据未齐")
        self.assertEqual(pb.put_call_zone(0.79), "极低区")
        self.assertEqual(pb.put_call_zone(0.80), "极低区")
        self.assertEqual(pb.put_call_zone(0.90), "常规区间")
        self.assertEqual(pb.put_call_zone(0.95), "极高区")


class OfflineIntegrationTests(unittest.TestCase):
    def test_danjuan_filters_future_ts_and_computes_erp(self):
        def fake_get(url, **kw):
            if "index_eva/dj" in url:
                return (
                    '{"data":{"items":['
                    '{"index_code":"SP500","pe":22.383,"pe_percentile":0.2252,"pb":5.13,"pb_percentile":0.84,'
                    '"roe":0.23,"yeild":0.011,"ts":1797955200000},'
                    '{"index_code":"SP500","pe":99.0,"pe_percentile":0.99,"pb":9.0,"pb_percentile":0.99,'
                    '"roe":0.1,"yeild":0.01,"ts":1798041600000},'
                    '{"index_code":"NDX","pe":28.45,"pe_percentile":0.3744,"pb":8.3,"pb_percentile":0.61,'
                    '"roe":0.29,"yeild":0.005,"ts":1797955200000}]}}'
                ).encode("utf-8")
            return (b'{"data":{"index_eva_pe_growths":[{"pe":22.5,"ts":1797955200000}],"horizontal_lines":['
                    b'{"line_name":"p30","line_value":23.17}]}}')

        block, notes = pb.fetch_danjuan_valuation(fake_get, None, "2026-12-23", 2.86)
        self.assertIsNotNone(block)
        # 1797955200000 = 北京 2026-12-23 00:00；1798041600000 晚一日（2026-12-24）必须被截断
        self.assertEqual(block["sp500"]["date"], "2026-12-23")
        self.assertAlmostEqual(block["sp500"]["pe"], 22.383)
        self.assertEqual(block["sp500"]["band"], "较低")
        self.assertAlmostEqual(block["sp500"]["erp_vs_real_dj"], round(100 / 22.383 - 2.86, 2), places=2)
        self.assertEqual(notes, [])

    def test_offline_build_pullback_produces_consistent_signals_and_backtest(self):
        ds = biz_dates("2016-01-04", 2900)
        ds = [d for d in ds if d <= "2026-12-23"]
        spx = [(d, 2000.0 + i * 2.0 + (i % 41) * 8.0) for i, d in enumerate(ds)]
        ndx = [(d, 4500.0 + i * 5.0 + (i % 53) * 12.0) for i, d in enumerate(ds)]
        vix = [(d, 14.0 + (i % 29) * 0.8) for i, d in enumerate(ds)]
        vxn = [(d, 20.0 + (i % 31) * 0.9) for i, d in enumerate(ds)]
        yahoo_map = {"^GSPC": spx, "^NDX": ndx, "^VIX": vix, "^VXN": vxn}
        cboe_map = {"VIX": vix, "VXN": vxn}
        liq = {"vol": {"vix": 21.0, "vix_date": ds[-1], "vix3m": 22.0, "vix3m_date": ds[-1], "put_call": {"total": 0.72}},
               "credit": {"hy_oas": 3.58}}

        def fake_get(url, **kw):
            if "index_eva/dj?day=today" in url:
                return ('{"data":{"items":[{"index_code":"SP500","pe":22.38,"pe_percentile":0.225,'
                        '"pb":5.1,"pb_percentile":0.8,"roe":0.22,"yeild":0.011,"ts":1797955200000}]}}').encode("utf-8")
            if "pe_history" in url:
                return b'{"data":{"index_eva_pe_growths":[],"horizontal_lines":[]}}'
            # CBOE ?dt= 页面在离线桩里返回 selectedDate 不匹配 -> 不写入假历史，仅验证无异常
            return b'{"selectedDate":"1999-01-01","ratios":[]}'

        block, notes = pb.build_pullback_desk(
            trade_date="2026-12-23", breadth={"pct_above_50": 46.0, "pct_above_200": 54.5},
            rates_block={"real10": 2.86}, liquidity=liq, prev_pullback=None,
            live_pc={"date": "2026-12-23", "total": 0.72, "index": 0.74, "equity": 0.53},
            http_get=fake_get, http_json=None,
            yahoo_daily=lambda sym, rng="1y": yahoo_map.get(sym, []),
            fetch_cboe_history=lambda name: cboe_map.get(name, []),
            pc_max_fetch=2,
        )
        self.assertTrue(all(n.startswith(pb.NOTE_PREFIX) for n in notes))
        self.assertIsNotNone(block["valuation_dj"]["sp500"])
        self.assertEqual(block["position"]["spx"]["date"], "2026-12-23")
        self.assertIsNotNone(block["vol"]["vxn"]["pct5y"])
        # 当前信号 VIX / VXN / 回撤均有非空数值（此前 bug 会 null）
        sig = block["signals"]["current"]["spx"]
        self.assertTrue(all(it["value"] is not None for it in sig["items"]))
        # 默认组合与回测 preset 的键一一对应且覆盖全部预设
        self.assertEqual(set(block["backtest"]["results"]["spx"].keys()),
                         {p["key"] for p in block["backtest"]["presets"]})
        for a in ("spx", "ndx"):
            for pk, r in block["backtest"]["results"][a].items():
                for h, hs in r["horizons"].items():
                    self.assertEqual(hs["n"] + hs["pending_n"] + hs["invalid_n"], r["n_triggers"])
                self.assertEqual(r["max_dd_1y"]["n"] + r["max_dd_1y"]["pending_n"], r["n_triggers"])


if __name__ == "__main__":
    unittest.main()
