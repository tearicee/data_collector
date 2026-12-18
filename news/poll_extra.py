#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
額外新聞來源輪詢：政府新聞稿 (sources_gov)、國外來源 (sources_foreign)
================================================================
使用者 2026-12-18：機器人類股大漲，但新聞庫幾乎沒有政策面與國外第一手消息 → 新增這兩類來源。
與每 15 分鐘的 download_news --mode poll 分開跑 (這些來源更新慢、單檔大，不必那麼頻繁，也不該拖慢主輪詢)：
  cron 每小時一次：python news/poll_extra.py --hours 30
各來源模組只要提供 rows(since, known_links=...) → store.FIELDS 格式的 list，以及 LAST_FAILED；
寫入一律經 store.upsert (唯一鍵 = 連結，已存的不覆寫)，之後由既有管線的 tag_news --changed 接手貼標與評分。
  --dry      只印不寫
  --source   gov,foreign (預設全部；模組不存在的自動略過)
"""
import argparse
import importlib
import inspect
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import store  # noqa: E402

SOURCES = {"gov": "sources_gov", "foreign": "sources_foreign"}


def known_links(since: datetime) -> set:
    """視窗涵蓋到的月份裡已存的連結 (讓來源模組跳過已抓過的原文頁)。"""
    months = {since.strftime("%Y-%m"), datetime.now().strftime("%Y-%m")}
    out = set()
    for ym in months:
        out |= store.existing_links(ym)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=int, default=30)
    ap.add_argument("--source", default=",".join(SOURCES))
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    since = datetime.now() - timedelta(hours=a.hours)
    known = known_links(since)
    total, failed, ran = 0, [], 0
    for key in [k.strip() for k in a.source.split(",") if k.strip()]:
        if key not in SOURCES:
            print(f"未知來源 {key}"); continue
        try:
            mod = importlib.import_module(SOURCES[key])
        except ImportError as e:
            print(f"{key}: 模組不存在或缺套件，略過 ({e})"); continue
        ran += 1
        try:                                         # 兩個模組的 rows() 參數不同：gov 收 known_links，foreign 收 stats
            params = inspect.signature(mod.rows).parameters
            stats = {}
            kw = {k: v for k, v in (("known_links", known), ("stats", stats)) if k in params}
            rows = mod.rows(since, **kw)
        except Exception as e:  # noqa: BLE001  (單一來源模組整個掛掉也不能影響另一個)
            failed.append(f"{key}: {type(e).__name__}: {str(e)[:80]}"); continue
        rows = [r for r in rows if r.get("連結") and r["連結"] not in known]
        bad = list(getattr(mod, "LAST_FAILED", [])) + [f"{k}: {str(v.get('error'))[:60]}" for k, v in stats.items()
                                                       if isinstance(v, dict) and v.get("error") and not str(v["error"]).startswith("略過")]   # 刻意不抓的 feed 不算失敗
        failed += [f"{key}/{b}" for b in bad]
        n = 0 if a.dry or not rows else store.upsert(rows)
        total += n
        by = {}
        for r in rows:
            by[r["來源"]] = by.get(r["來源"], 0) + 1
        print(f"{datetime.now():%F %T} {key}: 新 {len(rows)} 則{'' if a.dry else f'，寫入 {n}'}｜" + "、".join(f"{k}{v}" for k, v in sorted(by.items(), key=lambda x: -x[1])[:12]))
        if a.dry:
            for r in rows[:8]:
                print(f"    {str(r['發布時間'])[5:16]} {r['來源']}｜{r['標題'][:60]}｜內文 {len(r['內文'])} 字")
    if failed:
        print("失敗：" + "；".join(failed[:10]))
    return 1 if ran and len(failed) >= 8 else 0        # 個別機關偶爾失敗不告警；大面積失敗才算


if __name__ == "__main__":
    sys.exit(main())
