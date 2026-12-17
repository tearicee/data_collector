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
人工調整：mapping/族群調整.csv (event_rules/theme_adjust.py)，改完重跑當天即可 (已填評價的檔不覆寫，要先清掉評價或刪檔)。
用法：python news/gap_by_theme.py [--date 2026-12-17] [--all] [--push [--dry]]
"""
import argparse
import glob
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from event_rules import rules as R  # noqa: E402
from event_rules.theme_adjust import Adjustments, ensure_template  # noqa: E402

REVIEW_DIR = Path("/mnt/d/mops/news/review")
THEME_LOG = Path("/mnt/d/mops/news/themes/族群日誌_重建.parquet")
LOOKBACK = 5


def _read(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False) if path.exists() else pd.DataFrame()


def family_map(day=None, adj=None) -> dict:
    """個股 → 所屬母題材 (套用 mapping/族群調整.csv 在該日有效的加入/移除；調整檔的新題材名自成一族)。"""
    fam = lambda t: R.THEME_PARENT.get(t) or t
    adj = adj if adj is not None else Adjustments()
    day = pd.Timestamp(day) if day else pd.Timestamp.now()
    out = defaultdict(set)
    for t in set(R.THEME_STOCKS) | adj.themes():
        for c in adj.members(t, R.THEME_STOCKS.get(t, []), day):
            out[c].add(fam(t))
    if adj:                                          # 從母題材移除 = 該股在這個族群完全不算 (不論它掛在哪個子題材)
        for code, theme, act, lo, hi in adj.rows:
            if act == "移除" and lo <= day <= hi and fam(theme) == theme:
                out[code].discard(theme)
    return out


def discord_text(out: pd.DataFrame, date: str) -> str:
    """盤後摘要：一個族群一行 (先上漲、再下跌；單獨異動只報檔數)。"""
    lines = [f"**{date} 跳空檢討（族群彙總，盤後）**　成員後的 * ＝有新聞；括號＝命中/有新聞低分/無新聞"]
    for direction, label in (("上", "▲ 向上跳空"), ("下", "▼ 向下跳空")):
        part = out[out["方向"] == direction]
        if part.empty:
            continue
        lines.append(f"{label} {int(part['檔數'].sum())} 檔")
        for r in part.to_dict("records"):
            close = f"→收 {float(r['平均收盤%']):+.1f}%" if r["平均收盤%"] != "" else ""
            head = f"{r['族群']} {r['檔數']}檔（{r['命中']}/{r['有新聞低分']}/{r['無新聞']}）跳 {r['平均相對跳空%']:+.1f}%{close}"
            if r["族群"] == "單獨異動":
                lines.append(f"· {head}")
                continue
            rank = f"｜昨第{r['前一日族群名次']}" if r["前一日族群名次"] != "" else ""
            lines.append(f"· {head}{rank}｜{r['成員'][:70]}")
    lines.append("檔案：review/跳空族群彙總_" + date + ".csv（可填「我的評價」；要調整歸屬改 mapping/族群調整.csv）")
    return "\n".join(lines)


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


def _push(msg: str, date: str, dry: bool) -> None:
    print(msg)
    if dry:
        return
    import subprocess
    tmp = REVIEW_DIR / f".gap_theme_msg_{date}.txt"
    tmp.write_text(msg, encoding="utf-8")
    root = Path(__file__).resolve().parent.parent
    subprocess.run([sys.executable, str(root / "event_rules/push_discord.py"), "--mode", "text", "--key", f"gap-theme-{date}", "--text-file", str(tmp)], check=False)
    tmp.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="預設今天")
    ap.add_argument("--all", action="store_true", help="所有已有跳空檢討的日期")
    ap.add_argument("--push", action="store_true", help="送一則 Discord 摘要 (經 push_discord 的防呆，同一天只送一次)")
    ap.add_argument("--dry", action="store_true", help="搭配 --push：只印不送")
    a = ap.parse_args()
    ensure_template()
    adj = Adjustments()
    if adj.bad:
        print("族群調整.csv 格式有誤、已略過的列：", adj.bad)
    log = pd.read_parquet(THEME_LOG, columns=["日期", "名次", "母題材"]) if THEME_LOG.exists() else pd.DataFrame(columns=["日期", "名次", "母題材"])
    dates = sorted(f[-14:-4] for f in glob.glob(str(REVIEW_DIR / "跳空檢討_*.csv"))) if a.all else [a.date or str(pd.Timestamp.today().date())]
    for date in dates:
        path = REVIEW_DIR / f"跳空族群彙總_{date}.csv"
        if path.exists():
            old = pd.read_csv(path, dtype=str, keep_default_na=False)
            if "我的評價" in old and (old["我的評價"].str.strip() != "").any():
                print(f"{date}：已有評價，不覆寫")
                if a.push:
                    _push(discord_text(old.assign(**{c: pd.to_numeric(old[c], errors="coerce") for c in ("檔數", "命中", "有新聞低分", "無新聞", "平均相對跳空%")}), date), date, a.dry)
                continue
        out = summarize(date, family_map(date, adj), log)
        if out.empty:
            print(f"{date}：沒有跳空檢討資料")
            continue
        out.to_csv(path, index=False, encoding="utf-8-sig")
        if a.push and not a.all:
            _push(discord_text(out, date), date, a.dry)
        elif not a.all:
            for r in out.itertuples(index=False):
                print(f"{r.方向} {r.族群}｜{r.檔數} 檔 (命中 {r.命中}/低分 {r.有新聞低分}/無新聞 {r.無新聞})｜跳空 {r._7:+.1f}%｜昨名次 {r.前一日族群名次 or '-'}｜{r.成員[:90]}")
    if a.all:
        print(f"已寫 {len(dates)} 天")
    return 0


if __name__ == "__main__":
    sys.exit(main())
