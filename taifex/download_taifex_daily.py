#!/usr/bin/env python3
"""
下載期交所「每筆成交資料」(期貨 + 選擇權)，一個交易日一檔。

來源：期交所 OpenAPI (https://openapi.taifex.com.tw)
  - /v1/TimeAndSalesData         每日期貨每筆成交資料
  - /v1/OptionsTimeAndSalesData  每日選擇權每筆成交資料
  2026-12-25 起 www.taifex.com.tw 整站 (含原本的 Dailydownload zip) 掛上 Cloudflare 挑戰，
  程式抓不到；OpenAPI 的內容與那兩個 zip 逐列相同，改抓這裡。

輸出檔名、編碼 (Big5)、欄位、補空白的方式都照原本 zip 裡的 CSV 重排
(以 2026-12-24 交易日驗證：轉出的檔與原 CSV 逐位元組相同)，下游不用改：
  /mnt/d/Taifex/futures/Daily_YYYY_MM_DD.csv
  /mnt/d/Taifex/options/OptionsDaily_YYYY_MM_DD.csv

OpenAPI 的限制：
  - 只給「最新一個交易日」，不能指定日期，漏抓的日子補不回來 (要補只能用 FinMind 逐筆)。
  - 更新時間約 06:30 之後，不固定。所以排程起跑後若拿到的還是舊的一天就每隔幾分鐘重抓，
    等到應有的交易日出現為止；超過 --max-wait 仍沒有就以非 0 結束 (排程據此告警)。

應有的交易日 = 今天之前最近一個交易日 (FinMind 的 TaiwanStockTradingDate 行事曆 + 臨時休市清單；
讀不到行事曆時退回「平日」)。

用法：
  python download_taifex_daily.py                 # 排程用
  python download_taifex_daily.py --max-wait 0    # 只抓一次，不等
"""
from __future__ import annotations

import argparse
import csv
import logging
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable

import requests

BASE_DIR = Path(__file__).resolve().parent
DC_ROOT = BASE_DIR.parent
sys.path.insert(0, str(DC_ROOT))
from common import market_closures  # noqa: E402

API_BASE = "https://openapi.taifex.com.tw/v1"
TAIFEX_DATA_ROOT = Path("/mnt/d/Taifex")      # 資料在 D 槽；log 留在 BASE_DIR
TRADING_DATE_FILE = Path("/mnt/d/finmind_data/TaiwanStockTradingDate/TaiwanStockTradingDate.parquet")
HEARTBEAT_JOB = "taifex_daily"

TIMEOUT = (10, 300)
FETCH_RETRIES = 3
FETCH_BACKOFF = 20
DEFAULT_MAX_WAIT_MIN = 240       # 06:00 起跑，最晚等到 10:00
DEFAULT_POLL_MIN = 10

log = logging.getLogger("taifex")


class FetchError(Exception):
    """抓不到或內容不是預期的格式。"""


# ---------------------------------------------------------------- 格式轉換

def _num(s: str) -> str:
    """原 CSV 的小數不寫個位數的 0：0.5 -> .5、-0.5 -> -.5。"""
    s = s.strip()
    if s.startswith("0."):
        return s[1:]
    if s.startswith("-0."):
        return "-" + s[2:]
    return s


def _futures_line(r: list[str]) -> str:
    d, prod, month, t, price, vol, near, far, flag = (x.strip() for x in r)
    month = month if "/" in month else month + "     "     # 價差 (含 /) 不補空白
    return (f"{d},{prod:<7},{month},{t},{_num(price)},{vol},"
            f"{_num(near) or '-'},{_num(far) or '-'},{flag or ' '}")


def _options_line(r: list[str]) -> str:
    d, prod, strike, month, cp, t, price, vol, flag = (x.strip() for x in r)
    return (f"{d:<11},    {prod:<4},    {_num(strike):<54},    {month}  ,    {cp:<6},    "
            f"{t:<8},    {_num(price):<9},    {vol},    {flag or ' '}")


@dataclass(frozen=True)
class Product:
    name: str
    endpoint: str
    prefix: str
    api_header: tuple[str, ...]        # OpenAPI text/csv 的表頭；對不上就當失敗，不硬轉
    out_header: tuple[str, ...]        # 原 CSV 的表頭列 (選擇權多一列分隔線)
    line: Callable[[list[str]], str]


PRODUCTS = {
    "futures": Product(
        name="futures",
        endpoint="TimeAndSalesData",
        prefix="Daily",
        api_header=("交易日期", "商品代號", "到期月份(週別)", "成交時間", "成交價格",
                    "成交數量(B+S)", "近月價格", "遠月價格", "開盤集合競價"),
        out_header=("成交日期,商品代號,到期月份(週別),成交時間,成交價格,成交數量(B+S),"
                    "近月價格,遠月價格,開盤集合競價 ",),
        line=_futures_line,
    ),
    "options": Product(
        name="options",
        endpoint="OptionsTimeAndSalesData",
        prefix="OptionsDaily",
        api_header=("交易日期", "商品代號", "履約價格", "到期月份(週別)", "買賣權別", "成交時間",
                    "成交價格", "成交數量(BorS)", "開盤集合競價"),
        out_header=(
            " 成交日期,          商品代號,        履約價格,"
            "                                                      到期月份(週別),"
            "        買賣權別,      成交時間,          成交價格,         成交數量(B or S),"
            "     開盤集合競價 ",
            "---------- ---- ------- ---- ----------------------------------------------------- "
            "---- ------- ---- ----- ---- --------- ---- -------- ---- --------- ",
        ),
        line=_options_line,
    ),
}


def convert(product: Product, src: Path, dest: Path) -> tuple[date, int]:
    """OpenAPI 的 CSV (UTF-8) -> 原格式 CSV (Big5, CRLF)。回傳 (交易日, 列數)。

    檔內含前一日 15:00 起的夜盤，所以有兩個日曆日；交易日是其中較晚的那天。
    """
    last = ""
    rows = 0
    with open(src, encoding="utf-8-sig", newline="") as fin, \
            open(dest, "w", encoding="big5", newline="") as fout:
        reader = csv.reader(fin)
        header = tuple(h.strip() for h in next(reader, []))
        if header != product.api_header:
            raise FetchError(f"[{product.name}] 表頭和預期不同 (OpenAPI 可能改版): {header}")
        for h in product.out_header:
            fout.write(h + "\r\n")
        for r in reader:
            if not r:
                continue
            if len(r) != len(product.api_header):
                raise FetchError(f"[{product.name}] 第 {rows + 2} 列欄數不對: {r}")
            d = r[0].strip()
            if len(d) != 8 or not d.isdigit():
                raise FetchError(f"[{product.name}] 第 {rows + 2} 列日期不對: {r}")
            if d > last:
                last = d
            fout.write(product.line(r) + "\r\n")
            rows += 1
    if not rows:
        raise FetchError(f"[{product.name}] 沒有任何成交列")
    return datetime.strptime(last, "%Y%m%d").date(), rows


# ---------------------------------------------------------------- 下載

def fetch_csv(product: Product, dest: Path) -> None:
    """把 OpenAPI 的 CSV 存到 dest。被擋／非 200／不是 CSV 都丟 FetchError。"""
    url = f"{API_BASE}/{product.endpoint}"
    last_err = ""
    for attempt in range(1, FETCH_RETRIES + 1):
        try:
            with requests.get(url, headers={"Accept": "text/csv"}, timeout=TIMEOUT, stream=True) as resp:
                ctype = resp.headers.get("Content-Type", "")
                if resp.headers.get("cf-mitigated") or (resp.status_code == 403 and "html" in ctype):
                    raise FetchError(f"[{product.name}] 被 Cloudflare 挑戰擋住 "
                                     f"(HTTP {resp.status_code})，OpenAPI 也抓不到了")
                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code}"
                elif "html" in ctype:
                    last_err = f"回傳的是網頁不是資料 ({ctype})"
                else:
                    with open(dest, "wb") as f:
                        for chunk in resp.iter_content(1 << 20):
                            f.write(chunk)
                    return
        except requests.RequestException as e:
            last_err = f"連線錯誤 ({e})"
        if attempt < FETCH_RETRIES:
            log.info("[%s] %s，%ds 後重試 (%d/%d)", product.name, last_err,
                     FETCH_BACKOFF * attempt, attempt, FETCH_RETRIES)
            time.sleep(FETCH_BACKOFF * attempt)
    raise FetchError(f"[{product.name}] {url} 重試 {FETCH_RETRIES} 次仍失敗: {last_err}")


def out_path(product: Product, d: date, out_root: Path) -> Path:
    return out_root / product.name / f"{product.prefix}_{d:%Y_%m_%d}.csv"


def _same_file(a: Path, b: Path) -> bool:
    if a.stat().st_size != b.stat().st_size:
        return False
    with open(a, "rb") as fa, open(b, "rb") as fb:
        while True:
            ca, cb = fa.read(1 << 20), fb.read(1 << 20)
            if ca != cb:
                return False
            if not ca:
                return True


def download_latest(product: Product, out_root: Path, fetch=fetch_csv) -> tuple[date, int, str]:
    """抓 OpenAPI 目前那一天並存檔。回傳 (交易日, 列數, 'new'|'same'|'replaced')。"""
    save_dir = out_root / product.name
    save_dir.mkdir(parents=True, exist_ok=True)
    raw = save_dir / f".{product.prefix}.openapi.tmp"
    conv = save_dir / f".{product.prefix}.csv.tmp"
    try:
        fetch(product, raw)
        day, rows = convert(product, raw, conv)
        dest = out_path(product, day, out_root)
        if not dest.exists():
            state = "new"
        elif _same_file(conv, dest):
            return day, rows, "same"
        elif conv.stat().st_size < dest.stat().st_size:
            # 已有的檔比較大：寧可留著，不要用比較少的資料蓋掉
            raise FetchError(f"[{product.name}] {dest.name} 已存在且比這次抓到的大 "
                             f"({dest.stat().st_size:,} > {conv.stat().st_size:,} bytes)，不覆蓋")
        else:
            state = "replaced"
        conv.replace(dest)
        return day, rows, state
    finally:
        raw.unlink(missing_ok=True)
        conv.unlink(missing_ok=True)


# ---------------------------------------------------------------- 交易日

def load_calendar(path: Path = TRADING_DATE_FILE) -> set[date] | None:
    """FinMind 的台股交易日行事曆；讀不到回 None。"""
    try:
        import pandas as pd
        s = pd.to_datetime(pd.read_parquet(path)["date"])
        return set(s.dt.date)
    except Exception as e:  # noqa: BLE001  行事曆只是輔助，讀不到就退回平日
        log.info("讀不到交易日行事曆 (%s)，改用平日判斷", e)
        return None


def expected_trading_day(today: date, calendar: Iterable[date] | None) -> date:
    """今天之前最近一個交易日。行事曆沒涵蓋到的日期用「平日」判斷。"""
    cal = set(calendar) if calendar else set()
    covered = (min(cal), max(cal)) if cal else None
    d = today - timedelta(days=1)
    for _ in range(30):
        if covered and covered[0] <= d <= covered[1]:
            ok = d in cal and not market_closures.is_closure(d)
        else:
            ok = market_closures.is_trading_day(d)
        if ok:
            return d
        d -= timedelta(days=1)
    return d


# ---------------------------------------------------------------- 主流程

def run(out_root: Path, today: date, calendar, max_wait_min: float, poll_min: float,
        fetch=fetch_csv, sleep=time.sleep, now=time.monotonic) -> int:
    """回傳 exit code：0 應有的交易日兩個檔都在；1 有失敗或等到逾時仍是舊資料。"""
    expected = expected_trading_day(today, calendar)
    pending = {n: p for n, p in PRODUCTS.items() if not out_path(p, expected, out_root).exists()}
    if not pending:
        log.info("%s 的期貨、選擇權檔都已存在，不用抓", expected)
        return 0

    log.info("應有交易日 %s，待抓: %s", expected, ", ".join(pending))
    deadline = now() + max_wait_min * 60
    stats: dict = {}
    failed = False
    while True:
        for name, product in list(pending.items()):
            try:
                day, rows, state = download_latest(product, out_root, fetch)
            except FetchError as e:
                log.error("%s", e)
                failed = True
                del pending[name]
                continue
            note = {"new": "已存檔", "same": "已存在且內容相同", "replaced": "已覆蓋舊檔"}[state]
            log.info("[%s] OpenAPI 目前是 %s，%s 列，%s -> %s", name, day, f"{rows:,}", note,
                     out_path(product, day, out_root).name)
            if day >= expected:
                stats[name] = {"trading_day": day.isoformat(), "rows": rows}
                del pending[name]
                if day > expected:
                    log.warning("[%s] 拿到的 %s 比應有的 %s 還新，%s 那天已抓不到 (只能用 FinMind 補)",
                                name, day, expected, expected)
                    failed = True
        if not pending:
            break
        if now() >= deadline:
            log.error("等了 %g 分鐘，OpenAPI 仍未更新到 %s: %s", max_wait_min, expected, ", ".join(pending))
            failed = True
            break
        log.info("OpenAPI 還沒更新到 %s (%s)，%g 分鐘後再試", expected, ", ".join(pending), poll_min)
        sleep(poll_min * 60)

    if stats and out_root == TAIFEX_DATA_ROOT:      # 測試用的輸出目錄不寫正式心跳
        try:
            from common import heartbeat
            heartbeat.write(HEARTBEAT_JOB, stats=stats, message="資料已寫入，等 wrapper 回報執行結果")
        except Exception as e:  # noqa: BLE001  心跳寫不進去不該讓下載算失敗
            log.info("心跳統計寫入失敗 (%s)", e)
    if failed:
        return 1
    log.info("Done. Trading day: %s", expected)
    return 0


def setup_logging() -> None:
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    log.addHandler(console)
    file_handler = logging.FileHandler(BASE_DIR / "taifex_download.log", encoding="utf-8")
    file_handler.setFormatter(fmt)
    log.addHandler(file_handler)


def main() -> int:
    ap = argparse.ArgumentParser(description="下載期交所 OpenAPI 的期貨／選擇權每筆成交資料 (最新一個交易日)")
    ap.add_argument("--max-wait", type=float, default=DEFAULT_MAX_WAIT_MIN,
                    help=f"OpenAPI 還沒更新時最多等幾分鐘 (預設 {DEFAULT_MAX_WAIT_MIN}；0 = 只抓一次)")
    ap.add_argument("--poll", type=float, default=DEFAULT_POLL_MIN,
                    help=f"每隔幾分鐘重抓一次 (預設 {DEFAULT_POLL_MIN})")
    ap.add_argument("--out-root", type=Path, default=TAIFEX_DATA_ROOT,
                    help=f"輸出根目錄 (預設 {TAIFEX_DATA_ROOT})")
    args = ap.parse_args()
    setup_logging()
    return run(args.out_root, date.today(), load_calendar(), args.max_wait, args.poll)


if __name__ == "__main__":
    sys.exit(main())
