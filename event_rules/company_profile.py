#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
個股營運標籤：從法說會逐字稿/摘要 (alphamemo，news/collect_earnings_calls.py 已排程抓取) 整理
================================================================
使用者 2026-12-18：「營運項目」以法說逐字稿為主 (更新頻率高、有技術細節與法人提問)。
每家公司取最近 MAX_CALLS 場法說的 亮點 + 各段摘要 + 逐字稿 (免費版約 2,000 字)：
  法說提及題材   題材關鍵字.csv 的正則命中的題材與次數 (公司自己講到的題材，比新聞共現可靠)
  營運關鍵字     jieba 斷詞後，相對全體公司的特徵詞 (TF-IDF)；產品、技術、客戶類的詞
  分段文字       產品組合 / 新產品新技術 / 下游客戶 / 上游廠商 / 公司展望 (有的才列)，供檢視頁面顯示
輸出 D:/mops/news/themes/個股營運標籤.parquet (一家公司一列)。沒開法說的公司不在表內 (之後由公開資訊觀測站補)。
用法：python -m event_rules.company_profile
"""
import glob
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from event_rules import rules as R  # noqa: E402

CALL_GLOB = "/mnt/d/mops/news/earnings_call/法說摘要_*.parquet"
OUT = Path("/mnt/d/mops/news/themes/個股營運標籤.parquet")
MAX_CALLS, TOP_KW = 2, 20
SECTIONS = ["產品組合", "新產品／新技術", "下游客戶", "上游廠商", "公司展望、未來成長動能", "市場競爭策略", "訂單"]
EN_STOP = set("THE OF AND TO IN FOR ON WITH IS ARE WAS WERE BE BEEN OUR WE WILL THAT THIS AS AT BY FROM IT ITS AN OR NOT HAVE HAS HAD YOU YOUR THEY THEIR ALSO SO IF BUT CAN "
              "MORE NEXT NEW YEAR QUARTER THANK DR MR MS LET US ALL ANY WHICH WHAT ABOUT VERY MUCH WOULD COULD SHOULD THERE THAN THEN INTO OVER UP DOWN OUT".split())
FIN_RE = re.compile(r"營收|毛利|獲利|EPS|費用|年增|季增|季減|年減|同期|新台幣|億元|萬元|管理層|逐字稿|公司表示|表示|指出|法說|簡報|財報|稅後|淨利|損益|去年|今年|明年|前三季|上半年|下半年")


def _texts(row) -> tuple:
    parts, sect = [], {}
    try:
        hl = json.loads(row["亮點"]) if row["亮點"] else []
        parts += hl if isinstance(hl, list) else []
    except Exception:  # noqa: BLE001
        pass
    try:
        for k, v in json.loads(row["摘要"] or "{}").items():
            items = v.get("items") if isinstance(v, dict) else None
            if items:
                parts += items
                if k in SECTIONS:
                    sect[k] = " ".join(items)[:300]
    except Exception:  # noqa: BLE001
        pass
    parts.append(row["逐字稿"] or "")
    return "\n".join(parts), sect


def build() -> pd.DataFrame:
    files = sorted(glob.glob(CALL_GLOB))
    if not files:
        return pd.DataFrame()
    d = pd.concat(pd.read_parquet(f) for f in files)
    d = d[d["公司代號"].str.fullmatch(r"[1-9]\d{3}")].sort_values("法說日期")
    import jieba
    jieba.setLogLevel(60)
    words = {k for rx in R.THEMES.values() for k in re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,8}", rx)}
    for w in words:
        jieba.add_word(w, freq=50000)
    theme_rx = [(k, re.compile(v)) for k, v in R.THEMES.items()]
    fam = lambda t: R.THEME_PARENT.get(t) or t
    docs = {}
    for code, g in d.groupby("公司代號"):
        g = g.tail(MAX_CALLS)
        text, sect = "", {}
        for _, r in g.iterrows():
            t, s = _texts(r)
            text += "\n" + t
            sect.update(s)
        docs[code] = (g.iloc[-1], text, sect)
    name_set = set(d["公司名稱"])
    tok = lambda t: [w.upper() if w.isascii() else w for w in jieba.lcut(t)
                     if re.fullmatch(r"[\u4e00-\u9fff]{2,8}|[A-Za-z][A-Za-z0-9\-]{1,14}", w) and not FIN_RE.search(w) and w not in name_set and w.upper() not in EN_STOP]
    tfs = {c: Counter(tok(t)) for c, (_, t, _) in docs.items()}
    df = Counter(w for tf in tfs.values() for w in tf)
    n = len(tfs)
    rows = []
    for code, (last, text, sect) in docs.items():
        tf = tfs[code]
        kws = sorted(((w, k * math.log(n / df[w])) for w, k in tf.items() if k >= 2 and df[w] / n <= 0.15), key=lambda x: -x[1])[:TOP_KW]
        th = Counter()
        for k, rx in theme_rx:
            c = len(rx.findall(text))
            if c:
                th[fam(k)] += c
        rows.append({"代號": code, "名稱": last["公司名稱"], "法說日期": last["法說日期"], "連結": last["連結"],
                     "營運關鍵字": "、".join(w for w, _ in kws), "法說提及題材": json.dumps(dict(th.most_common(8)), ensure_ascii=False),
                     "分段": json.dumps(sect, ensure_ascii=False), "字數": len(text)})
    return pd.DataFrame(rows)


def load() -> dict:
    """代號 → {營運關鍵字: [..], 法說提及題材: {題材: 次數}, 法說日期, 分段}；檔案不存在回空 dict。"""
    if not OUT.exists():
        return {}
    d = pd.read_parquet(OUT)
    return {r.代號: {"kw": [w for w in r.營運關鍵字.split("、") if w], "themes": json.loads(r.法說提及題材), "date": r.法說日期,
                     "sect": json.loads(r.分段), "link": r.連結} for r in d.itertuples(index=False)}


def main() -> int:
    out = build()
    if out.empty:
        print("沒有法說摘要資料")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(OUT, index=False)
    print(f"個股營運標籤 {len(out)} 家 (法說 {out['法說日期'].min()}~{out['法說日期'].max()})")
    for c in ("8272", "6590", "3529", "5274"):
        r = out[out["代號"] == c]
        if len(r):
            print(f"  {c} {r.iloc[0]['名稱']}｜題材 {r.iloc[0]['法說提及題材'][:90]}｜關鍵字 {r.iloc[0]['營運關鍵字'][:110]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
