# -*- coding: utf-8 -*-
"""双向确认清单的回归护栏（2026-11-21）。

清单回答的是「下行还在加速，还是已在修复」，与 shock 的「当前像哪类冲击」分工不同。
两处实盘校准：
  - 2026-11-20（SPX −3.70、VIX9D 40.72、adv 24.3%）：风险 3/4，修复 0/4 → 下行加速
  - 2026-11-18（SPX −0.23、VIX9D 23.95、adv 47.2%）：风险 0/4，修复 3/4
    但两个交易日后 SPX −3.70%，说明「条件多数成立」不能被说成「确认」，
    故广度未修复时措辞强制带限定语。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402


def snap(spx=-3.70, spread=1.66, vix=35.89, term=4.95, term9d=4.83, vvix=138.03,
         hy20=20.0, adv=24.3, above200=48.8, sector_up=0) -> dict:
    return {
        "structure": {"index": {"spx_d1": spx, "spread": spread, "sector_up": sector_up}},
        "liquidity": {"vol": {"vix": vix, "term": term, "vix9d_term": term9d, "vvix": vvix},
                      "credit": {"hy_oas_chg20": hy20}},
        "breadth": {"adv_ratio": adv, "pct_above_200": above200},
    }


class ChecklistTests(unittest.TestCase):
    def test_1120_is_downside_acceleration(self):
        c = us.build_dual_checklist(snap())
        self.assertEqual(c["risk"]["hits"], 3)     # 近端倒挂 / 波动率极端 / 广度断裂
        self.assertEqual(c["repair"]["hits"], 0)
        self.assertEqual(c["state"], "下行加速")
        # 广度当日已断裂（adv 24.3% < 25%），故不带「尚未断裂」限定语
        self.assertTrue(c["risk"]["items"][3]["hit"])

    def test_structural_downside_keeps_breadth_caveat(self):
        # 前三项命中但广度未破：仍属结构性下跌，措辞需保留限定
        c = us.build_dual_checklist(snap(spx=-1.5, spread=0.1, term9d=2.5, vix=33.0,
                                         term=3.5, vvix=130.0, hy20=8.0,
                                         adv=40.0, above200=50.0, sector_up=4))
        self.assertEqual(c["risk"]["hits"], 3)
        self.assertIn("广度尚未断裂", c["state"])

    def test_1118_repair_majority_but_not_confirmed(self):
        c = us.build_dual_checklist(snap(spx=-0.23, spread=0.16, vix=24.56, term=0.27,
                                         term9d=-0.61, vvix=118.37, hy20=10.0,
                                         adv=47.2, above200=55.7, sector_up=5))
        self.assertEqual(c["risk"]["hits"], 0)
        self.assertEqual(c["repair"]["hits"], 3)   # 近端收敛 / VVIX 回落 / 信用稳定
        self.assertIn("修复条件多数成立", c["state"])
        self.assertIn("广度未修复", c["state"])
        self.assertNotIn("修复确认", c["state"])

    def test_full_repair_with_breadth_is_confirmed(self):
        c = us.build_dual_checklist(snap(spx=1.2, spread=0.4, vix=18.0, term=-1.0,
                                         term9d=-0.8, vvix=95.0, hy20=-5.0,
                                         adv=68.0, above200=62.0, sector_up=9))
        self.assertEqual(c["repair"]["hits"], 4)
        self.assertEqual(c["state"], "修复条件多数成立")

    def test_correlation_item_requires_same_direction(self):
        # 同跌且无分化才叫「相关性抬升」
        c = us.build_dual_checklist(snap(spx=-1.8, spread=0.1, term9d=0.0, vix=26.0,
                                         term=1.0, vvix=110.0, hy20=0.0,
                                         adv=40.0, above200=55.0, sector_up=3))
        self.assertTrue(c["risk"]["items"][0]["hit"])
        c2 = us.build_dual_checklist(snap(spx=-1.8, spread=2.1, term9d=0.0, vix=26.0,
                                          term=1.0, vvix=110.0, hy20=0.0,
                                          adv=40.0, above200=55.0, sector_up=3))
        self.assertFalse(c2["risk"]["items"][0]["hit"])

    def test_both_sides_high_is_turning_zone(self):
        c = us.build_dual_checklist(snap(spx=-2.0, spread=0.1, vix=33.0, term=3.5,
                                         term9d=2.5, vvix=115.0, hy20=5.0,
                                         adv=60.0, above200=50.0, sector_up=8))
        self.assertGreaterEqual(c["risk"]["hits"], 3)
        self.assertGreaterEqual(c["repair"]["hits"], 3)
        self.assertIn("转折区", c["state"])

    def test_missing_data_does_not_crash_or_claim(self):
        c = us.build_dual_checklist({})
        self.assertEqual(c["risk"]["hits"], 0)
        self.assertEqual(c["repair"]["hits"], 0)
        self.assertEqual(c["state"], "双向均未确认")

    def test_thresholds_are_declared(self):
        c = us.build_dual_checklist(snap())
        for grp in ("risk", "repair"):
            for it in c[grp]["items"]:
                self.assertTrue(it["threshold"])
                self.assertIsInstance(it["hit"], bool)


class CboeCsvTests(unittest.TestCase):
    """CBOE 两种 CSV 列式：SKEW/VVIX 两列，VIX/VIX9D 五列（DATE,OPEN,HIGH,LOW,CLOSE）。"""

    def _fetch(self, csv: str, name: str):
        orig = us.http_get
        us.http_get = lambda url, **kw: csv.encode("utf-8")
        try:
            return us.fetch_cboe_history(name)
        finally:
            us.http_get = orig

    def test_five_column_csv_picks_close_not_open(self):
        # 2026-11-20 实测：开盘 31.36、收盘 40.72。旧实现取 r[1] 会得到开盘价
        csv = "DATE,OPEN,HIGH,LOW,CLOSE\n11/19/2026,21.54,30.28,21.19,29.26\n11/20/2026,31.36,46.21,27.35,40.72\n"
        out = self._fetch(csv, "VIX9D")
        self.assertEqual(out[-1], ("2026-11-20", 40.72))

    def test_two_column_csv_uses_second_column(self):
        csv = "DATE,VVIX\n11/19/2026,127.10\n11/20/2026,138.03\n"
        out = self._fetch(csv, "VVIX")
        self.assertEqual(out[-1], ("2026-11-20", 138.03))

    def test_sorted_ascending(self):
        csv = "DATE,OPEN,HIGH,LOW,CLOSE\n11/20/2026,31.36,46.21,27.35,40.72\n11/19/2026,21.54,30.28,21.19,29.26\n"
        out = self._fetch(csv, "VIX9D")
        self.assertEqual([d for d, _ in out], ["2026-11-19", "2026-11-20"])


if __name__ == "__main__":
    unittest.main()
