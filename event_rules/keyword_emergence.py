#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
新關鍵字浮現偵測：新聞標題裡「突然變多」的詞 → 連到標題同時點名的個股 → 泡泡圖
================================================================
使用者 2026-12-17：新聞開始密集出現新的關鍵字時，就要把股票和題材連起來，才能第一時間反應。

做法 (純統計，不經 AI 模型)：
  斷詞     jieba (詞典加入股票簡稱與題材關鍵字)；候選詞 = 單詞 + 相鄰兩詞的組合 (抓「後量子密碼」「暫扣令」這類新詞)
  浮現     近 RECENT_DAYS 天篇數 vs 之前 BASE_DAYS 天的日均 (中間隔 GAP_DAYS 天，避免把正在升溫的前幾天算進基準)
           門檻：近期 ≥MIN_ARTICLES 篇、≥MIN_SOURCES 家媒體、日均為基準的 ≥MIN_RATIO 倍
  合併     同一批報導裡一起出現的詞併成一個「話題」(報導集合重疊 ≥MERGE_JACCARD)，以分數最高的詞當名稱
  既有題材 話題名稱或別名命中 題材關鍵字.csv 的正則 → 標「既有題材升溫」，否則「全新詞」
  連結個股 近期標題同時出現該詞與個股名的報導數；附個股近 3 日漲幅、現有題材歸屬、是否在最近的上榜族群強勢成員裡

輸出 (D:/mops/news/themes/)：
  新關鍵字_最新.csv / .parquet     當次結果 (一個話題一列)
  (檢視頁面的決定會回頭影響偵測：雜訊永久不列、事件靜音 14 天、備查只有和上榜族群有關時才再列)
  新關鍵字_歷史.parquet            逐日累積 (同一 asof 重跑會覆寫該日)
  新關鍵字泡泡圖.html              大小=近期篇數 (討論熱度)、縱軸=熱度倍數 (討論度增幅)、顏色=連結個股近 3 日漲跌 (紅漲綠跌)、橫軸=同一個漲跌幅
                                   (使用者 2026-12-25 指定大小、縱軸、顏色；橫軸未指定，用漲跌幅讓紅綠各在一邊)
用法：python -m event_rules.keyword_emergence [--asof 2026-12-17] [--no-html]
      python -m event_rules.keyword_emergence --backfill-from 2026-10-19 [--backfill-to 2026-12-16]
          回補：逐個交易日重跑偵測，連到 ≥2 檔的話題存到 新關鍵字_回補.parquet (不動 最新/歷史/泡泡圖)，
          給檢視頁面的「新關鍵字回補」清單用 (使用者 2026-12-19：補建過去兩個月的題材關鍵字、雜訊清單與事件紀錄)
"""
import argparse
import glob
import html
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from event_rules import rules as R  # noqa: E402
from event_rules.freshness import ROUNDUP_RE  # noqa: E402
from event_rules.theme_adjust import Decisions, family_of, load_keywords  # noqa: E402
from event_rules import company_profile  # noqa: E402

NEWS_TAGGED = "/mnt/d/mops/news/tagged/新聞標籤_*.parquet"
PRICE_GLOB = "/mnt/d/finmind_data/TaiwanStockPrice/*/TaiwanStockPrice_*.parquet"
STOCK_INFO = "/mnt/d/finmind_data/TaiwanStockInfo/TaiwanStockInfo.parquet"
OUT_DIR = Path("/mnt/d/mops/news/themes")

RECENT_DAYS, GAP_DAYS, BASE_DAYS = 3, 4, 90
MIN_ARTICLES, MIN_SOURCES, MIN_RATIO = 6, 3, 5.0
COMMON_RATE, COMMON_RATIO = 0.3, 10.0              # 平常就有在出現的詞 (日均 ≥0.3 篇) 要 ≥10 倍才算 (排除 醫療/資料/拍板/斥資 這類通用詞)
LINK_MIN_ARTICLES, LINK_MIN_SHARE = 2, 0.05        # 連結個股：一起被報導 ≥2 篇，且占該股近期標題的 ≥5% (台積電/鴻海 什麼新聞都會被帶到)
LINK_SOLO_SHARE = 0.15                             # 只有 1 篇時要占該股近期標題 ≥15% (冷門股)
PLOT_MIN_STOCKS = 2                                # 泡泡圖只畫連到 ≥2 檔的話題 (題材)；只連到 1 檔的是個股事件，留在表格
MIN_CJK = 4                                        # 標題至少要有幾個中文字才納入 (排除英文標題)
BASE_FLOOR = 0.1                                   # 基準日均的下限 (全新詞基準為 0，倍數用這個當分母)
MAX_BASE_RATE = 6.0                                # 平常就每天 >6 篇的詞 (營收、法說…) 不算新關鍵字
MERGE_JACCARD = 0.5
MAX_TOPICS, MAX_STOCKS = 60, 12
STOP = set("的 了 是 在 與 和 及 將 為 也 都 被 把 對 從 到 於 等 有 無 不 這 那 其 並 但 而 或 就 還 更 再 又 已 可 能 會 要 讓 給 向 以 之 所 因 由 "
           "股 元 億 萬 年 月 日 季 檔 公司 本公司 表示 指出 今年 明年 去年 今日 昨日 明日 今天 昨天 台股 股市 市場 投資 投資人 法人 外資 董事會 公告 "
           "一次 首度 持續 可望 有望 恐 傳 快訊 獨家 焦點 分析 專家 一文 曝光 關鍵 原因 影響 最新 相關 部分 全球 台灣 美國 中國 大陸 日本 韓國 歐洲".split())
COLUMN_RE = re.compile(r"《[^》]*》|〈[^〉]*〉|【[^】]*】|^[^｜|]{0,8}[｜|]")
NUM_RE = re.compile(r"[\d.%％,/:：\-+~～]+|[一二三四五六七八九十百千兩]+[檔家年月日季倍成元億萬]?")
PRICE_RE = re.compile(next(m["text"] for m in R.MODIFIERS if m["tag"] == "行情描述")
                      + r"|開高|開低|走高|走低|收高|收低|破底|千點|百點|萬點|翻揚|收紅|收黑|跳空|爆量|盤中|盤後|盤前|早盤|尾盤|終場|類股|個股|權值|多頭|空頭|殺盤|護盤|漲幅|跌幅|漲勢|跌勢|股王|股后")


def load_names() -> dict:
    si = pd.read_parquet(STOCK_INFO, columns=["stock_id", "stock_name", "type"]).drop_duplicates("stock_id", keep="last")
    si = si[si["type"].isin(["twse", "tpex"]) & si["stock_id"].str.fullmatch(r"[1-9]\d{3}")]
    return {c: re.sub(r"[*]|-KY|-創$", "", n) for c, n in zip(si["stock_id"], si["stock_name"])}


def make_tokenizer(names: dict):
    import jieba
    jieba.setLogLevel(60)
    theme_words = {k for rx in R.THEMES.values() for k in re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,8}", rx)}
    name_set = set(names.values())
    for w in name_set | theme_words:
        if 2 <= len(w) <= 8:
            jieba.add_word(w, freq=50000)
    for w in load_keywords():                        # 使用者在檢視頁面確認/修正過的詞：整個詞當一個單位切 (數據採集中心)
        jieba.add_word(w, freq=2000000)

    def ok(w: str) -> bool:
        if len(w) < 2 or w in STOP or w in name_set or NUM_RE.fullmatch(w) or PRICE_RE.search(w):
            return False
        return bool(re.fullmatch(r"[\u4e00-\u9fff]{2,10}|[A-Za-z][A-Za-z0-9\-\.]{1,14}", w))

    def tok(title: str) -> set:
        t = COLUMN_RE.sub(" ", title or "")
        words = [w.upper() if w.isascii() else w for w in jieba.lcut(t)]
        out = {w for w in words if ok(w)}
        for a, b in zip(words, words[1:]):           # 相鄰兩詞：兩邊都是有效詞、或一邊是單字 (「暫扣」+「令」)
            if a.strip() and b.strip() and not (a.isascii() and b.isascii()):
                ab = a + b
                if 3 <= len(ab) <= 8 and re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9]+", ab) and (ok(a) or ok(b)) \
                        and not any(n in ab for n in (a, b) if n in name_set) and not PRICE_RE.search(ab) \
                        and a not in STOP and b not in STOP and not NUM_RE.fullmatch(a) and not NUM_RE.fullmatch(b):
                    out.add(ab)
        return out
    return tok


def load_news(asof: pd.Timestamp) -> pd.DataFrame:
    lo = asof.normalize() - pd.Timedelta(days=RECENT_DAYS + GAP_DAYS + BASE_DAYS + 2)
    files = [f for f in sorted(glob.glob(NEWS_TAGGED)) if f[-15:-8] >= lo.strftime("%Y-%m")]
    nw = pd.concat(pd.read_parquet(f, columns=["發布時間", "來源", "標題", "個股代號", "連結"]) for f in files)
    nw = nw[(nw["發布時間"] >= lo) & (nw["發布時間"] <= asof)]
    nw = nw[~nw["標題"].str.contains(ROUNDUP_RE, na=False)].drop_duplicates("標題").reset_index(drop=True)
    # 英文標題 (國外來源 sources_foreign) 不參與新關鍵字偵測：過去基準是 0，任何普通英文字 (ANNOUNCES、BILLION) 都會被當成暴增的新詞。
    # 中文字少於 4 個的標題視為英文標題。這些新聞仍會進新聞庫、貼標與評分，只是不拿來算新詞。
    cjk = nw["標題"].map(lambda t: sum("\u4e00" <= ch <= "\u9fff" for ch in str(t)))   # 不用 str.count 的正則：Arrow 字串不支援 \u 寫法
    nw = nw[cjk >= MIN_CJK].reset_index(drop=True)
    return nw


def detect(nw: pd.DataFrame, asof: pd.Timestamp, names: dict) -> pd.DataFrame:
    tok = make_tokenizer(names)
    r_lo = asof.normalize() - pd.Timedelta(days=RECENT_DAYS - 1)
    b_hi = r_lo - pd.Timedelta(days=GAP_DAYS)
    b_lo = b_hi - pd.Timedelta(days=BASE_DAYS)
    rec = nw[nw["發布時間"] >= r_lo].reset_index(drop=True)
    base = nw[(nw["發布時間"] >= b_lo) & (nw["發布時間"] < b_hi)]
    base_df = Counter()
    for t in base["標題"]:
        base_df.update(tok(t))
    docs = defaultdict(set)
    rec_tokens = [tok(t) for t in rec["標題"]]
    for i, ts in enumerate(rec_tokens):
        for w in ts:
            docs[w].add(i)
    src = rec["來源"].tolist()
    cands = []
    for w, ids in docs.items():
        n = len(ids)
        if n < MIN_ARTICLES:
            continue
        base_rate = base_df[w] / BASE_DAYS
        ratio = (n / RECENT_DAYS) / max(base_rate, BASE_FLOOR)
        if base_rate > MAX_BASE_RATE or ratio < (COMMON_RATIO if base_rate >= COMMON_RATE else MIN_RATIO) or len({src[i] for i in ids}) < MIN_SOURCES:
            continue
        cands.append({"詞": w, "ids": ids, "n": n, "base_rate": base_rate, "ratio": ratio, "score": n * math.log(ratio)})
    noise = Decisions().noise_terms(asof)            # 檢視頁面判為「雜訊」的詞不再列出；「事件」只靜音 14 天 (theme_adjust.EVENT_MUTE_DAYS)
    cands = [c for c in cands if c["詞"] not in noise]
    cands.sort(key=lambda x: -x["score"])
    topics = []                                      # 報導集合重疊的詞併成同一話題
    for c in cands:
        for tp in topics:
            inter = len(c["ids"] & tp["ids"])
            if inter / len(c["ids"] | tp["ids"]) >= MERGE_JACCARD or inter / len(c["ids"]) >= 0.8:
                tp["alias"].append(c["詞"]); tp["alias_stat"][c["詞"]] = (c["n"], c["base_rate"])
                tp["ids"] |= c["ids"] if inter / len(c["ids"] | tp["ids"]) >= MERGE_JACCARD else set()
                break
        else:
            topics.append({**c, "alias": [], "alias_stat": {}})
    theme_rx = [(k, re.compile(v)) for k, v in R.THEMES.items()]
    by_theme = defaultdict(list)                     # 補充關鍵字併進題材判斷 (使用者確認「數據採集中心」屬於機器人)
    for w, t in load_keywords().items():
        by_theme[t].append(re.escape(w))
    theme_rx += [(t, re.compile("|".join(ws), re.I)) for t, ws in by_theme.items()]
    fam = family_of
    stock_fams = defaultdict(set)
    for t, lst in R.THEME_STOCKS.items():
        for c in lst:
            stock_fams[c].add(fam(t))
    stock_recent = Counter()                         # 個股近期被標題點名的篇數 (算連結的專一度)
    for t, cs in zip(rec["標題"], rec["個股代號"].fillna("")):
        for c in dict.fromkeys(cs.split(",")):
            if c in names and (names[c] in t or c in t):
                stock_recent[c] += 1
    is_known = lambda w: any(rx.search(w) for _, rx in theme_rx)
    rows = []
    for tp in topics[:MAX_TOPICS]:
        ids = sorted(tp["ids"])
        sub = rec.iloc[ids]
        alias = [a for a in tp["alias"] if (len(a) >= 3 or a.isascii()) and a not in tp["詞"]][:6]
        new_alias = [a for a in alias if not is_known(a) and tp["alias_stat"][a][1] < BASE_FLOOR]
        known = [k for k, rx in theme_rx if rx.search(tp["詞"])] or [k for k, rx in theme_rx if any(rx.fullmatch(a) for a in tp["alias"][:8])]
        st = Counter()
        for t, cs in zip(sub["標題"], sub["個股代號"].fillna("")):
            for c in dict.fromkeys(cs.split(",")):
                if c in names and (names[c] in t or c in t):
                    st[c] += 1
        st = Counter({c: n for c, n in st.items() if (n >= LINK_MIN_ARTICLES and n / stock_recent[c] >= LINK_MIN_SHARE)
                      or (n == 1 and n / stock_recent[c] >= LINK_SOLO_SHARE)})
        first = nw.loc[nw["標題"].str.contains(re.escape(tp["詞"]), na=False, case=False), "發布時間"].min()
        heads = sub.sort_values("發布時間")
        rows.append({
            "asof": asof.normalize(), "話題": tp["詞"], "別名": "、".join(alias),
            "類別": "全新詞" if not known else ("既有題材出現新詞" if new_alias else "既有題材升溫"), "新詞": "、".join(new_alias),
            "對應題材": "|".join(dict.fromkeys(fam(k) for k in known[:3])), "近期篇數": len(ids), "媒體家數": sub["來源"].nunique(),
            "基準日均": round(tp["base_rate"], 2), "熱度倍數": round((len(ids) / RECENT_DAYS) / max(tp["base_rate"], BASE_FLOOR), 1),
            "資料內首見": first.normalize() if pd.notna(first) else pd.NaT,
            "連結個股": ",".join(c for c, _ in st.most_common(MAX_STOCKS)),
            "連結個股_篇數": json.dumps({c: n for c, n in st.most_common(MAX_STOCKS)}, ensure_ascii=False),
            "連結個股數": sum(1 for n in st.values() if n >= 1),
            "標題例": " | ".join(heads["標題"].drop_duplicates().tail(3)), "連結例": heads["連結"].iloc[-1] if len(heads) else "",
        })
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    prof = company_profile.load()                    # 法說營運關鍵字有這個詞、但這波沒被報導到的公司 (文字相符、可能是下一批)
    def unreported(term, alias, linked):
        ws = {term.upper()} | {a.upper() for a in alias.split("、") if len(a) >= 3 or a.isascii()}
        hit = [c for c, p in prof.items() if c not in linked and c in names and any(w in ws or (len(w) >= 3 and any(w in x for x in ws)) for w in (k.upper() for k in p["kw"]))]
        return ",".join(hit[:10])
    out["法說相符未報導"] = [unreported(t, a, set(s.split(","))) for t, a, s in zip(out["話題"], out["別名"], out["連結個股"])]
    out["未有題材的個股"] = [",".join(c for c in s.split(",") if c and not stock_fams[c]) for s in out["連結個股"]]
    out["個股既有題材"] = [json.dumps({c: sorted(stock_fams[c])[:4] for c in s.split(",") if c}, ensure_ascii=False) for s in out["連結個股"]]
    return out


def add_prices(out: pd.DataFrame, asof: pd.Timestamp, names: dict) -> pd.DataFrame:
    """連結個股近 3 個交易日累計漲幅、最近一日漲幅與漲停檔數；是否在最近的上榜族群強勢成員裡。"""
    files = [f for f in sorted(glob.glob(PRICE_GLOB)) if f[-18:-8] <= str(asof.date())][-RECENT_DAYS:]
    px = pd.concat(pd.read_parquet(f, columns=["date", "stock_id", "close", "spread"]) for f in files)
    prev = px["close"] - px["spread"]
    px["pct"] = px["spread"] / prev.where(prev > 0) * 100
    p = px.pivot_table(index="date", columns="stock_id", values="pct", aggfunc="last")
    cum = ((1 + p / 100).prod() - 1) * 100
    last = p.iloc[-1]
    strong = set()
    f = OUT_DIR / "族群成員_重建.parquet"
    if f.exists():
        m = pd.read_parquet(f, columns=["日期", "代號"])
        strong = set(m.loc[m["日期"] >= m["日期"].max() - pd.Timedelta(days=4), "代號"])
    v3, v1, lim, det, hot = [], [], [], [], []
    for s in out["連結個股"]:
        cs = [c for c in s.split(",") if c in cum.index]
        v3.append(round(float(cum[cs].mean()), 2) if cs else np.nan)
        v1.append(round(float(last[cs].mean()), 2) if cs else np.nan)
        lim.append(int((last[cs] >= 9.5).sum()) if cs else 0)
        hot.append(sum(1 for c in cs if c in strong))
        det.append("、".join(f"{names.get(c, c)}{cum[c]:+.1f}%" for c in cs))
    out["個股近3日平均漲幅"], out["個股最近一日平均漲幅"], out["最近一日漲停檔數"] = v3, v1, lim
    out["近5日在上榜族群的檔數"], out["個股明細"] = hot, det
    out["法說相符未報導名稱"] = ["、".join(names.get(c, c) for c in s.split(",") if c) for s in out["法說相符未報導"]]
    out["股價資料日"] = str(p.index[-1])[:10]
    return out


# ---------------------------------------------------------------- 泡泡圖 (單一 HTML 檔，無外部相依)
BUBBLE_FLAT_PCT, BUBBLE_STRONG_PCT = 1, 5           # 泡泡顏色：連結個股近 3 日平均漲跌在 ±1% 內算持平 (灰)，≥5% 用深紅／深綠
HTML_TMPL = r"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>新關鍵字泡泡圖 __ASOF__</title>
<style>
.viz-root{color-scheme:light;--surface-1:#ffffff;--surface-2:#f6f6f6;--text-primary:#191919;--text-secondary:#666666;--grid:#e4e4e4;--series-1:#257de0;--up-2:#c62828;--up-1:#ef8a80;--dn-2:#1b8a3c;--dn-1:#86cf9b;--flat:#a8a8a8;--zero:#9c9c9c}
@media (prefers-color-scheme:dark){.viz-root{color-scheme:dark;--surface-1:#191919;--surface-2:#242424;--text-primary:#efefef;--text-secondary:#9c9c9c;--grid:#333333;--series-1:#338ced;--up-2:#ef5350;--up-1:#a84a48;--dn-2:#35b35a;--dn-1:#2f7745;--flat:#777777;--zero:#6a6a6a}}
html,body{margin:0;background:var(--surface-1)}
.viz-root{background:var(--surface-1);color:var(--text-primary);font:14px/1.5 system-ui,"Noto Sans TC","Microsoft JhengHei",sans-serif;padding:20px 24px 40px;max-width:1180px;margin:0 auto}
h1{font-size:20px;margin:0 0 2px}.sub{color:var(--text-secondary);margin:0 0 14px;font-size:13px}
.legend{display:flex;gap:18px;flex-wrap:wrap;align-items:center;font-size:13px;margin:0 0 6px}
.legend i{display:inline-block;width:12px;height:12px;border-radius:50%;margin-right:6px;vertical-align:-1px}
.legend label{color:var(--text-secondary);margin-left:auto}
svg{width:100%;height:auto;display:block;overflow:visible}
.axis text,.tick{fill:var(--text-secondary);font-size:12px}.grid{stroke:var(--grid);stroke-width:1}.zero{stroke:var(--zero);stroke-width:1;stroke-dasharray:3 3}
.bubble{stroke:var(--surface-1);stroke-width:2;fill-opacity:.78;cursor:pointer}.bubble:hover,.bubble:focus{fill-opacity:1;outline:none;stroke:var(--text-primary)}
.lab{fill:var(--text-primary);font-size:12px;pointer-events:none;paint-order:stroke;stroke:var(--surface-1);stroke-width:3px}
#tip{position:fixed;pointer-events:none;background:var(--surface-2);color:var(--text-primary);border:1px solid var(--grid);border-radius:8px;padding:10px 12px;max-width:380px;font-size:13px;box-shadow:0 4px 16px rgba(0,0,0,.18);display:none;z-index:9}
#tip b{font-size:15px}#tip .k{color:var(--text-secondary)}#tip div{margin-top:3px}
table{border-collapse:collapse;width:100%;margin-top:22px;font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--grid);vertical-align:top}
th{color:var(--text-secondary);font-weight:600;position:sticky;top:0;background:var(--surface-1)}td.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
tr.hit td{background:var(--surface-2);box-shadow:inset 0 2px 0 var(--series-1),inset 0 -2px 0 var(--series-1);transition:background .3s}
td .dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}a{color:inherit}
.note{color:var(--text-secondary);font-size:12px;margin-top:14px}
</style></head><body><div class="viz-root">
<h1>新關鍵字泡泡圖</h1>
<p class="sub">__ASOF__ 為止近 __RECENT__ 天的標題用詞，相對之前 __BASE__ 天暴增者。股價到 __PXDAY__。泡泡越大＝討論越多（近期篇數），越上＝討論度增幅越大（熱度倍數），紅＝題材內個股上漲、綠＝下跌（越右漲越多）。點泡泡可跳到下方表格的那一列。</p>
<div class="legend"><span><i style="background:var(--up-2)"></i>個股近 3 日漲 ≥__STRONG__%</span><span><i style="background:var(--up-1)"></i>小漲</span><span><i style="background:var(--flat)"></i>持平（±__FLAT__% 內）</span><span><i style="background:var(--dn-1)"></i>小跌</span><span><i style="background:var(--dn-2)"></i>跌 ≥__STRONG__%</span><span style="color:var(--text-secondary)">泡泡大小＝近期篇數</span>
<label><input type="checkbox" id="onlyNew"> 只看含新詞的</label></div>
<svg id="chart" viewBox="0 0 1100 560" role="img" aria-label="新關鍵字泡泡圖：縱軸熱度倍數、橫軸連結個股近3日平均漲幅、大小為近期篇數、紅漲綠跌"></svg>
<div id="tip"></div>
<table id="tbl"><thead><tr><th>話題</th><th>類別／對應題材</th><th class="n">近期篇數</th><th class="n">熱度倍數</th><th class="n">個股近3日</th><th>連結個股（近 3 日漲幅）</th><th>標題例</th></tr></thead><tbody></tbody></table>
<p class="note">只連到 1 檔或沒有連到個股的話題（個股事件、總經政治）只列在表格、不畫泡泡。倍數的分母是之前 __BASE__ 天的日均篇數（全新詞以每日 __FLOOR__ 篇計）。連結個股＝標題同時出現該詞與股名，只代表「一起被報導」，不代表已確認屬於該題材。</p>
</div><script>
const DATA = __DATA__;
const svg = document.getElementById('chart'), tip = document.getElementById('tip'), NS = 'http://www.w3.org/2000/svg';
const W = 1100, H = 560, M = {l: 64, r: 30, t: 16, b: 52};
const el = (n, a, p) => { const e = document.createElementNS(NS, n); for (const k in a) e.setAttribute(k, a[k]); (p || svg).appendChild(e); return e; };
// 顏色＝題材內連結個股近 3 日平均漲跌 (台股慣例：紅漲綠跌)；±FLAT% 內算持平，≥STRONG% 用深色
const FLAT = __FLAT__, STRONG = __STRONG__;
const col = d => d.y == null || Math.abs(d.y) < FLAT ? 'var(--flat)' : (d.y > 0 ? (d.y >= STRONG ? 'var(--up-2)' : 'var(--up-1)') : (d.y <= -STRONG ? 'var(--dn-2)' : 'var(--dn-1)'));
function row(k, v) { const d = document.createElement('div'); const s = document.createElement('span'); s.className = 'k'; s.textContent = k + '　'; d.appendChild(s); d.appendChild(document.createTextNode(v)); return d; }
function showTip(d, ev) {
  tip.replaceChildren(); const b = document.createElement('b'); b.textContent = d.term; tip.appendChild(b);
  tip.appendChild(row('篇數 / 倍數', d.n + ' 篇（' + d.src + ' 家媒體）/ ' + d.ratio + ' 倍'));
  tip.appendChild(row('個股近 3 日', d.y == null ? '—' : (d.y > 0 ? '+' : '') + d.y + '%' + (d.lim ? '，最近一日 ' + d.lim + ' 檔漲停' : '')));
  tip.appendChild(row('類別', d.cat + (d.theme ? '：' + d.theme : '')));
  if (d.neu) tip.appendChild(row('新詞', d.neu));
  if (d.alias) tip.appendChild(row('同批用詞', d.alias));
  if (d.stocks) tip.appendChild(row('連結個股', d.stocks));
  if (d.nomap) tip.appendChild(row('尚無題材歸屬', d.nomap));
  if (d.prof) tip.appendChild(row('法說提過、這波沒被報導', d.prof));
  if (d.head) tip.appendChild(row('標題', d.head));
  tip.style.display = 'block';
  const x = Math.min(ev.clientX + 14, innerWidth - tip.offsetWidth - 8), y = Math.min(ev.clientY + 14, innerHeight - tip.offsetHeight - 8);
  tip.style.left = Math.max(8, x) + 'px'; tip.style.top = Math.max(8, y) + 'px';
}
// 點泡泡 (或聚焦後按 Enter) → 捲到下方表格的那一列並短暫標亮
function goRow(d) {
  tip.style.display = 'none';
  const tr = document.getElementById('row-' + DATA.indexOf(d)); if (!tr) return;
  tr.scrollIntoView({behavior: 'smooth', block: 'center'});
  document.querySelectorAll('tr.hit').forEach(x => x.classList.remove('hit')); tr.classList.add('hit'); setTimeout(() => tr.classList.remove('hit'), 4000);
}
function draw() {
  svg.replaceChildren();
  const only = document.getElementById('onlyNew').checked;
  const pts = DATA.filter(d => d.y != null && d.ns >= __PLOTMIN__ && (!only || d.cat !== '既有題材升溫'));
  // 橫軸＝連結個股近 3 日平均漲幅 (線性，0 在中間)；縱軸＝熱度倍數 (討論度增幅，對數刻度)
  const ys = pts.map(d => Math.log10(d.ratio)), xs = pts.map(d => d.y);
  const y0 = Math.min(Math.log10(5), ...ys) - 0.05, y1 = Math.max(1.5, ...ys) + 0.12;
  const xA = Math.max(4, ...xs.map(Math.abs)) * 1.12, x0 = -xA, x1 = xA;
  const X = v => M.l + (v - x0) / (x1 - x0) * (W - M.l - M.r), Y = v => H - M.b - (Math.log10(v) - y0) / (y1 - y0) * (H - M.t - M.b);
  const nMax = Math.max(...pts.map(d => d.n), 1), Rr = n => 7 + 30 * Math.sqrt(n / nMax);
  for (const t of [5, 10, 20, 50, 100, 200, 500, 1000]) if (Math.log10(t) >= y0 && Math.log10(t) <= y1) {
    el('line', {x1: M.l, x2: W - M.r, y1: Y(t), y2: Y(t), class: 'grid'}); el('text', {x: M.l - 8, y: Y(t) + 4, 'text-anchor': 'end', class: 'tick'}).textContent = t + '×'; }
  const step = xA > 24 ? 10 : (xA > 12 ? 5 : 2);
  for (let v = Math.ceil(x0 / step) * step; v <= x1; v += step) { el('line', {x1: X(v), x2: X(v), y1: M.t, y2: H - M.b, class: v === 0 ? 'zero' : 'grid'}); el('text', {x: X(v), y: H - M.b + 18, 'text-anchor': 'middle', class: 'tick'}).textContent = (v > 0 ? '+' : '') + v + '%'; }
  el('text', {x: (M.l + W - M.r) / 2, y: H - 8, 'text-anchor': 'middle', class: 'tick'}).textContent = '題材內連結個股近 3 日平均漲幅（左跌右漲）';
  const yl = el('text', {x: 16, y: (M.t + H - M.b) / 2, 'text-anchor': 'middle', class: 'tick', transform: 'rotate(-90 16 ' + (M.t + H - M.b) / 2 + ')'}); yl.textContent = '討論度增幅：熱度倍數（近期日均篇數 ÷ 之前的日均，對數刻度）';
  const order = pts.slice().sort((a, b) => b.n - a.n), placed = [];
  for (const d of order) {
    const c = el('circle', {cx: X(d.y), cy: Y(d.ratio), r: Rr(d.n), fill: col(d), class: 'bubble', tabindex: 0, 'aria-label': d.term + '：' + d.n + ' 篇、' + d.ratio + ' 倍、個股近3日 ' + d.y + '%'});
    c.addEventListener('pointermove', e => showTip(d, e)); c.addEventListener('pointerleave', () => tip.style.display = 'none');
    c.addEventListener('focus', () => { const b = c.getBoundingClientRect(); showTip(d, {clientX: b.right, clientY: b.top}); }); c.addEventListener('blur', () => tip.style.display = 'none');
    c.addEventListener('click', () => goRow(d)); c.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); goRow(d); } });
  }
  for (const d of order) {                       // 直接標籤：由大到小放，會撞到已放的就不標 (留給滑鼠與表格)
    const w = d.term.length * 13 + 6, x = X(d.y), y = Y(d.ratio) - Rr(d.n) - 4, box = [x - w / 2, y - 13, x + w / 2, y + 3];
    if (box[0] < M.l || box[2] > W - 4 || box[1] < 2) continue;
    if (placed.some(b => !(box[2] < b[0] || box[0] > b[2] || box[3] < b[1] || box[1] > b[3]))) continue;
    placed.push(box); el('text', {x: x, y: y, 'text-anchor': 'middle', class: 'lab'}).textContent = d.term;
  }
  const tb = document.querySelector('#tbl tbody'); tb.replaceChildren();
  for (const d of DATA.filter(d => !only || d.cat === '全新詞')) {
    const tr = document.createElement('tr'); tr.id = 'row-' + DATA.indexOf(d); const cell = (t, cls) => { const td = document.createElement('td'); if (cls) td.className = cls; td.textContent = t; tr.appendChild(td); return td; };
    const t0 = cell(''); const dot = document.createElement('span'); dot.className = 'dot'; dot.style.background = col(d); t0.appendChild(dot);
    if (d.link) { const a = document.createElement('a'); a.href = d.link; a.target = '_blank'; a.rel = 'noopener'; a.textContent = d.term; t0.appendChild(a); } else t0.appendChild(document.createTextNode(d.term));
    cell(d.cat + (d.theme ? '：' + d.theme : '')); cell(d.n, 'n'); cell(d.ratio + '×', 'n'); cell(d.y == null ? '—' : (d.y > 0 ? '+' : '') + d.y + '%', 'n'); cell(d.stocks || '（未連到個股）'); cell(d.head || '');
    tb.appendChild(tr);
  }
}
document.getElementById('onlyNew').addEventListener('change', draw); draw();
</script></body></html>
"""


def write_html(out: pd.DataFrame, asof: pd.Timestamp, path: Path) -> None:
    data = []
    for r in out.sort_values("近期篇數", ascending=False).itertuples(index=False):
        y = r.個股近3日平均漲幅
        link = r.連結例 if str(r.連結例).startswith(("http://", "https://")) else ""
        data.append({"term": r.話題, "alias": r.別名, "neu": r.新詞, "cat": r.類別, "theme": r.對應題材, "n": int(r.近期篇數), "src": int(r.媒體家數),
                     "ratio": float(r.熱度倍數), "y": None if y != y else float(y), "lim": int(r.最近一日漲停檔數), "stocks": r.個股明細,
                     "ns": len([c for c in r.連結個股.split(",") if c]), "nomap": r.未有題材的個股, "prof": r.法說相符未報導名稱, "head": r.標題例.split(" | ")[-1][:80], "link": link})
    page = (HTML_TMPL.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
            .replace("__ASOF__", html.escape(f"{asof:%Y-%m-%d %H:%M}")).replace("__RECENT__", str(RECENT_DAYS)).replace("__BASE__", str(BASE_DAYS))
            .replace("__FLOOR__", str(BASE_FLOOR)).replace("__FLAT__", str(BUBBLE_FLAT_PCT)).replace("__STRONG__", str(BUBBLE_STRONG_PCT)).replace("__PLOTMIN__", str(PLOT_MIN_STOCKS)).replace("__PXDAY__", html.escape(str(out["股價資料日"].iloc[0]) if len(out) else "")))
    path.write_text(page, encoding="utf-8")


SHELF_HOT_MIN = 2                                  # 備查詞再浮現的條件：連結個股至少幾檔在近 5 日上榜族群的強勢成員裡


def apply_shelved(out: pd.DataFrame, asof: pd.Timestamp) -> pd.DataFrame:
    """檢視頁面判為「備查」的詞：平常不列；這次連結個股有 ≥SHELF_HOT_MIN 檔在近 5 日上榜族群、且已過冷卻期才留下 (欄位 備查再現=True)。
    要放在 add_prices 之後 (需要「近5日在上榜族群的檔數」)。"""
    sh = Decisions().shelved_terms()
    if out.empty:
        return out
    is_sh = out["話題"].isin(sh)
    back = is_sh & (out["近5日在上榜族群的檔數"] >= SHELF_HOT_MIN) & out["話題"].map(lambda t: asof >= sh.get(t, asof))
    out = out[~is_sh | back].copy()
    out["備查再現"] = out["話題"].isin(sh)
    return out


def backfill(start: pd.Timestamp, end: pd.Timestamp, out_dir: Path) -> int:
    """逐個有行情的交易日重跑 detect (當天 23:59 的視角)，累積到 新關鍵字_回補.parquet；同一 asof 重跑會覆寫該日。"""
    days = sorted({pd.Timestamp(f[-18:-8]) for f in glob.glob(PRICE_GLOB)})
    days = [d for d in days if start.normalize() <= d <= end.normalize()]
    names, frames = load_names(), []
    for d in days:
        asof = d + pd.Timedelta(hours=23, minutes=59)
        out = detect(load_news(asof), asof, names)
        out = out[out["連結個股"].str.count(",") >= PLOT_MIN_STOCKS - 1] if len(out) else out
        if len(out):
            frames.append(apply_shelved(add_prices(out, asof, names), asof))
        print(f"{d:%Y-%m-%d}：連到 ≥{PLOT_MIN_STOCKS} 檔的話題 {len(out)} 個", flush=True)
    if not frames:
        print("回補區間內沒有話題")
        return 0
    new = pd.concat(frames, ignore_index=True)
    path = out_dir / "新關鍵字_回補.parquet"
    old = pd.read_parquet(path) if path.exists() else pd.DataFrame()
    if len(old):
        old = old[~old["asof"].isin(new["asof"].unique())]
    pd.concat([old, new], ignore_index=True).sort_values("asof").to_parquet(path, index=False)
    print(f"回補 {len(days)} 個交易日 → {new['話題'].nunique()} 個不重複話題，存到 {path}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", help="假裝在這個時間 (回測用)，預設現在")
    ap.add_argument("--no-html", action="store_true")
    ap.add_argument("--out", default=str(OUT_DIR))
    ap.add_argument("--backfill-from", help="回補起日 (含)")
    ap.add_argument("--backfill-to", help="回補迄日 (含)，預設昨天")
    a = ap.parse_args()
    if a.backfill_from:
        return backfill(pd.Timestamp(a.backfill_from), pd.Timestamp(a.backfill_to) if a.backfill_to else pd.Timestamp.now().normalize() - pd.Timedelta(days=1), Path(a.out))
    asof = pd.Timestamp(a.asof) if a.asof else pd.Timestamp.now()
    if a.asof and len(a.asof) <= 10:
        asof += pd.Timedelta(hours=23, minutes=59)
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    names = load_names()
    nw = load_news(asof)
    out = detect(nw, asof, names)
    if out.empty:
        print(f"{asof:%Y-%m-%d}：沒有達門檻的新關鍵字 (新聞 {len(nw):,} 則)")
        return 0
    out = apply_shelved(add_prices(out, asof, names), asof)
    out.to_parquet(out_dir / "新關鍵字_最新.parquet", index=False)
    out.to_csv(out_dir / "新關鍵字_最新.csv", index=False, encoding="utf-8-sig")
    hist = out_dir / "新關鍵字_歷史.parquet"
    old = pd.read_parquet(hist) if hist.exists() else pd.DataFrame()
    if len(old):
        old = old[old["asof"] != asof.normalize()]
    pd.concat([old, out], ignore_index=True).to_parquet(hist, index=False)
    if not a.no_html:
        write_html(out, asof, out_dir / "新關鍵字泡泡圖.html")
    print(f"{asof:%Y-%m-%d %H:%M}：新聞 {len(nw):,} 則 → 話題 {len(out)} 個 ({out['類別'].value_counts().to_dict()})；"
          f"有連結個股的 {(out['連結個股'] != '').sum()} 個")
    show = out[out["連結個股"].str.count(",") >= PLOT_MIN_STOCKS - 1].sort_values("近期篇數", ascending=False).head(28)
    for r in show.itertuples(index=False):
        print(f"  {r.話題}｜{r.類別}{'(' + r.對應題材 + ')' if r.對應題材 else ''}｜{r.近期篇數}篇 {r.熱度倍數}×｜個股3日 {r.個股近3日平均漲幅}%｜{r.個股明細[:60]}｜別名 {r.別名[:40]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
