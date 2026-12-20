"""口径同步守门测试。

校验 config/seat_universe.yaml 与 README「当前席位分组」段落一致，
防止 yaml 与文档再次三路漂移（2026-10-03 重构前曾发生）。
"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import ts_config  # noqa: E402

README = Path(__file__).resolve().parents[1] / "README.md"
README_TEXT = README.read_text(encoding="utf-8")


def _readme_group_line(label: str) -> str:
    pattern = rf"^- {label}：(.+)$"
    match = re.search(pattern, README_TEXT, flags=re.MULTILINE)
    if not match:
        raise AssertionError(f"README 缺少「{label}」分组行")
    body = match.group(1)
    # 去掉行内备注（分号后的说明文字）
    return body.split("；")[0]


def _readme_names(label: str) -> list[str]:
    return [name.strip() for name in _readme_group_line(label).split("、") if name.strip()]


class SeatUniverseSyncTests(unittest.TestCase):
    def test_readme_domestic_matches_yaml(self):
        self.assertEqual(_readme_names("内资"), ts_config.domestic_brokers())

    def test_readme_foreign_matches_yaml(self):
        self.assertEqual(_readme_names("外资"), ts_config.foreign_brokers())

    def test_readme_family_matches_yaml(self):
        self.assertEqual(_readme_names("家人"), ts_config.family_brokers())

    def test_yaml_is_nonempty_and_deduplicated(self):
        for names in ts_config.seat_groups().values():
            self.assertTrue(names, "分组名单不得为空")
            self.assertEqual(len(names), len(set(names)), "分组名单不得有重复")

    def test_seat_flow_subset_is_deduplicated(self):
        flow = ts_config.seat_flow_brokers()
        self.assertEqual(len(flow), len(set(flow)))

    def test_exclusion_pipelines_are_frozen_sets(self):
        for pipeline in ts_config.PIPELINES:
            excluded = ts_config.excluded_symbols(pipeline)
            self.assertIsInstance(excluded, frozenset)
            self.assertTrue(excluded)

    def test_so_excluded_from_both_futures_pipelines(self):
        """2026-11-17 用户确认不关注 SO：行情与席位两条链路都不得再取、再等。

        这条与 SC/EC「行情保留、席位排除」的口径不同，是「不进本站宇宙」，
        因此允许两条链路同时排除；改动此处必须先拿到用户确认。
        """
        for pipeline in ("fiona_market_quotes", "fiona_seat_rankings"):
            self.assertIn("SO", ts_config.excluded_symbols(pipeline))

    def test_li_excluded_from_both_futures_pipelines(self):
        """2026-11-27 用户确认「LI 也列入两条链路排除，维持 58」。

        LI（氢氧化锂，2026-11-26 上市）源端无会员持仓（11-20～11-27 全 total=0）、
        亦无板块映射，若不排除会把席位等待门槛从 56 抬到 57 而快照宇宙仍是 58。
        与 SO 同属「不进本站宇宙」，改回前必须先拿到用户确认。
        """
        for pipeline in ("fiona_market_quotes", "fiona_seat_rankings"):
            self.assertIn("LI", ts_config.excluded_symbols(pipeline))

    def test_cm_excluded_from_both_futures_pipelines(self):
        """2026-12-20 用户确认「按 SO/LI 先例，CM 列入排除集」（选 1）。

        CM（瓦楞原纸，2026-12-18 上市首日）当日行情宇宙 58→59，源端会员持仓 total=0
        （同所 RB 180 行正常，非整所延迟）、无板块映射（归「其他商品」被过滤，快照仍 58），
        席位门槛被抬到 56 而覆盖 55 → daily-wait 卡 55/56。与 SO/LI 同属「不进本站宇宙」，
        改回前必须先拿到用户确认。
        """
        for pipeline in ("fiona_market_quotes", "fiona_seat_rankings"):
            self.assertIn("CM", ts_config.excluded_symbols(pipeline))

    def test_yaml_mentions_single_source_rule(self):
        self.assertIn("唯一权威源", README_TEXT)

    def test_quote_only_not_overlapping_unpublished_board(self):
        """quote_only 与 SEAT_BOARD_UNPUBLISHED 不得重叠（2026-11-19 席位翻倍事故）。

        重叠时 build_research_dashboard 会把该品种的持仓行取两遍：rankings_rows 已含
        fiona 主力持仓行，unpublished_extra 再从机构 contract_rows 追加同一批行，
        席位数字直接翻倍（实测国泰君安 BZ 多单 4039 → 8078）。BZ 于 2026-11-19 源端恢复后
        已从两个集合同时移出，此测试防止再次叠加。
        """
        import build_research_dashboard as dashboard

        overlap = set(ts_config.quote_only_varieties()) & set(dashboard.SEAT_BOARD_UNPUBLISHED)
        self.assertEqual(overlap, set(), f"两处口径重叠会重复计数: {sorted(overlap)}")


if __name__ == "__main__":
    unittest.main()
