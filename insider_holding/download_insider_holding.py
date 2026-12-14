#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全上市櫃公司「董監事持股明細」(t187ap11) 每月抓取器
================================================================
資料來源 (OpenAPI, 皆為 UTF-8 JSON)：
  - 上市 (TWSE):  https://openapi.twse.com.tw/v1/opendata/t187ap11_L
  - 上櫃 (TPEx):  https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap11_O

說明：
  - 兩來源 schema 相同，但 TWSE 的欄位鍵是「選任時持股 」(帶尾端空白)，
    TPEx 為「選任時持股」，本程式一律 strip 正規化。
  - 每筆資料帶有「資料年月」(民國 YYYMM，如 11505=民國115年5月)，
    產出檔以「西元年月」命名 (如 2026-05)，並加上「市場別」欄位 (上市/上櫃)。
    CSV 內欄位「資料年月」保留原始民國值不變。
  - 每月 20 號執行時，API 已公布上個月的申報資料。
  - CSV 以 utf-8-sig (UTF-8 BOM) 寫出，Windows Excel 可直接開啟。
  - 具冪等性：同一資料年月重跑會覆寫該月檔案，不會累積重複。

輸出：
  /mnt/d/mops/insider_holding/data/董監持股明細_<資料年月>.csv
"""

import argparse
import csv
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

# --------------------------------------------------------------------------
DATA_DIR = Path("/mnt/d/mops/insider_holding/data")

SOURCES = [
    ("上市", "https://openapi.twse.com.tw/v1/opendata/t187ap11_L"),
    ("上櫃", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap11_O"),
]

# 正規化後的標準欄位順序 (市場別 置於最前)
FIELDS = [
    "市場別",
    "出表日期",
    "資料年月",
    "公司代號",
    "公司名稱",
    "職稱",
    "姓名",
    "選任時持股",
    "目前持股",
    "設質股數",
    "設質股數佔持股比例",
    "內部人關係人目前持股合計",
    "內部人關係人設質股數",
    "內部人關係人設質比例",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}


def ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg: str) -> None:
    print(f"{ts()} {msg}", flush=True)


def fetch_json(url: str, retries: int = 4, timeout: int = 60):
    """抓取 OpenAPI JSON，強制 UTF-8 解碼，失敗指數退避重試。"""
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=timeout)
            resp.raise_for_status()
            # 不依賴 resp.encoding (TWSE 回 text/html)，直接以 UTF-8 解碼原始 bytes
            data = json.loads(resp.content.decode("utf-8"))
            if not isinstance(data, list):
                raise ValueError(f"回傳非 list (type={type(data).__name__})")
            return data
        except Exception as e:  # noqa: BLE001
            last_err = e
            wait = min(2 ** attempt, 30)
            log(f"  [WARN] 第 {attempt}/{retries} 次抓取失敗: {e}；{wait}s 後重試")
            time.sleep(wait)
    raise RuntimeError(f"抓取失敗 {url}: {last_err}")


def roc_to_ce_ym(roc_ym: str) -> str:
    """民國 YYYMM -> 西元 YYYY-MM (如 11505 -> 2026-05)；無法解析則原樣回傳。"""
    s = (roc_ym or "").strip()
    if len(s) >= 5 and s.isdigit():
        year = int(s[:-2]) + 1911
        month = s[-2:]
        return f"{year}-{month}"
    return s or "unknown"


def normalize(row: dict, market: str) -> dict:
    """strip 欄位鍵/值的前後空白，補上市場別。"""
    clean = {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items()}
    out = {"市場別": market}
    for f in FIELDS:
        if f == "市場別":
            continue
        out[f] = clean.get(f, "")
    return out


def write_csv(rows: list, ce_ym: str) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out_path = DATA_DIR / f"董監持股明細_{ce_ym}.csv"
    tmp_path = out_path.with_suffix(".csv.tmp")
    with open(tmp_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    tmp_path.replace(out_path)  # 原子性覆寫
    return out_path


def main() -> int:
    ap = argparse.ArgumentParser(description="全上市櫃董監事持股明細每月抓取")
    ap.parse_args()

    log("==== 董監事持股明細下載開始 ====")

    all_rows = []
    per_market = {}
    for market, url in SOURCES:
        log(f"---- 抓取 {market}：{url}")
        raw = fetch_json(url)
        rows = [normalize(r, market) for r in raw]
        per_market[market] = len(rows)
        all_rows.extend(rows)
        log(f"  [{market}] 取得 {len(rows):,} 筆")

    if not all_rows:
        log("[ERROR] 兩來源皆無資料，中止")
        return 1

    # 依資料年月分組（正常情況兩市場同月，理論上僅一組；分組以防跨月）
    groups: dict = {}
    for r in all_rows:
        ym = r.get("資料年月", "").strip() or "unknown"
        groups.setdefault(ym, []).append(r)

    written = []
    for ym, rows in sorted(groups.items()):
        # 排序：市場別 → 公司代號 → 職稱，輸出穩定
        rows.sort(key=lambda r: (r["市場別"], r["公司代號"], r["職稱"]))
        ce_ym = roc_to_ce_ym(ym)  # 檔名用西元年月
        path = write_csv(rows, ce_ym)
        written.append((ce_ym, len(rows), path))
        log(f"  [WRITE] 資料年月={ym}(民國)/{ce_ym}(西元) 共 {len(rows):,} 筆 -> {path}")

    log(
        f"==== 完成 上市={per_market.get('上市', 0):,} 上櫃={per_market.get('上櫃', 0):,} "
        f"合計={len(all_rows):,} 筆，產出 {len(written)} 個檔案 ===="
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        log(f"[FATAL] {e}")
        sys.exit(1)
