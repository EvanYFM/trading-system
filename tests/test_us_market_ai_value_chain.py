# -*- coding: utf-8 -*-
"""AI 产业链景气跟踪（2026-12-23）口径测试：SEC 季频拆解 + 轮动/成本/回撤代理。"""
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402


def series(ret_pct: float, days: int = 61) -> list[tuple[str, float]]:
    out = [(f"2026-01-{i:02d}", 100.0) for i in range(1, days)]
    out.append(("2026-03-31", round(100.0 * (1 + ret_pct / 100), 6)))
    return out


def fact(start, end, val, form="10-Q", filed="2026-10-30"):
    return {"start": start, "end": end, "val": val, "form": form, "filed": filed}


class QuarterlyFromFactsTests(unittest.TestCase):
    def test_ytd_cumulative_is_diffed_to_quarters(self):
        doc = {"units": {"USD": [
            fact("2026-01-01", "2026-03-31", 10),
            fact("2026-01-01", "2026-06-30", 25),
            fact("2026-01-01", "2026-09-30", 45),
            fact("2026-01-01", "2026-12-31", 70, form="10-K"),
        ]}}
        q = us.quarterly_from_facts(doc)
        self.assertEqual(sorted(q), ["2026-03-31", "2026-06-30", "2026-09-30", "2026-12-31"])
        self.assertEqual([q[k] for k in sorted(q)], [10, 15, 20, 25])

    def test_standalone_quarter_facts_also_work(self):
        doc = {"units": {"USD": [
            fact("2026-01-01", "2026-03-31", 10),
            fact("2026-04-01", "2026-06-30", 15),
            fact("2026-07-01", "2026-09-30", 20),
        ]}}
        q = us.quarterly_from_facts(doc)
        self.assertEqual([q[k] for k in sorted(q)], [10, 15, 20])

    def test_later_filing_wins_and_other_forms_ignored(self):
        doc = {"units": {"USD": [
            fact("2026-01-01", "2026-03-31", 10, filed="2026-05-01"),
            fact("2026-01-01", "2026-03-31", 12, filed="2026-05-09"),  # 重述后
            fact("2026-01-01", "2026-06-30", 99, form="8-K"),          # 非定期报告
        ]}}
        self.assertEqual(us.quarterly_from_facts(doc), {"2026-03-31": 12})

    def test_empty_doc(self):
        self.assertEqual(us.quarterly_from_facts({}), {})


class TtmStatsTests(unittest.TestCase):
    ENDS = ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31",
            "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"]

    def q8(self):
        return dict(zip(self.ENDS, [10, 20, 30, 40, 15, 25, 35, 45]))

    def test_ttm_and_yoy(self):
        s = us.ttm_stats(self.q8())
        self.assertEqual(s["end"], "2025-12-31")
        self.assertEqual(s["ttm"], 120)       # 15+25+35+45
        self.assertEqual(s["prev_ttm"], 100)  # 10+20+30+40
        self.assertEqual(s["yoy"], 20.0)

    def test_requested_end_gives_older_ttm(self):
        s = us.ttm_stats(self.q8(), "2025-06-30")
        self.assertEqual(s["end"], "2025-06-30")
        self.assertEqual(s["ttm"], 30 + 40 + 15 + 25)
        self.assertIsNone(s["yoy"])  # 缺 2024 更早季度，不给同比

    def test_missing_quarter_returns_none_not_partial(self):
        q = self.q8()
        del q["2025-09-30"]
        self.assertIsNone(us.ttm_stats(q))

    def test_too_short_returns_none(self):
        self.assertIsNone(us.ttm_stats({"2025-09-30": 1, "2025-12-31": 2}))


class CloudCapexTests(unittest.TestCase):
    """2026-12-23：SEC XBRL 季频 → 云厂 TTM Capex/CFO/FCF 口径。"""

    ENDS = ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31",
            "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"]

    def quarters(self, base):
        """前四季 = base/2，后四季 = base → 单季 base；TTM = 4×base，上年 TTM = 2×base。"""
        return {e: (base if i >= 4 else base / 2) for i, e in enumerate(self.ENDS)}

    def test_aggregates_ttm_growth_and_fcf(self):
        base = 1_000_000_000.0

        def fake_fetch(cik, concept):
            return self.quarters(base * (1.5 if concept == us.CFO_CONCEPT else 1.0))

        with mock.patch.object(us, "sec_fetch_quarters", side_effect=fake_fetch) as m:
            out = us.fetch_cloud_capex()
        self.assertEqual(m.call_count, 10)  # 5 家 × (capex + CFO)
        self.assertEqual(len(out["companies"]), 5)
        self.assertEqual(out["as_of"], "2025-12-31")
        c0 = out["companies"][0]
        self.assertEqual(c0["ticker"], "MSFT")
        self.assertEqual(c0["capex_bn"], 4.0)
        self.assertEqual(c0["capex_yoy_pct"], 100.0)
        self.assertEqual(c0["cfo_bn"], 6.0)
        self.assertEqual(c0["fcf_bn"], 2.0)
        self.assertEqual(c0["fcf_chg_bn"], 1.0)
        t = out["total"]
        self.assertEqual(t["n"], 5)
        self.assertEqual(t["n_yoy"], 5)
        self.assertEqual(t["capex_bn"], 20.0)
        self.assertEqual(t["capex_yoy_pct"], 100.0)
        self.assertEqual(t["fcf_bn"], 10.0)
        self.assertEqual(t["fcf_chg_bn"], 5.0)
        self.assertEqual(t["negative_fcf_count"], 0)
        self.assertEqual(out["errors"], [])

    def test_negative_fcf_and_partial_failure(self):
        base = 1_000_000_000.0

        def fake_fetch(cik, concept):
            if cik == "0001652044":  # GOOGL 模拟失败
                raise RuntimeError("403")
            if cik == "0000789019" and concept == us.CFO_CONCEPT:
                return self.quarters(base * 0.5)  # MSFT CFO 2bn < capex 4bn → FCF −2bn
            return self.quarters(base * (1.5 if concept == us.CFO_CONCEPT else 1.0))

        with mock.patch.object(us, "sec_fetch_quarters", side_effect=fake_fetch):
            out = us.fetch_cloud_capex()
        self.assertEqual(len(out["companies"]), 4)
        self.assertEqual(len(out["errors"]), 1)
        self.assertIn("GOOGL", out["errors"][0])
        msft = next(c for c in out["companies"] if c["ticker"] == "MSFT")
        self.assertEqual(msft["fcf_bn"], -2.0)
        self.assertEqual(out["total"]["negative_fcf_count"], 1)

    def test_all_failed_is_safe(self):
        with mock.patch.object(us, "sec_fetch_quarters", side_effect=RuntimeError("down")):
            out = us.fetch_cloud_capex()
        self.assertEqual(out["companies"], [])
        self.assertIsNone(out["as_of"])
        self.assertEqual(len(out["errors"]), 5)
        self.assertEqual(out["total"]["n"], 0)


class ValueChainBuilderTests(unittest.TestCase):
    def rows(self):
        rows = {}
        for s, _ in us.AI_THEMES["semis"][1]:
            rows[s] = series(10)      # 半导体 7 只 +10%
        for s, _ in us.AI_THEMES["infra"][1]:
            rows[s] = series(20)      # 基建 6 只 +20%
        for s, _ in us.AI_THEMES["cloud"][1]:
            rows[s] = series(5)       # 应用 6 只 +5%
        for s, _ in us.AI_CYBER:
            rows[s] = series(3)       # 网安 6 只 +3%
        rows["SMH"] = series(6)
        rows["^SOX"] = [(f"2025-{i:03d}", 100.0) for i in range(1, 200)] + [("2026-03-31", 80.0)]
        return rows

    def test_rotation_equal_weight_and_spreads(self):
        vc = us.build_ai_value_chain(self.rows(), 0.0)
        hw, ap, cy = vc["rotation"]["hardware"], vc["rotation"]["apps"], vc["rotation"]["cyber"]
        self.assertEqual((hw["n"], ap["n"], cy["n"]), (13, 6, 6))
        expect_hw = round((7 * 10 + 6 * 20) / 13, 2)
        self.assertAlmostEqual(hw["d20"], expect_hw, places=2)
        self.assertAlmostEqual(ap["d20"], 5.0, places=2)
        self.assertAlmostEqual(cy["d20"], 3.0, places=2)
        self.assertAlmostEqual(hw["rs20"], expect_hw, places=2)  # spx20 = 0
        self.assertEqual(vc["rotation"]["apps_minus_hardware_20"], round(5.0 - expect_hw, 2))
        self.assertEqual(vc["rotation"]["cyber_minus_apps_20"], -2.0)
        self.assertEqual(len(vc["rotation"]["cyber_members"]), 6)
        self.assertTrue(all(m["d20"] == 3.0 for m in vc["rotation"]["cyber_members"]))

    def test_cost_spread_and_drawdown(self):
        rows = self.rows()
        # MU 属于半导体、NVDA 属于半导体：用专门序列测成本/回撤，本用例不检查 rotation
        rows["MU"] = series(8)
        rows["NVDA"] = [(f"2025-{i:03d}", 100.0) for i in range(1, 200)] + [("2026-03-31", 70.0)]
        vc = us.build_ai_value_chain(rows, 0.0, {"companies": [{"ticker": "MSFT"}]})
        self.assertEqual(vc["cost"]["mu"]["d20"], 8.0)
        self.assertEqual(vc["cost"]["smh"]["d20"], 6.0)
        self.assertEqual(vc["cost"]["mu_minus_smh_20"], 2.0)
        self.assertEqual(vc["drawdown"]["sox"]["dd_pct"], -20.0)
        self.assertEqual(vc["drawdown"]["sox"]["high_date"], "2025-001")
        self.assertEqual(vc["drawdown"]["nvda"]["dd_pct"], -30.0)
        self.assertEqual(vc["drawdown"]["smh"]["dd_pct"], 0.0)  # SMH 末值即最高
        self.assertEqual(vc["capex"]["companies"][0]["ticker"], "MSFT")

    def test_missing_data_degrades_cleanly(self):
        rows = self.rows()
        rows.pop("MU")
        rows.pop("^SOX")
        vc = us.build_ai_value_chain(rows, 0.0)
        self.assertIsNone(vc["cost"]["mu_minus_smh_20"])
        self.assertIsNone(vc["drawdown"]["sox"])
        self.assertIsNotNone(vc["rotation"]["hardware"]["d20"])
        self.assertTrue(vc["gaps"])
        self.assertIn("ARR", vc["gaps"][0])

    def test_empty_series_does_not_raise(self):
        vc = us.build_ai_value_chain({}, None, None)
        self.assertIsNone(vc["rotation"]["apps_minus_hardware_20"])
        self.assertIsNone(vc["cost"]["mu_minus_smh_20"])
        self.assertIsNone(vc["drawdown"]["nvda"])
        self.assertIsNone(vc["capex"])

    def test_drawdown_helper(self):
        ser = [("2026-01-01", 100.0), ("2026-01-02", 120.0), ("2026-01-03", 90.0)]
        d = us.drawdown_from_high(ser)
        self.assertEqual(d["high"], 120.0)
        self.assertEqual(d["high_date"], "2026-01-02")
        self.assertEqual(d["dd_pct"], -25.0)
        self.assertIsNone(us.drawdown_from_high([]))


if __name__ == "__main__":
    unittest.main()
