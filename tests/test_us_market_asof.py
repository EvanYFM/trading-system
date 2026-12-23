# -*- coding: utf-8 -*-
"""历史日回放（--date）的回归护栏（2026-11-05 新增）。

设计前提：脚本内所有下游计算都以「序列末点」为当期（ret_n 取 series[-1]、
均线/新高新低取 closes[-n:]、分位取 pts[-1]、VIX 期限结构比两条序列末点）。
因此回放的正确性等价于一条性质：**每个取数出口都按 as-of 截断**。
本测试锁住截断语义本身，以及「截断后当期 = as-of 当日」这一推论。

不联网：只测纯函数与已构造序列。
"""
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_us_market_daily as us  # noqa: E402

CN_TZ = timezone(timedelta(hours=8))


def series(*rows):
    return [(d, float(v)) for d, v in rows]


class AsOfTruncateTests(unittest.TestCase):
    def setUp(self):
        self._orig = us.AS_OF

    def tearDown(self):
        us.AS_OF = self._orig

    def test_truncate_drops_points_after_as_of(self):
        us.AS_OF = "2026-11-03"
        s = series(("2026-11-02", 100), ("2026-11-03", 101), ("2026-11-04", 105))
        self.assertEqual(us.as_of_truncate(s), [("2026-11-02", 100.0), ("2026-11-03", 101.0)])

    def test_truncate_keeps_boundary_day(self):
        # 含等号：as-of 当日的收盘价必须保留，否则当期会退回前一日
        us.AS_OF = "2026-11-03"
        s = series(("2026-11-02", 100), ("2026-11-03", 101))
        self.assertEqual(len(us.as_of_truncate(s)), 2)
        self.assertEqual(us.as_of_truncate(s)[-1][0], "2026-11-03")

    def test_truncate_is_noop_when_as_of_unset(self):
        us.AS_OF = None
        s = series(("2026-11-02", 100), ("2026-11-04", 105))
        self.assertEqual(us.as_of_truncate(s), s)

    def test_truncate_handles_empty(self):
        us.AS_OF = "2026-11-03"
        self.assertEqual(us.as_of_truncate([]), [])

    def test_as_of_before_all_points_yields_empty(self):
        us.AS_OF = "2026-10-01"
        s = series(("2026-11-02", 100), ("2026-11-04", 105))
        self.assertEqual(us.as_of_truncate(s), [])

    def test_current_point_becomes_as_of_after_truncate(self):
        # 关键推论：截断后 ret_n / ticker_block 的「当期」落到 as-of 而非最新日
        full = series(("2026-10-30", 100), ("2026-11-02", 101), ("2026-11-03", 102), ("2026-11-04", 110))
        us.AS_OF = "2026-11-03"
        cut = us.as_of_truncate(full)
        self.assertEqual(us.ret_n(cut, 1), 0.99)          # 102/101−1
        self.assertEqual(us.ticker_block(cut, None)["price"], 102.0)
        self.assertEqual(us.ret_n(full, 1), 7.84)          # 未截断时是 110/102−1，两者必须不同

    def test_anchor_uses_as_of_midnight(self):
        us.AS_OF = "2026-11-03"
        self.assertEqual(us.as_of_anchor().strftime("%Y-%m-%d %H:%M"), "2026-11-03 00:00")
        self.assertEqual(us.as_of_anchor().utcoffset(), timedelta(hours=8))

    def test_anchor_falls_back_to_now(self):
        us.AS_OF = None
        delta = abs((us.as_of_anchor() - datetime.now(CN_TZ)).total_seconds())
        self.assertLess(delta, 5)


class AcmDateParseTests(unittest.TestCase):
    def test_text_formats(self):
        self.assertEqual(us._acm_date("03-Nov-2026"), "2026-11-03")
        self.assertEqual(us._acm_date("2026-11-03"), "2026-11-03")
        self.assertEqual(us._acm_date("11/03/2026"), "2026-11-03")

    def test_excel_serial(self):
        # 2026-11-03 的 Excel 序列号
        serial = (datetime(2026, 11, 3) - datetime(1899, 12, 30)).days
        self.assertEqual(us._acm_date(float(serial)), "2026-11-03")

    def test_garbage_returns_none(self):
        self.assertIsNone(us._acm_date("n/a"))


class CurveTruncateTests(unittest.TestCase):
    def setUp(self):
        self._orig = us.AS_OF

    def tearDown(self):
        us.AS_OF = self._orig

    def test_curve_on_or_before_respects_truncated_dict(self):
        # treasury_curve_csv 的键是 MM/DD/YYYY；截断后 max() 即 as-of 当日
        us.AS_OF = "2026-11-03"
        curves = {"11/02/2026": {"10 Yr": 4.95}, "11/03/2026": {"10 Yr": 4.92},
                  "11/04/2026": {"10 Yr": 4.90}}
        cut = datetime.strptime(us.AS_OF, "%Y-%m-%d")
        kept = {k: v for k, v in curves.items()
                if datetime.strptime(k, "%m/%d/%Y") <= cut}
        latest = max(kept, key=lambda k: datetime.strptime(k, "%m/%d/%Y"))
        self.assertEqual(latest, "11/03/2026")
        self.assertEqual(kept[latest]["10 Yr"], 4.92)


class TrailingCloseFillTests(unittest.TestCase):
    """当日日线 close=null 的回填护栏（2026-11-12 新增）。

    背景：Yahoo 在收盘后数小时仍可能给 ETF/个股返回 close=null 的当日空棒，而指数已有值。
    上游 `if c is None: continue` 会静默丢掉这条空棒，使 d1/d5 与整段广度退化成
    「昨天相对前天」，但快照 date 仍写今天 —— 不报错、不写 notes，属最危险的一类静默错数。
    这里锁住回填的四个边界：只在「同日 + 已收盘 + meta 有价」时补，其余一律不补。
    """

    BAR = int(datetime(2026, 11, 11, 14, 30, tzinfo=timezone.utc).timestamp())
    CLOSE = int(datetime(2026, 11, 11, 21, 0, tzinfo=timezone.utc).timestamp())

    def _meta(self, rmt=None, px=759.81, end=None):
        return {"regularMarketPrice": px, "regularMarketTime": self.CLOSE if rmt is None else rmt,
                "currentTradingPeriod": {"regular": {"end": self.CLOSE if end is None else end}}}

    def test_fills_null_trailing_bar_after_close(self):
        out = us.fill_trailing_close([self.BAR], [None], self._meta())
        self.assertEqual(out, [759.81])

    def test_keeps_existing_close_untouched(self):
        out = us.fill_trailing_close([self.BAR], [749.92], self._meta(px=999.0))
        self.assertEqual(out, [749.92])

    def test_skips_intraday_when_session_not_closed(self):
        # 盘中（13:00 ET）不得把未收盘价当收盘价
        out = us.fill_trailing_close([self.BAR], [None], self._meta(rmt=self.CLOSE - 3 * 3600))
        self.assertEqual(out, [None])

    def test_skips_when_meta_date_differs(self):
        out = us.fill_trailing_close([self.BAR], [None],
                                     self._meta(rmt=int(datetime(2026, 11, 10, 21, 0,
                                                                 tzinfo=timezone.utc).timestamp())))
        self.assertEqual(out, [None])

    def test_fills_prev_session_when_period_points_to_next_day(self):
        # 次日盘前：currentTradingPeriod.regular 已指向下一交易日，rmt 早于该 end；
        # 但空棒与 rmt 同日且已过 16:00 ET，必须仍回填（2026-12-23 实测：否则丢 12-22 整根）
        out = us.fill_trailing_close([self.BAR], [None],
                                     self._meta(end=self.CLOSE + 24 * 3600))
        self.assertEqual(out, [759.81])

    def test_skips_without_meta_price(self):
        self.assertEqual(us.fill_trailing_close([self.BAR], [None], {"regularMarketTime": self.CLOSE}), [None])
        self.assertEqual(us.fill_trailing_close([self.BAR], [None], {}), [None])

    def test_open_end_timestamp_is_immutable(self):
        closes = [None]
        us.fill_trailing_close([self.BAR], closes, self._meta())
        self.assertEqual(closes, [None])


if __name__ == "__main__":
    unittest.main()
