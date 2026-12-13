# -*- coding: utf-8 -*-
"""估值回退通道测试（2026-11-25）。

背景：multpl 直连在本机已不可用——直连超时、走本地代理 TLS 握手被拒
（schannel 35 / python UNEXPECTED_EOF_WHILE_READING），2026-11-24 快照因此整段
valuation 为 null。回退方案是用文本代理（r.jina.ai）取回 multpl 的**同一张月表**：
同一数据源、同一序列，只换传输通道，所以 10 年分位与 hist 必须保持连续。

这组测试固定四件事：
1. 两种传输的解析结果等价（HTML 表格 ↔ Markdown 表格），† 估算标记随单元格走；
2. 直连失败时确实走回退，且 transport 如实标注；
3. 解析出的月度点不足 120（残页）时不得照算「10 年分位」，必须换通道；
4. 两条通道都失败时返回 None（降级到「—」，不伪造数值）。
"""
import json
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as fetch  # noqa: E402

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# 从 2016-01 起 n 个月，最后一期为 latest；用来满足 MIN_PE_POINTS
N_MONTHS = 130


def _dates(n=N_MONTHS):
    out, y, m = [], 2016, 1
    for _ in range(n):
        out.append((MONTHS[m - 1], y))
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return out


def _md_series(base=20.0, latest=24.69, n=N_MONTHS, tail=None):
    rows = [f"| {mon} 1, {yr} | {base} |" for mon, yr in _dates(n)]
    mon, yr = _dates(n)[-1]
    rows[-1] = f"| {mon} 1, {yr} | {latest} |"
    if tail:
        rows.append(tail)
    return ("Title: S&P 500 PE Ratio by Month\n\nMarkdown Content:\n\u2020 Estimate\n\n"
            "| Date | Value |\n| --- | --- |\n" + "\n".join(rows) + "\n\nBack to top\n")


def _html_series(base=20.0, latest=24.69, n=N_MONTHS):
    dates = _dates(n)
    cells = "".join(f"<tr><td>{mon} 1, {yr}</td><td>&#x2002;{base}</td></tr>"
                    for mon, yr in dates[:-1])
    mon, yr = dates[-1]
    cells += f"<tr><td>{mon} 1, {yr}</td><td>&#x2002;&#x2020; {latest}</td></tr>"
    return f"<html><body><table><tr><th>Date</th><th>Value</th></tr>{cells}</table></body></html>"


HTML_SMALL = """<html><body><table>
<tr><th>Date</th><th>Value</th></tr>
<tr><td>Nov 23, 2026</td><td>&#x2002;† 24.69</td></tr>
<tr><td>Nov 1, 2026</td><td>&#x2002;† 25.73</td></tr>
<tr><td>Oct 1, 2026</td><td>&#x2002;26.16</td></tr>
</table></body></html>"""

MD_SMALL = """Title: S&P 500 PE Ratio by Month

URL Source: https://www.multpl.com/s-p-500-pe-ratio/table/by-month

Markdown Content:
\u2020 Estimate

| Date | Value |
| --- | --- |
| Nov 23, 2026 | \u2020 24.69 |
| Nov 1, 2026 | \u2020 25.73 |
| Oct 1, 2026 | 26.16 |

Back to top
"""


class ValuationParserTests(unittest.TestCase):
    def test_html_and_markdown_agree(self):
        a = fetch._multpl_points_html(HTML_SMALL)
        b = fetch._multpl_points_markdown(MD_SMALL)
        self.assertEqual(a, b, "两种传输解析出的序列必须逐条相同")
        self.assertEqual([p[1] for p in a], [24.69, 25.73, 26.16])

    def test_estimate_flag_tracks_cell(self):
        pts = {d: (v, est) for d, v, est in fetch._multpl_points_html(HTML_SMALL)}
        self.assertTrue(pts["2026-11-23"][1], "带 † 的最新一期应标为估算值")
        self.assertFalse(pts["2026-10-01"][1], "无 † 的历史月不应标为估算值")

    def test_markdown_ignores_non_table_lines(self):
        pts = fetch._multpl_points_markdown(MD_SMALL)
        self.assertEqual(len(pts), 3, "标题/说明/表头/分隔行都必须跳过")


class ValuationFallbackTests(unittest.TestCase):
    def setUp(self):
        self._as_of = fetch.AS_OF
        fetch.AS_OF = None

    def tearDown(self):
        fetch.AS_OF = self._as_of

    def test_falls_back_to_reader_when_direct_fails(self):
        def fake_get(url, **kw):
            if url == fetch.MULTPL_URL:
                raise RuntimeError("direct blocked")
            self.assertTrue(url.startswith(fetch.READER_PREFIX), f"回退目标应为文本代理，实得 {url}")
            return _md_series().encode("utf-8")

        with mock.patch.object(fetch, "http_get", side_effect=fake_get):
            v = fetch.build_valuation(2.79)
        self.assertIsNotNone(v)
        self.assertEqual(v["transport"], "reader")
        self.assertEqual(v["source"], "multpl")
        self.assertEqual(v["pe"], 24.69)
        self.assertEqual(v["pe_date"], "2026-10-01")
        self.assertEqual(v["earnings_yield"], 4.05)
        self.assertEqual(v["erp_vs_real"], 1.26)
        self.assertIn("文本代理", v["note"])

    def test_direct_path_keeps_transport_direct(self):
        with mock.patch.object(fetch, "http_get", return_value=_html_series().encode("utf-8")):
            v = fetch.build_valuation(2.79)
        self.assertEqual(v["transport"], "direct")
        self.assertNotIn("文本代理", v["note"])

    def test_truncated_page_is_rejected_and_falls_back(self):
        """直连只回一行（残页）时不得照算 10 年分位，必须换通道。"""
        def fake_get(url, **kw):
            if url == fetch.MULTPL_URL:
                return HTML_SMALL.encode("utf-8")
            return _md_series().encode("utf-8")

        with mock.patch.object(fetch, "http_get", side_effect=fake_get):
            v = fetch.build_valuation(2.79)
        self.assertEqual(v["transport"], "reader", "残页应被判为不可用并回退")
        self.assertEqual(len(v["hist"]), 120)

    def test_both_channels_fail_returns_none(self):
        with mock.patch.object(fetch, "http_get", side_effect=RuntimeError("no route")):
            v = fetch.build_valuation(2.79)
        self.assertIsNone(v, "两条通道都失败必须降级为 None，不得伪造数值")

    def test_as_of_truncates_to_replay_date(self):
        md = _md_series(tail="| Dec 1, 2026 | 23.10 |")
        fetch.AS_OF = "2026-10-31"
        with mock.patch.object(fetch, "http_get", side_effect=lambda u, **k: (
                (_ for _ in ()).throw(RuntimeError("x")) if u == fetch.MULTPL_URL else md.encode("utf-8"))):
            v = fetch.build_valuation(2.79)
        self.assertEqual(v["pe_date"], "2026-10-01", "as-of 截断后不得取到未来月份")
        self.assertEqual(v["pe"], 24.69)

    def test_percentile_uses_trailing_120(self):
        # 前 129 个月 20，最新 30 → 分位 100%，hist 截到 120 条
        with mock.patch.object(fetch, "http_get", side_effect=lambda u, **k: (
                (_ for _ in ()).throw(RuntimeError("x")) if u == fetch.MULTPL_URL
                else _md_series(base=20.0, latest=30.0).encode("utf-8"))):
            v = fetch.build_valuation(2.79)
        self.assertEqual(v["pe_pct10y"], 100.0)
        self.assertEqual(len(v["hist"]), 120)
        self.assertEqual(v["pe"], 30.0)


class ValuationContinuityTests(unittest.TestCase):
    """回退取到的历史必须与最近一份含估值的快照逐月一致（同源连续性）。"""

    def test_matches_last_published_valuation_if_available(self):
        deploy = ROOT.parent / "futures-workstation"
        if not (deploy / "us-market/data/snapshots").is_dir():
            deploy = ROOT.parent / "futures-workstation-deploy2"
        snap_dir = deploy / "us-market" / "data" / "snapshots"
        if not snap_dir.exists():
            self.skipTest("部署仓不在同级目录，跳过连续性对照")
        prev = None
        for p in sorted(snap_dir.glob("2026*.json"), reverse=True):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if data.get("valuation"):
                prev = data["valuation"]
                break
        if not prev:
            self.skipTest("档案里没有可对照的估值块")

        # 先真实取一次文本代理内容（这一跳不在 mock 内），再让直连在 mock 里失败
        try:
            reader_txt = fetch.http_get(fetch.READER_PREFIX + fetch.MULTPL_URL,
                                        timeout=45, retries=1).decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"文本代理不可用，跳过在线连续性对照：{e}")

        def fake_get(url, **kw):
            if url == fetch.MULTPL_URL:
                raise RuntimeError("direct blocked")
            return reader_txt.encode("utf-8")

        old_as_of = fetch.AS_OF
        fetch.AS_OF = None
        try:
            with mock.patch.object(fetch, "http_get", side_effect=fake_get):
                cur = fetch.build_valuation(prev.get("real10"))
        finally:
            fetch.AS_OF = old_as_of
        self.assertIsNotNone(cur)

        old = {p["date"]: p["pe"] for p in prev["hist"]}
        new = {p["date"]: p["pe"] for p in cur["hist"]}
        common = sorted(set(old) & set(new))
        self.assertGreaterEqual(len(common), 60, "重叠月份过少，无法证明同源")
        drift = [(d, old[d], new[d]) for d in common if abs(old[d] - new[d]) > 1e-9]
        self.assertEqual(drift, [], f"同一 multpl 序列不应出现数值漂移：{drift[:5]}")


if __name__ == "__main__":
    unittest.main()
