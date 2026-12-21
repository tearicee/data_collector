#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
盤前晨報 (08:20)：使用者 2026-11-09「每天早上 8 點 20 準時從本地端整理好新聞用排程發送」
================================================================
一則訊息三段，全部來自本機已算好的資料 (不上網、不另外抓)：
  1. 昨 14:00 起達門檻 (事件分 ≥7) 的事件；即時沒推過的標「補」
  2. 題材熱點 (theme_heat 盤前視窗)
  3. 今日事件 (event_calendar：今天的法說/股東會/上市櫃買賣日 + 新聞裡帶今天日期的事件句；高頻數據不列)
由 push_discord --mode daily 在上午呼叫 (既有 08:20 cron)，晚間 21:30 仍是補漏。

精簡版 (使用者 2026-12-17「精簡 08:20 盤前晨報的資訊內容」；原本一份約 6,000 字、要拆成 4 則 Discord 訊息)：
  · 事件一則一行「分數 方向 代號｜標題」：不帶日期時間；即時已推過的不再附連結 (推播時給過了)，只有「補」的附；
    同一檔個股只留最高分的一則；標題去掉欄目前綴/公告套語並截短；最多 TOP_EVENTS 則，其餘只報則數
  · 題材熱點 0 個時整段不出現；有的話每個題材只留第一行，最多 TOP_THEMES 個
  · 今日事件：法說/股東會只列家數與最熱的幾家；新聞句只留排程型事件 (央行、掛牌、財報、聽證…)，
    去掉公告條文/國庫券/興櫃推薦券商這類雜訊，同一件事只留最短的一句，最多 TOP_TODAY 句
用法：python -m event_rules.morning_brief --dry
"""
import argparse
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TOP_EVENTS, TOP_THEMES, TOP_TODAY = 12, 5, 5
TITLE_LEN, SENT_LEN, LINK_MAX = 38, 44, 120
NOTICE = "達公布注意交易資訊標準"
TODAY_KEEP_RE = re.compile(r"央行|中央銀行|理監事|利率決|升息|降息|FOMC|聯準會|Fed|掛牌|財報|聽證|作證|結算|發表會|記者會|公布|上市|開幕|生效|上路|投票|選舉")
TODAY_DROP_RE = re.compile(r"國庫券|辭任|聲明|同天期|最晚要在|最後買進日|競價拍賣|興櫃|創新板|投顧|法說會|法人說明會|除息|填息|繳款|彙總表|權證|^\s*[\d一二三四五六七八九十]+[.、．]|^\s*-+")
TODAY_TOPIC_RE = re.compile(r"歐洲央行|日本央行|英國央行|聯準會|FOMC|美光|甲骨文|輝達|黃仁勳|川普|馬斯克|商務部長|中央銀行|台灣央行|央行")
_TOPIC_ALIAS = {"中央銀行": "台灣央行", "央行": "台灣央行", "FOMC": "聯準會"}


def _clip(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[:n - 1].rstrip("，、：: ") + "…"


def short_title(title: str, name: str = "") -> str:
    """標題去掉欄目前綴、公告套語、法說 Memo 的開場白。"""
    t = re.sub(r"^(《[^》]{1,8}》|〈[^〉]{1,12}〉|【[^】]{1,8}】|(快訊|獨家|獨|焦點股|快評)\s*[／/》:：]\s*)+", "", title or "").strip()
    if NOTICE in t:
        return "達注意標準，公布自結財務數字"
    m = re.match(r"^(\S+) \d+/\d+ 法說會：(.*)$", t)
    if m:                                           # 「湧德 12/16 法說會：湧德表示，…」→「湧德法說：…」
        body = re.sub(rf"^(以音訊日期[^：:]*[：:]\s*)?(({re.escape(m[1])}|公司|管理層|經營團隊)(表示|稱|指出|說明)，?)?", "", m[2])
        return f"{m[1]}法說：{body}"
    t = re.sub(r"^(代(重要)?子公司\S{2,12}?公告|公告本公司|本公司|公告)", "", t)
    if name and t.startswith(f"{name} "):          # MoneyDJ 轉貼重訊：「巨大 美國海關…」
        t = t[len(name) + 1:]
    return t


def event_line(r, nm: dict, seen: bool) -> str:
    code = next((c for c in str(r.stocks).split(",") if c), "")
    name = nm.get(code, "")
    title = short_title(r.title, name)
    who = code if (not name or re.sub(r"-KY|-創|\*", "", name) in title[:12]) else f"{code} {name}"
    link = "" if seen or not str(r.id).startswith("http") or len(str(r.id)) > LINK_MAX else f" <{r.id}>"
    return f"{'' if seen else '補 '}{r.score:.1f} {r.direction or '－'} {who or '－'}｜{_clip(title, TITLE_LEN)}{link}"


def events_section(now: pd.Timestamp) -> list:
    from event_rules import push_discord as P
    sc, nm = P.load(), P.names()
    start = (now.normalize() - pd.Timedelta(days=1)) + pd.Timedelta(hours=14)
    g = sc[(sc["time"] >= start) & (sc["time"] <= now) & (sc["event_score"] >= P.THRESHOLD)]
    g = g.sort_values(["score", "event_score"], ascending=False).drop_duplicates("event_id")
    first = g["stocks"].astype(str).str.split(",").str[0]
    g = g[~(first.duplicated() & (first != "") & (first != "None"))]     # 同一檔個股只留最高分的一則
    if g.empty:
        return []
    pushed, mem = set(P._state()["pushed"]), P.members(sc)
    seen = [P._seen({"key": e, "members": mem.get(e, [])}, pushed) for e in g["event_id"]]
    g = g.assign(seen_=seen, rank_=range(len(g)))
    show = g[(g["rank_"] < TOP_EVENTS) | ~g["seen_"]]                    # 即時沒推過的 (補) 一定列，不受則數上限影響
    lines = [f"**事件 {len(g)} 則**（昨 14:00 起 ≥{P.THRESHOLD:g} 分；補＝即時未推）"]
    for r in show.itertuples(index=False):
        lines.append(event_line(r, nm, r.seen_))
    if len(g) > len(show):
        lines.append(f"…另 {len(g) - len(show)} 則已即時推過，略")
    return lines


def theme_section(now: pd.Timestamp) -> list:
    from event_rules import theme_heat as T
    try:
        msg, rows, _ = T.compose("pre", now)
        T.save_rows(rows, now.normalize(), "pre")
    except Exception as e:  # noqa: BLE001  (價格檔缺、假日等，不要讓晨報整個失敗)
        return [f"**題材熱點**：無法計算 ({type(e).__name__}: {str(e)[:60]})"]
    if not rows:
        return []
    heads = [ln for ln in msg.split("\n")[1:] if ln.startswith("**")]      # 每個題材只留第一行 (則數/倍數)，籃子與標題不列
    return [f"**題材熱點 {len(rows)} 個**"] + [f"· {h.replace('**', '')}" for h in heads[:TOP_THEMES]]


def _bigrams(s: str) -> set:
    """去重用：先拿掉日期、數字與排程套語 (每句都有「12月17日」「將於」，不能算相似)。"""
    s = re.sub(r"\d+\s*月\s*\d+\s*日|\d+/\d+|\d+|將於|預計於?|舉行|召開|公布|正式|今年", "", s)
    s = "".join(ch for ch in s if ch.isalnum())
    return {s[i:i + 2] for i in range(len(s) - 1)}


def today_sentences(events: list) -> list:
    """新聞裡帶今天日期的句子 → 只留排程型事件，同一件事只留最短的一句。"""
    cand = []
    for s in events:
        s = re.sub(r"^(周|週)[一二三四五六日]\s*[（(][^)）]*[)）]\s*", "", str(s)).strip()
        s = re.sub(r"^(另外|此外|而|其中|同時|對於)[，,]?\s*", "", s)
        if TODAY_KEEP_RE.search(s) and not TODAY_DROP_RE.search(s):
            cand.append(s)
    out, topics, grams = [], set(), []
    for s in sorted(dict.fromkeys(cand), key=len):
        tp = {_TOPIC_ALIAS.get(m, m) for m in TODAY_TOPIC_RE.findall(s)}
        bg = _bigrams(s)
        if (tp and tp <= topics) or any(len(bg & g) / max(1, min(len(bg), len(g))) >= 0.25 for g in grams):
            continue
        topics |= tp; grams.append(bg); out.append(_clip(s, SENT_LEN))
        if len(out) >= TOP_TODAY:
            break
    return out


def today_section(now: pd.Timestamp) -> list:
    from event_rules import event_calendar as C
    ne, me, _, lo, _ = C.build(now, now.normalize(), days=1)
    lines = []
    if len(me):
        for kind, g in me.groupby("類型"):
            top = g.sort_values("熱度", ascending=False).head(4)
            names = "、".join(f"{x.名稱}{'(' + x.目的 + ')' if x.目的 else ''}" for x in top.itertuples(index=False))
            lines.append(f"· {kind} {len(g)} 家｜{names}{'…' if len(g) > len(top) else ''}")
    if len(ne):
        lines += [f"· {_clip(s, SENT_LEN)}" for s in ne.loc[ne["類型"] == "人工事件", "事件"].tolist()]      # 檢視頁面判為「事件」的詞：使用者確認過，不經排程詞篩選
        lines += [f"· {s}" for s in today_sentences(ne.loc[~ne["類型"].isin(["高頻數據", "人工事件"]), "事件"].tolist())]
    return [f"**今日 {lo:%m/%d} 週{C.WD[lo.weekday()]}**"] + lines if lines else []


def build(now: pd.Timestamp | None = None) -> str:
    now = now or pd.Timestamp.now()
    parts = [f"**{now:%m-%d %H:%M} 盤前晨報**"]
    for fn in (events_section, theme_section, today_section):
        try:
            sec = fn(now)
            if sec:                                 # 沒內容的段落整段省略
                parts.append("\n".join(sec))
        except Exception as e:  # noqa: BLE001
            parts.append(f"**{fn.__name__}**：失敗 ({type(e).__name__}: {str(e)[:80]})")
    if len(parts) == 1:
        parts.append("無達門檻事件、題材熱點與今日事件")
    return "\n".join(parts)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--asof", help="假裝在這個時間 (測試用)")
    a = ap.parse_args()
    now = pd.Timestamp(a.asof) if a.asof else pd.Timestamp.now()
    msg = build(now)
    print(msg)
    if not a.dry:
        from common import notify_discord
        from event_rules.push_discord import webhook
        notify_discord.post(msg, webhook_url=webhook(), code_block=False)
