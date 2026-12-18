#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
公司基本資料「主要經營業務」(公開資訊觀測站 t05st03) → 沒開法說的公司的營運標籤來源
================================================================
使用者 2026-12-18：營運項目以法說逐字稿為主，沒開法說的公司用公開資訊觀測站補。
逐家查 https://mops.twse.com.tw/mops/api/t05st03 (一家一次請求)，只留 主要經營業務 與少數識別欄位。
  · 可中斷續抓：已抓過且未超過 REFRESH_DAYS 天的略過；每 50 家存檔一次
  · 放慢速度 (每次間隔 SLEEP 秒加亂數)；連續失敗 MAX_FAIL 次就停，下次排程再續
輸出 D:/mops/news/themes/公司基本資料.parquet (代號、名稱、產業、主要經營業務、抓取日)
用法：python -m event_rules.company_basic [--limit N] [--codes 4174,6708]
"""
import argparse
import random
import sys
import time
from pathlib import Path

import pandas as pd
import requests

STOCK_INFO = "/mnt/d/finmind_data/TaiwanStockInfo/TaiwanStockInfo.parquet"
INDUSTRY_GLOB = "/mnt/d/mops/MopsIndustry/*/MopsIndustry_*.parquet"
OUT = Path("/mnt/d/mops/news/themes/公司基本資料.parquet")
URL = "https://mops.twse.com.tw/mops/api/t05st03"
HEADERS = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
           "Origin": "https://mops.twse.com.tw", "Referer": "https://mops.twse.com.tw/mops/"}
SLEEP, MAX_FAIL, REFRESH_DAYS, SAVE_EVERY = 1.6, 6, 120, 50


def universe() -> list:
    """現行上市櫃公司：用每天更新的產業類別清單 (common/download_industry_class.py)。
    不用 FinMind 的 TaiwanStockInfo —— 那份含歷年已下市、停止公開發行的代號 (2026-12-18 查過：
    查無資料的 155 家全部是這類，MOPS 回「已下市」或「不繼續公開發行」)，每次都去查只是白費請求。"""
    import glob
    files = sorted(glob.glob(INDUSTRY_GLOB))
    if files:
        ind = pd.read_parquet(files[-1], columns=["stock_id"])
        return sorted(c for c in ind["stock_id"].astype(str).unique() if len(c) == 4 and c[0] in "123456789" and c.isdigit())
    si = pd.read_parquet(STOCK_INFO, columns=["stock_id", "type"]).drop_duplicates("stock_id", keep="last")
    return sorted(si.loc[si["type"].isin(["twse", "tpex"]) & si["stock_id"].str.fullmatch(r"[1-9]\d{3}"), "stock_id"])


def fetch_one(sess: requests.Session, code: str):
    r = sess.post(URL, json={"companyId": code}, headers=HEADERS, timeout=30)
    r.raise_for_status()
    j = r.json()
    res = j.get("result") or {}
    if j.get("code") != 200 or not res:
        return None
    val = lambda k: str((res.get(k) or {}).get("value") or "") if isinstance(res.get(k), dict) else str(res.get(k) or "")   # 欄位是 {"value":..., "isHidden":...}
    return {"代號": code, "名稱": val("companyName").strip(), "產業": val("industryCategory").strip(),
            "主要經營業務": " ".join(val("mainBusiness").split()), "抓取日": pd.Timestamp.now().normalize()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="這次最多抓幾家 (0 = 不限)")
    ap.add_argument("--codes", help="只抓這些代號 (逗號分隔)，會覆寫既有資料")
    a = ap.parse_args()
    old = pd.read_parquet(OUT) if OUT.exists() else pd.DataFrame(columns=["代號", "名稱", "產業", "主要經營業務", "抓取日"])
    have = dict(zip(old["代號"], pd.to_datetime(old["抓取日"])))
    cut = pd.Timestamp.now().normalize() - pd.Timedelta(days=REFRESH_DAYS)
    todo = a.codes.split(",") if a.codes else [c for c in universe() if c not in have or have[c] < cut]
    if a.limit:
        todo = todo[:a.limit]
    rows, fail, ok, empty = {r["代號"]: r for r in old.to_dict("records")}, 0, 0, 0

    def save():
        OUT.parent.mkdir(parents=True, exist_ok=True)
        tmp = OUT.with_suffix(".parquet.tmp")
        pd.DataFrame(list(rows.values())).to_parquet(tmp, index=False)
        tmp.replace(OUT)

    sess = requests.Session()
    for i, code in enumerate(todo, 1):
        try:
            row = fetch_one(sess, code)
            fail = 0
            if row:
                rows[code] = row
                ok += 1
            else:                                     # 查無資料 (下市、代號異動)：記一筆空的，避免每次重查
                rows[code] = {"代號": code, "名稱": "", "產業": "", "主要經營業務": "", "抓取日": pd.Timestamp.now().normalize()}
                empty += 1
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"{code} 失敗 ({type(e).__name__}: {str(e)[:60]})，連續 {fail} 次", flush=True)
            if fail >= MAX_FAIL:
                print("連續失敗過多，先停；下次執行會從沒抓到的續抓", flush=True)
                break
            time.sleep(10 * fail)
        if i % SAVE_EVERY == 0:
            save()
            print(f"{i}/{len(todo)} 已存 (成功 {ok}、查無 {empty})", flush=True)
        time.sleep(SLEEP + random.random())
    save()
    done = pd.DataFrame(list(rows.values()))
    print(f"本次待抓 {len(todo)} 家：成功 {ok}、查無 {empty}；累計 {len(done)} 家，其中有主要經營業務 {(done['主要經營業務'] != '').sum()} 家")
    return 0


if __name__ == "__main__":
    sys.exit(main())
