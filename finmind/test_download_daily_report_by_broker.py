"""download_daily_report_by_broker 單元測試。執行：cd finmind && ../.venv/bin/python -m unittest test_download_daily_report_by_broker"""
import tempfile
import unittest
from pathlib import Path

import pandas as pd

import download_daily_report_by_broker as m

DS = "TaiwanStockWarrantTradingDailyReport"
D = "2026-09-30"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        m.OUT_ROOT = self.tmp
        m.PRICE_ROOT = self.tmp / "TaiwanStockPrice"
        m.LOG_FILE = self.tmp / "log.txt"
        m.REQUEST_DELAY = m.MIN_REQUEST_INTERVAL = 0
        self.responses = {}          # broker -> list of (rows, status)，依呼叫次序取用
        self.calls = []
        m.api_get = self.fake_api

    def fake_api(self, session, token, url, params, blackout=None):
        sid = params["securities_trader_id"]
        self.calls.append(sid)
        seq = self.responses[sid]
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def rows(self, sid, warrants):
        return [{"securities_trader": "x", "price": 1.0, "buy": 1000, "sell": 0,
                 "securities_trader_id": sid, "stock_id": w, "date": D} for w in warrants], "ok"

    def price(self, traded):
        f = m.PRICE_ROOT / D[:4] / f"TaiwanStockPrice_{D}.parquet"
        f.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"stock_id": list(traded) + ["2330", "00631L", "712345"],
                      "Trading_Volume": [1000] * len(traded) + [5, 5, 5]}).to_parquet(f)

    def run_day(self, refresh=False):
        return m.download_one_date(None, "t", "u", DS, D, sorted(self.responses), None, refresh, [0])

    def dest(self):
        return m.out_path(DS, D)


class CoverageTest(Base):
    def test_only_listed_warrants_count(self):
        self.price(["030001", "030002", "08123P"])
        self.assertAlmostEqual(m.coverage(DS, D, ["030001", "08123P", "712345"]), 2 / 3)
        self.assertEqual(m.coverage("TaiwanStockTradingDailyReport", D, ["2330"]), 1.0)

    def test_no_price_file(self):
        self.assertIsNone(m.coverage(DS, D, ["030001"]))


class DownloadTest(Base):
    def test_complete_day(self):
        self.price(["030001", "030002"])
        self.responses = {"A": [self.rows("A", ["030001"])], "B": [self.rows("B", ["030002"])], "C": [([], "nodata")]}
        self.assertEqual(self.run_day(), "ok")
        self.assertTrue(self.dest().exists())
        self.assertFalse(m.incomplete_marker(self.dest()).exists())
        self.assertEqual(self.run_day(), "skip")

    def test_incomplete_day_is_marked_and_refetched_until_complete(self):
        self.price(["030001", "030002", "030003", "030004"])
        self.responses = {"A": [self.rows("A", ["030001"]), self.rows("A", ["030001", "030002", "030003", "030004"])]}
        self.assertEqual(self.run_day(), "incomplete")
        self.assertTrue(m.incomplete_marker(self.dest()).exists())
        self.assertEqual(len(pd.read_parquet(self.dest())), 1)
        self.assertEqual(self.run_day(), "ok")                    # 有標記 → 不跳過，重抓
        self.assertFalse(m.incomplete_marker(self.dest()).exists())
        self.assertEqual(len(pd.read_parquet(self.dest())), 4)

    def test_refetch_never_replaces_with_worse_data(self):
        self.price(["030001", "030002", "030003", "030004"])
        self.responses = {"A": [self.rows("A", ["030001", "030002"]), self.rows("A", ["030001"])]}
        self.assertEqual(self.run_day(), "incomplete")
        self.assertEqual(self.run_day(), "incomplete")
        self.assertEqual(len(pd.read_parquet(self.dest())), 2)    # 舊檔還在

    def test_failed_broker_is_retried(self):
        self.price(["030001", "030002"])
        self.responses = {"A": [self.rows("A", ["030001"])], "B": [(None, "fail"), self.rows("B", ["030002"])]}
        self.assertEqual(self.run_day(), "ok")
        self.assertEqual(self.calls, ["A", "B", "B"])

    def test_day_with_unrecoverable_broker_is_not_saved(self):
        self.price(["030001", "030002"])
        self.responses = {"A": [self.rows("A", ["030001"])], "B": [(None, "fail")]}
        self.assertEqual(self.run_day(), "fail")
        self.assertFalse(self.dest().exists())

    def test_holiday_all_nodata(self):
        self.responses = {"A": [([], "nodata")], "B": [([], "nodata")]}
        self.assertEqual(self.run_day(), "nodata")
        self.assertFalse(self.dest().exists())

    def test_no_price_file_is_saved_as_ok(self):
        self.responses = {"A": [self.rows("A", ["030001"])]}
        self.assertEqual(self.run_day(), "ok")


if __name__ == "__main__":
    unittest.main()
