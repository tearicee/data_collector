"""trading_day 單元測試。執行：cd common && ../.venv/bin/python -m unittest test_trading_day"""
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import pandas as pd

import trading_day as m


class Fake:
    """假的交易所回應：twse_days = 該月有成交的日期；tpex_days = 有上櫃行情的日期。"""

    def __init__(self, twse_days=(), tpex_days=(), taifex_date=None, down=()):
        self.twse_days, self.tpex_days, self.taifex_date, self.down = set(twse_days), set(tpex_days), taifex_date, down
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        if "twse.com.tw" in url:
            if "twse" in self.down:
                raise OSError("down")
            return {"stat": "OK", "data": [[f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"] for d in sorted(self.twse_days)]}
        if "tpex.org.tw" in url:
            if "tpex" in self.down:
                raise OSError("down")
            y, mo, dd = url.split("date=")[1].split("&")[0].split("/")
            n = 900 if date(int(y), int(mo), int(dd)) in self.tpex_days else 0
            return {"tables": [{"totalCount": n, "data": []}]}
        if "taifex" in url:
            if self.taifex_date is None:
                raise OSError("down")
            return [{"Date": self.taifex_date.strftime("%Y%m%d")}]
        raise AssertionError(url)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cal = self.tmp / "cal.parquet"
        # 行事曆：12/21~12/24、12/28、12/29 有開；12/25 (五) 是假日
        days = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29"]
        pd.DataFrame({"date": days}).to_parquet(self.cal)
        for sub in ("price", "taifex", "archive"):
            (self.tmp / sub).mkdir()

    def checker(self, now, fake):
        return m.TradingDayChecker(now=now, fetch=fake, calendar_file=self.cal, price_dir=self.tmp / "price",
                                   taifex_dir=self.tmp / "taifex", archive_dir=self.tmp / "archive")

    def touch(self, kind, d: date, name=None):
        if kind == "price":
            p = self.tmp / "price" / str(d.year) / f"TaiwanStockPrice_{d.isoformat()}.parquet"
        elif kind == "taifex":
            p = self.tmp / "taifex" / f"Daily_{d:%Y_%m_%d}.csv"
        else:
            p = self.tmp / "archive" / d.isoformat() / (name or "future_tick_TXFA7.parquet")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()


class CheckTest(Base):
    def test_scheduled_holiday_is_closed(self):
        fake = Fake(twse_days=[date(2026, 12, 24)])
        v = self.checker(datetime(2026, 12, 25, 16, 0), fake).check(date(2026, 12, 25))
        self.assertFalse(v.open)
        self.assertFalse(any("tpex" in u for u in fake.calls))        # 行事曆 + 證交所已足夠，不必再問櫃買

    def test_weekend_is_closed(self):
        self.assertFalse(self.checker(datetime(2026, 12, 28, 9, 0), Fake()).check(date(2026, 12, 26)).open)

    def test_local_evidence_short_circuits_network(self):
        self.touch("price", date(2026, 12, 24))
        fake = Fake()
        self.assertTrue(self.checker(datetime(2026, 12, 25, 16, 0), fake).check(date(2026, 12, 24)).open)
        self.assertEqual(fake.calls, [])

    def test_today_before_data_is_published_is_open(self):
        # 交易日 16:00：證交所、櫃買都還查不到今天 → 不能當成休市
        fake = Fake(twse_days=[date(2026, 12, 23)])
        v = self.checker(datetime(2026, 12, 24, 16, 0), fake).check(date(2026, 12, 24))
        self.assertTrue(v.open)

    def test_today_confirmed_by_twse(self):
        fake = Fake(twse_days=[date(2026, 12, 24)])
        self.assertTrue(self.checker(datetime(2026, 12, 24, 16, 0), fake).check(date(2026, 12, 24)).open)

    def test_typhoon_day_not_in_calendar_is_closed_when_two_sources_agree(self):
        # 12/22 行事曆說有開，但證交所、櫃買、自己的歸檔都沒有那天 (臨時休市)，而且之後的日子有資料
        self.touch("taifex", date(2026, 12, 23))
        fake = Fake(twse_days=[date(2026, 12, 21), date(2026, 12, 23)], tpex_days=[date(2026, 12, 23)])
        v = self.checker(datetime(2026, 12, 24, 16, 0), fake).check(date(2026, 12, 22))
        self.assertFalse(v.open)
        self.assertIn("臨時休市", v.reason)

    def test_one_negative_source_is_not_enough(self):
        # 只有證交所說沒有，其他來源都連不上／沒有 → 照常下載
        self.tmp.joinpath("archive").rmdir()
        fake = Fake(twse_days=[date(2026, 12, 21)], down=("tpex",))
        v = self.checker(datetime(2026, 12, 24, 16, 0), fake).check(date(2026, 12, 22))
        self.assertTrue(v.open)

    def test_makeup_day_missing_from_calendar_is_open_if_exchange_has_data(self):
        # 行事曆沒列 (當成休市)，但證交所有那天的成交 → 有開盤
        fake = Fake(twse_days=[date(2026, 12, 25)])
        self.assertTrue(self.checker(datetime(2026, 12, 28, 9, 0), fake).check(date(2026, 12, 25)).open)

    def test_night_only_archive_does_not_count(self):
        self.touch("archive", date(2026, 12, 25), "future_tick_TXFA7_night.parquet")
        c = self.checker(datetime(2026, 12, 28, 9, 0), Fake())
        self.assertIs(c.archive(date(2026, 12, 25)), False)

    def test_all_sources_down_falls_back_to_calendar(self):
        fake = Fake(down=("twse", "tpex"))
        c = self.checker(datetime(2026, 12, 25, 16, 0), fake)
        self.assertFalse(c.check(date(2026, 12, 25)).open)     # 行事曆假日
        self.assertTrue(c.check(date(2026, 12, 24)).open)      # 行事曆交易日、來源全掛 → 照常下載

    def test_filter_open_days_keeps_day_when_check_raises(self):
        class Boom:
            def check(self, d):
                raise RuntimeError("x")
        logs = []
        self.assertEqual(m.filter_open_days([date(2026, 12, 25)], logs.append, Boom()), [date(2026, 12, 25)])

    def test_filter_open_days(self):
        self.touch("price", date(2026, 12, 24))
        logs = []
        c = self.checker(datetime(2026, 12, 25, 16, 0), Fake(twse_days=[date(2026, 12, 24)]))
        self.assertEqual(m.filter_open_days([date(2026, 12, 25), date(2026, 12, 24)], logs.append, c), [date(2026, 12, 24)])
        self.assertTrue(any("2026-12-25" in x for x in logs))


if __name__ == "__main__":
    unittest.main()
