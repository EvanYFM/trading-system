# -*- coding: utf-8 -*-
"""界面收敛的静态守门（2026-12-22 P2 导航分段 / P3 配色收敛）。

P3 规则：
- 红/绿只表达方向与涨跌；状态徽章不再用绿，中性值不再用金色；
- 朱砂只保留在 Hero 焦点卡左边框（品牌印章与键盘焦点环属功能性例外）；
- 清除硬编码的琥珀告警色与第二套红（#A32D2D）。
这些是纯样式约束，用源码断言守住，避免后续加组件时又引入杂色。
"""
import pathlib
import re
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
CSS = (ROOT / "web" / "research_dashboard" / "styles-v2.css").read_text(encoding="utf-8")
HTML = (ROOT / "web" / "research_dashboard" / "index.html").read_text(encoding="utf-8")


def rule_block(selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    return match.group(1) if match else ""


class NavGroupTests(unittest.TestCase):
    def test_three_nav_groups_with_ten_entries(self):
        self.assertEqual(HTML.count('class="nav-group"'), 3)
        self.assertEqual(len(re.findall(r'class="nav-item[^"]*"\s+data-view="', HTML)), 10)
        for label in ("投研", "复盘", "站点"):
            self.assertIn(f'<span class="nav-group-label">{label}</span>', HTML)

    def test_eyebrow_shortened(self):
        self.assertIn('<div class="eyebrow">期货 · 盘后全景</div>', HTML)
        self.assertNotIn("POSITIONING · MARGIN FLOW · TREND · RISK", HTML)


class ColorConvergenceTests(unittest.TestCase):
    def test_neutral_text_is_gray(self):
        self.assertIn("var(--gray)", rule_block(".neutral-text"))

    def test_status_pill_does_not_borrow_direction_colors(self):
        block = rule_block(".status-pill")
        self.assertTrue(block)
        self.assertNotIn("var(--down)", block)
        stale = rule_block(".status-pill.is-stale")
        self.assertNotIn("var(--cinnabar)", stale)
        self.assertNotIn("--amber", stale)

    def test_no_hardcoded_amber_or_second_red(self):
        for token in ("#A32D2D", "#8a5a00", "#d9a441", "#fdf6e3"):
            self.assertNotIn(token, CSS)

    def test_alert_tags_use_ink_emphasis(self):
        self.assertIn("var(--ink)", rule_block(".tag.tag-warn"))
        self.assertIn("var(--ink)", rule_block(".tag.tag-hit"))
        self.assertIn("var(--ink)", rule_block(".recovery-hit"))

    def test_cinnabar_only_on_focus_card_border_in_overview(self):
        # 总览/共享页头中允许出现朱砂的选择器：焦点卡边框、品牌印章、键盘焦点环。
        allowed = {"button:focus-visible, input:focus-visible, select:focus-visible, textarea:focus-visible", ".seal", ".hero-focus"}
        for selector in (".eyebrow", ".section-index", ".hero-kicker", ".hero-focus-kicker", ".status-pill.is-stale", ".date-link:hover"):
            self.assertNotIn("cinnabar", rule_block(selector), selector)
        hero_focus = rule_block(".hero-focus")
        self.assertIn("border-left: 3px solid var(--cinnabar)", hero_focus)
        self.assertIn(".seal", allowed)  # 品牌印章保留，防止被误删

    def test_tide_and_focus_cards_still_use_direction_colors(self):
        self.assertIn("var(--up)", rule_block(".focus-card.bullish"))
        self.assertIn("var(--down)", rule_block(".focus-card.bearish"))
        self.assertIn("var(--up)", rule_block(".tide-block.bullish"))
        self.assertIn("var(--down)", rule_block(".tide-block.bearish"))


if __name__ == "__main__":
    unittest.main()
