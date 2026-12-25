#!/usr/bin/env python3
"""
逐「券商分點代碼」下載分點報表 / 權證分點報表 (SPONSOR 降級後用)。

背景：
  SPONSORPRO 可用 storage_objects「一次拿特定日期、全市場」bulk 下載 (1 請求/日)；
  降級為 SPONSOR 後該 bulk 不可用，分點資料須改走「專屬 endpoint + securities_trader_id」
  逐券商代碼、單一日期查詢，再把所有券商的回傳併成「該日完整報表」。

  本腳本即此 fallback。輸出檔路徑/欄位與 bulk 版完全相同 (drop-in 取代)，故未來只要把
  daily 排程從 download_tick.py(storage_objects) 換成本腳本即可。

兩資料集 (專屬 endpoint，單一 date，by securities_trader_id；data_id 形式無效)：
  TaiwanStockTradingDailyReport        → /api/v4/taiwan_stock_trading_daily_report
  TaiwanStockWarrantTradingDailyReport → /api/v4/taiwan_stock_warrant_trading_daily_report
  回傳欄位皆：securities_trader, price, buy, sell, securities_trader_id, stock_id, date

券商代碼來源：securities_trader_ids.parquet (build_trader_ids.py 產生：master ∪ 歷史觀察)，
  執行時再 union 當前 master TaiwanSecuritiesTraderInfo (抓新開分點)。

防封鎖：402/額度自動暫停等配額重置、連續失敗熔斷、每請求最小間隔、401/403 立即中止、原子寫檔。
盤中讓道：--blackout 08:00-14:30。skip-existing：該日 parquet 已存在則跳過 (除非 --refresh)。
休市日：日期區間模式先用 common/trading_day.py 交叉判斷有沒有開盤，沒開的日子不打 API (--date 單日不判斷)。
完整性：抓完對照日成交價檔當天有成交的代號；涵蓋不到 99.5% 就掛 <檔名>.incomplete 標記，
        之後在視窗內每次執行都重抓 (有比較完整才換檔)，並以非 0 結束讓排程告警。有券商抓失敗的日子不存檔。

用法：
  python download_daily_report_by_broker.py --dataset TaiwanStockWarrantTradingDailyReport --date 2026-06-26
  python download_daily_report_by_broker.py --dataset TaiwanStockTradingDailyReport --start 2026-06-20 --end 2026-06-27 --reverse
"""
import argparse
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import requests
from dotenv import dotenv_values

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR.parent))
from common.trading_day import filter_open_days  # noqa: E402

OUT_ROOT = Path("/mnt/d/finmind_data")
LOG_FILE = BASE_DIR / "download_daily_report_by_broker.log"
TRADER_IDS_FILE = BASE_DIR / "securities_trader_ids.parquet"
MASTER = OUT_ROOT / "TaiwanSecuritiesTraderInfo" / "TaiwanSecuritiesTraderInfo.parquet"

ENDPOINTS = {
    "TaiwanStockTradingDailyReport":
        "https://api.finmindtrade.com/api/v4/taiwan_stock_trading_daily_report",
    "TaiwanStockWarrantTradingDailyReport":
        "https://api.finmindtrade.com/api/v4/taiwan_stock_warrant_trading_daily_report",
}
COLUMNS = ["securities_trader", "price", "buy", "sell", "securities_trader_id", "stock_id", "date"]

# 完整性核對：分點檔裡出現的代號，對照日成交價檔當天「有成交量」的代號。
#   分點     → 四碼股票 (上市 + 上櫃)
#   權證分點 → 上市權證 (03~08 開頭六碼)。上櫃權證 (7 開頭) 不在日成交價檔裡，無從核對。
# 實測完整的日子涵蓋率是 100%；2026-06~10 有 70 多天只有 23%~93%，當時沒有任何檢查所以沒人知道。
COVERAGE_IDS = {
    "TaiwanStockTradingDailyReport": r"^\d{4}$",
    "TaiwanStockWarrantTradingDailyReport": r"^0[3-8][0-9A-Z]{4}$",
}
MIN_COVERAGE = 0.995
PRICE_ROOT = OUT_ROOT / "TaiwanStockPrice"

REQUEST_DELAY = 0.25
MIN_REQUEST_INTERVAL = 0.5
TIMEOUT = (10, 300)
MAX_RETRIES = 5
BACKOFF_BASE = 5
MAX_CONSECUTIVE_FAILURES = 12
QUOTA_PAUSE = 600
QUOTA_MAX_PAUSES = 24


def log(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_token() -> str:
    token = dotenv_values(BASE_DIR / ".env").get("finmind_api_key", "").strip()
    if not token:
        log("ERROR: .env 找不到 finmind_api_key")
        sys.exit(1)
    return token


def parse_blackout(s):
    if not s:
        return None
    a, b = s.split("-")
    ah, am = map(int, a.split(":"))
    bh, bm = map(int, b.split(":"))
    return (ah * 60 + am, bh * 60 + bm)


def wait_if_blackout(blackout):
    if not blackout:
        return
    announced = False
    while True:
        now = datetime.now()
        cur = now.hour * 60 + now.minute
        if blackout[0] <= cur < blackout[1]:
            if not announced:
                log(f"  [黑名單] 盤中暫停，等待至 {blackout[1]//60:02d}:{blackout[1]%60:02d}")
                announced = True
            time.sleep(60)
        else:
            if announced:
                log("  [黑名單] 時段結束，恢復下載")
            return


def is_quota_msg(msg: str) -> bool:
    m = msg.lower()
    return "limit" in m or "402" in m or ("request" in m and "exceed" in m)


def api_get(session, token, url, params, blackout=None):
    """回傳 (rows, status)。402/額度→暫停等配額；401/403→sys.exit。"""
    headers = {"Authorization": f"Bearer {token}"}
    quota_pauses = 0
    attempt = 0
    while True:
        attempt += 1
        wait_if_blackout(blackout)
        try:
            resp = session.get(url, headers=headers, params=params, timeout=TIMEOUT)
        except requests.RequestException as e:
            if attempt > MAX_RETRIES:
                return None, "fail"
            time.sleep(BACKOFF_BASE * attempt)
            continue
        code = resp.status_code
        if code == 402:
            quota_pauses += 1
            if quota_pauses > QUOTA_MAX_PAUSES:
                return None, "fail"
            log(f"    [額度] HTTP 402，暫停 {QUOTA_PAUSE}s 等配額重置 ({quota_pauses}/{QUOTA_MAX_PAUSES})")
            time.sleep(QUOTA_PAUSE)
            attempt = 0
            continue
        if code == 200:
            try:
                payload = resp.json()
            except ValueError:
                return None, "fail"
            if payload.get("status") != 200:
                msg = str(payload.get("msg", ""))
                if is_quota_msg(msg):
                    quota_pauses += 1
                    if quota_pauses > QUOTA_MAX_PAUSES:
                        return None, "fail"
                    log(f"    [額度] {msg}，暫停 {QUOTA_PAUSE}s ({quota_pauses}/{QUOTA_MAX_PAUSES})")
                    time.sleep(QUOTA_PAUSE)
                    attempt = 0
                    continue
                return None, "fail"
            rows = payload.get("data", []) or []
            return rows, ("ok" if rows else "nodata")
        if code in (401, 403):
            log(f"    權限錯誤 HTTP {code} → token 失效或無權限 (降級後仍須 SPONSOR)。中止。")
            sys.exit(2)
        if code == 429 or code >= 500:
            if attempt > MAX_RETRIES:
                return None, "fail"
            time.sleep(BACKOFF_BASE * attempt)
            continue
        return None, "fail"


def load_broker_codes() -> list:
    codes = set()
    if TRADER_IDS_FILE.exists():
        codes |= set(pd.read_parquet(TRADER_IDS_FILE)["securities_trader_id"].astype(str))
        log(f"  券商代碼讀自 {TRADER_IDS_FILE.name}：{len(codes)} 個")
    else:
        log(f"  WARNING: 找不到 {TRADER_IDS_FILE.name}，請先跑 build_trader_ids.py")
    # 執行時 union 當前 master，補新開分點
    if MASTER.exists():
        m = set(pd.read_parquet(MASTER, columns=["securities_trader_id"])["securities_trader_id"].astype(str))
        new = m - codes
        if new:
            log(f"  自當前 master 補入 {len(new)} 個新代碼")
        codes |= m
    return sorted(codes)


def out_path(dataset, d: str) -> Path:
    return OUT_ROOT / dataset / d[:4] / f"{dataset}_{d}.parquet"


def save_atomic(df: pd.DataFrame, dest: Path):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".parquet.tmp")
    df.to_parquet(tmp, index=False)
    tmp.replace(dest)


def incomplete_marker(dest: Path) -> Path:
    return dest.with_name(dest.name + ".incomplete")


def coverage(dataset: str, d: str, stock_ids) -> float | None:
    """當天有成交的代號裡，分點資料涵蓋了多少 (0~1)。日成交價檔還沒有、或沒有可比的代號時回 None。"""
    pattern = COVERAGE_IDS.get(dataset)
    f = PRICE_ROOT / d[:4] / f"TaiwanStockPrice_{d}.parquet"
    if not pattern or not f.exists():
        return None
    p = pd.read_parquet(f, columns=["stock_id", "Trading_Volume"])
    traded = set(p.loc[(p["Trading_Volume"] > 0) & p["stock_id"].astype(str).str.match(pattern), "stock_id"].astype(str))
    if not traded:
        return None
    return len(traded & set(map(str, stock_ids))) / len(traded)


def fetch_brokers(session, token, url, dataset, d, codes, blackout, fail_state):
    """逐券商抓一天。回傳 (frames, 有料數, 無料數, 失敗的券商代碼)。"""
    frames, failed = [], []
    ok = nod = 0
    for n, sid in enumerate(codes, 1):
        rows, status = api_get(session, token, url, {"securities_trader_id": sid, "date": d}, blackout)
        if status == "ok":
            frames.append(pd.DataFrame(rows))
            ok += 1
        elif status == "nodata":
            nod += 1
        else:
            failed.append(sid)
            fail_state[0] += 1
            if fail_state[0] >= MAX_CONSECUTIVE_FAILURES:
                log(f"==== 連續 {fail_state[0]} 次失敗，熔斷中止 ====")
                sys.exit(3)
        if status != "fail":
            fail_state[0] = 0
        time.sleep(REQUEST_DELAY if status == "ok" else MIN_REQUEST_INTERVAL)
        if n % 200 == 0:
            log(f"    [{dataset}] {d} 進度 {n}/{len(codes)}  有料券商={ok} 無料={nod} 失敗={len(failed)}")
    return frames, ok, nod, failed


def download_one_date(session, token, url, dataset, d: str, codes, blackout, refresh, fail_state):
    """回傳 'ok' / 'skip' / 'nodata' / 'incomplete' (存了但對不上日成交) / 'fail' (有券商抓不到，不存檔)。"""
    dest = out_path(dataset, d)
    marker = incomplete_marker(dest)
    exists = dest.exists() and dest.stat().st_size > 0
    if exists and not refresh and not marker.exists():
        log(f"  [{dataset}] {d} 已存在，跳過")
        return "skip"
    if exists and marker.exists():
        log(f"  [{dataset}] {d} 上次抓到的不完整，重抓")

    frames, ok, nod, failed = fetch_brokers(session, token, url, dataset, d, codes, blackout, fail_state)
    if failed:      # 失敗的券商再試一輪；還是不行就不存，留給下次整天重抓 (存了就會被當成完整而永遠缺那幾家)
        log(f"  [{dataset}] {d} 有 {len(failed)} 家券商失敗，重試")
        more, ok2, nod2, failed = fetch_brokers(session, token, url, dataset, d, failed, blackout, fail_state)
        frames += more
        ok += ok2
        nod += nod2
    if failed:
        log(f"  [{dataset}] {d} 仍有 {len(failed)} 家券商抓不到 ({failed[:8]}…)，這天不存檔，下次重抓")
        return "fail"
    if not frames:
        log(f"  [{dataset}] {d} 全部券商皆無資料 (可能非交易日)")
        return "nodata"
    df = pd.concat(frames, ignore_index=True)
    # 對齊 bulk 欄位順序
    df = df[[c for c in COLUMNS if c in df.columns]]

    cov = coverage(dataset, d, df["stock_id"].unique())
    if exists:      # 重抓：沒有比較好就留舊檔
        old_cov = coverage(dataset, d, pd.read_parquet(dest, columns=["stock_id"])["stock_id"].unique())
        old_rows = pd.read_parquet(dest, columns=["stock_id"]).shape[0]
        worse = (cov is not None and old_cov is not None and cov < old_cov) or \
                ((cov is None or cov == old_cov) and len(df) < old_rows)
        if worse:
            log(f"  [{dataset}] {d} 重抓結果沒有比較完整 (涵蓋 {cov} vs 舊 {old_cov}，列數 {len(df):,} vs {old_rows:,})，保留舊檔")
            return "incomplete" if marker.exists() else "skip"
    complete = cov is None or cov >= MIN_COVERAGE
    if not complete:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()          # 先掛標記再換檔
    save_atomic(df, dest)
    if complete:
        marker.unlink(missing_ok=True)
    cov_txt = "未核對(無日成交價檔)" if cov is None else f"{cov:.1%}"
    log(f"  [{dataset}] {d} {'OK ' if complete else '不完整'} rows={len(df):,} 有料券商={ok}/{len(codes)} "
        f"stocks={df['stock_id'].nunique():,} 成交代號涵蓋={cov_txt} size={dest.stat().st_size/1e6:.1f}MB")
    return "ok" if complete else "incomplete"


def weekday_dates(start: date, end: date, reverse):
    days = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return list(reversed(days)) if reverse else days


def main():
    ap = argparse.ArgumentParser(description="逐券商代碼下載分點/權證分點報表 (SPONSOR fallback)")
    ap.add_argument("--dataset", required=True, choices=list(ENDPOINTS),
                    help="TaiwanStockTradingDailyReport 或 TaiwanStockWarrantTradingDailyReport")
    ap.add_argument("--date", help="單一日期 YYYY-MM-DD")
    ap.add_argument("--start", help="起始日期 (與 --end 搭配)")
    ap.add_argument("--end", help="結束日期")
    ap.add_argument("--reverse", action="store_true", help="從最近往回")
    ap.add_argument("--refresh", action="store_true", help="覆寫既有日檔")
    ap.add_argument("--blackout", default="", help="盤中暫停時段，如 08:00-14:30")
    ap.add_argument("--dates", help="逗號分隔的多個日期 (補抓不完整的日子用，通常搭配 --refresh --interval)")
    ap.add_argument("--interval", type=float, default=None,
                    help="每次請求的間隔秒數 (大量補抓時調大，留額度給其他排程；1.2 ≈ 每小時 3,000 次)")
    args = ap.parse_args()

    if not args.date and not args.dates and not (args.start and args.end):
        log("ERROR: 需 --date、--dates 或 --start+--end")
        sys.exit(1)
    if args.interval is not None:
        global REQUEST_DELAY, MIN_REQUEST_INTERVAL
        REQUEST_DELAY = MIN_REQUEST_INTERVAL = args.interval

    blackout = parse_blackout(args.blackout)
    token = load_token()
    session = requests.Session()
    url = ENDPOINTS[args.dataset]
    codes = load_broker_codes()
    if not codes:
        sys.exit(1)

    if args.dates:
        days = [datetime.strptime(x.strip(), "%Y-%m-%d").date() for x in args.dates.split(",") if x.strip()]
    elif args.date:
        days = [datetime.strptime(args.date, "%Y-%m-%d").date()]
    else:
        s = datetime.strptime(args.start, "%Y-%m-%d").date()
        e = datetime.strptime(args.end, "%Y-%m-%d").date()
        days = filter_open_days(weekday_dates(s, e, args.reverse), log)     # 休市日不打 API

    fail_state = [0]
    log(f"==== by-broker 下載 {args.dataset} | {len(days)} 日 × {len(codes)} 券商 | "
        f"blackout={args.blackout or '無'} {'[refresh]' if args.refresh else ''} ====")
    counts = {"ok": 0, "skip": 0, "nodata": 0, "incomplete": 0, "fail": 0}
    bad = []
    for dd in days:
        wait_if_blackout(blackout)
        st = download_one_date(session, token, url, args.dataset, dd.isoformat(),
                               codes, blackout, args.refresh, fail_state)
        counts[st] = counts.get(st, 0) + 1
        if st in ("incomplete", "fail"):
            bad.append(f"{dd.isoformat()}({st})")
    log(f"==== 完成 {args.dataset} ==== 新={counts['ok']} 跳過={counts['skip']} 無資料={counts['nodata']} "
        f"不完整={counts['incomplete']} 失敗={counts['fail']}")
    if bad:
        log(f"  需要注意的日期: {', '.join(bad)}")
        sys.exit(1)             # 排程據此告警


if __name__ == "__main__":
    main()
