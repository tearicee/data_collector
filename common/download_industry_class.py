#!/usr/bin/env python3
"""每日收集上市櫃公司的產業類別，留下可回溯的歷史（FinMind TaiwanStockInfo 只有最新快照，沒有變更紀錄）。

來源：
  1. 公開資訊觀測站 t51sb01 公司基本資料（上市 sii、上櫃 otc）：代號、產業類別、實收資本額、已發行普通股數、面額
     → /mnt/d/mops/MopsIndustry/YYYY/MopsIndustry_YYYY-MM-DD.parquet
  2. 櫃買中心「櫃買指數成分股」（indexInfo/consti）：代號、名稱、發行仟股數、收市價、產業類別（櫃買計算類股平均用的母體與股數）
     → /mnt/d/mops/TpexIndexConstituents/YYYY/TpexIndexConstituents_YYYY-MM-DD.parquet

每天各存一份，之後要查某檔股票的產業類別何時變更，逐日比對即可。已存在的當日檔不重抓。
用法：python download_industry_class.py [--date YYYY-MM-DD] [--force]
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import date, datetime
from io import StringIO
from pathlib import Path

import pandas as pd
import requests

ROOT = Path("/mnt/d/mops")
MOPS_URL = "https://mopsov.twse.com.tw/mops/web/ajax_t51sb01"
TPEX_URL = "https://www.tpex.org.tw/www/zh-tw/indexInfo/consti"
HEADERS = {"User-Agent": "Mozilla/5.0"}
STOCK_ID_RE = r"[1-9]\d{3}"


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S}  [industry] {msg}", flush=True)


def parse_mops(html: str, market: str) -> pd.DataFrame:
    tables = pd.read_html(StringIO(html))
    table = max(tables, key=len)
    table.columns = [re.sub(r"\s+", "", str(c)) for c in table.columns]
    if "公司代號" not in table.columns or "產業類別" not in table.columns:
        raise ValueError(f"MOPS 表格缺少欄位: {list(table.columns)[:6]}")
    table = table[table["公司代號"].astype(str).str.fullmatch(STOCK_ID_RE)]

    def numeric(prefix: str = "", contains: str = "") -> pd.Series:
        col = next((c for c in table.columns if (prefix and c.startswith(prefix)) or (contains and contains in c)), None)
        if col is None:
            return pd.Series([float("nan")] * len(table), index=table.index)
        text = table[col].astype(str)
        if contains == "面額":
            return pd.to_numeric(text.str.extract(r"([\d.]+)\s*元")[0], errors="coerce")
        return pd.to_numeric(text.str.replace(",", ""), errors="coerce")

    name_col = next((c for c in table.columns if c in ("公司簡稱", "公司名稱")), None)
    return pd.DataFrame({
        "stock_id": table["公司代號"].astype(str).values,
        "stock_name": table[name_col].astype(str).str.strip().values if name_col else "",
        "market": market,
        "category": table["產業類別"].astype(str).str.strip().values,
        "capital": numeric("實收資本額").values,
        "issued_shares": numeric("已發行普通股數").values,
        "par_value": numeric(contains="面額").values,
    })


def fetch_mops() -> pd.DataFrame:
    frames = []
    for typek, market in (("sii", "TWSE"), ("otc", "OTC")):
        resp = requests.post(MOPS_URL, data={"encodeURIComponent": "1", "step": "1", "firstin": "1", "off": "1", "TYPEK": typek},
                             headers=HEADERS, timeout=60)
        resp.raise_for_status()
        frame = parse_mops(resp.text, market)
        if len(frame) < 100:
            raise ValueError(f"MOPS {typek} 公司數異常: {len(frame)}")
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


def fetch_tpex_constituents(day: date) -> pd.DataFrame:
    """櫃買成分股頁面只有交易日、且當天要收盤後一段時間才有；當天沒有就往前找最近一個有資料的日子（最多 7 天）。"""
    from datetime import timedelta

    for back in range(0, 8):
        query = day - timedelta(days=back)
        resp = requests.get(TPEX_URL, params={"type": "Daily", "date": query.strftime("%Y/%m/%d"), "id": "", "response": "json"},
                            headers=HEADERS, timeout=60)
        resp.raise_for_status()
        payload = resp.json()
        table = payload["tables"][0]
        if table.get("data"):
            if back:
                log(f"櫃買成分股 {day} 尚無資料，改用 {query}")
            break
    else:
        raise ValueError(f"櫃買成分股 {day} 往前 7 天都無資料")
    frame = pd.DataFrame(table["data"], columns=["stock_id", "stock_name", "shares_k", "close", "category"])
    frame["issued_shares"] = pd.to_numeric(frame["shares_k"].str.replace(",", ""), errors="coerce") * 1000
    frame["close"] = pd.to_numeric(frame["close"].str.replace(",", ""), errors="coerce")
    frame["source_date"] = str(query)
    return frame[["stock_id", "stock_name", "category", "issued_shares", "close", "source_date"]]


def save(frame: pd.DataFrame, dataset: str, day: date) -> Path:
    path = ROOT / dataset / str(day.year) / f"{dataset}_{day}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.parquet")
    frame.assign(date=str(day)).to_parquet(tmp, index=False)
    tmp.replace(path)
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="每日收集上市櫃產業類別（MOPS）與櫃買指數成分股")
    parser.add_argument("--date", type=date.fromisoformat, default=date.today())
    parser.add_argument("--force", action="store_true", help="已存在也重抓")
    args = parser.parse_args()
    day, failed = args.date, 0
    for dataset, fetch in (("MopsIndustry", fetch_mops), ("TpexIndexConstituents", lambda: fetch_tpex_constituents(day))):
        path = ROOT / dataset / str(day.year) / f"{dataset}_{day}.parquet"
        if path.exists() and not args.force:
            log(f"{dataset} {day} 已存在，略過")
            continue
        try:
            frame = fetch()
            save(frame, dataset, day)
            log(f"{dataset} {day} OK  rows={len(frame)}")
        except Exception as exc:
            failed += 1
            log(f"{dataset} {day} 失敗: {type(exc).__name__}: {str(exc)[:120]}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
