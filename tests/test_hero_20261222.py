# -*- coding: utf-8 -*-
"""总览 Hero 判读块（P1，2026-12-22）的回归测试。

覆盖：
- 三组读数与姿态句（同向 / 未同向 / 全中性 / 缺数据）；
- 焦点规则：directionConflict=true 里取 |趋势因子 − 席位因子| 最大；
- 下一步价位：只在技术位与行情同合约时给出，取现价上方最近压力 + 下方最近两档支撑。
"""
import pathlib
import sys
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_research_dashboard import build_hero  # noqa: E402


def cta_row(symbol, trend, seat, score, signal="偏空", conflict=True, variety=None):
    return {
        "symbol": symbol,
        "variety": variety or f"{symbol}品种",
        "sector": "有色金属",
        "score": score,
        "signal": signal,
        "changePct": -2.16,
        "close": 89800.0,
        "factors": {"trend": trend, "seat": seat, "position": -62, "carry": 33, "option": None},
        "directionConflict": conflict,
    }


def instrument(symbol, close=89800.0, quote_contract="LC2705", tech_contract="lc2705", key_levels=None):
    return {
        "symbol": symbol,
        "sector": "有色金属",
        "quote": {"close": close, "contract": quote_contract},
        "technical": {
            "contract": tech_contract,
            "close": close,
            "keyLevels": key_levels if key_levels is not None else {
                "resistances": [
                    {"label": "日线中枢上沿", "value": 92600.0},
                    {"label": "60分钟中枢上沿", "value": 90000.0},
                ],
                "supports": [
                    {"label": "EMA5", "value": 89214.74297891029},
                    {"label": "EMA20", "value": 87084.34340406799},
                ],
            },
        },
    }


def snapshot(bullish=26, bearish=30, cta=None, tm_long=16, tm_short=13, instruments=None, summary_extra=None):
    summary = {
        "instrumentCount": 58,
        "bullishCount": bullish,
        "bearishCount": bearish,
        "domesticForeignSameCount": 19,
        "familyReverseCount": 31,
        "strongestBullish": {"variety": "沪镍", "symbol": "NI", "amountSignal": 92309326.2, "amountScope": "same"},
        "strongestBearish": {"variety": "沪金", "symbol": "AU", "amountSignal": -343000000.0, "amountScope": "adjacent"},
    }
    summary.update(summary_extra or {})
    return {
        "date": "20261221",
        "summary": summary,
        "cta": cta if cta is not None else [
            cta_row("AA", 40, -50, -10),
            cta_row("BB", -80, 20, 15, "偏多"),
            cta_row("CC", 100, -100, -60, "强空", conflict=False),
            cta_row("DD", None, 20, 10),
        ],
        "trendMoney": {"windows": {"5": {"long": [{"symbol": f"L{i}"} for i in range(tm_long)], "short": [{"symbol": f"S{i}"} for i in range(tm_short)]}}, "coverage": {"rankedSymbols": 56, "universe": 58}},
        "instruments": instruments if instruments is not None else [instrument("BB")],
    }


class ReadingTests(unittest.TestCase):
    def test_mixed_readings_sentence(self):
        hero = build_hero(snapshot())
        self.assertEqual(hero["sentence"], "整体偏空，三组读数未同向。")
        self.assertEqual(hero["stance"], "偏空")
        self.assertEqual(hero["tone"], "bear")
        readings = {item["key"]: item for item in hero["readings"]}
        self.assertEqual(readings["netDirection"]["value"], "26 多 / 30 空")
        self.assertEqual(readings["netDirection"]["tone"], "bear")
        self.assertEqual(readings["ctaStrong"]["value"], "0 强多 / 1 强空")
        self.assertEqual(readings["trendMoney5"]["value"], "16 净多 / 13 净空")
        self.assertEqual(readings["trendMoney5"]["tone"], "bull")
        self.assertEqual(readings["trendMoney5"]["note"], "六家前五汇总去重 · 覆盖 56/58 个品种")

    def test_aligned_readings(self):
        hero = build_hero(snapshot(
            bullish=35, bearish=20,
            cta=[cta_row("AA", 80, 60, 70, "强多", conflict=False), cta_row("BB", 90, 80, 80, "强多", conflict=False)],
            tm_long=20, tm_short=5,
        ))
        self.assertEqual(hero["sentence"], "三组读数同向偏多。")
        self.assertEqual(hero["stance"], "偏多")

    def test_all_neutral(self):
        hero = build_hero(snapshot(
            bullish=25, bearish=25,
            cta=[cta_row("AA", 0, 0, 5, "中性", conflict=False)],
            tm_long=5, tm_short=5,
        ))
        self.assertEqual(hero["sentence"], "三组读数均无方向。")
        self.assertEqual(hero["stance"], "均衡")

    def test_incomplete_snapshot_is_honest(self):
        data = snapshot(cta=[], tm_long=0, tm_short=0)
        data["trendMoney"] = {}
        hero = build_hero(data)
        self.assertEqual(hero["sentence"], "该快照读数不完整，仅列可用项。")
        readings = {item["key"]: item for item in hero["readings"]}
        self.assertEqual(readings["ctaStrong"]["value"], "未收录")
        self.assertEqual(readings["trendMoney5"]["value"], "未收录")
        self.assertIsNone(hero["focus"])

    def test_secondary_keeps_scope_warning(self):
        hero = build_hero(snapshot())
        secondary = {item["label"]: item for item in hero["secondary"]}
        self.assertEqual(secondary["最强净多"]["value"], "沪镍 NI")
        self.assertEqual(secondary["最强净多"]["note"], "+0.92 亿")
        self.assertEqual(secondary["最强净空"]["note"], "-3.43 亿（邻月估算）")
        self.assertEqual(secondary["内外资同向"]["value"], "19 个")
        self.assertIn("仅参考", secondary["内外资同向"]["note"])


class FocusTests(unittest.TestCase):
    def test_picks_max_gap_among_conflict_only(self):
        # CC 差值 200 但不是 directionConflict，不得入选；DD 因子缺失不得入选。
        hero = build_hero(snapshot())
        focus = hero["focus"]
        self.assertEqual(focus["symbol"], "BB")
        self.assertEqual(focus["gap"], 100)
        self.assertEqual(focus["trend"], -80)
        self.assertEqual(focus["seat"], 20)
        self.assertEqual(focus["tone"], "bull")
        self.assertIn("差值 100", focus["reason"])
        self.assertIn("趋势 -80 / 席位 +20", focus["reason"])

    def test_next_levels_from_key_levels(self):
        hero = build_hero(snapshot())
        next_step = hero["focus"]["next"]
        self.assertEqual(next_step, "站上 90,000（60分钟中枢上沿）才算修复；跌破 89,215（EMA5）看 87,084（EMA20）")
        levels = hero["focus"]["levels"]
        self.assertEqual(levels["resistance"]["label"], "60分钟中枢上沿")
        self.assertEqual(levels["support1"]["text"], "89,215")
        self.assertEqual(levels["support2"]["text"], "87,084")

    def test_tie_breaks_by_symbol(self):
        hero = build_hero(snapshot(
            cta=[cta_row("ZZ", -60, 60, 0), cta_row("AA", 50, -70, -10)],
            instruments=[],
        ))
        self.assertEqual(hero["focus"]["symbol"], "AA")

    def test_no_conflict_returns_none(self):
        hero = build_hero(snapshot(cta=[cta_row("AA", 50, -20, -10, conflict=False)]))
        self.assertIsNone(hero["focus"])

    def test_contract_mismatch_skips_levels(self):
        hero = build_hero(snapshot(instruments=[instrument("BB", quote_contract="LC2705", tech_contract="LC2701")]))
        focus = hero["focus"]
        self.assertIsNone(focus["levels"])
        self.assertEqual(focus["next"], "")
        # 焦点本身仍然给出（背离不依赖技术位）
        self.assertEqual(focus["symbol"], "BB")

    def test_levels_on_wrong_side_skipped(self):
        hero = build_hero(snapshot(instruments=[instrument("BB", close=1000.0, quote_contract="X2705", tech_contract="x2705", key_levels={
            "resistances": [{"label": "旧压力", "value": 900.0}],
            "supports": [{"label": "旧支撑", "value": 1100.0}],
        })]))
        self.assertIsNone(hero["focus"]["levels"])
        self.assertEqual(hero["focus"]["next"], "")

    def test_single_support_text(self):
        hero = build_hero(snapshot(instruments=[instrument("BB", key_levels={
            "resistances": [],
            "supports": [{"label": "EMA20", "value": 87084.34340406799}],
        })]))
        self.assertEqual(hero["focus"]["next"], "跌破 87,084（EMA20）转弱")


if __name__ == "__main__":
    unittest.main()
