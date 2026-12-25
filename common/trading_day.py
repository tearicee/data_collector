#!/usr/bin/env python3
"""判斷某一天台股／期貨有沒有開盤 (多個來源交叉驗證)。

給「逐股票／逐券商」這種一天要打上千次 API 的下載器用：沒開盤的日子直接跳過，
不要對每檔股票各打一次才發現全部沒資料 (休市日逐筆 + 分 K + 兩種分點 ≈ 8,500 次白打，
而且 7 天視窗內每天都會重打一遍)。

來源 (每個來源回 True=有開盤 / False=確定沒開 / None=看不出來)：
  calendar  本機 FinMind TaiwanStockTradingDate 行事曆 + 臨時休市清單 (事先公布的假期)
  twse      證交所「每日市場成交資訊」FMTQIK：該月有成交的日期清單
  tpex      櫃買「上櫃股票每日收盤行情」：該日筆數
  taifex    期交所：本機 D:/Taifex/futures/Daily_<日期>.csv；當天則看 OpenAPI 期貨每日行情的日期
  archive   自己錄的行情歸檔 D:/data_archive/<日期>/ 有沒有日盤檔 (開收盤資料)
  price     本機 FinMind 日成交價檔 TaiwanStockPrice_<日期>.parquet 是否存在

判定 (寧可多打，不可漏抓)：
  1. 任何一個「實際資料」來源 (twse/tpex/taifex/archive/price) 說有開盤 → 有開盤
  2. 否則行事曆說休市 (含週末) → 休市
  3. 否則 (行事曆說有開、但還沒看到實際資料)：
     至少兩個實際資料來源明確說沒開 → 休市 (颱風假這類臨時休市)
     不然 → 當作有開盤 (資料可能只是還沒公布)

「明確說沒開」對過去的日期才成立；對今天，交易所要到收盤後才有資料，
所以今天 17:00 以前查不到一律算 None，不算 False。

CLI：
  python common/trading_day.py [YYYY-MM-DD]     # 印出判定與各來源；exit 0 有開盤、1 休市
"""
from __future__ import annotations

import json
import sys
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

DC_ROOT = Path(__file__).resolve().parent.parent
if str(DC_ROOT) not in sys.path:
    sys.path.insert(0, str(DC_ROOT))
from common import market_closures  # noqa: E402

CALENDAR_FILE = Path("/mnt/d/finmind_data/TaiwanStockTradingDate/TaiwanStockTradingDate.parquet")
PRICE_DIR = Path("/mnt/d/finmind_data/TaiwanStockPrice")
TAIFEX_DIR = Path("/mnt/d/Taifex/futures")
ARCHIVE_DIR = Path("/mnt/d/data_archive")

TWSE_FMTQIK = "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={ymd}&response=json"
TPEX_QUOTES = "https://www.tpex.org.tw/www/zh-tw/afterTrading/otc?date={y}/{m:02d}/{d:02d}&type=EW&response=json"
TAIFEX_DAILY = "https://openapi.taifex.com.tw/v1/DailyMarketReportFut"

TODAY_DATA_READY_HOUR = 17      # 今天的收盤資料，這個時間以後還查不到才算「沒開」
ACTUAL = ("twse", "tpex", "taifex", "archive", "price")


def _get_json(url: str, timeout: int = 20):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


@dataclass
class Verdict:
    day: date
    open: bool
    reason: str
    evidence: dict = field(default_factory=dict)

    def __str__(self) -> str:
        mark = {True: "有", False: "無", None: "?"}
        ev = " ".join(f"{k}={mark[v]}" for k, v in self.evidence.items())
        return f"{self.day} {'有開盤' if self.open else '休市'}：{self.reason} [{ev}]"


class TradingDayChecker:
    """同一次執行內快取行事曆與證交所的月份清單。fetch 可換成假的做測試。"""

    def __init__(self, now: datetime | None = None, fetch=_get_json,
                 calendar_file: Path = CALENDAR_FILE, price_dir: Path = PRICE_DIR,
                 taifex_dir: Path = TAIFEX_DIR, archive_dir: Path = ARCHIVE_DIR):
        self.now = now or datetime.now()
        self.fetch = fetch
        self.calendar_file, self.price_dir = calendar_file, price_dir
        self.taifex_dir, self.archive_dir = taifex_dir, archive_dir
        self._calendar: set[date] | None | bool = False        # False = 還沒讀
        self._twse_months: dict[str, set[date] | None] = {}
        self._taifex_today: date | None | bool = False

    # ---- 各來源 ----
    def _absent(self, d: date) -> bool | None:
        """查不到資料時：過去的日期算 False，今天要過了資料公布時間才算。"""
        today = self.now.date()
        if d < today:
            return False
        if d == today and self.now.hour >= TODAY_DATA_READY_HOUR:
            return False
        return None

    def calendar(self, d: date) -> bool | None:
        if self._calendar is False:
            try:
                import pandas as pd
                self._calendar = set(pd.to_datetime(pd.read_parquet(self.calendar_file)["date"]).dt.date)
            except Exception:  # noqa: BLE001
                self._calendar = None
        if market_closures.is_closure(d) or d.weekday() >= 5:
            return False
        cal = self._calendar
        if not cal or not (min(cal) <= d <= max(cal)):
            return None
        return d in cal

    def twse(self, d: date) -> bool | None:
        key = f"{d:%Y%m}"
        if key not in self._twse_months:
            try:
                j = self.fetch(TWSE_FMTQIK.format(ymd=f"{d:%Y%m}01"))
                days = set()
                for row in j.get("data") or []:
                    y, m, dd = str(row[0]).strip().split("/")
                    days.add(date(int(y) + 1911, int(m), int(dd)))
                # 整個月都沒資料時 stat 不是 OK；那也是明確的「這個月還沒有成交日」
                self._twse_months[key] = days if (j.get("stat") == "OK" or "沒有符合" in str(j.get("stat"))) else None
            except Exception:  # noqa: BLE001
                self._twse_months[key] = None
        days = self._twse_months[key]
        if days is None:
            return None
        return True if d in days else self._absent(d)

    def tpex(self, d: date) -> bool | None:
        try:
            j = self.fetch(TPEX_QUOTES.format(y=d.year, m=d.month, d=d.day))
            tables = j.get("tables") or []
            n = int(tables[0].get("totalCount", len(tables[0].get("data") or []))) if tables else 0
        except Exception:  # noqa: BLE001
            return None
        return True if n > 0 else self._absent(d)

    def taifex(self, d: date) -> bool | None:
        if (self.taifex_dir / f"Daily_{d:%Y_%m_%d}.csv").exists():
            return True
        # 檔案是隔天早上才下載；之後的交易日檔已經在、這天卻沒有 → 這天沒開
        later = [p for p in self.taifex_dir.glob("Daily_*.csv") if p.stem[6:] > f"{d:%Y_%m_%d}"]
        if later:
            return False
        if d == self.now.date():
            if self._taifex_today is False:
                try:
                    rows = self.fetch(TAIFEX_DAILY)
                    ds = max(str(r.get("Date", "")) for r in rows)
                    self._taifex_today = datetime.strptime(ds, "%Y%m%d").date()
                except Exception:  # noqa: BLE001
                    self._taifex_today = None
            if self._taifex_today == d:
                return True
        return None

    def archive(self, d: date) -> bool | None:
        folder = self.archive_dir / d.isoformat()
        if not self.archive_dir.exists():
            return None
        if folder.is_dir() and any(not p.name.endswith("_night.parquet") for p in folder.glob("*.parquet")):
            return True
        today = self.now.date()            # 日盤歸檔約 14:35
        if d < today or (d == today and self.now.hour >= 15):
            return False
        return None

    def price(self, d: date) -> bool | None:
        f = self.price_dir / str(d.year) / f"TaiwanStockPrice_{d.isoformat()}.parquet"
        return True if f.exists() else None       # 沒有檔不代表沒開 (可能只是還沒抓)

    # ---- 判定 ----
    def check(self, d: date) -> Verdict:
        ev: dict = {"calendar": self.calendar(d)}
        # 先看不用連網的；已經有肯定答案就不必再打交易所
        for name in ("price", "taifex", "archive"):
            ev[name] = getattr(self, name)(d)
            if ev[name] is True:
                return Verdict(d, True, f"{name} 有當日資料", ev)
        if d > self.now.date():
            return Verdict(d, ev["calendar"] is not False, "未來日期，只看行事曆", ev)
        ev["twse"] = self.twse(d)
        if ev["twse"] is True:
            return Verdict(d, True, "證交所有當日成交", ev)
        if ev["calendar"] is False:
            return Verdict(d, False, "行事曆休市，且沒有任何來源顯示有成交", ev)
        ev["tpex"] = self.tpex(d)
        if ev["tpex"] is True:
            return Verdict(d, True, "櫃買有當日成交", ev)
        no = [k for k in ACTUAL if ev.get(k) is False]
        if len(no) >= 2:
            return Verdict(d, False, f"行事曆沒列休市，但 {'、'.join(no)} 都沒有當日資料 (臨時休市)", ev)
        return Verdict(d, True, "還看不到當日資料，但也無法確定休市，照常下載", ev)


def filter_open_days(days, log=print, checker: TradingDayChecker | None = None) -> list:
    """留下有開盤的日期；休市的日子各記一行。判斷過程出任何錯都當作有開盤。"""
    checker = checker or TradingDayChecker()
    kept = []
    for d in days:
        try:
            v = checker.check(d)
        except Exception as e:  # noqa: BLE001
            log(f"  開盤判斷失敗 ({d}: {e})，照常下載")
            kept.append(d)
            continue
        if v.open:
            kept.append(d)
        else:
            log(f"  跳過 {v}")
    return kept


def main() -> int:
    d = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date.today()
    v = TradingDayChecker().check(d)
    print(v)
    return 0 if v.open else 1


if __name__ == "__main__":
    sys.exit(main())
