#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
族群人工檢視頁面 (本機網頁，點選操作)：http://localhost:8765
================================================================
使用者 2026-12-18：手動調整盡量用選取的方式做，並要有進度條掌握進度。

族群選單依筆畫數排序 (英數開頭在前)；族群名稱取自 族群歸屬調整.csv → 對照表母題材。未歸類個股卡片會顯示
themes/人工/未歸類_建議.csv 的建議族群，可一鍵照建議歸類。
另外 http://localhost:8765/bubble 直接顯示最新的新關鍵字泡泡圖 (頁面右上有連結)。
四個待辦清單，每點一次就即時存檔 (中途關掉、重開機都不會遺失)：
  候選成員   themes/候選成員.parquet 的 A 級 → 加入 / 不是 / 略過
  大籃子瘦身 成員 >40 檔的母題材裡，幾乎沒跟著族群走強過的成員 (走強 ≤1 天) → 保留 / 移除
  未歸類個股 themes/未歸類個股.parquet (近 60 個交易日強勢 ≥3 天、沒有題材) → 選族群歸類 / 待觀察 / 略過
             待觀察的個股之後強勢天數再多 3 天會重新出現
  新關鍵字   themes/新關鍵字_歷史.parquet 近 7 天、連到 ≥2 檔的話題 → 建立或加入題材 (勾選個股) / 事件 (可改日期) / 雜訊
             系統擷取的詞可以直接修正 (數據採 → 數據採集中心)，個股可用代號或名稱手動加；
             確認的詞寫進 themes/人工/題材關鍵字_補充.csv，之後斷詞與題材判斷都會用到
             判為事件：寫進 themes/人工/人工事件.csv (日期、詞、勾選的個股、標題例) → 事件行事曆與晨報「今日」會列出；
                       這個詞只靜音 14 天，之後再暴增 (新的事件) 會重新出現在清單
             判為備查：不是雜訊、留著紀錄，但現階段用不上 (轉虧、減資、庫藏股、降評這類)；不進行事曆、平常不再列出，
                       只有再次浮現時連結個股有 ≥2 檔在近 5 日上榜族群、且離上次決定已過 14 天，才會回到清單 (卡片標「備查詞再現」)
             判為雜訊的詞，之後的新關鍵字偵測永久不再列出

  新關鍵字回補 themes/新關鍵字_回補.parquet (keyword_emergence --backfill-from 產生的過去兩個月話題) → 操作同新關鍵字，決定也記在同一類
             可依週篩選；財報、營收、得獎這類例行用語 (theme_adjust.ROUTINE_RE) 先集中成一張卡，勾選後可一次標為雜訊、一次標為事件，或移出預篩逐張處理
另外 http://localhost:8765/link 顯示族群前向連結 (event_link：升溫族群 × 未來兩週事件)。

候選成員卡片會顯示 themes/人工/候選成員_建議.csv 的判斷 (建議、信心、理由、依據)；勾「只看略過／待觀察的」可回頭重新決定。
寫入：themes/人工/決策紀錄.csv (每次點選一列)；「加入/移除/歸類/建立題材」同時寫 mapping/族群調整.csv
      (族群日誌重建與跳空族群彙總會套用；新聞評分用的 題材概念股.csv 不動)。「復原上一步」會連調整檔一起還原。
只綁 127.0.0.1，並檢查 Host 標頭，只有本機瀏覽器能用。
用法：python -m event_rules.review_server [--port 8765]
"""
import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from event_rules import company_profile  # noqa: E402
from event_rules import rules as R  # noqa: E402
from event_rules.theme_adjust import (ROUTINE_RE, Adjustments, Decisions, append_adjust, append_event, append_keyword, event_mute_until, EVENT_MUTE_DAYS,  # noqa: E402
                                       family_of, group_overrides, keyword_origins, remove_adjust, remove_event, remove_keyword)

THEMES_DIR = Path("/mnt/d/mops/news/themes")
BIG_FAMILY, SLIM_MAX_DAYS, KW_DAYS, REWATCH_DAYS = 40, 1, 7, 3
KINDS = [("候選", "候選成員"), ("瘦身", "大籃子瘦身"), ("未歸類", "未歸類個股"), ("關鍵字", "新關鍵字"), ("回補", "新關鍵字回補")]


def _read(name: str) -> pd.DataFrame:
    p = THEMES_DIR / f"{name}.parquet"
    return pd.read_parquet(p) if p.exists() else pd.DataFrame()


def _names() -> dict:
    try:
        si = pd.read_parquet("/mnt/d/finmind_data/TaiwanStockInfo/TaiwanStockInfo.parquet", columns=["stock_id", "stock_name"])
        return dict(zip(si["stock_id"], si["stock_name"]))
    except Exception:  # noqa: BLE001
        return {}


REC_PATH = THEMES_DIR / "人工" / "候選成員_建議.csv"
UNM_REC_PATH = THEMES_DIR / "人工" / "未歸類_建議.csv"   # 鍵 = 代號；建議 = 歸類/待觀察；建議子題材 = 建議的族群名稱


def _recs(path: Path = None) -> dict:
    """判斷建議 (候選成員：鍵 = 母題材|代號；未歸類：鍵 = 代號)：建議、信心、建議子題材、理由、依據。檔案不存在回空。"""
    path = path or REC_PATH
    if not path.exists():
        return {}
    import csv
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {r["鍵"]: {"rec": r.get("建議", ""), "conf": r.get("信心", ""), "sub": r.get("建議子題材", ""), "why": r.get("理由", ""), "src": r.get("依據", "")}
                for r in csv.DictReader(f) if r.get("鍵")}


def build_state() -> dict:
    dec, adj, prof, names = Decisions(), Adjustments(), company_profile.load(), _names()
    latest = dec.latest()
    fam = family_of
    families = sorted({fam(t) for t in set(R.THEME_STOCKS) | adj.themes()})      # 調整檔裡寫的若是子題材名，也折成它所屬的族群
    regrouped = set(group_overrides().values())      # 由子題材獨立出來的族群 (家居/家具、汽車…) 本身就是同類公司，不需要瘦身
    adjusted = {(c, t) for c, t, a, _, _ in adj.rows} if adj else set()
    adj_codes = {c for c, t, a, _, _ in adj.rows if a == "加入"} if adj else set()

    def pinfo(code):
        p = prof.get(code)
        if not p:
            return {}
        return {"pkw": "、".join(p["kw"][:12]), "pth": "、".join(f"{k}×{v}" for k, v in list(p["themes"].items())[:4]),
                "psrc": f"法說 {p['date']}" if p.get("src", "法說") == "法說" else "公開資訊觀測站", "pbiz": (p.get("biz") or "")[:160], "plink": p["link"]}

    def done(kind, key):
        r = latest.get((kind, key))
        return {"decision": r["決定"], "theme": r["題材"]} if r else None

    sections = {}
    # ---- 候選成員 A 級
    items = []
    c = _read("候選成員")
    recs = _recs()
    if len(c):
        for r in c[c["等級"] == "A"].itertuples(index=False):
            key = f"{r.母題材}|{r.代號}"
            items.append({"key": key, "code": r.代號, "name": r.名稱, "theme": r.母題材, "ind": r.產業,
                          "meta": f"一起走強 {r.一起走強天數} 天（該股共強勢 {r.該股強勢天數} 天）｜共現新聞 {r.共現新聞數} 篇｜{'已有其他題材' if r.已有其他題材 else '目前沒有任何題材'}",
                          "ex": r.新聞例, **pinfo(r.代號), "advice": recs.get(key), "done": done("候選", key)})
    sections["候選"] = items
    # ---- 大籃子瘦身
    items = []
    t = _read("題材成員_時序")
    if len(t):
        t = t[t["對照表成員"]]
        size = t.groupby("母題材")["代號"].nunique()
        for f in size[size > BIG_FAMILY].sort_values(ascending=False).index:
            if f in regrouped:
                continue
            g = t[(t["母題材"] == f) & (t["走強天數"] <= SLIM_MAX_DAYS)].sort_values("走強天數")
            for r in g.itertuples(index=False):
                key = f"{f}|{r.代號}"
                if (r.代號, f) in adjusted and not latest.get(("瘦身", key)):
                    continue
                items.append({"key": key, "code": r.代號, "name": names.get(r.代號, r.名稱 or ""), "theme": f,
                              "meta": f"{f} 共 {int(size[f])} 檔｜這檔跟著族群走強 {int(r.走強天數)} 天", **pinfo(r.代號), "done": done("瘦身", key)})
    sections["瘦身"] = items
    # ---- 未歸類個股
    items = []
    u = _read("未歸類個股")
    base = {}                                        # 各母題材近 60 個交易日進前 3 名的比例 (PCB、矽光子幾乎天天上榜，要扣掉這個底)
    dl = _read("族群日誌_重建")
    if len(dl):
        last = sorted(dl["日期"].unique())[-60:]
        dd = dl[dl["日期"].isin(last) & (dl["名次"] <= 3)]
        base = (dd.groupby("母題材")["日期"].nunique() / max(len(last), 1)).to_dict()
    urecs = _recs(UNM_REC_PATH)
    if len(u):
        for r in u.itertuples(index=False):
            d = done("未歸類", r.代號)
            if r.代號 in adj_codes and not d:
                continue
            if d and d["decision"] == "待觀察":
                try:
                    was = int(latest[("未歸類", r.代號)]["備註"] or 0)
                except ValueError:
                    was = 0
                if int(r.強勢天數) >= was + REWATCH_DAYS:
                    d = None                          # 待觀察後又多強勢了幾天 → 重新出現
            co = json.loads(r.同日上榜族群 or "{}")
            lift = {k: (v / max(int(r.強勢天數), 1)) / max(base.get(k, 0.02), 0.02) for k, v in co.items()}
            co = {k: v for k, v in co.items() if v >= 3 and lift[k] >= 1.5}            # 只留「比平常更常同時出現」的族群
            p = prof.get(r.代號, {})
            sug = list(dict.fromkeys([k for k in p.get("themes", {}) if k in families][:3] + [k for k in sorted(co, key=lambda k: -lift[k]) if k in families][:2]))
            items.append({"key": r.代號, "code": r.代號, "name": r.名稱, "ind": r.產業, "days": int(r.強勢天數),
                          "meta": f"近 60 個交易日強勢 {r.強勢天數} 天（漲停 {r.漲停天數} 天）｜最近 {str(r.最近強勢日)[:10]}｜新聞 {r.新聞數} 則",
                          "co": "、".join(f"{k}×{v}天（平常的 {lift[k]:.1f} 倍）" for k, v in co.items()), "ex": r.標題例, "sug": sug, **pinfo(r.代號),
                          "advice": urecs.get(r.代號), "done": d})
    sections["未歸類"] = items
    # ---- 新關鍵字
    items = []
    k = _read("新關鍵字_歷史")
    if len(k):
        k = k[k["asof"] >= k["asof"].max() - pd.Timedelta(days=KW_DAYS)].sort_values("asof").drop_duplicates("話題", keep="last")
        k = k[k["連結個股"].str.count(",") >= 1].sort_values(["asof", "近期篇數"], ascending=False)
        handled = keyword_origins()                  # 已確認過的詞 (含修正後的寫法)：斷詞改善後同一話題換了名字也不再重問
        for r in k.itertuples(index=False):
            if r.話題 in handled and not latest.get(("關鍵字", r.話題)):
                continue
            stocks = [{"code": c, "name": names.get(c, c)} for c in r.連結個股.split(",") if c]
            extra = [{"code": c, "name": names.get(c, c)} for c in str(getattr(r, "法說相符未報導", "") or "").split(",") if c.isdigit()]   # 舊資料沒有這欄會是 nan
            items.append({"key": r.話題, "theme": r.對應題材.split("|")[0] if r.對應題材 else r.話題,
                          "meta": ("備查詞再現（連結個股在上榜族群）｜" if getattr(r, "備查再現", False) in (True,) else "") + f"{str(r.asof)[:10]}｜{r.類別}{'：' + r.對應題材 if r.對應題材 else ''}｜{r.近期篇數} 篇、{r.熱度倍數} 倍｜個股近 3 日 {r.個股近3日平均漲幅}%",
                          "alias": r.別名, "detail": r.個股明細, "ex": r.標題例, "stocks": stocks, "extra": extra, "date": str(r.asof)[:10],
                          "done": None if _event_expired(latest.get(("關鍵字", r.話題)), r.asof) else done("關鍵字", r.話題)})
    sections["關鍵字"] = items
    # ---- 新關鍵字回補 (過去兩個月；同一話題只出一張卡，列出它浮現過的日期)
    current, items = {it["key"] for it in items}, []
    b = _read("新關鍵字_回補")
    if len(b):
        b = b[b["連結個股"].str.count(",") >= 1].sort_values("asof")
        dates = b.groupby("話題")["asof"].agg(lambda s: "、".join(f"{d:%m/%d}" for d in s.iloc[-6:]) + ("…" if len(s) > 6 else ""))
        first = b.groupby("話題")["asof"].min()
        handled = keyword_origins()
        for r in b.drop_duplicates("話題", keep="last").sort_values(["asof", "近期篇數"], ascending=[True, False]).itertuples(index=False):
            if r.話題 in current or (r.話題 in handled and not latest.get(("關鍵字", r.話題))):
                continue
            stocks = [{"code": c, "name": names.get(c, c)} for c in r.連結個股.split(",") if c]
            extra = [{"code": c, "name": names.get(c, c)} for c in str(getattr(r, "法說相符未報導", "") or "").split(",") if c.isdigit()]
            wk = first[r.話題] - pd.Timedelta(days=first[r.話題].weekday())
            items.append({"key": r.話題, "theme": r.對應題材.split("|")[0] if r.對應題材 else r.話題,
                          "meta": f"浮現 {dates[r.話題]}｜{r.類別}{'：' + r.對應題材 if r.對應題材 else ''}｜{r.近期篇數} 篇、{r.熱度倍數} 倍｜個股近 3 日 {r.個股近3日平均漲幅}%",
                          "alias": r.別名, "detail": r.個股明細, "ex": r.標題例, "stocks": stocks, "extra": extra, "date": str(r.asof)[:10],
                          "week": f"{wk:%Y-%m-%d}", "routine": bool(ROUTINE_RE.search(r.話題)),
                          "done": None if _event_expired(latest.get(("關鍵字", r.話題)), r.asof) else done("關鍵字", r.話題)})
    sections["回補"] = items
    prog = {kind: {"label": label, "done": sum(1 for it in sections[kind] if it["done"]), "total": len(sections[kind])} for kind, label in KINDS}
    listed = _read_listed()
    return {"sections": sections, "progress": prog, "families": families, "n_adjust": len(adj.rows) if adj else 0, "stocks": listed,
            "updated": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M")}


def _event_expired(row, asof) -> bool:
    """上次的決定已不適用這次浮現 → 要重新檢視 (不算已處理)：
    事件：靜音期已過，這次是新的事件；備查：冷卻期已過還出現在清單，代表偵測判定它和上榜族群有關 (apply_shelved 才會放行)。"""
    if not row:
        return False
    if row["決定"] == "事件":
        return pd.Timestamp(asof) >= event_mute_until(row).normalize()
    if row["決定"] == "備查":
        return pd.Timestamp(asof) >= (pd.Timestamp(row["時間"]) + pd.Timedelta(days=EVENT_MUTE_DAYS)).normalize()
    return False


def _topic_example(key: str) -> str:
    """話題最近一次浮現的標題例 (寫進人工事件檔，行事曆上看得出是哪件事)。"""
    k = pd.concat([_read("新關鍵字_回補"), _read("新關鍵字_歷史")])
    k = k[k["話題"] == key] if len(k) else k
    return str(k.sort_values("asof").iloc[-1]["標題例"] or "") if len(k) else ""


def _read_listed() -> list:
    """上市櫃普通股「代號 名稱」清單 (新關鍵字卡片手動加個股的選單)。"""
    try:
        si = pd.read_parquet("/mnt/d/finmind_data/TaiwanStockInfo/TaiwanStockInfo.parquet", columns=["stock_id", "stock_name", "type"])
        si = si[si["type"].isin(["twse", "tpex"]) & si["stock_id"].str.fullmatch(r"[1-9]\d{3}")].drop_duplicates("stock_id", keep="last")
        return [f"{c} {n}" for c, n in zip(si["stock_id"], si["stock_name"])]
    except Exception:  # noqa: BLE001
        return []


def decide(body: dict) -> dict:
    kind, key, decision = str(body.get("kind", "")), str(body.get("key", "")), str(body.get("decision", ""))
    theme = str(body.get("theme", "")).strip()
    kind = "關鍵字" if kind == "回補" else kind      # 回補清單的決定和新關鍵字記在同一類 (雜訊清單、補充關鍵字、人工事件共用)
    allowed = {"候選": {"加入", "不是", "略過"}, "瘦身": {"保留", "移除"}, "未歸類": {"歸類", "待觀察", "略過"}, "關鍵字": {"題材", "事件", "備查", "雜訊"}}
    if kind not in allowed or decision not in allowed[kind] or not key:
        return {"ok": False, "error": "參數不對"}
    rows, note = [], str(body.get("note", ""))[:60]
    if kind == "關鍵字":                             # 原本判為事件、現在改判 (備查/雜訊/題材/換日期的事件)：先把行事曆上舊的那列拿掉
        prev = Decisions().latest("關鍵字").get(("關鍵字", key))
        for d0, t0, a0 in json.loads((prev or {}).get("調整列") or "[]") if prev and prev["決定"] == "事件" else []:
            remove_event(d0, t0)
    if kind in ("候選", "瘦身"):
        theme, code = key.split("|", 1)
        if decision == "加入":
            rows.append([code, theme, "加入"])
        elif decision == "移除":
            rows.append([code, theme, "移除"])
    elif kind == "未歸類" and decision == "歸類":
        if not theme:
            return {"ok": False, "error": "請先選族群"}
        rows.append([key, theme, "加入"])
    elif kind == "關鍵字" and decision == "題材":
        codes = [str(c) for c in body.get("stocks", []) if str(c).isdigit()]
        if not theme or not codes:
            return {"ok": False, "error": "請填題材名稱並至少勾一檔"}
        rows += [[c, theme, "加入"] for c in codes]
    written = [r for r in rows if append_adjust(r[0], r[1], r[2], f"檢視頁面:{kind}")]
    if kind == "關鍵字" and decision == "事件":      # 寫進人工事件檔 → 事件行事曆；日期預設是話題浮現那天，使用者可改成事件實際發生／將發生的日子
        try:
            date = pd.Timestamp(str(body.get("date", "")).strip() or pd.Timestamp.now()).strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            return {"ok": False, "error": "日期格式不對"}
        term = str(body.get("term", "")).strip()[:40] or key
        codes = [str(c) for c in body.get("stocks", []) if str(c).isdigit()]
        append_event(date, term, codes, _topic_example(key), key)
        written.append([date, key, "事件"])
        theme, note = "", f"{date}" + (f" 詞={term}" if term != key else "")
    if kind == "關鍵字" and decision == "題材":      # 使用者可修正系統擷取的詞 (數據採 → 數據採集中心)；存成該題材的補充關鍵字
        term = str(body.get("term", "")).strip()[:20] or key
        if append_keyword(term, theme, key if term != key else ""):
            written.append([term, theme, "關鍵字"])
        note = f"詞={term}" if term != key else note
    Decisions().add(kind, key, decision, theme, note, written)
    return {"ok": True, "written": len(written)}


def batch(body: dict) -> dict:
    """回補清單的例行用語預篩：勾選的詞一次標為雜訊或事件 (每個詞各記一列，可逐筆復原)。
    事件：日期用各自最後浮現那天、個股用當時連結的個股，和逐張按「事件」寫的內容相同。"""
    decision = str(body.get("decision", "雜訊"))
    items = [it for it in body.get("items", []) if isinstance(it, dict) and str(it.get("key", "")).strip()][:500]
    if decision not in ("雜訊", "事件", "備查") or not items:
        return {"ok": False, "error": "沒有勾選"}
    n = 0
    for it in items:
        if decision == "事件":
            n += bool(decide({"kind": "回補", "key": str(it["key"]), "decision": "事件", "date": str(it.get("date", "")), "stocks": it.get("stocks", [])}).get("ok"))
        else:
            n += bool(decide({"kind": "回補", "key": str(it["key"]), "decision": decision, "note": "預篩批次"}).get("ok"))
    return {"ok": True, "n": n}


def link_page() -> str:
    """族群前向連結的簡單頁面 (event_link.fmt 的文字轉成 HTML)。"""
    import html
    import re
    from event_rules import event_link as L
    txt = L.fmt(L.build(pd.Timestamp.now())) or "視窗內沒有可連結的事件"
    body = "\n".join(re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(ln)) or "&nbsp;" for ln in txt.split("\n"))
    return ("<!DOCTYPE html><html lang='zh-Hant'><head><meta charset='utf-8'><title>族群前向連結</title><style>:root{color-scheme:light dark}"
            "body{font:14px/1.7 system-ui,'Noto Sans TC','Microsoft JhengHei',sans-serif;max-width:980px;margin:0 auto;padding:18px 20px;white-space:pre-wrap}"
            "b{font-size:15px}</style></head><body>" + body + f"\n\n<small>整理 {pd.Timestamp.now():%Y-%m-%d %H:%M}｜<a href='/'>回族群人工檢視</a></small></body></html>")


def undo() -> dict:
    dec = Decisions()
    for r in reversed(dec.rows):
        if r["決定"] == "復原":
            continue
        later = [x for x in dec.rows if x["類別"] == r["類別"] and x["鍵"] == r["鍵"]]
        if later[-1]["決定"] == "復原":
            continue
        for code, theme, action in json.loads(r.get("調整列") or "[]"):
            if action == "關鍵字":
                remove_keyword(code, theme)
            elif action == "事件":                   # code = 日期、theme = 話題
                remove_event(code, theme)
            else:
                remove_adjust(code, theme, action)
        dec.add(r["類別"], r["鍵"], "復原", r["題材"], f"復原 {r['決定']}")
        return {"ok": True, "undone": f"{r['類別']}｜{r['鍵']}｜{r['決定']}"}
    return {"ok": False, "error": "沒有可以復原的"}


PAGE = r"""<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>族群人工檢視</title>
<style>
:root{color-scheme:light dark;--bg:#fff;--bg2:#f5f5f5;--fg:#191919;--mut:#666;--line:#e2e2e2;--acc:#257de0;--ok:#0a8a2a;--bad:#c9382b}
@media (prefers-color-scheme:dark){:root{--bg:#191919;--bg2:#242424;--fg:#efefef;--mut:#9c9c9c;--line:#363636;--acc:#338ced;--ok:#2fb24b;--bad:#eb6263}}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.55 system-ui,"Noto Sans TC","Microsoft JhengHei",sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:18px 20px 60px}h1{font-size:20px;margin:0}.sub{color:var(--mut);font-size:13px;margin:2px 0 14px}
.bars{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px;margin-bottom:14px}
.bar{border:1px solid var(--line);border-radius:10px;padding:10px 12px;cursor:pointer;background:var(--bg)}.bar.on{border-color:var(--acc);box-shadow:0 0 0 1px var(--acc)}
.bar b{display:flex;justify-content:space-between;font-size:14px}.bar span{color:var(--mut);font-weight:400;font-variant-numeric:tabular-nums}
.track{height:8px;background:var(--bg2);border-radius:4px;margin-top:8px;overflow:hidden}.fill{height:100%;background:var(--acc);border-radius:4px;transition:width .25s}
.all .fill{background:var(--ok)}.tools{display:flex;gap:14px;align-items:center;margin:0 0 12px;color:var(--mut);font-size:13px;flex-wrap:wrap}
button{font:inherit;border:1px solid var(--line);background:var(--bg2);color:var(--fg);border-radius:7px;padding:5px 12px;cursor:pointer}button:hover{border-color:var(--acc)}
button.p{background:var(--acc);border-color:var(--acc);color:#fff}button.n{color:var(--bad)}button.s{padding:3px 10px;font-size:13px}
.card{border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-bottom:10px}.card.done{opacity:.55}
.card h3{margin:0 0 2px;font-size:15px}.card h3 small{color:var(--mut);font-weight:400;margin-left:8px}.meta,.ev{color:var(--mut);font-size:13px}.ev{margin-top:3px}
.ev b{color:var(--fg);font-weight:500}.act{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:9px}
select{font:inherit;padding:5px 8px;border:1px solid var(--line);border-radius:7px;background:var(--bg);color:var(--fg);max-width:230px}.tsel{display:inline-flex;gap:6px;align-items:center}
input[type=text]{font:inherit;padding:5px 8px;border:1px solid var(--line);border-radius:7px;background:var(--bg);color:var(--fg);width:180px}
label.ck{display:inline-flex;align-items:center;gap:4px;margin-right:10px;font-size:13px}.tag{display:inline-block;border-radius:5px;padding:1px 8px;background:var(--bg2);font-size:12px;margin-left:8px}
.empty{color:var(--mut);padding:30px 0;text-align:center}
.adv{border-left:3px solid var(--acc);background:var(--bg2);border-radius:0 8px 8px 0;padding:8px 12px;margin:8px 0 4px;font-size:13px}
.adv b{font-size:14px}.adv b.yes{color:var(--ok)}.adv b.no{color:var(--bad)}.adv b.hold{color:var(--mut)}#msg{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:var(--fg);color:var(--bg);padding:8px 16px;border-radius:8px;display:none;font-size:13px}
</style></head><body><div class="wrap">
<h1>族群人工檢視 <a href="/bubble" target="_blank" style="font-size:13px;font-weight:400;margin-left:12px;color:var(--acc)">新關鍵字泡泡圖 ↗</a><a href="/link" target="_blank" style="font-size:13px;font-weight:400;margin-left:12px;color:var(--acc)">族群前向連結 ↗</a></h1><p class="sub" id="sub"></p>
<div class="bars" id="bars"></div>
<div class="tools"><label><input type="checkbox" id="showDone"> 顯示已處理的</label><label><input type="checkbox" id="onlySkip"> <span id="skipL">只看略過／待觀察的（重新決定）</span></label><select id="week" style="display:none"></select><label id="routineL" style="display:none"><input type="checkbox" id="showRoutine"> 例行用語也逐張看</label><button class="s" id="undo">復原上一步</button><span id="hint"></span></div>
<div id="list"></div></div><div id="msg"></div><datalist id="fams"></datalist><datalist id="stk"></datalist>
<script>
let S = null, cur = '候選';
const $ = id => document.getElementById(id), E = (t, c, x) => { const e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; return e; };
const HINT = {'候選': '系統發現這檔多次跟著該族群一起走強、新聞也一起出現。確定屬於就按「加入」。', '瘦身': '這些成員幾乎沒有跟著族群走強過，留著會稀釋族群訊號。不相關就「移除」。',
  '未歸類': '沒有任何題材的強勢股。點建議的族群，或自己選／輸入新族群名稱；看不出來就「待觀察」，之後又走強會再出現。', '關鍵字': '是可延伸的題材就勾選個股並建立／加入題材（詞擷取得不好可以直接改，個股可以自己加）；有明確日期的單一事件按「事件」（寫進事件行事曆，日期可改成事件實際的日子，勾選的個股一併記錄；這個詞 14 天後再暴增會重新出現）；不是雜訊但現階段用不上的按「備查」（留紀錄、不進行事曆，之後只有再浮現且和上榜族群有關才會回來）；得獎、展覽、例行用語按「雜訊」（之後不再出現）。'};
HINT['回補'] = '過去兩個月浮現過的話題，操作同「新關鍵字」，可依週篩選。財報、營收、得獎這類例行用語先集中在最上面一張卡：勾選後可一次標為雜訊、備查或事件（日期用各自最後浮現那天），或移出預篩逐張處理。勾「只看判為事件的」可以把先前的事件改判為備查。';
// 預篩卡：勾選狀態與「移出預篩」都記在瀏覽器 (重新整理不會被重新勾起來)；三個動作都只作用在勾選的詞
const LS = k => { try { return new Set(JSON.parse(localStorage.getItem(k) || '[]')); } catch (e) { return new Set(); } }, LSave = (k, s) => localStorage.setItem(k, JSON.stringify([...s]));
const unticked = LS('rv_unticked'), unbatched = LS('rv_unbatched');
function batchCard(rt) {
  const c = E('div', 'card'); c.append(E('h3', '', '例行用語預篩（' + rt.length + ' 個）'), E('div', 'meta', '財報、營收、得獎、公告這類用語。勾選要一起處理的詞，再按下面其中一個動作；沒勾的留在這張卡，可以換一批再處理。滑鼠停在詞上可看標題例。'));
  const box = E('div', 'ev'), cks = [];
  for (const it of rt) { const l = E('label', 'ck'), k = E('input'); k.type = 'checkbox'; k.checked = !unticked.has(it.key); k.value = it.key; cks.push(k);
    k.onchange = () => { k.checked ? unticked.delete(it.key) : unticked.add(it.key); LSave('rv_unticked', unticked); n.textContent = '已勾 ' + cks.filter(x => x.checked).length + ' 個'; };
    l.title = it.ex || ''; l.append(k, it.key); box.append(l); }
  const a = E('div', 'act'), n = E('span', 'meta', '已勾 ' + cks.filter(x => x.checked).length + ' 個');
  const all = v => { for (const k of cks) { k.checked = v; v ? unticked.delete(k.value) : unticked.add(k.value); } LSave('rv_unticked', unticked); n.textContent = '已勾 ' + (v ? cks.length : 0) + ' 個'; };
  const B = (t, cls, fn) => { const b = E('button', cls, t); b.onclick = fn; a.append(b); return b; };
  const picked = () => { const ks = new Set(cks.filter(k => k.checked).map(k => k.value)); if (!ks.size) toast('沒有勾選'); return rt.filter(it => ks.has(it.key)); };
  const send = async (decision) => { const its = picked(); if (!its.length) return;
    const r = await api('/api/batch', {decision, items: its.map(it => ({key: it.key, date: it.date, stocks: it.stocks.map(s => s.code)}))});
    toast(r.ok ? '已標為' + decision + ' ' + r.n + ' 個' : (r.error || '失敗')); await load(); };
  B('全選', 's', () => all(true)); B('全不選', 's', () => all(false)); a.append(n);
  B('勾選的標為雜訊', 'n', () => send('雜訊')); B('勾選的標為備查', '', () => send('備查')); B('勾選的標為事件', '', () => send('事件'));
  B('勾選的移出預篩（逐張看）', '', () => { const its = picked(); if (!its.length) return; for (const it of its) unbatched.add(it.key); LSave('rv_unbatched', unbatched); render(); });
  c.append(box, a); return c;
}
function toast(t) { const m = $('msg'); m.textContent = t; m.style.display = 'block'; clearTimeout(toast.t); toast.t = setTimeout(() => m.style.display = 'none', 2200); }
async function api(path, body) { const r = await fetch(path, body ? {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {}); return r.json(); }
async function load() { S = await api('/api/state'); render(); }
async function act(kind, key, decision, extra) { const r = await api('/api/decide', Object.assign({kind, key, decision}, extra || {})); if (!r.ok) { toast(r.error || '失敗'); return; } toast(decision + (decision === '事件' ? '（已寫入事件行事曆）' : (r.written ? '（已寫入調整檔 ' + r.written + ' 列）' : ''))); await load(); }
function bars() {
  const b = $('bars'); b.replaceChildren(); let d = 0, t = 0;
  for (const k of Object.keys(S.progress)) { const p = S.progress[k]; d += p.done; t += p.total;
    const x = E('div', 'bar' + (k === cur ? ' on' : '')); const h = E('b'); h.append(p.label, E('span', '', p.done + ' / ' + p.total)); x.append(h);
    const tr = E('div', 'track'), f = E('div', 'fill'); f.style.width = (p.total ? p.done / p.total * 100 : 0) + '%'; tr.append(f); x.append(tr);
    x.onclick = () => { cur = k; render(); }; b.append(x); }
  const a = E('div', 'bar all'); const h = E('b'); h.append('整體進度', E('span', '', d + ' / ' + t + '（' + (t ? Math.round(d / t * 100) : 100) + '%）')); a.append(h);
  const tr = E('div', 'track'), f = E('div', 'fill'); f.style.width = (t ? d / t * 100 : 100) + '%'; tr.append(f); a.append(tr); a.style.cursor = 'default'; b.prepend(a);
}
function ev(card, label, text) { if (!text) return; const d = E('div', 'ev'); d.append(E('b', '', label + '　'), text); card.append(d); }
const STROKE = new Intl.Collator('zh-Hant-u-co-stroke');
function famSorted() { if (!famSorted.c) famSorted.c = S.families.slice().sort((a, b) => { const x = /^[\x00-\x7f]/.test(a), y = /^[\x00-\x7f]/.test(b); return x !== y ? (x ? -1 : 1) : STROKE.compare(a, b); }); return famSorted.c; }
// 族群下拉選單：英數開頭在前，其餘依筆畫數排序；最後一項可輸入新族群名稱。回傳的物件有 .value
function themeInput(val) {
  const w = E('span', 'tsel'), s = E('select'), i = E('input'); i.type = 'text'; i.placeholder = '新族群名稱'; i.style.width = '130px';
  const o0 = E('option', '', '選族群（依筆畫）…'); o0.value = ''; s.append(o0);
  for (const f of famSorted()) { const o = E('option', '', f); o.value = f; s.append(o); }
  const on = E('option', '', '＋ 新族群…'); on.value = '__new__'; s.append(on);
  const sync = () => { i.style.display = s.value === '__new__' ? '' : 'none'; };
  if (val && S.families.includes(val)) s.value = val; else if (val) { s.value = '__new__'; i.value = val; }
  s.onchange = () => { sync(); if (s.value === '__new__') i.focus(); }; sync(); w.append(s, i);
  Object.defineProperty(w, 'value', {get: () => s.value === '__new__' ? i.value.trim() : s.value});
  return w;
}
function card(kind, it) {
  const c = E('div', 'card' + (it.done ? ' done' : '')); const h = E('h3');
  if (kind === '關鍵字' || kind === '回補') h.textContent = it.key; else { h.textContent = it.name + ' ' + it.code; if (kind !== '未歸類') h.append(E('small', '', (kind === '候選' ? '→ ' : '在 ') + it.theme)); if (it.ind) h.append(E('small', '', it.ind)); }
  if (it.done) h.append(E('span', 'tag', '已處理：' + it.done.decision + (it.done.theme && kind !== '候選' && kind !== '瘦身' ? ' → ' + it.done.theme : '')));
  c.append(h, E('div', 'meta', it.meta));
  if (it.advice) { const d = E('div', 'adv'); d.append(E('b', (it.advice.rec === '加入' || it.advice.rec === '歸類') ? 'yes' : (it.advice.rec === '不加入' ? 'no' : 'hold'), '建議' + it.advice.rec + (it.advice.rec === '歸類' && it.advice.sub ? '：' + it.advice.sub : '')), E('span', 'meta', '　信心 ' + it.advice.conf + (it.advice.rec !== '歸類' && it.advice.sub ? '　可放：' + it.advice.sub : '')));
    d.append(E('div', '', it.advice.why), E('div', 'meta', '依據：' + it.advice.src)); c.append(d); }
  ev(c, '常一起走強的族群', it.co); ev(c, '同批用詞', it.alias); ev(c, '連結個股', it.detail);
  ev(c, '營運題材', it.pth ? it.pth + '（' + it.psrc + '）' : ''); ev(c, '營運關鍵字', it.pkw ? it.pkw + (it.pth ? '' : '（' + it.psrc + '）') : ''); ev(c, '主要經營業務', it.pbiz); ev(c, '新聞', it.ex);
  const a = E('div', 'act'); const B = (t, cls, fn) => { const b = E('button', cls, t); b.onclick = fn; a.append(b); return b; };
  if (kind === '候選') { B('加入', 'p', () => act(kind, it.key, '加入')); B('不是', 'n', () => act(kind, it.key, '不是')); B('略過', '', () => act(kind, it.key, '略過')); }
  else if (kind === '瘦身') { B('保留', '', () => act(kind, it.key, '保留')); B('移除', 'n', () => act(kind, it.key, '移除')); }
  else if (kind === '未歸類') { if (it.advice && it.advice.rec === '歸類' && it.advice.sub) B('照建議：' + it.advice.sub, 'p', () => act(kind, it.key, '歸類', {theme: it.advice.sub, note: '依助理建議'}));
    for (const s of (it.sug || []).filter(x => !(it.advice && it.advice.sub === x))) B(s, 's', () => act(kind, it.key, '歸類', {theme: s}));
    const i = themeInput(''); a.append(i); B('歸類', '', () => act(kind, it.key, '歸類', {theme: i.value}));
    B('待觀察', '', () => act(kind, it.key, '待觀察', {note: String(it.days)})); B('略過', '', () => act(kind, it.key, '略過')); }
  else { const box = E('div', 'ev'); const cks = [];
    const add = (s, on, lab) => { const l = E('label', 'ck'); const k = E('input'); k.type = 'checkbox'; k.checked = on; k.value = s.code; cks.push(k); l.append(k, s.name + (lab || '')); box.append(l); };
    for (const s of it.stocks) add(s, true); for (const s of it.extra || []) add(s, false, '（法說提過）'); c.append(box);
    const more = E('div', 'act'); const si = E('input'); si.type = 'text'; si.setAttribute('list', 'stk'); si.placeholder = '加其他個股：打代號或名稱';
    const addStock = () => { const m = si.value.trim().match(/^(\d{4})\s*(.*)$/); const hit = m ? (S.stocks || []).find(x => x.startsWith(m[1] + ' ')) : (S.stocks || []).find(x => x.split(' ')[1] === si.value.trim());
      if (!hit) { toast('找不到這檔，請從選單選'); return; } const code = hit.slice(0, 4); if (cks.some(k => k.value === code)) { cks.find(k => k.value === code).checked = true; } else add({code: code, name: hit.slice(5)}, true, '（手動）'); si.value = ''; si.focus(); };
    si.addEventListener('keydown', e => { if (e.key === 'Enter') addStock(); }); si.addEventListener('change', () => { if ((S.stocks || []).includes(si.value)) addStock(); });
    const ab = E('button', 's', '加入清單'); ab.onclick = addStock; more.append(si, ab); c.append(more);
    const tl = E('span', 'meta', '關鍵字'); const ti = E('input'); ti.type = 'text'; ti.value = it.key; ti.title = '系統擷取的詞不好可以直接改'; ti.style.width = '150px';
    const hl = E('span', 'meta', '題材'); const i = themeInput(it.theme); a.append(tl, ti, hl, i);
    B('建立／加入題材', 'p', () => act(kind, it.key, '題材', {theme: i.value, term: ti.value, stocks: cks.filter(k => k.checked).map(k => k.value)}));
    const di = E('input'); di.type = 'date'; di.value = it.date || ''; di.title = '事件日期：預設是這個詞浮現那天，可改成事件實際發生／將發生的日子';
    a.append(E('span', 'meta', '事件日期'), di);
    B('事件', '', () => act(kind, it.key, '事件', {date: di.value, term: ti.value, stocks: cks.filter(k => k.checked).map(k => k.value)}));
    B('備查', '', () => act(kind, it.key, '備查')).title = '不是雜訊、留著紀錄，但現階段用不上：不進行事曆、平常不再出現；之後再浮現且和上榜族群有關才會回來'; B('雜訊', 'n', () => act(kind, it.key, '雜訊')); }
  c.append(a); return c;
}
function render() {
  $('sub').textContent = '更新 ' + S.updated + '　調整檔目前 ' + S.n_adjust + ' 列　每點一次即時存檔';
  const dl = $('fams'); if (!dl.children.length) for (const f of S.families) { const o = E('option'); o.value = f; dl.append(o); }
  const sl = $('stk'); if (!sl.children.length) for (const f of S.stocks || []) { const o = E('option'); o.value = f; sl.append(o); }
  bars(); $('hint').textContent = HINT[cur];
  const L = $('list'); L.replaceChildren(); const show = $('showDone').checked, skip = $('onlySkip').checked;
  const kw = cur === '關鍵字' || cur === '回補'; $('skipL').textContent = kw ? '只看判為事件的（可改判備查／雜訊）' : '只看略過／待觀察的（重新決定）';
  let items = S.sections[cur].filter(it => skip ? (it.done && (kw ? it.done.decision === '事件' : (it.done.decision === '略過' || it.done.decision === '待觀察'))) : (show || !it.done));
  const wk = $('week'), back = cur === '回補'; wk.style.display = back ? '' : 'none'; $('routineL').style.display = back ? '' : 'none';
  if (back) { const sel = wk.value, left = {}; for (const it of S.sections[cur]) { left[it.week] = left[it.week] || [0, 0]; left[it.week][1]++; if (it.done) left[it.week][0]++; }
    wk.replaceChildren(); const o0 = E('option', '', '全部週'); o0.value = ''; wk.append(o0);
    for (const w of Object.keys(left).sort()) { const o = E('option', '', w.slice(5).replace('-', '/') + ' 那週（' + left[w][0] + ' / ' + left[w][1] + '）'); o.value = w; wk.append(o); }
    wk.value = left[sel] ? sel : ''; if (wk.value) items = items.filter(it => it.week === wk.value);
    if (!$('showRoutine').checked && !skip) { const inB = it => it.routine && !it.done && !unbatched.has(it.key); const rt = items.filter(inB); items = items.filter(it => !inB(it)); if (rt.length) L.append(batchCard(rt)); } }
  if (!items.length && !L.children.length) L.append(E('div', 'empty', S.sections[cur].length ? '這一項都處理完了 🎉' : '目前沒有待處理的項目'));
  for (const it of items.slice(0, 60)) L.append(card(cur, it));
  if (items.length > 60) L.append(E('div', 'empty', '還有 ' + (items.length - 60) + ' 筆，處理完上面的會自動補上'));
}
$('showDone').onchange = render; $('onlySkip').onchange = render; $('week').onchange = render; $('showRoutine').onchange = render; $('undo').onclick = async () => { const r = await api('/api/undo', {}); toast(r.ok ? '已復原：' + r.undone : r.error); await load(); };
if (location.hash) { const h = decodeURIComponent(location.hash.slice(1)); if (HINT[h]) cur = h; }   // 可用 /#關鍵字 直接開某一欄
load();
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _local(self) -> bool:                       # 只接受本機瀏覽器 (擋掉其他網站透過 DNS 重綁打進來)
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("localhost", "127.0.0.1")

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode(), "application/json; charset=utf-8")

    def do_GET(self):  # noqa: N802
        if not self._local():
            return self._send(403, b"forbidden", "text/plain")
        if self.path in ("/", "/index.html"):
            return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        if self.path == "/api/state":
            return self._json(build_state())
        if self.path == "/bubble":                   # 新關鍵字泡泡圖 (keyword_emergence 每天 08:10、19:40 重新產生的檔案)
            f = THEMES_DIR / "新關鍵字泡泡圖.html"
            return self._send(200, f.read_bytes(), "text/html; charset=utf-8") if f.exists() else self._send(404, "還沒有泡泡圖".encode(), "text/plain; charset=utf-8")
        if self.path == "/link":                     # 族群前向連結 (每次開啟即時整理)
            try:
                return self._send(200, link_page().encode(), "text/html; charset=utf-8")
            except Exception as e:  # noqa: BLE001
                return self._send(500, f"前向連結整理失敗：{type(e).__name__}: {e}".encode(), "text/plain; charset=utf-8")
        self._send(404, b"not found", "text/plain")

    def do_POST(self):  # noqa: N802
        if not self._local() or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send(403, b"forbidden", "text/plain")
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 100_000)) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._json({"ok": False, "error": "格式錯誤"}, 400)
        if self.path == "/api/decide":
            return self._json(decide(body))
        if self.path == "/api/batch":
            return self._json(batch(body))
        if self.path == "/api/undo":
            return self._json(undo())
        self._send(404, b"not found", "text/plain")

    def log_message(self, fmt, *args):              # 只記寫入動作
        if self.command == "POST":
            sys.stderr.write(f"{pd.Timestamp.now():%F %T} {self.path} {args[1] if len(args) > 1 else ''}\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"族群人工檢視：http://localhost:{a.port}")
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
