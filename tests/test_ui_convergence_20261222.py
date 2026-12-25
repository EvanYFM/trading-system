# -*- coding: utf-8 -*-
"""界面收敛的静态守门（2026-12-22 P2 导航分段 / P3 配色收敛，含四视图扩展）。

规则：
- 红/绿只表达方向与涨跌：状态徽章、表单消息、草稿徽章、操作序列（开/平/加仓）、
  记录类型徽章、已执行标记、违规告警等不再借用红绿；中性值不再用金色；
- 朱砂全站只保留在：Hero 焦点卡左边框、品牌印章、键盘焦点环；
- 清除硬编码的琥珀告警色与第二套红（#A32D2D），去掉已无引用的 --neutral / --amber 变量。
纯样式约束用源码断言守住，避免后续加组件时又引入杂色。
"""
import pathlib
import re
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
CSS = (ROOT / "web" / "research_dashboard" / "styles-v2.css").read_text(encoding="utf-8")
HTML = (ROOT / "web" / "research_dashboard" / "index.html").read_text(encoding="utf-8")
CSS_NO_COMMENTS = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
RULES = re.findall(r"([^{}]+)\{([^{}]*)\}", CSS_NO_COMMENTS)


def rule_block(selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS_NO_COMMENTS)
    return match.group(1) if match else ""


class NavGroupTests(unittest.TestCase):
    def test_three_nav_groups_with_ten_entries(self):
        self.assertEqual(HTML.count('class="nav-group"'), 3)
        # 2026-12-25 新增「欧线观察」：投研 6 / 复盘 2 / 站点 3，共 11 个入口，仍三段可见不折叠
        self.assertEqual(len(re.findall(r'class="nav-item[^"]*"\s+data-view="', HTML)), 11)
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
        for token in ("#A32D2D", "#8a5a00", "#d9a441", "#fdf6e3", "rgba(168, 64, 46, .45)"):
            self.assertNotIn(token, CSS)

    def test_retired_color_tokens_removed(self):
        for token in ("--neutral", "--amber"):
            self.assertNotIn(token, CSS)

    def test_alert_tags_use_ink_emphasis(self):
        self.assertIn("var(--ink)", rule_block(".tag.tag-warn"))
        self.assertIn("var(--ink)", rule_block(".tag.tag-hit"))
        self.assertIn("var(--ink)", rule_block(".recovery-hit"))

    def test_cinnabar_only_in_focus_card_seal_and_focus_ring(self):
        selectors = set()
        for selector, body in RULES:
            if "var(--cinnabar)" in body:
                selectors.add(" ".join(selector.split()))
        expected = {
            "button:focus-visible, input:focus-visible, select:focus-visible, textarea:focus-visible",
            ".seal",
            ".hero-focus",
        }
        self.assertEqual(selectors, expected)
        self.assertIn("border-left: 3px solid var(--cinnabar)", rule_block(".hero-focus"))

    def test_views_do_not_borrow_direction_colors_for_non_direction_states(self):
        selector_list = [
            ".form-message",
            ".decision-mode-badge.draft",
            ".decision-delete:hover",
            ".decision-list-item.is-active",
            ".history-delete-btn:hover",
            ".history-edit-btn:hover",
            ".history-entry.is-executed",
            ".history-badge-observation",
            ".history-badge-trade",
            ".history-badge-narrative",
            ".is-executed .history-exec-flag",
            ".history-event-open strong, .history-event-close strong, .history-event-add strong",
            ".history-no-trade",
            ".history-date i",
            ".history-symbol-item.is-active em",
            ".history-export-btn",
            ".obs-violation-warning",
            ".history-violation b",
            ".detail-stamp",
            ".evidence-rail article.decision",
            ".decision-save",
        ]
        for selector in selector_list:
            block = rule_block(selector)
            self.assertTrue(block, selector)
            for forbidden in ("var(--up)", "var(--down)", "var(--cinnabar)", "var(--neutral"):
                self.assertNotIn(forbidden, block, f"{selector} 不应使用 {forbidden}")

    def test_publish_is_solid_ink_primary(self):
        block = rule_block(".decision-publish")
        self.assertIn("background: var(--ink)", block)
        self.assertIn("var(--paper)", block)
        self.assertNotIn("cinnabar", block)

    def test_tide_focus_and_direction_badges_still_use_direction_colors(self):
        self.assertIn("var(--up)", rule_block(".focus-card.bullish"))
        self.assertIn("var(--down)", rule_block(".focus-card.bearish"))
        self.assertIn("var(--up)", rule_block(".tide-block.bullish"))
        self.assertIn("var(--down)", rule_block(".tide-block.bearish"))
        self.assertIn("var(--up)", rule_block(".detail-stamp.bullish"))
        self.assertIn("var(--down)", rule_block(".detail-stamp.bearish"))
        self.assertIn("var(--up)", rule_block(".decision-signal.bullish"))
        self.assertIn("var(--down)", rule_block(".decision-signal.bearish"))


if __name__ == "__main__":
    unittest.main()
