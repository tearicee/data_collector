#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
族群日誌重建：用「當天漲停、成交金額放大、新聞變多」的邏輯，從歷史資料重建每日熱門族群與成員
================================================================
使用者 2026-12-17：手工紀錄 (大盤多空_族群.csv / 族群類股觀察.csv) 的做法是「當天看到哪些股票漲停且成交金額放大、
新聞開始變多，就記為熱門題材」，後來太例行就沒再記 → 缺的日誌與成員由系統用同樣邏輯重建，並保留時間維度。

每個交易日：
  強勢股   漲停 (漲幅 ≥9.5%，鎖死漲停量會縮，不另要求放量)；或漲幅 ≥7% 且成交金額 ≥ 前 20 日均值 2 倍
  族群判定 (子題材，成員來自 mapping/題材概念股.csv；再彙總到母題材)
    漲停型  強勢成員 ≥3 檔 (成員 ≤8 檔的小族群 ≥2 檔)
    量增型  族群成交金額占全市場比重 ≥ 前 20 日均值 1.5 倍、≥3 檔漲 3% 以上、成員中位數勝大盤 2% 以上
            (記憶體、航運這類大型股放量上漲但不漲停的日子)
  分數     強勢成員集中度 (超幾何檢定：相對當天全市場強勢股比例) + 漲 5% 以上成員集中度
           + 2×log2(金額占比放大倍數) + 前一日前兩名的族群 +2 (主流有延續性)
  新聞     題材關鍵字在標題出現的篇數 (前一交易日 13:30 後 ~ 當日 13:30 前) 與前 60 日基準的倍數 (只記錄，不進分數)
  強勢族群旗標  1 = 有漲停型族群且漲停成員 ≥3；-1 = 沒有任何族群上榜且多數族群下跌；其餘 0

輸出 (D:/mops/news/themes/)：
  族群日誌_重建.parquet / .csv   每日上榜族群 (名次、母題材、代表子題材、型態、強勢成員、金額放大、新聞倍數)
  族群成員_重建.parquet          每日 × 族群 × 強勢成員
  每日強弱_重建.parquet          每日強勢族群旗標、全市場強勢股數
  題材成員_時序.parquet / .csv   題材 × 個股：首次/最近一次跟著族群走強的日期、次數、狀態 (活躍/休眠/未曾走強)
  候選成員.parquet / .csv        對照表沒收、但多次在某族群上榜日一起走強的個股 (附產業、共現新聞數) → 待確認
  未歸類強勢股.parquet           每日沒有任何題材歸屬的強勢股 (依產業分組，附 jieba 斷詞後的新聞關鍵字)
  未歸類個股.parquet / .csv      沒有題材歸屬、近 60 個交易日強勢 ≥3 天的個股，一檔一列 (檢視頁面用)
  手工_主流日誌.parquet / 手工_族群成員.parquet   使用者手工紀錄整理後 (題材別名正規化、成員日期往前 1 個交易日)
用法：python -m event_rules.theme_rebuild [--start 2023-05-01] [--manual-dir DIR] [--evaluate]
"""
import argparse
import glob
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import hypergeom

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from event_rules import rules as R  # noqa: E402
from event_rules.freshness import ROUNDUP_RE  # noqa: E402
from event_rules.theme_adjust import Adjustments, family_of  # noqa: E402

PRICE_GLOB = "/mnt/d/finmind_data/TaiwanStockPrice/*/TaiwanStockPrice_*.parquet"
STOCK_INFO = "/mnt/d/finmind_data/TaiwanStockInfo/TaiwanStockInfo.parquet"
INDUSTRY_GLOB = "/mnt/d/mops/MopsIndustry/*/MopsIndustry_*.parquet"
NEWS_TAGGED = "/mnt/d/mops/news/tagged/新聞標籤_*.parquet"
OUT_DIR = Path("/mnt/d/mops/news/themes")
MANUAL_DIR = OUT_DIR / "手工原始"

LIMIT_PCT, SOFT_PCT, SOFT_AMT = 9.5, 7.0, 2.0         # 強勢股：漲停；或 ≥7% 且金額 ≥2 倍
AMT_WINDOW = 20
SMALL_BASKET, MIN_K, MIN_K_SMALL = 8, 3, 2
VOL_SHARE, VOL_UP_PCT, VOL_UP_N, VOL_EXCESS = 1.5, 3.0, 3, 2.0   # 量增型
W_AMT, W_UP5, HYST, MIN_SCORE, TOP_N = 2.0, 1.0, 2.0, 4.0, 8
NEWS_BASE_DAYS = 60
ACTIVE_DAYS, CAND_MIN_DAYS, CAND_MIN_SHARE = 120, 3, 0.25      # 成員活躍判定；候選成員門檻
KW_MAX_DF, KW_MIN_LIFT = 0.003, 8.0                            # 未歸類強勢股的新聞關鍵字：全體標題出現率 <0.3% (排除 公布/每股/公司 這類通用詞)、lift ≥8
# 手工題材名 → 對照表題材 (寫法不同者)；對不上的保留原名
MANUAL_ALIAS = {"光通訊": "矽光子", "CPO": "矽光子", "被動元件": "被動", "BBU": "BBU/電源", "機殼": "AI伺服器-機殼", "低軌衛星": "低軌",
                "IPC": "工業電腦", "海運": "航運", "散裝": "航運", "散裝航運": "航運", "散裝海運": "航運", "特化": "特用化學", "顯卡": "顯示卡",
                "POWER": "power", "Power": "power", "旅行社": "旅遊", "IC封測": "封測", "載板": "PCB-ABF載板", "廠務": "半導體廠務",
                "伺服器": "AI伺服器", "神盾集團": "神盾", "CoWoS": "CoWoS/先進封裝", "權值": "權值股"}
MANUAL_SKIP = {"無", "None", "出國", "沒看盤", "全市場"}


# ---------------------------------------------------------------- 資料
def load_panel(start: str):
    """回傳 (漲跌幅%, 成交金額) 兩張 日×個股 表；漲跌幅對參考價 (收盤-漲跌)。往前多讀 60 天算均量。"""
    lo = str((pd.Timestamp(start) - pd.Timedelta(days=60)).date())
    files = [f for f in sorted(glob.glob(PRICE_GLOB)) if f[-18:-8] >= lo]
    px = pd.concat(pd.read_parquet(f, columns=["date", "stock_id", "Trading_money", "close", "spread"]) for f in files)
    si = pd.read_parquet(STOCK_INFO, columns=["stock_id", "stock_name", "type"]).drop_duplicates("stock_id", keep="last")
    listed = set(si.loc[si["type"].isin(["twse", "tpex"]), "stock_id"])
    px = px[px["stock_id"].str.fullmatch(r"[1-9]\d{3}") & px["stock_id"].isin(listed)]
    px["date"] = pd.to_datetime(px["date"])
    prev = px["close"] - px["spread"]
    px["pct"] = px["spread"] / prev.where(prev > 0) * 100
    pct = px.pivot_table(index="date", columns="stock_id", values="pct", aggfunc="last")
    amt = px.pivot_table(index="date", columns="stock_id", values="Trading_money", aggfunc="last")
    names = {c: re.sub(r"[*]|-KY|-創$", "", n) for c, n in zip(si["stock_id"], si["stock_name"])}
    f = sorted(glob.glob(INDUSTRY_GLOB))
    ind = pd.read_parquet(f[-1], columns=["stock_id", "category"]) if f else pd.DataFrame(columns=["stock_id", "category"])
    return pct, amt, names, dict(zip(ind["stock_id"].astype(str), ind["category"]))


def load_baskets(columns) -> dict:
    """子題材 → 成員 (只留有股價的上市櫃普通股、≥2 檔)。母題材聯集不當成族群 (太大、沒有鑑別力)。"""
    out = {}
    for t, lst in R.THEME_STOCKS.items():
        if t in R.THEME_PARENT.values() and t not in R.THEME_PARENT:   # 純母題材 (聯集)
            continue
        m = [c for c in dict.fromkeys(lst) if c in columns]
        if len(m) >= 2:
            out[t] = m
    return out


def apply_adjustments(baskets: dict, adj, columns) -> tuple:
    """人工調整 (mapping/族群調整.csv)：沒有起迄日的直接改成員；有起迄日的回傳「逐日成員」函式給重建用。
    調整檔裡的新題材名 = 自建族群。回傳 (baskets, dated)；dated: 題材 → (全期間可能的成員, day → 當日成員)。"""
    if not adj:
        return baskets, {}
    out, dated = dict(baskets), {}
    fam_rm = defaultdict(set)                       # 從母題材移除 (檢視頁面「大籃子瘦身」) → 該母題材底下每個子題材都拿掉這檔
    for code, theme, act, lo, hi in adj.rows:
        if act == "移除" and lo == pd.Timestamp.min and hi == pd.Timestamp.max and theme not in out:
            fam_rm[theme].add(code)
    for t in list(out):
        rm = fam_rm.get(family(t))
        if rm:
            out[t] = [c for c in out[t] if c not in rm]
            if len(out[t]) < 2:
                out.pop(t)
    for t in adj.themes():
        base = out.get(t, [])
        if adj.changes_over_time(t):
            every = [c for c in dict.fromkeys(base + [c for c, a, _, _ in adj.by_theme[t] if a == "加入"]) if c in columns]
            if len(every) >= 2:
                out[t] = every
                dated[t] = (lambda day, t=t, base=base: [c for c in adj.members(t, base, day) if c in columns])
        else:
            m = [c for c in adj.members(t, base, pd.Timestamp.now()) if c in columns]
            if len(m) >= 2:
                out[t] = m
            else:
                out.pop(t, None)
    return out, dated


def family(t: str) -> str:
    return family_of(t)                             # 族群歸屬調整.csv 優先，其次對照表的母題材


def reaction_days(times: pd.Series, days: list) -> list:
    """新聞歸到「反應日」：13:30 前 → 當日 (若為交易日)，否則下一個交易日。"""
    idx = pd.DatetimeIndex(days)
    d = times.dt.normalize()
    pos = idx.searchsorted(d.values, side="left")
    same = (pos < len(idx)) & (idx[np.minimum(pos, len(idx) - 1)] == d.values) & ((times.dt.hour * 60 + times.dt.minute) < 13 * 60 + 30).values
    pos2 = np.where(same, pos, idx.searchsorted(d.values, side="right"))
    return [idx[p] if p < len(idx) else pd.NaT for p in pos2]


def load_news(days: list, start: str) -> pd.DataFrame:
    lo = (pd.Timestamp(start) - pd.Timedelta(days=NEWS_BASE_DAYS * 2)).strftime("%Y-%m")
    files = [f for f in sorted(glob.glob(NEWS_TAGGED)) if f[-15:-8] >= lo]
    nw = pd.concat(pd.read_parquet(f, columns=["發布時間", "標題", "個股代號"]) for f in files)
    nw = nw[~nw["標題"].str.contains(ROUNDUP_RE, na=False)].drop_duplicates("標題")
    nw["rday"] = reaction_days(nw["發布時間"], days)
    return nw.dropna(subset=["rday"])


def theme_news_counts(nw: pd.DataFrame, fams: set, days: list) -> pd.DataFrame:
    """母題材 × 反應日 的標題篇數 (題材關鍵字.csv 的正則)。"""
    cols = {}
    for f in sorted(fams):
        rx = R.THEMES.get(f)
        if rx:
            cols[f] = nw.loc[nw["標題"].str.contains(rx, na=False), "rday"].value_counts()
    return pd.DataFrame(cols).reindex(days).fillna(0)


# ---------------------------------------------------------------- 每日族群
def rebuild(pct, amt, baskets, start: str, dated: dict | None = None):
    amt = amt.reindex(index=pct.index, columns=pct.columns)        # 兩張表的個股欄位可能不同 (整段期間沒有成交金額的股票)
    ratio = amt / amt.rolling(AMT_WINDOW, min_periods=10).mean().shift(1)
    pct = pct.astype(float)
    b = lambda x: x.fillna(False).astype(bool)             # 缺值 (停牌、新上市) 一律當不成立
    lim = b(pct >= LIMIT_PCT)
    strong = lim | b((pct >= SOFT_PCT) & (ratio.astype(float) >= SOFT_AMT))
    up5, up3 = b(pct >= 5), b(pct >= VOL_UP_PCT)
    mkt = pct.median(axis=1)
    tot = amt.sum(axis=1)
    share = pd.DataFrame({t: amt[m].sum(axis=1) / tot for t, m in baskets.items()})
    share_ratio = share / share.rolling(AMT_WINDOW, min_periods=10).mean().shift(1)
    log10 = math.log(10)
    daily, members, flags, prev_top = [], [], [], set()
    for d in pct.index[pct.index >= pd.Timestamp(start)]:
        p = pct.loc[d]
        s_set, l_set = set(strong.columns[strong.loc[d].values]), set(lim.columns[lim.loc[d].values])
        u5, u3 = set(up5.columns[up5.loc[d].values]), set(up3.columns[up3.loc[d].values])
        n_all, sr = int(p.notna().sum()), share_ratio.loc[d]
        fam_best, fam_members, neg = {}, defaultdict(set), 0
        for t, m in baskets.items():
            if dated and t in dated:                 # 有起迄日的人工調整：當日成員 (金額占比仍用全期間成員算，差異很小)
                m = dated[t](d)
                if len(m) < 2:
                    continue
            v = p[m].dropna()
            if v.empty:
                continue
            med_ex = float(v.median() - mkt[d])
            neg += med_ex < 0
            ks = s_set.intersection(m)
            a = float(sr.get(t, np.nan))
            is_limit = len(ks) >= (MIN_K_SMALL if len(m) <= SMALL_BASKET else MIN_K)
            is_vol = a == a and a >= VOL_SHARE and len(u3.intersection(m)) >= VOL_UP_N and med_ex >= VOL_EXCESS
            if not (is_limit or is_vol):
                continue
            sc = -hypergeom.logsf(len(ks) - 1, n_all, max(len(s_set), 1), len(m)) / log10 if ks else 0.0
            sc += W_UP5 * (-hypergeom.logsf(len(u5.intersection(m)) - 1, n_all, max(len(u5), 1), len(m)) / log10)
            if a == a and a > 1:
                sc += W_AMT * math.log2(a)
            f = family(t)
            if f in prev_top:
                sc += HYST
            lead = ks or u3.intersection(m)
            fam_members[f] |= lead
            if f not in fam_best or sc > fam_best[f]["score"]:
                fam_best[f] = {"score": sc, "子題材": t, "型態": "漲停型" if is_limit else "量增型", "成員數": len(m),
                               "強勢數": len(ks), "漲停數": len(l_set.intersection(m)), "金額占比倍數": round(a, 2) if a == a else np.nan,
                               "中位超額": round(med_ex, 2)}
        ranked = sorted(((f, x) for f, x in fam_best.items() if x["score"] >= MIN_SCORE), key=lambda kv: -kv[1]["score"])[:TOP_N]
        for rank, (f, x) in enumerate(ranked, 1):
            mem = sorted(fam_members[f], key=lambda c: -p.get(c, 0))
            daily.append({"日期": d, "名次": rank, "母題材": f, **x, "score": round(x["score"], 2), "母題材強勢數": len(mem), "強勢成員": ",".join(mem)})
            for c in mem:
                members.append({"日期": d, "母題材": f, "子題材": x["子題材"], "代號": c, "漲跌幅": round(float(p[c]), 2),
                                "金額倍數": round(float(ratio.at[d, c]), 2) if ratio.at[d, c] == ratio.at[d, c] else np.nan, "漲停": c in l_set})
        has_strong = any(x["型態"] == "漲停型" and x["漲停數"] >= 3 for _, x in ranked)
        weak = not ranked and (neg / max(len(baskets), 1) >= 0.6 or mkt[d] <= -1.0)
        flags.append({"日期": d, "強勢族群": 1 if has_strong else (-1 if weak else 0), "上榜族群數": len(ranked), "全市場強勢股": len(s_set),
                      "全市場漲停": len(l_set), "大盤中位漲跌": round(float(mkt[d]), 2)})
        prev_top = {f for f, _ in ranked[:2]}
    dcols = ["日期", "名次", "母題材", "score", "子題材", "型態", "成員數", "強勢數", "漲停數", "金額占比倍數", "中位超額", "母題材強勢數", "強勢成員"]
    mcols = ["日期", "母題材", "子題材", "代號", "漲跌幅", "金額倍數", "漲停"]
    return pd.DataFrame(daily, columns=dcols), pd.DataFrame(members, columns=mcols), pd.DataFrame(flags), strong, lim, ratio


# ---------------------------------------------------------------- 成員時序、候選成員、未歸類
def membership_timeline(members: pd.DataFrame, baskets: dict, last_day: pd.Timestamp, days: list) -> pd.DataFrame:
    """題材 × 個股：跟著族群走強的首次/最近日期與次數。對照表成員沒走強過的也列出 (狀態=未曾走強)。"""
    pos = {d: i for i, d in enumerate(days)}
    g = members.groupby(["母題材", "代號"]).agg(首次走強=("日期", "min"), 最近走強=("日期", "max"), 走強天數=("日期", "nunique"),
                                              漲停天數=("漲停", "sum")).reset_index()
    in_basket = defaultdict(set)
    for t, m in baskets.items():
        in_basket[family(t)] |= set(m)
    g["對照表成員"] = [c in in_basket[f] for f, c in zip(g["母題材"], g["代號"])]
    g["距今交易日"] = [pos[last_day] - pos[d] for d in g["最近走強"]]
    g["狀態"] = np.where(g["距今交易日"] <= ACTIVE_DAYS, "活躍", "休眠")
    seen = set(zip(g["母題材"], g["代號"]))
    rest = [{"母題材": f, "代號": c, "走強天數": 0, "漲停天數": 0, "對照表成員": True, "狀態": "未曾走強"} for f, m in in_basket.items() for c in m if (f, c) not in seen]
    return pd.concat([g, pd.DataFrame(rest)], ignore_index=True)


def candidate_members(daily, strong, baskets, names, industry, nw) -> pd.DataFrame:
    """對照表沒收、但多次在某族群上榜日一起走強的個股。條件：一起走強 ≥3 天，且占該股強勢日的 ≥25%。
    證據欄：同產業成員數、標題同時出現該股與題材關鍵字的新聞數。只是候選，分類仍要查官方來源或人工確認。"""
    in_basket = defaultdict(set)
    for t, m in baskets.items():
        in_basket[family(t)] |= set(m)
    top = daily[daily["名次"] <= 3]
    strong_days = strong.sum()
    co = Counter()
    for d, f in zip(top["日期"], top["母題材"]):
        for c in strong.columns[strong.loc[d].values]:
            if c not in in_basket[f]:
                co[(f, c)] += 1
    fam_ind = {f: Counter(industry.get(c, "") for c in m) for f, m in in_basket.items()}
    title_by_stock = defaultdict(list)
    for t, cs in zip(nw["標題"], nw["個股代號"].fillna("")):
        for c in cs.split(","):
            if c and (c in t or names.get(c, "\0") in t):
                title_by_stock[c].append(t)
    rows = []
    for (f, c), n in co.items():
        tot = int(strong_days.get(c, 0))
        if n < CAND_MIN_DAYS or n / max(tot, 1) < CAND_MIN_SHARE:
            continue
        rx = R.THEMES.get(f)
        hits = [t for t in title_by_stock.get(c, []) if rx and re.search(rx, t)]
        same_ind = fam_ind[f].get(industry.get(c, ""), 0)
        if not hits and same_ind < 2:               # 沒有新聞共現、產業也不同 → 多半只是同一天剛好都強
            continue
        rows.append({"母題材": f, "代號": c, "名稱": names.get(c, ""), "產業": industry.get(c, ""), "一起走強天數": n, "該股強勢天數": tot,
                     "占比": round(n / max(tot, 1), 2), "族群內同產業成員數": same_ind, "共現新聞數": len(hits), "新聞例": " | ".join(hits[-2:])[:160],
                     "已有其他題材": any(c in m for m in baskets.values())})
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    # 等級：A 新聞共現 ≥3 篇且一起走強 ≥4 天 (抽查多為正確的多重歸屬)；B 有新聞共現；C 只有同產業 (僅供參考)
    out["等級"] = np.where((out["共現新聞數"] >= 3) & (out["一起走強天數"] >= 4), "A", np.where(out["共現新聞數"] >= 1, "B", "C"))
    return out.sort_values(["等級", "共現新聞數", "一起走強天數"], ascending=[True, False, False])


def _tokenizer(names: dict):
    import jieba
    jieba.setLogLevel(60)
    for w in set(names.values()) | {k for rx in R.THEMES.values() for k in re.findall(r"[\u4e00-\u9fffA-Za-z0-9/+\-]{2,}", rx)}:
        if 2 <= len(w) <= 8:
            jieba.add_word(w, freq=50000)
    stop = set("的 了 是 在 與 和 及 將 為 也 都 被 把 對 從 到 於 等 有 無 不 這 那 其 並 但 而 或 就 還 更 再 又 已 可 能 會 要 讓 給 向 以 之 所 因 由 股 元 億 萬 年 月 日 季 檔".split())
    price = next(re.compile(m["text"]) for m in R.MODIFIERS if m["tag"] == "行情描述")

    def tok(title: str) -> set:
        t = re.sub(r"《[^》]*》|〈[^〉]*〉|【[^】]*】", " ", title)
        return {w.upper() if w.isascii() else w for w in jieba.lcut(t)
                if len(w) >= 2 and w not in stop and not re.fullmatch(r"[\d.%％,/:\-]+", w) and w not in names.values() and not price.search(w)}
    return tok


def unmapped_strong(strong, lim, pct, ratio, baskets, names, industry, nw, start) -> pd.DataFrame:
    """沒有任何題材歸屬的強勢股，依日期×產業分組 (≥2 檔才列)；附這些個股反應日新聞標題的特徵詞 (jieba，對全體標題算 lift)。"""
    mapped = {c for m in baskets.values() for c in m}
    tok = _tokenizer(names)
    nw = nw.assign(tokens=[tok(t) for t in nw["標題"]])
    df_all, n_all = Counter(), len(nw)
    for ts in nw["tokens"]:
        df_all.update(ts)
    by = defaultdict(list)
    for d, cs, ts, t in zip(nw["rday"], nw["個股代號"].fillna(""), nw["tokens"], nw["標題"]):
        for c in cs.split(","):
            if c and c not in mapped and (c in t or names.get(c, "\0") in t):
                by[(d, c)].append(ts)
    rows = []
    for d in strong.index[strong.index >= pd.Timestamp(start)]:
        cs = [c for c in strong.columns[strong.loc[d].values] if c not in mapped]
        grp = defaultdict(list)
        for c in cs:
            grp[industry.get(c, "未知")].append(c)
        for ind, lst in grp.items():
            if len(lst) < 2:
                continue
            docs = [ts for c in lst for ts in by.get((d, c), [])]
            cnt = Counter(w for ts in docs for w in ts)
            kws = sorted(((w, k, (k / len(docs)) / ((df_all[w] + 1) / n_all)) for w, k in cnt.items() if k >= 2 and df_all[w] / n_all < KW_MAX_DF),
                         key=lambda x: -x[1] * math.log(max(x[2], 1.01)))
            rows.append({"日期": d, "產業": ind, "檔數": len(lst), "漲停數": int(sum(lim.at[d, c] for c in lst)),
                         "個股": ",".join(f"{c}{names.get(c, '')}" for c in sorted(lst, key=lambda c: -pct.at[d, c])),
                         "有新聞檔數": sum(1 for c in lst if by.get((d, c))), "新聞關鍵字": "、".join(f"{w}({k})" for w, k, lf in kws[:8] if lf >= KW_MIN_LIFT)})
    return pd.DataFrame(rows)


def unmapped_stocks(daily, strong, lim, baskets, names, industry, nw, days, lookback: int = 60) -> pd.DataFrame:
    """沒有任何題材歸屬的個股，近 lookback 個交易日強勢 ≥3 天者，一檔一列 (檢視頁面「未歸類」清單用)：
    強勢/漲停天數、最近一次、強勢那些天有哪些族群上榜 (前 3 名的母題材與天數)、近期點名標題。"""
    mapped = {c for m in baskets.values() for c in m}
    win = days[-lookback:]
    s, l = strong.loc[win], lim.loc[win]
    cnt = s.sum()
    codes = [c for c in cnt.index[cnt >= 3] if c not in mapped]
    top = daily[daily["名次"] <= 3].groupby("日期")["母題材"].apply(list).to_dict()
    titles = defaultdict(list)
    recent = nw[nw["rday"] >= win[0]]
    for t, cs in zip(recent["標題"], recent["個股代號"].fillna("")):
        for c in cs.split(","):
            if c in codes and (c in t or names.get(c, "\0") in t):
                titles[c].append(t)
    rows = []
    for c in codes:
        ds = list(s.index[s[c].values])
        co = Counter(f for d in ds for f in top.get(d, []))
        rows.append({"代號": c, "名稱": names.get(c, ""), "產業": industry.get(c, ""), "強勢天數": int(cnt[c]), "漲停天數": int(l[c].sum()),
                     "最近強勢日": ds[-1], "同日上榜族群": json.dumps(dict(co.most_common(4)), ensure_ascii=False),
                     "新聞數": len(titles[c]), "標題例": " | ".join(dict.fromkeys(titles[c][-3:]))[:240]})
    out = pd.DataFrame(rows)
    return out.sort_values(["強勢天數", "漲停天數"], ascending=False) if len(out) else out


# ---------------------------------------------------------------- 手工紀錄
def _split(s: str) -> list:
    return [x.strip() for x in re.split(r"[+、,/，\s]+", s or "") if x.strip() and x.strip() not in MANUAL_SKIP]


def load_manual(manual_dir: Path, days: list, valid_codes: set):
    """回傳 (主流日誌, 族群成員, 問題列)。成員日期往前 1 個交易日 (使用者註記，已用股價驗證)；題材名套別名。"""
    import csv
    pos = {d: i for i, d in enumerate(days)}
    log, mem, bad = [], [], []
    p1, p2 = manual_dir / "大盤多空_族群.csv", manual_dir / "族群類股觀察.csv"
    if p1.exists():
        rows = list(csv.reader(open(p1, encoding="utf-8-sig")))
        hdr = [h.replace("\n", "") for h in rows[0]]
        for r in rows[1:]:
            if not r or not re.fullmatch(r"\d{4}-\d\d-\d\d", r[0]):
                continue
            r = r + [""] * (20 - len(r))
            num = {hdr[i]: (int(r[i]) if re.fullmatch(r"-?\d+", r[i].strip()) else None) for i in range(6, 20)}
            themes = [(lv, t) for i, lv in ((2, "主流"), (3, "二線"), (4, "二線"), (5, "二線")) for t in _split(r[i])]
            log.append({"日期": pd.Timestamp(r[0]), "主觀多空": r[1].strip(), "題材": [MANUAL_ALIAS.get(t, t) for _, t in themes],
                        "層級": [lv for lv, _ in themes], "原始寫法": [t for _, t in themes], **num})
    if p2.exists():
        for r in list(csv.reader(open(p2, encoding="utf-8-sig")))[1:]:
            r = r + [""] * (19 - len(r))
            pairs = []
            if re.fullmatch(r"\d{4}-\d\d-\d\d", r[0].strip()) and r[1].strip():
                pairs.append((r[0].strip(), r[1].strip(), [r[2].strip()]))
            if re.fullmatch(r"\d{4}-\d\d-\d\d", r[10].strip()) and r[11].strip() not in ("", "None"):
                pairs.append((r[10].strip(), r[11].strip(), [c.strip() for c in r[12:] if c.strip()]))
            for ds, g, codes in pairs:
                d = pd.Timestamp(ds)
                i = pos.get(d)
                if i is None:                                         # 紀錄日不是交易日 → 取之前最近的交易日
                    i = int(pd.DatetimeIndex(days).searchsorted(d, side="left"))
                for c in codes:
                    if c not in valid_codes:
                        bad.append({"日期": ds, "族群": g, "值": c, "問題": "不是有效的上市櫃代號"})
                        continue
                    if i >= 1:
                        mem.append({"日期": days[i - 1], "紀錄日": d, "族群": MANUAL_ALIAS.get(g, g), "原始寫法": g, "代號": c})
    return pd.DataFrame(log), pd.DataFrame(mem).drop_duplicates(["日期", "族群", "代號"]) if mem else pd.DataFrame(), pd.DataFrame(bad)


def evaluate(daily, flags, mlog, mmem, members) -> None:
    """重建結果對照手工紀錄 (手工主流歸到母題材)。"""
    by_day = daily.groupby("日期")["母題材"].apply(list).to_dict()
    known = set(R.THEME_STOCKS) | set(R.THEME_PARENT)
    rows = []
    for r in mlog.itertuples(index=False):
        ts = [family(t) for t in r.題材 if t in known]
        if not ts or r.日期 not in set(flags["日期"]):
            continue
        rk = by_day.get(r.日期, [])
        rows.append((r.日期, rk.index(ts[0]) + 1 if ts[0] in rk else 99, any(t in rk for t in ts)))
    e = pd.DataFrame(rows, columns=["d", "rank", "any"])
    e["期間"] = np.where(e.d >= "2025-07-01", "2025-07 起", np.where(e.d >= "2024-07-01", "2024-07~2025-06", "2023-05~2024-06"))
    print("手工主流在重建名次中的位置：")
    print(e.groupby("期間").agg(天數=("d", "size"), 第1名=("rank", lambda x: (x == 1).mean()), 前3名=("rank", lambda x: (x <= 3).mean()),
                              前5名=("rank", lambda x: (x <= 5).mean()), 任一手工題材上榜=("any", "mean")).round(2).to_string())
    col = "強勢族群"
    if col in mlog:
        m = mlog[["日期", col]].dropna().merge(flags[["日期", col]], on="日期", suffixes=("_手工", "_重建"))
        print("強勢族群旗標 (列=手工、欄=重建)：")
        print(pd.crosstab(m[f"{col}_手工"].astype(int), m[f"{col}_重建"]).to_string())
        print(f"完全一致 {(m[f'{col}_手工'] == m[f'{col}_重建']).mean():.0%}；方向不相反 {((m[f'{col}_手工'] * m[f'{col}_重建']) >= 0).mean():.0%}")
    if len(mmem):
        s = set(zip(members["日期"], members["代號"]))
        hit = np.array([(d, c) in s for d, c in zip(mmem["日期"], mmem["代號"])])
        print(f"手工族群成員 (位移後) {len(mmem)} 筆中，當日也在重建的上榜族群強勢成員裡：{hit.mean():.0%}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2023-05-01")
    ap.add_argument("--manual-dir", default=str(MANUAL_DIR))
    ap.add_argument("--evaluate", action="store_true", help="對照手工紀錄印出吻合度")
    ap.add_argument("--out", default=str(OUT_DIR))
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    pct, amt, names, industry = load_panel(a.start)
    adj = Adjustments()
    baskets, dated = apply_adjustments(load_baskets(set(pct.columns)), adj, set(pct.columns))
    if adj:
        print(f"人工調整 {len(adj.rows)} 列 (題材 {len(adj.themes())} 個)" + (f"；格式有誤略過 {adj.bad}" if adj.bad else ""))
    days = list(pct.index)
    daily, members, flags, strong, lim, ratio = rebuild(pct, amt, baskets, a.start, dated)
    nw = load_news(days, a.start)
    cnt = theme_news_counts(nw, set(daily["母題材"]), days)
    base = cnt.rolling(NEWS_BASE_DAYS, min_periods=20).mean().shift(1)
    daily["新聞篇數"] = [int(cnt.at[d, f]) if f in cnt else np.nan for d, f in zip(daily["日期"], daily["母題材"])]
    daily["新聞倍數"] = [round(cnt.at[d, f] / max(base.at[d, f], 0.5), 1) if f in cnt and base.at[d, f] == base.at[d, f] else np.nan
                      for d, f in zip(daily["日期"], daily["母題材"])]
    daily["強勢成員名稱"] = [",".join(names.get(c, c) for c in s.split(",")[:12]) for s in daily["強勢成員"]]
    members["名稱"] = members["代號"].map(names)
    timeline = membership_timeline(members, baskets, days[-1], days)
    timeline["名稱"] = timeline["代號"].map(names)
    cand = candidate_members(daily, strong.loc[strong.index >= pd.Timestamp(a.start)], baskets, names, industry, nw)
    unm = unmapped_strong(strong, lim, pct, ratio, baskets, names, industry, nw[nw["rday"] >= pd.Timestamp(a.start)], a.start)
    ustk = unmapped_stocks(daily, strong, lim, baskets, names, industry, nw, days)
    mlog, mmem, bad = load_manual(Path(a.manual_dir), days, set(pct.columns))
    for name, df, csv_too in (("族群日誌_重建", daily, True), ("族群成員_重建", members, False), ("每日強弱_重建", flags, True),
                              ("題材成員_時序", timeline, True), ("候選成員", cand, False), ("未歸類強勢股", unm, True), ("未歸類個股", ustk, True),
                              ("手工_主流日誌", mlog, False), ("手工_族群成員", mmem, False), ("手工_問題列", bad, True)):
        if len(df):
            df.to_parquet(out / f"{name}.parquet", index=False)
            if csv_too:
                df.to_csv(out / f"{name}.csv", index=False, encoding="utf-8-sig")
    if len(cand):                                   # CSV 只放 A、B 級 (C 級只有同產業，量大且不可靠，留在 parquet)
        cand[cand["等級"] != "C"].to_csv(out / "候選成員.csv", index=False, encoding="utf-8-sig")
    print(f"期間 {flags['日期'].min().date()}~{flags['日期'].max().date()} 共 {len(flags)} 個交易日；子題材籃 {len(baskets)} 個")
    print(f"族群日誌 {len(daily)} 列 (有族群上榜的 {daily['日期'].nunique()} 天，平均每天 {len(daily) / len(flags):.1f} 個)；"
          f"型態 {daily['型態'].value_counts().to_dict()}；強勢族群旗標 {flags['強勢族群'].value_counts().sort_index().to_dict()}")
    print(f"成員時序 {len(timeline)} 列：{timeline['狀態'].value_counts().to_dict()}；候選成員 {len(cand)} 筆 ({cand['等級'].value_counts().sort_index().to_dict() if len(cand) else {}})；未歸類強勢股群 {len(unm)} 個；手工問題列 {len(bad)}")
    if a.evaluate and len(mlog):
        evaluate(daily, flags, mlog, mmem, members)
    return 0


if __name__ == "__main__":
    sys.exit(main())
