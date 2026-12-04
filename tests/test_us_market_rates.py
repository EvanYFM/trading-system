# -*- coding: utf-8 -*-
"""财政部收益率曲线的 XML 源与键名映射（2026-12-04）。

背景：CSV 导出端点整体 404，改用同一站点的 XML feed（实测 200）。
XML 的期限字段是 BC_10YEAR，而下游只认 "10 Yr"——映射错了不会报错，
只会让 real10 恒为 None（12-04 之前就是这样，键写成 "10 YR" 大写 R）。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402

FIXTURE = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata"
      xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices">
  <entry><content type="application/xml"><m:properties>
    <d:NEW_DATE>2026-12-02T00:00:00</d:NEW_DATE>
    <d:BC_2YEAR>4.85</d:BC_2YEAR>
    <d:BC_10YEAR>5.07</d:BC_10YEAR>
    <d:BC_30YEAR>5.41</d:BC_30YEAR>
  </m:properties></content></entry>
  <entry><content type="application/xml"><m:properties>
    <d:NEW_DATE>2026-12-03T00:00:00</d:NEW_DATE>
    <d:BC_2YEAR>4.86</d:BC_2YEAR>
    <d:BC_10YEAR>5.08</d:BC_10YEAR>
    <d:BC_30YEAR>5.42</d:BC_30YEAR>
  </m:properties></content></entry>
</feed>
"""

REAL_FIXTURE = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata"
      xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices">
  <entry><content type="application/xml"><m:properties>
    <d:NEW_DATE>2026-12-03T00:00:00</d:NEW_DATE>
    <d:TC_5YEAR>2.77</d:TC_5YEAR>
    <d:TC_10YEAR>2.95</d:TC_10YEAR>
  </m:properties></content></entry>
</feed>
"""


class TenorMapTests(unittest.TestCase):
    def test_nominal_map_covers_key_points(self):
        for k in ("BC_1MONTH", "BC_3MONTH", "BC_2YEAR", "BC_10YEAR", "BC_30YEAR"):
            self.assertIn(k, us._XML_NOM_TENOR)

    def test_tenor_keys_use_lowercase_r(self):
        # 12-04 的 bug：代码取 "10 YR"，实际键是 "10 Yr" → real10 恒为 None
        vals = set(us._XML_NOM_TENOR.values()) | set(us._XML_REAL_TENOR.values())
        self.assertIn("10 Yr", vals)
        self.assertNotIn("10 YR", vals)

    def test_real_map_has_no_short_tenors(self):
        # TIPS 曲线只有 5 年以上，短端没有实际收益率
        self.assertNotIn("1 Mo", set(us._XML_REAL_TENOR.values()))
        self.assertIn("5 Yr", set(us._XML_REAL_TENOR.values()))


class XmlParseTests(unittest.TestCase):
    def _parse(self, xml: str, real: bool = False):
        orig = us.http_get
        us.http_get = lambda url, **kw: xml.encode("utf-8")
        try:
            return us.treasury_curve_xml(2026, real=real)
        finally:
            us.http_get = orig

    def test_parses_dates_and_tenors(self):
        out = self._parse(FIXTURE)
        self.assertIn("12/03/2026", out)
        self.assertEqual(out["12/03/2026"]["10 Yr"], 5.08)
        self.assertEqual(out["12/03/2026"]["2 Yr"], 4.86)

    def test_sorted_dates_both_present(self):
        out = self._parse(FIXTURE)
        self.assertEqual(sorted(out), ["12/02/2026", "12/03/2026"])

    def test_real_curve_uses_tc_fields(self):
        out = self._parse(REAL_FIXTURE, real=True)
        self.assertEqual(out["12/03/2026"]["10 Yr"], 2.95)

    def test_skips_entries_without_date(self):
        bad = FIXTURE.replace("<d:NEW_DATE>2026-12-02T00:00:00</d:NEW_DATE>", "")
        out = self._parse(bad)
        self.assertNotIn("12/02/2026", out)
        self.assertIn("12/03/2026", out)


if __name__ == "__main__":
    unittest.main()
