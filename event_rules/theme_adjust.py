#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
族群人工調整：使用者維護的 D:/mops/news/mapping/族群調整.csv
================================================================
使用者 2026-12-18：系統歸的族群會有「漏掉的、無關被拉進來的、有其他相關性沒被發現的」，要留手動調整的空間。
不直接改 題材概念股.csv (那是新聞評分共用的對照表，改了要全量重貼)，另放一個只影響「族群」產出的調整檔：

  代號   股票代號
  題材   題材名稱。寫現有的子題材/母題材 = 調整該族群；寫新的名字 = 自建一個族群 (至少 2 檔才會上榜)
  動作   加入 / 移除
  起日   YYYY-MM-DD，空白 = 一直以來
  迄日   YYYY-MM-DD，空白 = 持續有效      ← 只想修某一天的跳空彙總，起迄日填同一天
  備註   自由填寫

套用範圍：族群日誌重建 (theme_rebuild)、跳空族群彙總 (gap_by_theme)。新聞評分與題材關鍵字不受影響。
"""
import csv
import re
from collections import defaultdict
from pathlib import Path

import pandas as pd

ADJUST_PATH = Path("/mnt/d/mops/news/mapping/族群調整.csv")
HEADER = ["代號", "題材", "動作", "起日", "迄日", "備註"]


class Adjustments:
    def __init__(self, path: Path = ADJUST_PATH):
        self.rows, self.bad = [], []
        if not path.exists():
            return
        with open(path, encoding="utf-8-sig", newline="") as f:
            for i, r in enumerate(csv.DictReader(f), 2):
                code, theme, act = (r.get("代號") or "").strip(), (r.get("題材") or "").strip(), (r.get("動作") or "").strip()
                if not (code or theme or act):
                    continue
                try:
                    lo = pd.Timestamp(r["起日"]) if (r.get("起日") or "").strip() else pd.Timestamp.min
                    hi = pd.Timestamp(r["迄日"]) if (r.get("迄日") or "").strip() else pd.Timestamp.max
                except (ValueError, TypeError):
                    self.bad.append((i, "日期格式要 YYYY-MM-DD"))
                    continue
                if not code or not theme or act not in ("加入", "移除"):
                    self.bad.append((i, "代號、題材必填；動作只能是 加入 或 移除"))
                    continue
                self.rows.append((code, theme, act, lo, hi))
        self.by_theme = defaultdict(list)
        for code, theme, act, lo, hi in self.rows:
            self.by_theme[theme].append((code, act, lo, hi))

    def __bool__(self) -> bool:
        return bool(self.rows)

    def themes(self) -> set:
        return set(self.by_theme) if self.rows else set()

    def members(self, theme: str, base: list, day) -> list:
        """某題材在某日的成員：對照表成員 + 加入 − 移除 (只看該日有效的調整列)。"""
        if not self.rows or theme not in self.by_theme:
            return list(base)
        day = pd.Timestamp(day)
        out = list(dict.fromkeys(base))
        for code, act, lo, hi in self.by_theme[theme]:
            if not (lo <= day <= hi):
                continue
            if act == "加入" and code not in out:
                out.append(code)
            elif act == "移除" and code in out:
                out.remove(code)
        return out

    def changes_over_time(self, theme: str) -> bool:
        """這個題材的調整是否有起迄日 (有的話重建時要逐日算成員)。"""
        return any(lo != pd.Timestamp.min or hi != pd.Timestamp.max for _, _, lo, hi in self.by_theme.get(theme, []))


def ensure_template(path: Path = ADJUST_PATH) -> bool:
    """調整檔不存在時建一個只有表頭的空檔，方便使用者直接用 Excel 開來填。"""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerow(HEADER)
    return True


# ---------------------------------------------------------------- 檢視頁面的決策紀錄 (event_rules/review_server.py)
DECISION_PATH = Path("/mnt/d/mops/news/themes/人工/決策紀錄.csv")
DECISION_HEADER = ["時間", "類別", "鍵", "決定", "題材", "備註", "調整列"]


def append_adjust(code: str, theme: str, action: str, note: str = "", path: Path = ADJUST_PATH) -> bool:
    """在調整檔加一列 (同代號、同題材、同動作且沒有起迄日的已存在就不重複加)。回傳是否真的寫入。"""
    ensure_template(path)
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if any((r.get("代號") or "").strip() == code and (r.get("題材") or "").strip() == theme and (r.get("動作") or "").strip() == action
           and not (r.get("起日") or "").strip() and not (r.get("迄日") or "").strip() for r in rows):
        return False
    with open(path, "a", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerow([code, theme, action, "", "", note])
    return True


def remove_adjust(code: str, theme: str, action: str, path: Path = ADJUST_PATH) -> bool:
    """復原用：拿掉調整檔裡最後一筆相符 (沒有起迄日) 的列。"""
    if not path.exists():
        return False
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    for i in range(len(rows) - 1, 0, -1):
        r = rows[i] + [""] * (6 - len(rows[i]))
        if r[0].strip() == code and r[1].strip() == theme and r[2].strip() == action and not r[3].strip() and not r[4].strip():
            del rows[i]
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                csv.writer(f).writerows(rows)
            return True
    return False


class Decisions:
    """檢視頁面每點一次就寫一列；同一 (類別, 鍵) 以最後一列為準。"""

    def __init__(self, path: Path = DECISION_PATH):
        self.path = path
        self.rows = []
        if path.exists():
            with open(path, encoding="utf-8-sig", newline="") as f:
                self.rows = list(csv.DictReader(f))

    def latest(self, kind: str = "") -> dict:
        out = {}
        for r in self.rows:
            if not kind or r["類別"] == kind:
                out[(r["類別"], r["鍵"])] = r
        return {k: v for k, v in out.items() if v["決定"] != "復原"}

    def add(self, kind: str, key: str, decision: str, theme: str = "", note: str = "", adjust_rows=()) -> dict:
        import json
        row = {"時間": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"), "類別": kind, "鍵": key, "決定": decision, "題材": theme,
               "備註": note, "調整列": json.dumps(list(adjust_rows), ensure_ascii=False)}
        new = not self.path.exists()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=DECISION_HEADER)
            if new:
                w.writeheader()
            w.writerow(row)
        self.rows.append(row)
        return row

    def noise_terms(self, asof=None) -> set:
        """新關鍵字偵測不列出的詞：判為「雜訊」的永久不列；判為「事件」的只靜音 EVENT_MUTE_DAYS 天
        (同一個詞日後再有新事件要能重新浮現；事件本身已寫進人工事件檔 → 事件行事曆)。"""
        asof = pd.Timestamp(asof) if asof is not None else pd.Timestamp.now()
        return {k[1] for k, r in self.latest("關鍵字").items() if r["決定"] == "雜訊" or (r["決定"] == "事件" and asof < event_mute_until(r))}


    def shelved_terms(self) -> dict:
        """判為「備查」的詞 → 最早可以再浮現的時間 (決定時間 + EVENT_MUTE_DAYS)。
        備查＝不是雜訊、留著紀錄，但現階段用不上：不進行事曆、平常不再列出；
        只有再次浮現時和當下上榜的族群有關 (keyword_emergence.apply_shelved)，而且離上次決定已過冷卻期，才會回到檢視清單。"""
        return {k[1]: pd.Timestamp(r["時間"]) + pd.Timedelta(days=EVENT_MUTE_DAYS) for k, r in self.latest("關鍵字").items() if r["決定"] == "備查"}


EVENT_MUTE_DAYS = 14                                # 判為「事件」的詞靜音幾天 (偵測看近 3 天對前 90 天，事件熱度通常一週內退掉)


def event_mute_until(row: dict) -> pd.Timestamp:
    """「事件」決定的靜音到期時間：事件日期 + EVENT_MUTE_DAYS (回補舊事件時，不會從按下的那一刻起算而誤靜音到未來)；
    舊紀錄沒有事件日期的，用決定時間。"""
    import json
    base = pd.Timestamp(row["時間"])
    try:
        d = next((x[0] for x in json.loads(row.get("調整列") or "[]") if len(x) == 3 and x[2] == "事件"), None)
        base = pd.Timestamp(d) if d else base
    except (ValueError, TypeError):
        pass
    return base + pd.Timedelta(days=EVENT_MUTE_DAYS)


# 例行用語 (財報季、營收公布、得獎、公告套語)：回補時先整批列出讓使用者一次確認為雜訊。只是預篩，仍要使用者按下才生效。
ROUTINE_RE = re.compile(r"前[一二三四]季|第[一二三四]季|上季|本季|Q[1-4]|季報|年報|半年報|每股|EPS|盈餘|獲利|營收|業績|虧損|轉盈|轉虧|財報|財務|報表|報告書|"
                        r"年[增減]|月[增減]|季[增減]|看增|看旺|百分|股利|配息|配發|除息|除權|"
                        r"獎$|大獎|金獎|銀獎|肯定|百大|永續|評鑑|決議|通過|董事會|股東會|公告|說明會|法說|榮獲|殊榮|"
                        r"同期|淨利|營業利益|本業|雙創|雙減|雙位|首季|上月|月營|自結|收年|利年|增近|賺贏|暢旺|史次|歷史次|第[二三四五]高|"       # 財報/營收套語
                        r"暴跌|崩跌|血洗|蒸發|領跌|狂噴|急拉|強攻|逃命|保衛戰|年線|季線|填息|降評|零股|"                                     # 行情描述
                        r"庫藏|減資|股份|一股|比率|餘額|薪酬|異動|事宜|分派|基準|數量|費用|淨值|設立|展延", re.I)                         # 公告套語


# ---------------------------------------------------------------- 人工事件 (檢視頁面「新關鍵字」判為事件時寫入 → 事件行事曆)
EVENT_PATH = Path("/mnt/d/mops/news/themes/人工/人工事件.csv")
EVENT_HEADER = ["日期", "事件", "個股", "標題例", "話題", "時間"]


def load_events(path: Path = EVENT_PATH) -> list:
    """人工事件列 (dict)。event_calendar 會把落在視窗內的併進事件日曆與晨報的「今日」。"""
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if (r.get("日期") or "").strip() and (r.get("事件") or "").strip()]


def append_event(date: str, term: str, stocks=(), example: str = "", topic: str = "", path: Path = EVENT_PATH) -> bool:
    """同一 (日期, 話題) 只留一列：重按「事件」(改日期以外的內容) 會覆寫。"""
    topic = topic or term
    rows = [r for r in load_events(path) if not (r["日期"] == date and (r.get("話題") or r["事件"]) == topic)]
    rows.append({"日期": date, "事件": term, "個股": ",".join(stocks), "標題例": example, "話題": topic, "時間": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")})
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=EVENT_HEADER)
        w.writeheader()
        w.writerows({k: r.get(k, "") for k in EVENT_HEADER} for r in rows)
    return True


def remove_event(date: str, topic: str, path: Path = EVENT_PATH) -> bool:
    """復原用：拿掉 (日期, 話題) 那一列。"""
    rows = load_events(path)
    keep = [r for r in rows if not (r["日期"] == date and (r.get("話題") or r["事件"]) == topic)]
    if len(keep) == len(rows):
        return False
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=EVENT_HEADER)
        w.writeheader()
        w.writerows({k: r.get(k, "") for k in EVENT_HEADER} for r in keep)
    return True


# ---------------------------------------------------------------- 補充關鍵字 (檢視頁面「新關鍵字」判為題材時寫入)
KEYWORD_PATH = Path("/mnt/d/mops/news/themes/人工/題材關鍵字_補充.csv")
KEYWORD_HEADER = ["關鍵字", "題材", "原始擷取", "時間"]


def load_keywords(path: Path = KEYWORD_PATH) -> dict:
    """關鍵字 → 題材。使用者在檢視頁面確認 (並可修正用詞) 的題材關鍵字；
    新關鍵字偵測會把這些詞加進斷詞詞典，並把它們視為該題材的既有關鍵字。
    不寫進 mapping/題材關鍵字.csv (那個檔一改就要全量重貼歷史新聞)。"""
    if not path.exists():
        return {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {r["關鍵字"].strip(): r["題材"].strip() for r in csv.DictReader(f) if (r.get("關鍵字") or "").strip() and (r.get("題材") or "").strip()}


def keyword_origins(path: Path = KEYWORD_PATH) -> set:
    """已處理過的詞 (修正後的詞與系統原本擷取的詞都算)，檢視清單用來判斷「這個話題處理過了」。"""
    if not path.exists():
        return set()
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {x.strip() for r in csv.DictReader(f) for x in (r.get("關鍵字") or "", r.get("原始擷取") or "") if x.strip()}


def append_keyword(term: str, theme: str, origin: str = "", path: Path = KEYWORD_PATH) -> bool:
    if load_keywords(path).get(term) == theme:
        return False
    new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(KEYWORD_HEADER)
        w.writerow([term, theme, origin, pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")])
    return True


def remove_keyword(term: str, theme: str, path: Path = KEYWORD_PATH) -> bool:
    if not path.exists():
        return False
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    for i in range(len(rows) - 1, 0, -1):
        if len(rows[i]) >= 2 and rows[i][0].strip() == term and rows[i][1].strip() == theme:
            del rows[i]
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                csv.writer(f).writerows(rows)
            return True
    return False


# ---------------------------------------------------------------- 族群歸屬調整 (子題材 → 族群)
GROUP_PATH = Path("/mnt/d/mops/news/mapping/族群歸屬調整.csv")
GROUP_HEADER = ["子題材", "族群", "備註"]
_group_cache = {"key": None, "map": {}}


def group_overrides(path: Path = GROUP_PATH) -> dict:
    """子題材 → 族群。使用者 2026-12-18：傳產、金融/營建、內需/消費 這類大雜燴母題材把家具、水泥、汽車、水資源全混在一起，
    成員雖然不常漲，但不該因此失去分類 → 把子題材各自獨立成族群 (家居/家具、水泥/建材、汽車…)。
    只影響「族群」這一層 (族群日誌、跳空彙總、檢視頁面)；新聞評分用的 題材概念股.csv 母題材欄不動。"""
    try:
        key = (str(path), path.stat().st_mtime)
    except OSError:
        return {}
    if _group_cache["key"] != key:
        with open(path, encoding="utf-8-sig", newline="") as f:
            _group_cache["map"] = {(r.get("子題材") or "").strip(): (r.get("族群") or "").strip() for r in csv.DictReader(f)
                                   if (r.get("子題材") or "").strip() and (r.get("族群") or "").strip()}
        _group_cache["key"] = key
    return _group_cache["map"]


def family_of(theme: str, path: Path = GROUP_PATH) -> str:
    """題材所屬的族群：族群歸屬調整檔優先，其次 題材概念股.csv 的母題材，都沒有就是自己。"""
    from event_rules import rules as R
    return group_overrides(path).get(theme) or R.THEME_PARENT.get(theme) or theme
