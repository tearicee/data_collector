#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
台灣政府新聞稿來源 (政策面)：行政院與財經／科技部會的官方新聞稿
================================================================
獨立模組，不寫入資料；由 download_news.poll() 之類的呼叫端決定要不要 store.upsert。

    import sources_gov
    rows = sources_gov.rows(since)            # list[dict]，欄位同 store.FIELDS；分類一律「政策」
    sources_gov.LAST_FAILED                   # 這次失敗的機關 ["經濟部: ...", ...]
    sources_gov.LAST_STATS                    # 各機關 {原始, 保留, 全文, 重複, 濾除:[標題], 錯誤}

來源 (2026-12-18 實測)：
  RSS，description 即全文、不必再抓原文頁 (每輪每個機關 1 個請求)：
    行政院 (本院新聞 + 院會決議)、國科會、國發會、金管會、財政部、中央銀行、
    經濟部產業發展署、經濟部國際貿易署、交通部
  沒有 RSS，抓新聞列表頁後逐篇抓原文頁 (取得精確發布時間與全文)：
    經濟部 (本部新聞，含所屬機關)、數位發展部、經濟部能源署

發布時間：
  多數 RSS 的 pubDate 是 GMT，轉成台灣時間。產發署寫「CST」指台灣時間 (email.utils 會當成美國中部時間，先換成 +0800)。
  金管會、交通部只給日期：當天的用抓取當下 (第一次看到的時間，一定不早於實際發布)，
  較早日期的用該日 23:59:00 —— 寧可偏晚，不讓回測偷看到未來。

相關性過濾 (relevant())：政府新聞稿大半是人事、活動、慶典、稅務宣導，預設只留
  與產業／經濟／金融／科技／能源／貿易／法規有關的標題；--all 或 rows(..., all_items=True) 可關掉。
  列表頁來源先用標題過濾再抓原文，濾掉的不花請求。

爬蟲禮儀：單線、每次請求間隔 1.5~3 秒；403 (明確擋爬) 不重試，直接跳過該機關並回報；
  每個機關每輪最多抓 MAX_DETAIL 篇原文。

命令列：
  .venv/bin/python news/sources_gov.py --hours 48 --dry      只印各機關則數與標題樣本，不寫入
  加 --all 關掉過濾；--only 經濟部,數位發展部 只跑指定機關；--max-detail N 限制每個機關抓原文的篇數
"""
import argparse
import html
import json
import random
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin

from lxml import etree
from lxml import html as lxml_html

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import download_news as DN  # noqa: E402  沿用 SESSION / SLEEP / clean_html / parse_pubdate / clean_link / log / ts / tw_relevant

CATEGORY = "政策"
MAX_DETAIL = 12          # 每個機關每輪最多抓幾篇原文 (超過的這輪先不收，下一輪再抓)
MIN_BODY = 200           # 內文達此長度才算有全文 (同 download_news.MIN_BODY)

# (機關, RSS 網址, 選項)   選項：date_only=pubDate 只有日期；keep=不經相關性過濾；strip_date=標題尾巴帶「115年12月16日」；
#                          drop_lead=內文開頭 40 字符合此樣式的視為宣導稿濾掉
RSS_FEEDS = [
    ("行政院", "https://www.ey.gov.tw/RSS_Content.aspx?ModuleType=3", {}),                       # 本院新聞
    ("行政院", "https://www.ey.gov.tw/RSS_Content.aspx?ModuleType=6", {"keep": True}),           # 院會決議 (每週四，通過的法案／方案)
    ("經濟部產業發展署", "https://www.ida.gov.tw/ctlr?PRO=rss.RSSView&t=1", {}),
    ("經濟部國際貿易署", "https://www.trade.gov.tw/RSS/List.aspx?nodeID=40", {}),
    ("國科會", "https://www.nstc.gov.tw/nstc/rss/newsdata", {"strip_date": True}),
    ("國發會", "https://www.ndc.gov.tw/Rss_News.aspx?n=114AAE178CD95D4C", {}),
    ("金管會", "https://www.fsc.gov.tw/RSS/Messages?serno=201202290009&language=chinese", {"date_only": True}),
    ("財政部", "https://www.mof.gov.tw/Rss/384fb3077bb349ea973e7fc6f13b6974", {"drop_lead": r"國稅局|^.{2}關表示"}),   # 各區國稅局／各關的宣導稿占九成
    ("中央銀行", "https://www.cbc.gov.tw/tw/rss-302-1.xml", {}),
    ("交通部", "https://www.motc.gov.tw/ch/app/rss/News", {"date_only": True}),
]
MOEA_LIST = "https://www.moea.gov.tw/Mns/populace/news/NewsList.aspx?kind=1&menu_id=40"
MODA_LIST = "https://moda.gov.tw/press/press-releases/372"
EA_LIST = "https://www.moeaea.gov.tw/ECW/populace/news/News.aspx?kind=1&menu_id=41"
# 執行順序 = 跨機關同標題去重時的優先順序 (經濟部本部新聞會轉載能源署／產發署／貿易署的稿)
ORDER = ["行政院", "經濟部", "經濟部產業發展署", "經濟部國際貿易署", "經濟部能源署", "國科會", "國發會",
         "金管會", "數位發展部", "財政部", "中央銀行", "交通部"]

LAST_FAILED: list = []
LAST_STATS: dict = {}


class Blocked(RuntimeError):
    """站方明確拒絕 (403)：不重試、不繞過，跳過該機關。"""


# ------------------------------------------------------------------ 相關性過濾
# 與產業／經濟／金融／科技／能源／貿易／法規有關的政策用詞 (比對標題)
POLICY_RE = re.compile(
    r"產業|經濟|經貿|貿易|出口|進口|外銷|關稅|稅率|(?<!\d)301(?!\d)|232條款|產能過剩|談判|臺美|台美|反傾銷|貿易救濟|供應鏈|投資|招商|補助|補貼|獎勵|輔導|租稅|抵減|產創|"
    r"法規|修法|修正|草案|條例|預告|管制|鬆綁|核准|審議會|委員會議|院會|"
    r"金融|銀行|保險|壽險|證券|期貨|股市|上市|上櫃|ETF|基金|外匯|匯率|利率|升息|降息|理監事|貨幣|準備金|公債|國庫券|信用管制|房貸|房市|不動產|"
    r"通膨|物價|景氣|GDP|PMI|經理人指數|訂單|稅收|海關|"
    r"科技|AI|人工智慧|半導體|晶片|積體電路|機器人|無人機|無人載具|量子|衛星|太空|算力|資料中心|資安|5G|6G|頻譜|頻率|電信|海纜|數位|智慧|"
    r"能源|電價|電力|電網|供電|綠電|再生能源|風電|光電|太陽能|核電|核能|核安|儲能|氫能|地熱|天然氣|液化石油氣|油價|油氣|躉購|淨零|碳費|碳權|減碳|低碳|"
    r"製造|工業|中小企業|新創|園區|電動車|電動化|車輛|造船|遊艇|國防|軍工|生技|醫材|醫療科技|新藥|航運|港口|港務|港群|航空|機場|鋼|石化|水泥|紡織|工具機|機械|"
    r"兆元|國家發展方案|公共建設|前瞻|特別預算|特別條例|主權基金", re.I)
# 一定不要的：人事、採購、站務、例行開標與報表
HARD_NOISE_RE = re.compile(
    r"徵才|職缺|職務代理|約僱|甄選|招標|系統維護|維護作業|暫停服務|開標結果|每日新聞|首長行程|"
    r"國稅局|遺產稅|贈與稅|綜所稅|綜合所得稅|房屋稅|地價稅|牌照稅|報稅|統一發票|發票|扣繳|申報扣抵|營業人|記帳|納稅者|稽徵")
# 多半與股市無關的：頒獎、典禮、慶典、觀光、社福、防詐宣導。標題同時帶 STRONG_RE 的實質政策詞才留
SOFT_NOISE_RE = re.compile(
    r"頒獎|頒發|頒贈|貢獻獎|表揚|得獎|獲獎|榮獲|獲殊榮|金獎|金質獎|揭曉|典禮|慶祝|紀念|緬懷|褒揚|音樂會|市集|捐|公益|志工|路跑|攝影|徵件|競賽|黑客松|"
    r"防詐|詐騙|打詐|反詐|勿信|呼籲消費者|民宿|觀光|旅遊|旅客|連假|疏運|燈塔|郵票|郵購|禮盒|祈願|津貼|轉型正義|毒品|消保|消基會|檢測結果|"
    r"研習營|沙龍|講座|開幕|閉幕|圓滿|ISO ?\d|徵選|獲選名單")
STRONG_RE = re.compile(
    r"關稅|(?<!\d)301(?!\d)|反傾銷|出口管制|貿易救濟|抵減|修法|修正|草案|條例|預告|電價|躉購|利率|升息|降息|理監事|信用管制|"
    r"選商|容量分配|特別預算|兆元|行動方案|投資|合作備忘錄|MOU|供應鏈|半導體|晶片|機器人|無人機|量子|衛星|算力|資料中心|核電|風電|儲能", re.I)


def relevant(title: str) -> bool:
    """標題是否與產業／經濟／金融／科技／能源／貿易／法規有關 (預設過濾)。"""
    t = title or ""
    if HARD_NOISE_RE.search(t):
        return False
    if SOFT_NOISE_RE.search(t) and not STRONG_RE.search(t):
        return False
    if POLICY_RE.search(t):
        return True
    try:                                   # 台股題材詞／公司名／大廠名 (download_news.tw_relevant)
        return DN.tw_relevant(t)
    except Exception:  # noqa: BLE001  規則檔讀不到時只靠政策詞
        return False


# ------------------------------------------------------------------ 抓取
def fetch(url: str, retries: int = 2):
    """間隔 SLEEP 後 GET；403 立刻放棄 (Blocked)，其餘錯誤短暫退避後重試。"""
    last = None
    for attempt in range(1, retries + 1):
        time.sleep(random.uniform(*DN.SLEEP))
        try:
            r = DN.SESSION.get(url, timeout=30)
            if r.status_code == 403:
                raise Blocked(f"HTTP 403 站方拒絕，跳過 {url[:80]}")
            r.raise_for_status()
            return r
        except Blocked:
            raise
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt < retries:
                wait = int(getattr(getattr(e, "response", None), "headers", {}).get("Retry-After") or 0) or 10 * attempt
                DN.log(f"  [WARN] 第 {attempt}/{retries} 次失敗: {e}；{wait}s 後重試")
                time.sleep(wait)
    raise RuntimeError(f"GET 失敗 {url[:90]}: {last}")


def _row(source: str, pub: datetime, title: str, body: str, link: str, kw: str = "") -> dict:
    body = DN.clean_html(body)
    return {"發布時間": pub.strftime("%Y-%m-%d %H:%M:%S"), "來源": source, "分類": CATEGORY,
            "標題": re.sub(r"\s+", " ", DN.clean_html(title)).strip(), "摘要": body[:300], "內文": body,
            "連結": link, "個股代號": "", "關鍵字": kw, "抓取時間": DN.ts()}


def norm_title(t: str) -> str:
    return re.sub(r"[\W_]+", "", t or "")


def stamp_date_only(d: date, now: datetime) -> datetime:
    """只有日期的來源：當天的用抓取當下，較早的用該日 23:59 (寧晚勿早)。"""
    return now if d >= now.date() else datetime(d.year, d.month, d.day, 23, 59)


def roc_date(s: str) -> date:
    """'115-12-16' / '2026-12-16' / '115年12月16日' → date。"""
    y, m, d = (int(x) for x in re.search(r"(\d{2,4})\D+(\d{1,2})\D+(\d{1,2})", s).groups())
    return date(y + 1911 if y < 1000 else y, m, d)


# ------------------------------------------------------------------ RSS (全文在 description)
def parse_rss(content: bytes, source: str, since: datetime, now: datetime = None,
              date_only: bool = False, strip_date: bool = False, **_) -> list:
    now = now or datetime.now()
    root = ET.fromstring(content.lstrip(b"\xef\xbb\xbf").strip())
    rows = []
    for it in root.iter("item"):
        raw = (it.findtext("pubDate") or "").strip()
        try:
            if date_only or re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                d = date.fromisoformat(raw) if "-" in raw[:5] else parsedate_to_datetime(raw).date()   # 金管會寫 00:00 GMT，實際只有日期
                if d < since.date():
                    continue
                pub = stamp_date_only(d, now)
            else:
                pub = DN.parse_pubdate(re.sub(r"\s+CST$", " +0800", raw))
                if pub < since:
                    continue
        except Exception:  # noqa: BLE001
            continue
        title = DN.clean_html(it.findtext("title"))
        if strip_date:
            title = re.sub(r"\s*\d{2,3}年\d{1,2}月\d{1,2}日\s*$", "", title)
        link = DN.clean_link(html.unescape(it.findtext("link") or ""))
        if title and link:
            rows.append(_row(source, pub, title, it.findtext("description") or "", link))
    return rows


# ------------------------------------------------------------------ 列表頁 + 原文頁
def _node_text(node) -> str:
    for bad in node.xpath(".//script|.//style|.//figure|.//figcaption|.//link"):
        bad.drop_tree()
    return DN.clean_html(etree.tostring(node, encoding="unicode", method="html"))


def moea_list(text: str) -> list:
    """經濟部本部新聞列表 → [{標題, 連結, 日期, 單位}]"""
    out = []
    for tr in lxml_html.fromstring(text).xpath("//table[contains(@id,'grdNews')]//tr[td]"):
        a = tr.xpath(".//a[contains(@href,'news_id=')]")
        ymd = [("".join(tr.xpath(f".//span[contains(@class,'begin-date-{k}')]/text()")) or "").strip() for k in ("yy", "mm", "dd")]
        if not a or not all(ymd):
            continue
        out.append({"標題": a[0].text_content().strip(), "連結": urljoin(MOEA_LIST, a[0].get("href")),
                    "日期": roc_date("-".join(ymd)),
                    "單位": "".join(tr.xpath(".//span[contains(@class,'org-name')]/text()")).strip()})
    return out


def moea_detail(text: str) -> tuple:
    tree = lxml_html.fromstring(text)
    m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", " ".join(tree.xpath("//div[contains(@class,'div-sub-info')]//div[contains(@class,'div-begin-date')]/text()")))
    body = tree.xpath("//div[@id='divPageDetail_Content']//div[contains(@class,'div-left-info')]")
    return (datetime.strptime(m[1], "%Y-%m-%d %H:%M") if m else None), (_node_text(body[0]) if body else "")


def moda_list(text: str) -> list:
    out = []
    for li in lxml_html.fromstring(text).xpath("//li[a[contains(@href,'/press/press-releases/')]]"):
        a = li.xpath("./a")[0]
        d, title = "".join(a.xpath(".//div[contains(@class,'listDate')]/text()")).strip(), "".join(a.xpath(".//b//text()"))
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) or not title.strip():
            continue
        out.append({"標題": re.sub(r"\s+", " ", title).strip(), "連結": urljoin(MODA_LIST, a.get("href")), "日期": date.fromisoformat(d),
                    "單位": "".join(a.xpath(".//div[contains(@class,'listUnit')]/text()")).strip()})
    return out


def moda_detail(text: str) -> tuple:
    m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', text)
    pub = None
    if m:
        try:
            pub = datetime.fromisoformat(m[1]).astimezone().replace(tzinfo=None)
        except ValueError:
            pub = None
    body = lxml_html.fromstring(text).xpath("//div[contains(@class,'cpArticle')]")
    return pub, (_node_text(body[0]) if body else "")


def ea_list(text: str) -> list:
    out = []
    for div in lxml_html.fromstring(text).xpath("//div[contains(@class,'DataTable_Text')][a[contains(@href,'news_id=')]]"):
        a, d = div.xpath("./a")[0], "".join(div.xpath("./span/text()"))
        if not re.search(r"\d+-\d+-\d+", d):
            continue
        out.append({"標題": a.text_content().strip(), "連結": urljoin(EA_LIST, a.get("href")), "日期": roc_date(d), "單位": ""})
    return out


def ea_detail(text: str) -> tuple:
    node = lxml_html.fromstring(text).xpath("//div[@id='divNewsDetail']")
    if not node:
        return None, ""
    node, pub = node[0], None
    m = re.search(r"發布日期：\s*(\d{2,4}-\d{1,2}-\d{1,2})\s*(上午|下午)?\s*(\d{1,2}):(\d{2})", re.sub(r"\s+", " ", node.text_content()))
    if m:
        h = int(m[3]) % 12 + (12 if m[2] == "下午" else 0) if m[2] else int(m[3])
        d = roc_date(m[1])
        pub = datetime(d.year, d.month, d.day, h, int(m[4]))
    for bad in node.xpath("./div[contains(@class,'divTitle')]|./div[contains(.,'發布日期') and string-length(normalize-space(.))<40]"):
        bad.drop_tree()
    return pub, _node_text(node)


LIST_SOURCES = {  # 機關: (列表頁, 列表解析, 原文解析)
    "經濟部": (MOEA_LIST, moea_list, moea_detail),
    "數位發展部": (MODA_LIST, moda_list, moda_detail),
    "經濟部能源署": (EA_LIST, ea_list, ea_detail),
}


def list_rows(source: str, since: datetime, keep, max_detail: int, known: set, st: dict) -> list:
    """列表頁 → 以日期與 keep(標題) 篩過 → 逐篇抓原文 (精確時間 + 全文)。"""
    url, parse_list, parse_detail = LIST_SOURCES[source]
    now = datetime.now()
    items = [it for it in parse_list(fetch(url).content.decode("utf-8", "ignore")) if it["日期"] >= since.date()]
    st["原始"] += len(items)
    todo = [it for it in items if keep(it["標題"], st) and it["連結"] not in known]
    if len(todo) > max_detail:
        DN.log(f"  [WARN] {source} 待抓原文 {len(todo)} 篇超過上限 {max_detail}，其餘下一輪再抓")
        st["未抓"] = len(todo) - max_detail
        todo = todo[:max_detail]                       # 列表由新到舊
    rows = []
    for it in todo:
        pub, body = None, ""
        try:
            pub, body = parse_detail(fetch(it["連結"]).content.decode("utf-8", "ignore"))
        except Blocked:
            raise
        except Exception as e:  # noqa: BLE001  原文抓不到就只留標題
            DN.log(f"  [WARN] 原文抓取失敗 {it['連結']}: {e}")
        if pub and pub < since:
            st["原始"] -= 1
            continue
        rows.append(_row(source, pub or stamp_date_only(it["日期"], now), it["標題"], body, DN.clean_link(it["連結"]), it["單位"]))
    return rows


# ------------------------------------------------------------------ 彙整
def collect(since: datetime, all_items: bool = False, only=None, max_detail: int = MAX_DETAIL, known_links=None) -> tuple:
    """回傳 (rows, stats)。stats[機關] = {原始, 保留, 全文, 重複, 未抓, 濾除:[標題], 錯誤}；單一機關失敗只記在 錯誤。
    known_links：已存的連結 (呼叫端可傳 store.existing_links)，列表頁來源遇到就不再抓原文。"""
    known, seen, out, stats = set(known_links or ()), set(), [], {}
    now = datetime.now()

    def stat(source):
        return stats.setdefault(source, {"原始": 0, "保留": 0, "全文": 0, "重複": 0, "未抓": 0, "濾除": [], "錯誤": None})

    def keep(title, st, force=False):
        k = norm_title(title)
        if k in seen:
            st["重複"] += 1
            return False
        if not (all_items or force or relevant(title)):
            st["濾除"].append(title)
            return False
        seen.add(k)
        return True

    def add(source, rows):
        st = stat(source)
        rows = [r for r in rows if r["連結"] not in known]
        st["保留"] += len(rows)
        st["全文"] += sum(len(r["內文"]) >= MIN_BODY for r in rows)
        out.extend(rows)

    for source in ORDER:
        if only and source not in only:
            continue
        st = stat(source)
        try:
            if source in LIST_SOURCES:
                add(source, list_rows(source, since, keep, max_detail, known, st))
            for src, url, opt in RSS_FEEDS:
                if src != source:
                    continue
                rs = parse_rss(fetch(url).content, source, since, now, **opt)
                st["原始"] += len(rs)
                lead = None if all_items else opt.get("drop_lead")
                for r in rs:
                    if lead and re.search(lead, r["內文"][:40]):
                        st["濾除"].append(r["標題"])
                    elif keep(r["標題"], st, force=opt.get("keep", False)):
                        add(source, [r])
        except Exception as e:  # noqa: BLE001  單一機關失敗不影響其他機關
            st["錯誤"] = str(e)
            DN.log(f"  [ERROR] {source}: {e}")
    return out, stats


def rows(since: datetime, all_items: bool = False, **kw) -> list:
    """since 之後發布的政府新聞稿 (store.FIELDS 格式)。失敗的機關記在 LAST_FAILED，明細在 LAST_STATS。"""
    global LAST_FAILED, LAST_STATS
    out, LAST_STATS = collect(since, all_items=all_items, **kw)
    LAST_FAILED = [f"{k}: {v['錯誤']}" for k, v in LAST_STATS.items() if v["錯誤"]]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="台灣政府新聞稿 (政策面)")
    ap.add_argument("--hours", type=int, default=48)
    ap.add_argument("--dry", action="store_true", help="只印各機關則數與標題樣本，不寫入")
    ap.add_argument("--all", action="store_true", help="關掉相關性過濾")
    ap.add_argument("--only", help="只跑指定機關 (逗號分隔)")
    ap.add_argument("--max-detail", type=int, default=MAX_DETAIL, help="列表頁來源每個機關最多抓幾篇原文")
    ap.add_argument("--samples", type=int, default=5, help="每個機關印幾則標題樣本")
    ap.add_argument("--json", help="把這次的列與統計另存成 JSON (檢視用，不是正式資料)")
    a = ap.parse_args()
    if not a.dry:
        print("本模組不自行寫入正式資料，請加 --dry 檢視；正式寫入由 download_news 的輪詢統一呼叫 rows() 後 upsert。")
        return 2
    since = datetime.now() - timedelta(hours=a.hours)
    only = set(a.only.split(",")) if a.only else None
    got = rows(since, all_items=a.all, only=only, max_detail=a.max_detail)
    DN.log(f"==== 政府新聞稿 {since:%Y-%m-%d %H:%M} 之後 (過濾{'關' if a.all else '開'}) ====")
    for source, st in LAST_STATS.items():
        mine = [r for r in got if r["來源"] == source]
        flag = f"  [失敗] {st['錯誤']}" if st["錯誤"] else ""
        print(f"{source}: 原始 {st['原始']} → 保留 {st['保留']} (全文 {st['全文']}、濾除 {len(st['濾除'])}、重複 {st['重複']}、未抓 {st['未抓']}){flag}")
        for r in mine[:a.samples]:
            print(f"    + {r['發布時間'][:16]} {r['標題'][:60]} [{len(r['內文'])}字]")
        for t in st["濾除"][:a.samples]:
            print(f"    - {t[:60]}")
    raw, kept = sum(s["原始"] for s in LAST_STATS.values()), len(got)
    print(f"合計：原始 {raw} → 保留 {kept}；失敗機關：{'、'.join(f.split(':')[0] for f in LAST_FAILED) or '無'}")
    if a.json:
        Path(a.json).write_text(json.dumps({"rows": got, "stats": LAST_STATS}, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
