#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
族群前向連結：升溫的族群 / 記錄過的事件與題材 × 未來 1~2 週的事件行事曆
================================================================
使用者 2026-12-19：新聞出現記錄過的事件/題材時，結合未來 1~2 週的重大事件行事曆做題材的前向連結。
先做最準的兩種連結 (關鍵字比對事件句雜訊多：「被動買盤」→被動元件、「希爾頓飯店」→觀光，等人工確認清單再上)：

  連結 (未來事件 → 族群)
    成員個股   族群成員在視窗內的公司事件 (event_calendar.mops_events：法說、股東會、上市櫃買賣日、公開收購截止、減資換發)
    人工事件   檢視頁面判為「事件」且日期落在視窗內的詞 (themes/人工/人工事件.csv)，用它勾選的個股連到族群
  觸發 (哪些族群現在值得看)
    上榜       族群日誌_重建 最近 5 個交易日有上榜
    新關鍵字   新關鍵字_最新 裡對應到既有題材的話題
    補充關鍵字 檢視頁面確認過的題材關鍵字 (題材關鍵字_補充.csv) 近 3 天又出現在新聞標題
  再現 (記錄過的事件又出現)
    人工事件的詞在記錄之後、近 3 天的新聞標題再度出現 (該詞在新關鍵字偵測靜音 14 天，這裡補上提醒)

族群成員用 themes/題材成員_時序.parquet (已套用人工調整)；傳產、內需/消費、金融/營建 這類大雜燴不做個股連結。
輸出：D:/mops/news/calendar/前向連結_<起算日>.parquet；文字段落可接在事件日曆後面 (event_calendar.main)。
用法：python -m event_rules.event_link [--asof 2026-12-19] [--days 14] [--save]      # 預設只印不存
"""
import argparse
import glob
import sys
from collections import defaultdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from event_rules import event_calendar as C  # noqa: E402
from event_rules.theme_adjust import family_of, load_events, load_keywords  # noqa: E402

THEMES_DIR = Path("/mnt/d/mops/news/themes")
NEWS_TAGGED = "/mnt/d/mops/news/tagged/新聞標籤_*.parquet"
GENERIC = {"傳產", "內需/消費", "金融/營建", "關稅", "ESG"}      # 大雜燴母題材：成員彼此不相關，個股事件連過來沒有意義
HOT_DAYS, RECALL_DAYS, MIN_RECALL = 5, 3, 2          # 上榜看幾個交易日；再現/補充關鍵字看近幾天的標題、至少幾篇
MAX_LINES, MAX_OTHER = 8, 8                          # 每個族群最多列幾行；未升溫族群最多列幾個


def _read(name: str) -> pd.DataFrame:
    p = THEMES_DIR / f"{name}.parquet"
    return pd.read_parquet(p) if p.exists() else pd.DataFrame()


def load_members() -> dict:
    """族群 → 成員代號集合 (題材成員_時序：已套用人工調整；沒有這個檔就退回對照表)。"""
    out = defaultdict(set)
    tl = _read("題材成員_時序")
    if len(tl):
        for f, c in zip(tl["母題材"], tl["代號"]):
            out[f].add(c)
    else:
        from event_rules import rules as R
        for t, lst in R.THEME_STOCKS.items():
            out[family_of(t)].update(lst)
    return {f: cs for f, cs in out.items() if f not in GENERIC}


def recent_titles(asof: pd.Timestamp, days: int = RECALL_DAYS) -> pd.DataFrame:
    lo = asof.normalize() - pd.Timedelta(days=days - 1)
    frames = [pd.read_parquet(f, columns=["標題", "發布時間"]) for f in sorted(glob.glob(NEWS_TAGGED))[-2:]]
    if not frames:
        return pd.DataFrame(columns=["標題", "發布時間"])
    nw = pd.concat(frames)
    nw["發布時間"] = pd.to_datetime(nw["發布時間"])
    return nw[(nw["發布時間"] >= lo) & (nw["發布時間"] <= asof)].drop_duplicates("標題")


def links(me: pd.DataFrame, man: pd.DataFrame, members: dict) -> pd.DataFrame:
    """未來事件 → 族群。一檔個股屬於幾個族群就連幾列。"""
    by_stock = defaultdict(set)
    for f, cs in members.items():
        for c in cs:
            by_stock[c].add(f)
    rows = []
    for r in me.itertuples(index=False) if len(me) else []:
        for f in by_stock.get(r.個股, ()):
            rows.append({"族群": f, "日期": r.日期, "類型": r.類型, "個股": r.個股, "名稱": r.名稱, "說明": r.目的, "熱度": r.熱度, "連結方式": "成員個股"})
    for r in man.itertuples(index=False) if len(man) else []:
        fams = set().union(*[by_stock.get(c, set()) for c in r.個股.split(",") if c]) if r.個股 else set()
        for f in fams or {""}:                       # 沒連到族群的人工事件也留著 (族群空白)
            rows.append({"族群": f, "日期": r.日期, "類型": "人工事件", "個股": r.個股, "名稱": r.鍵, "說明": r.事件, "熱度": 0.0, "連結方式": "人工事件"})
    cols = ["族群", "日期", "類型", "個股", "名稱", "說明", "熱度", "連結方式"]
    return pd.DataFrame(rows, columns=cols).sort_values(["族群", "日期", "類型", "熱度"], ascending=[True, True, True, False]).reset_index(drop=True)


def triggers(asof: pd.Timestamp, titles: pd.DataFrame) -> dict:
    """族群 → 觸發原因 (list of str：上榜、新關鍵字、補充關鍵字)。"""
    out, order = defaultdict(list), {}
    j = _read("族群日誌_重建")
    if len(j):
        j = j[j["日期"] <= asof]
        days = sorted(j["日期"].unique())[-HOT_DAYS:]
        for f, g in j[j["日期"].isin(days)].groupby("母題材"):
            best = g.sort_values("名次").drop_duplicates("日期").sort_values("日期", ascending=False)
            out[f].append("上榜 " + "、".join(f"{d:%m/%d} 第{n}名" for d, n in zip(best["日期"], best["名次"])))
            order[f] = (-best["日期"].iloc[0].value, int(best["名次"].iloc[0]))
    k = _read("新關鍵字_最新")
    if len(k):
        for r in k[k["對應題材"].fillna("") != ""].itertuples(index=False):
            out[family_of(r.對應題材.split("|")[0])].append(f"新關鍵字「{r.話題}」{r.近期篇數} 篇")
    for w, t in load_keywords().items():
        n = int(titles["標題"].str.contains(w, regex=False, na=False).sum()) if len(titles) else 0
        if n >= MIN_RECALL:
            out[family_of(t)].append(f"確認過的關鍵字「{w}」近 {RECALL_DAYS} 日 {n} 篇")
    fams = sorted((f for f in out if f not in GENERIC), key=lambda f: order.get(f, (0, 99)))     # 最近上榜、名次高的排前面；沒上榜的在後
    return {f: out[f] for f in fams}


def recalls(asof: pd.Timestamp, titles: pd.DataFrame, names: dict) -> list:
    """記錄過的人工事件，其詞在記錄之後又出現在近幾天的標題 → [{事件, 日期, 個股, 篇數, 標題例}]。"""
    out = []
    for e in load_events():
        term = e["事件"].strip()
        try:
            since = pd.Timestamp(e.get("時間") or e["日期"])
        except (ValueError, TypeError):
            continue
        t = titles[(titles["發布時間"] > since) & titles["標題"].str.contains(term, regex=False, na=False)] if len(titles) else titles
        if len(t) >= MIN_RECALL:
            codes = [c for c in (e.get("個股") or "").split(",") if c]
            out.append({"事件": term, "日期": e["日期"], "個股": "、".join(names.get(c, c) for c in codes[:6]), "篇數": len(t),
                        "標題例": t.sort_values("發布時間").iloc[-1]["標題"]})
    return out


def build(asof: pd.Timestamp, days: int = 14, start: pd.Timestamp | None = None) -> dict:
    lo = (start if start is not None else asof + pd.Timedelta(days=1)).normalize()
    hi = lo + pd.Timedelta(days=days - 1)
    names, members, titles = C.TN.CODE_NAMES, load_members(), recent_titles(asof)
    me = C.mops_events(asof, lo, hi, C._heat(asof), names)
    man = C.manual_events(lo, hi, names)
    return {"links": links(me, man, members), "triggers": triggers(asof, titles), "recalls": recalls(asof, titles, names), "lo": lo, "hi": hi}


def _family_lines(g: pd.DataFrame) -> list:
    lines = []
    for (d, kind), x in g.groupby(["日期", "類型"], sort=True):
        if kind == "人工事件":
            lines += [f"· {d:%m/%d} 人工事件：{s[:70]}" for s in dict.fromkeys(x["說明"])]
        else:
            who = [f"{r.名稱}{'(' + r.說明 + ')' if r.說明 else ''}" for r in x.drop_duplicates("個股").itertuples(index=False)]
            lines.append(f"· {d:%m/%d} {kind}：{'、'.join(who[:6])}{'…' if len(who) > 6 else ''}")
    return lines[:MAX_LINES] + ([f"· …另有 {len(lines) - MAX_LINES} 行"] if len(lines) > MAX_LINES else [])


def fmt(res: dict) -> str:
    lk, trg = res["links"], res["triggers"]
    lines = [f"**族群前向連結 {res['lo']:%m/%d}–{res['hi']:%m/%d}**（升溫族群 × 未來事件；連結＝成員個股的公司事件、人工事件）"]
    hot = [f for f in trg if f in set(lk["族群"])]
    for f in hot:
        lines.append(f"\n**{f}**（{'｜'.join(trg[f][:3])}）")
        lines += _family_lines(lk[lk["族群"] == f])
    quiet = [f for f in trg if f not in hot]
    if quiet:
        lines.append("\n升溫但視窗內沒有連到事件：" + "、".join(quiet))
    other = lk[~lk["族群"].isin(hot) & (lk["族群"] != "")]
    if len(other):
        cnt = other.drop_duplicates(["族群", "日期", "類型", "個股"]).groupby("族群").size().sort_values(ascending=False)
        cnt = cnt[cnt >= 2].head(MAX_OTHER)
        if len(cnt):
            lines.append("\n**未升溫、但事件集中的族群**")
            for f, n in cnt.items():
                g = other[other["族群"] == f].drop_duplicates(["日期", "類型", "個股"])
                lines.append(f"· {f} {n} 件：" + "、".join(f"{r.日期:%m/%d} {r.名稱}{r.類型 if r.類型 != '人工事件' else ''}" for r in g.head(5).itertuples(index=False)) + ("…" if n > 5 else ""))
    loose = lk[(lk["族群"] == "")]
    if len(loose):
        lines.append("\n**人工事件（沒有連到族群）**")
        lines += [f"· {r.日期:%m/%d} {r.說明[:70]}" for r in loose.itertuples(index=False)]
    if res["recalls"]:
        lines.append("\n**記錄過的事件再度出現**")
        lines += [f"· {r['事件']}（{r['日期'][5:].replace('-', '/')} 記錄{'；' + r['個股'] if r['個股'] else ''}）近 {RECALL_DAYS} 日 {r['篇數']} 篇：{r['標題例'][:50]}" for r in res["recalls"]]
    return "\n".join(lines) if len(lines) > 1 else ""


def save(res: dict, asof: pd.Timestamp) -> None:
    if len(res["links"]):
        C.OUT.mkdir(parents=True, exist_ok=True)
        lk = res["links"].assign(觸發=res["links"]["族群"].map(lambda f: "｜".join(res["triggers"].get(f, []))), 整理時間=asof)
        lk.to_parquet(C.OUT / f"前向連結_{res['lo']:%Y-%m-%d}.parquet", index=False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", help="假裝在這個時間整理 (預設：現在)")
    ap.add_argument("--start", help="視窗起算日 (預設：asof 的隔天)")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--save", action="store_true", help="存 calendar/前向連結_<起算日>.parquet (預設只印)")
    a = ap.parse_args()
    asof = pd.Timestamp(a.asof) if a.asof else pd.Timestamp.now()
    if a.asof and len(a.asof) <= 10:
        asof = asof + pd.Timedelta(hours=21)
    res = build(asof, a.days, pd.Timestamp(a.start) if a.start else None)
    print(fmt(res) or "視窗內沒有可連結的事件")
    print(f"\n[連結 {len(res['links'])} 列、觸發族群 {len(res['triggers'])}、再現事件 {len(res['recalls'])}]")
    if a.save:
        save(res, asof)
    return 0


if __name__ == "__main__":
    sys.exit(main())
