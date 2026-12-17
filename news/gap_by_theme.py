#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
跳空檢討 → 依族群彙總 (一個族群一列，供人工主觀檢視)
================================================================
使用者 2026-12-17：跳空檢討與無新聞大漲跌一天幾十到上百筆，資訊太雜無法逐筆評價 → 改成依當日上榜族群彙總。

讀 review/跳空檢討_日期.csv (有新聞) 與 無新聞大漲跌_日期.csv，把異常跳空的個股歸到族群：
  · 一檔可屬多個題材 → 歸到「當天一起跳空的成員最多」的母題材 (同數時取前一日族群日誌名次較前者)，每檔只出現一次
  · 沒有任何題材歸屬的 → 依產業歸成「未歸類：<產業>」
  · 只有 1 檔的族群併成「單獨異動」一列
每列：方向、族群、檔數、有新聞/命中/無新聞檔數、平均相對跳空與收盤、前一日族群名次、近 5 日上榜天數、成員明細、代表新聞、我的評價 (空白待填)
輸出 review/跳空族群彙總_日期.csv；已有人填過「我的評價」的檔不覆寫。
用法：python news/gap_by_theme.py [--date 2026-12-17] [--all]
"""
import argparse
import glob
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from event_rules import rules as R  # noqa: E402

REVIEW_DIR = Path("/mnt/d/mops/news/review")
THEME_LOG = Path("/mnt/d/mops/news/themes/族群日誌_重建.parquet")
LOOKBACK = 5


def _read(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False) if path.exists() else pd.DataFrame()


def family_map() -> dict:
    fam = lambda t: R.THEME_PARENT.get(t) or t
    out = defaultdict(set)
    for t, lst in R.THEME_STOCKS.items():
        for c in lst:
            out[c].add(fam(t))
    return out


def summarize(date: str, fams: dict, log: pd.DataFrame) -> pd.DataFrame:
    g, n = _read(REVIEW_DIR / f"跳空檢討_{date}.csv"), _read(REVIEW_DIR / f"無新聞大漲跌_{date}.csv")
    if g.empty and n.empty:
        return pd.DataFrame()
    if len(g):
        g = g.assign(news=True)
    if len(n):
        n = n.assign(news=False, 類別="無新聞", 最高事件分="", 標題="")
    d = pd.concat([x for x in (g, n) if len(x)], ignore_index=True)
    num = lambda s: pd.to_numeric(d[s], errors="coerce") if s in d else pd.Series(float("nan"), index=d.index)
    d["gap"], d["close"], d["sc"] = num("相對跳空%"), num("收盤漲跌%"), num("最高事件分")
    d = d.dropna(subset=["gap"]).drop_duplicates("代號")
    day = pd.Timestamp(date)
    prev = log[log["日期"] < day]
    last_day = prev["日期"].max() if len(prev) else None
    rank_prev = dict(zip(prev.loc[prev["日期"] == last_day, "母題材"], prev.loc[prev["日期"] == last_day, "名次"])) if last_day is not None else {}
    recent_days = sorted(prev["日期"].unique())[-LOOKBACK:]
    n_recent = prev[prev["日期"].isin(recent_days)].groupby("母題材")["日期"].nunique().to_dict()
    rows = []
    for direction, part in (("上", d[d["gap"] > 0]), ("下", d[d["gap"] < 0])):
        left = dict(zip(part["代號"], part.index))
        groups = []
        while left:                                  # 貪婪歸群：每輪取還沒歸群的成員最多的母題材
            cnt = Counter(f for c in left for f in fams.get(c, ()))
            if not cnt or cnt.most_common(1)[0][1] < 2:
                break
            best = min(cnt, key=lambda f: (-cnt[f], rank_prev.get(f, 99), f))
            mem = [c for c in left if best in fams.get(c, ())]
            groups.append((best, mem))
            for c in mem:
                left.pop(c)
        by_ind = defaultdict(list)
        for c in left:
            if not fams.get(c):
                by_ind[part.at[left[c], "產業"] or "未知"].append(c)
        solo = [c for c in left if fams.get(c)]
        for ind, mem in by_ind.items():
            if len(mem) >= 2:
                groups.append((f"未歸類：{ind}", mem))
            else:
                solo += mem
        if solo:
            groups.append(("單獨異動", solo))
        idx = dict(zip(part["代號"], part.index))
        for name, mem in groups:
            sub = part.loc[[idx[c] for c in mem]].sort_values("gap", ascending=direction != "上")
            top = sub.sort_values("sc", ascending=False).iloc[0]
            rows.append({
                "日期": date, "方向": direction, "族群": name, "檔數": len(sub), "命中": int((sub["類別"] == "命中").sum()),
                "有新聞低分": int((sub["news"] & (sub["類別"] != "命中")).sum()), "無新聞": int((~sub["news"]).sum()),
                "平均相對跳空%": round(sub["gap"].mean(), 2), "平均收盤%": round(sub["close"].mean(), 2) if sub["close"].notna().any() else "",
                "前一日族群名次": rank_prev.get(name, ""), f"近{LOOKBACK}日上榜天數": n_recent.get(name, 0) if not name.startswith(("未歸類", "單獨")) else "",
                "成員": "、".join(f"{r.名稱}{r.gap:+.1f}%{'*' if r.news else ''}" for r in sub.itertuples()),
                "代表新聞": (f"[{top['sc']:.1f}] {top['標題'][:60]}" if top["sc"] == top["sc"] and top["標題"] else ""),
                "我的評價": "",
            })
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    out["_k"] = out["族群"].map(lambda s: 2 if s == "單獨異動" else (1 if s.startswith("未歸類") else 0))
    return out.sort_values(["方向", "_k", "檔數"], ascending=[False, True, False]).drop(columns="_k")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="預設今天")
    ap.add_argument("--all", action="store_true", help="所有已有跳空檢討的日期")
    a = ap.parse_args()
    fams = family_map()
    log = pd.read_parquet(THEME_LOG, columns=["日期", "名次", "母題材"]) if THEME_LOG.exists() else pd.DataFrame(columns=["日期", "名次", "母題材"])
    dates = sorted(f[-14:-4] for f in glob.glob(str(REVIEW_DIR / "跳空檢討_*.csv"))) if a.all else [a.date or str(pd.Timestamp.today().date())]
    for date in dates:
        path = REVIEW_DIR / f"跳空族群彙總_{date}.csv"
        if path.exists():
            old = pd.read_csv(path, dtype=str, keep_default_na=False)
            if "我的評價" in old and (old["我的評價"].str.strip() != "").any():
                print(f"{date}：已有評價，不覆寫")
                continue
        out = summarize(date, fams, log)
        if out.empty:
            print(f"{date}：沒有跳空檢討資料")
            continue
        out.to_csv(path, index=False, encoding="utf-8-sig")
        if not a.all:
            for r in out.itertuples(index=False):
                print(f"{r.方向} {r.族群}｜{r.檔數} 檔 (命中 {r.命中}/低分 {r.有新聞低分}/無新聞 {r.無新聞})｜跳空 {r._7:+.1f}%｜昨名次 {r.前一日族群名次 or '-'}｜{r.成員[:90]}")
    if a.all:
        print(f"已寫 {len(dates)} 天")
    return 0


if __name__ == "__main__":
    sys.exit(main())
