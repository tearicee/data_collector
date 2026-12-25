"""download_taifex_daily 單元測試。執行：cd taifex && ../.venv/bin/python -m unittest test_download_taifex_daily"""
import tempfile
import unittest
from datetime import date
from pathlib import Path

import download_taifex_daily as m

FUT_HEAD = "\ufeff交易日期,商品代號,到期月份(週別),成交時間,成交價格,成交數量(B+S),近月價格,遠月價格,開盤集合競價\r\n"
OPT_HEAD = "\ufeff交易日期,商品代號,履約價格,到期月份(週別),買賣權別,成交時間,成交價格,成交數量(BorS),開盤集合競價\r\n"


def fut_body(day, prev, n=1):
    return (f"{prev},TX,202701,150000,37500,2,,, \r\n"
            + f"{day},CAF,202701,084500,190,6,,,*\r\n" * n)


def opt_body(day, prev):
    return f"{prev},TXO,32400,202612F4,P,235124,2.9,1, \r\n{day},CCO,77.5,202612W5,P,093107,0.66,5,*\r\n"


class FakeApi:
    """依序回傳每次呼叫該給的交易日 (最後一個重複用)。"""

    def __init__(self, days, rows=1):
        self.days, self.rows, self.calls = list(days), rows, []

    def __call__(self, product, dest):
        self.calls.append(product.name)
        n = sum(1 for c in self.calls if c == product.name) - 1
        day = self.days[min(n, len(self.days) - 1)]
        if isinstance(day, Exception):
            raise day
        d, prev = day.strftime("%Y%m%d"), "20261201"
        text = (FUT_HEAD + fut_body(d, prev, self.rows)) if product.name == "futures" else (OPT_HEAD + opt_body(d, prev))
        Path(dest).write_text(text, encoding="utf-8")


class LineFormatTest(unittest.TestCase):
    """期望值是 2026-12-24 原始 CSV 裡的實際列。"""

    def test_futures_lines(self):
        f = m._futures_line
        self.assertEqual(f(["20261224", "BTF", "202701", "123225", "4107", "10", "", "", " "]),
                         "20261224,BTF    ,202701     ,123225,4107,10,-,-, ")
        self.assertEqual(f(["20261224", "CAF", "202701", "084500", "190", "6", "", "", "*"]),
                         "20261224,CAF    ,202701     ,084500,190,6,-,-,*")
        self.assertEqual(f(["20261223", "MTX", "202612W5", "183217", "37516", "2", "", "", " "]),
                         "20261223,MTX    ,202612W5     ,183217,37516,2,-,-, ")
        self.assertEqual(f(["20261224", "CAF", "202701/202702", "085455", "0.5", "4", "188", "188.5", " "]),
                         "20261224,CAF    ,202701/202702,085455,.5,4,188,188.5, ")

    def test_options_lines(self):
        f = m._options_line
        self.assertEqual(
            f(["20261224", "CAO", "180", "202612W5", "P", "120518", "7.95", "5", " "]),
            "20261224   ,    CAO ,    180" + " " * 51 + ",    202612W5  ,    P     ,    120518  ,    7.95     ,    5,     ")
        self.assertEqual(
            f(["20261224", "TXO", "59800", "202703", "C", "084500", "11", "1", "*"]),
            "20261224   ,    TXO ,    59800" + " " * 49 + ",    202703  ,    C     ,    084500  ,    11       ,    1,    *")

    def test_num(self):
        self.assertEqual([m._num(x) for x in ["0.5", "-0.5", "10.5", "0", "", " 7 "]],
                         [".5", "-.5", "10.5", "0", "", "7"])


class ConvertTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_trading_day_is_latest_date_and_output_is_big5_crlf(self):
        src, dest = self.tmp / "a", self.tmp / "b"
        src.write_text(FUT_HEAD + fut_body("20261224", "20261223", 2), encoding="utf-8")
        day, rows = m.convert(m.PRODUCTS["futures"], src, dest)
        self.assertEqual((day, rows), (date(2026, 12, 24), 3))
        lines = dest.read_bytes().decode("big5").split("\r\n")
        self.assertEqual(lines[0], m.PRODUCTS["futures"].out_header[0])
        self.assertEqual(lines[1], "20261223,TX     ,202701     ,150000,37500,2,-,-, ")
        self.assertEqual(lines[-1], "")

    def test_header_change_is_an_error(self):
        src = self.tmp / "a"
        src.write_text(FUT_HEAD.replace("近月價格", "近月") + fut_body("20261224", "20261223"), encoding="utf-8")
        with self.assertRaises(m.FetchError):
            m.convert(m.PRODUCTS["futures"], src, self.tmp / "b")

    def test_html_or_empty_is_an_error(self):
        src = self.tmp / "a"
        for text in ["<!DOCTYPE html><html>Just a moment...</html>", FUT_HEAD]:
            src.write_text(text, encoding="utf-8")
            with self.assertRaises(m.FetchError):
                m.convert(m.PRODUCTS["futures"], src, self.tmp / "b")


class ExpectedDayTest(unittest.TestCase):
    def test_weekday_fallback_without_calendar(self):
        self.assertEqual(m.expected_trading_day(date(2026, 12, 28), None), date(2026, 12, 25))   # 週一 -> 上週五
        self.assertEqual(m.expected_trading_day(date(2026, 12, 26), None), date(2026, 12, 25))   # 週六

    def test_calendar_holiday_and_unscheduled_closure(self):
        cal = {date(2026, 10, 21), date(2026, 10, 22), date(2026, 10, 23), date(2026, 10, 27)}
        # 10/26 行事曆沒有 (假日)、10/23 是臨時休市清單裡的颱風假
        self.assertEqual(m.expected_trading_day(date(2026, 10, 27), cal), date(2026, 10, 22))


class RunTest(unittest.TestCase):
    TODAY = date(2026, 12, 26)          # 週六，應有交易日 12/25
    EXP = date(2026, 12, 25)

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.sleeps = []
        self.clock = 0.0

    def run_it(self, api, max_wait=30, poll=10):
        def sleep(s):
            self.sleeps.append(s)
            self.clock += s
        return m.run(self.root, self.TODAY, None, max_wait, poll, fetch=api, sleep=sleep, now=lambda: self.clock)

    def exists(self, kind, d):
        return m.out_path(m.PRODUCTS[kind], d, self.root).exists()

    def test_fresh_data_saved(self):
        self.assertEqual(self.run_it(FakeApi([self.EXP])), 0)
        self.assertTrue(self.exists("futures", self.EXP) and self.exists("options", self.EXP))
        self.assertEqual(self.sleeps, [])
        self.assertEqual(list(self.root.glob("*/.*")), [])           # 暫存檔清掉了

    def test_waits_until_api_updates(self):
        api = FakeApi([date(2026, 12, 24), date(2026, 12, 24), self.EXP])
        self.assertEqual(self.run_it(api), 0)
        self.assertEqual(self.sleeps, [600, 600])
        self.assertTrue(self.exists("futures", self.EXP) and self.exists("futures", date(2026, 12, 24)))

    def test_still_stale_after_deadline_fails(self):
        self.assertEqual(self.run_it(FakeApi([date(2026, 12, 24)]), max_wait=20), 1)
        self.assertEqual(self.sleeps, [600, 600])
        self.assertFalse(self.exists("futures", self.EXP))

    def test_no_request_when_files_already_there(self):
        self.run_it(FakeApi([self.EXP]))
        api = FakeApi([self.EXP])
        self.assertEqual(self.run_it(api), 0)
        self.assertEqual(api.calls, [])

    def test_fetch_error_fails_without_waiting(self):
        self.assertEqual(self.run_it(FakeApi([m.FetchError("被 Cloudflare 挑戰擋住")])), 1)
        self.assertEqual(self.sleeps, [])

    def test_newer_than_expected_is_reported_as_failure_but_saved(self):
        self.assertEqual(self.run_it(FakeApi([date(2026, 12, 28)])), 1)
        self.assertTrue(self.exists("futures", date(2026, 12, 28)))

    def test_does_not_overwrite_bigger_existing_file(self):
        p = m.PRODUCTS["futures"]
        m.download_latest(p, self.root, FakeApi([self.EXP], rows=5))
        before = m.out_path(p, self.EXP, self.root).read_bytes()
        with self.assertRaises(m.FetchError):
            m.download_latest(p, self.root, FakeApi([self.EXP], rows=1))
        self.assertEqual(m.out_path(p, self.EXP, self.root).read_bytes(), before)
        self.assertEqual(m.download_latest(p, self.root, FakeApi([self.EXP], rows=5))[2], "same")
        self.assertEqual(m.download_latest(p, self.root, FakeApi([self.EXP], rows=9))[2], "replaced")


if __name__ == "__main__":
    unittest.main()
