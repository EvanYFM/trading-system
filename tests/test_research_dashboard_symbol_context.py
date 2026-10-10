import pathlib
import re
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class ResearchDashboardSymbolContextTests(unittest.TestCase):
    def test_detail_history_action_carries_current_symbol_without_changing_global_history(self):
        app = (ROOT / "web" / "research_dashboard" / "app.js").read_text(encoding="utf-8")

        self.assertIn('data-history-context="${escapeHtml(item.symbol)}"', app)
        handler = re.search(
            r'const historyContext = event\.target\.closest\("\[data-history-context\]"\);\s*'
            r'if \(historyContext\) \{ state\.historySymbol = historyContext\.dataset\.historyContext; '
            r'switchView\("history"\);',
            app,
        )
        self.assertIsNotNone(handler)
        self.assertIn('if (view === "history") renderHistory();', app)
        self.assertNotIn('data-history-context="${escapeHtml(item.symbol)}" data-view="history"', app)


if __name__ == "__main__":
    unittest.main()
