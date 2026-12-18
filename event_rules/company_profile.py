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
沒開法說的公司 (使用者 2026-12-18)：用公開資訊觀測站「主要經營業務」(event_rules/company_basic.py 抓的 公司基本資料.parquet) 補：
  營運關鍵字 = 業務項目逐項拆開 (去掉 製造/買賣/銷售 等尾綴)；提及題材 = 同一套題材正則。來源欄標明 法說 / 公開資訊觀測站。
  有法說的公司也把主要經營業務放進「分段」供檢視頁面顯示。
輸出 D:/mops/news/themes/個股營運標籤.parquet (一家公司一列)。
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
BASIC = Path("/mnt/d/mops/news/themes/公司基本資料.parquet")
BIZ_TAIL_RE = re.compile(r"(之|的)?(研究|研發|開發|設計|製造|加工|買賣|銷售|進出口|代理|經銷|批發|零售|租賃|安裝|維修|測試|服務|業務|貿易|及|與|等)+業?$")
BIZ_HEAD_RE = re.compile(r"^(各種|各類|各式|各項|其他|一般|有關|前述|上述|前各項|相關)+")
BIZ_DROP_RE = re.compile(r"^(國際|輸出業|製造輸出業|除許可業務外|得經營|法令非禁止|國際貿易|進出口貿易|設計|製造|測試|銷售|買賣|研究|開發|服務)?$|經營法令|許可業務")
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
                     "分段": json.dumps(sect, ensure_ascii=False), "字數": len(text), "來源": "法說", "主要經營業務": ""})
    out = pd.DataFrame(rows)
    if not BASIC.exists():
        return out
    b = pd.read_parquet(BASIC)
    b = b[b["主要經營業務"].fillna("") != ""]
    biz = dict(zip(b["代號"], b["主要經營業務"]))
    if len(out):                                     # 有法說的公司：主要經營業務只當補充顯示
        out["主要經營業務"] = out["代號"].map(biz).fillna("")
    have = set(out["代號"]) if len(out) else set()
    extra = []
    for r in b[~b["代號"].isin(have)].itertuples(index=False):
        th = Counter()
        for k, rx in theme_rx:
            c = len(rx.findall(r.主要經營業務))
            if c:
                th[fam(k)] += c
        extra.append({"代號": r.代號, "名稱": re.sub(r"股份有限公司|有限公司", "", r.名稱), "法說日期": "", "連結": "",
                      "營運關鍵字": "、".join(business_items(r.主要經營業務)[:TOP_KW]), "法說提及題材": json.dumps(dict(th.most_common(8)), ensure_ascii=False),
                      "分段": "{}", "字數": len(r.主要經營業務), "來源": "公開資訊觀測站", "主要經營業務": r.主要經營業務})
    return pd.concat([out, pd.DataFrame(extra)], ignore_index=True)


def business_items(text: str) -> list:
    """主要經營業務 → 逐項的業務/產品名稱 (去掉營業項目代碼、編號、製造買賣等尾綴、法條式敘述)。"""
    t = re.sub(r"[（(][^）)]{0,30}[）)]|[A-Z]{1,2}\d{5,6}|\d+\s*[.、)）]", " ", text or "")
    out = []
    for seg in re.split(r"[、，,。；;．:：\n\s]+|及|與", t):
        w = BIZ_HEAD_RE.sub("", seg.strip(" -"))
        w = BIZ_TAIL_RE.sub("", w)
        if 2 <= len(w) <= 14 and not BIZ_DROP_RE.search(w) and w not in out:
            out.append(w)
    return out


def load() -> dict:
    """代號 → {營運關鍵字: [..], 法說提及題材: {題材: 次數}, 法說日期, 分段}；檔案不存在回空 dict。"""
    if not OUT.exists():
        return {}
    d = pd.read_parquet(OUT)
    if "來源" not in d:
        d = d.assign(來源="法說", 主要經營業務="")
    return {r.代號: {"kw": [w for w in r.營運關鍵字.split("、") if w], "themes": json.loads(r.法說提及題材), "date": r.法說日期,
                     "sect": json.loads(r.分段), "link": r.連結, "src": r.來源, "biz": r.主要經營業務} for r in d.itertuples(index=False)}


def main() -> int:
    out = build()
    if out.empty:
        print("沒有法說摘要資料")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(OUT, index=False)
    print(f"個股營運標籤 {len(out)} 家：{out['來源'].value_counts().to_dict()}")
    for c in ("8272", "6590", "3529", "5274"):
        r = out[out["代號"] == c]
        if len(r):
            print(f"  {c} {r.iloc[0]['名稱']}｜題材 {r.iloc[0]['法說提及題材'][:90]}｜關鍵字 {r.iloc[0]['營運關鍵字'][:110]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
