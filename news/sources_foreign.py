#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
國外新聞來源 (官方 RSS／Atom) → 與 store.FIELDS 相同格式的列，分類一律「國外」
================================================================
兩類來源 (清單見 FEEDS，2026-12-18 逐一實測)：
  - 外國媒體中文版：共同社 (繁)、BBC 中文 (繁)、法廣 (繁)、紐約時報中文網 (繁)、
      韓聯社、德國之聲、韓國中央日報、FT 中文網、日經中文網 (簡 → OpenCC s2tw 轉繁，再套 ZH_TERMS 改成台灣用語)。
      綜合新聞居多，只留標題與台股題材有關的 (zh_relevant：沿用 download_news.tw_relevant，
      但先拿掉政要人名，避免「川普」兩字就讓政治新聞全進來)。
  - 英文科技／產業／財經與原廠新聞稿：標題原文保留、不機器翻譯；用 EN_KEYWORDS 做相關性過濾，
      命中的中文題材標籤寫進「關鍵字」欄，讓下游 (針對中文設計) 至少有中文詞可對。

原則：只讀媒體自己提供的 feed，一個來源一輪一個請求；不抓原文頁、不登入、不繞付費牆；
  feed 自己帶全文 (content:encoded) 才存全文，否則只有標題＋摘要。
  401/403/404 視為對方不開放，直接放棄不重試 (不是限流，重試等於硬闖)。
時間：一律轉成台北時間的 naive datetime (不依賴主機時區)；feed 沒標時區的用該來源的 tz。

用法：
  python news/sources_foreign.py --hours 48 --dry      只印各來源抓到／過濾後幾則與標題樣本 (預設就不寫入)
  python news/sources_foreign.py --hours 48 --all      關掉相關性過濾
  python news/sources_foreign.py --hours 6 --write     寫入 store (整合前請勿對正式資料執行)
整合：from sources_foreign import rows; store.upsert(rows(since))
"""
import argparse
import random
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DC_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DC_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import download_news as D  # noqa: E402  沿用 SESSION / SLEEP / clean_html / clean_link / log / ts / tw_relevant

CATEGORY = "國外"
TAIPEI = ZoneInfo("Asia/Taipei")

# ------------------------------------------------------------------ 英文相關性關鍵字 (易於維護：中文題材標籤 → 英文樣式)
# 不分大小寫、整詞比對 (前後不可接英數字)。標題命中任一 → 保留；只在摘要命中 → 需再有第二個標籤或一個 EN_WEAK。
EN_KEYWORDS = {
    # 半導體／製程／封裝
    "半導體": r"semiconductors?|chips?|chipmakers?|chip makers?|chipmaking|foundry|foundries|wafers?|fabs?|lithography|EUV|ASML|"
              r"Applied Materials|Lam Research|Tokyo Electron|KLA|GlobalFoundries|SMIC|Rapidus|UMC|MediaTek|Qualcomm|Broadcom|"
              r"Marvell|Arm Holdings|RISC-V|Intel|AMD|ASICs?|2nm|3nm|1\.4nm|18A|Renesas|Infineon|STMicro\w*|NXP|Texas Instruments|onsemi|Wolfspeed",
    "台積電": r"TSMC|Taiwan Semiconductor",
    "先進封裝": r"advanced packaging|CoWoS|chip packaging|hybrid bonding|glass substrates?|panel-level packaging|ASE Technology|Amkor",
    "PCB／載板": r"PCBs?|printed circuit boards?|copper[- ]clad laminates?|CCL|IC substrates?|ABF",
    "被動元件": r"MLCCs?|Murata|TDK|Yageo|passive components?",
    "台灣": r"Taiwan|Taiwanese|Taipei|Foxconn|Hon Hai|Quanta|Wistron|Wiwynn|Pegatron|Inventec|Delta Electronics|ASUS|Acer|Largan|Compal",
    # AI 伺服器／資料中心
    "輝達": r"Nvidia|Jensen Huang|Blackwell|Vera Rubin|Rubin Ultra|CUDA",
    "AI伺服器": r"AI servers?|AI chips?|AI accelerators?|GPUs?|data cent(?:er|re)s?|datacenters?|hyperscalers?|AI infrastructure|AI factory|"
                r"AI factories|server racks?|Supermicro|Super Micro|Dell Technologies|CoreWeave|Stargate|capex|capital expenditures?|TPUs?|Trainium",
    "散熱／電力": r"liquid cooling|immersion cooling|power supply units?|800V|HVDC|gas turbines?|Vertiv|small modular reactors?",
    # 記憶體
    "記憶體": r"memory (?:chips?|prices?|crunch|shortage|makers?|market)|DRAM|NAND|HBM\d?|high[- ]bandwidth memory|flash memory|SSDs?|"
              r"Micron|SK ?hynix|Kioxia|SanDisk|Western Digital|Seagate|CXMT|YMTC|LPDDR\d?|DDR\d",
    # 光通訊／網通
    "光通訊": r"silicon photonics|co-packaged optics|CPO|optical transceivers?|optical interconnects?|optical modules?|optical connectivity|photonics|"
              r"Lumentum|Coherent Corp|Corning|Arista|Credo|Astera Labs|Ciena|800G|1\.6T|InfiniBand|low[- ]earth[- ]orbit|LEO satellites?|Starlink",
    # 機器人
    "機器人": r"robots?|robotics|humanoids?|Optimus|Unitree|Figure AI|Boston Dynamics|Agility Robotics|Fanuc|ABB Robotics|"
              r"embodied AI|physical AI|cobots?|robotaxis?|harmonic drives?|actuators?",
    # 電動車／電池
    "電動車": r"EV (?:incentives?|subsid(?:y|ies)|tax(?:es| credits?)?|tariffs?|sales|makers?)|Tesla|Cybercab|BYD|Rivian|Lucid|CATL|solid[- ]state batter(?:y|ies)|EV batter(?:y|ies)|"
              r"battery (?:cells?|makers?|venture|plants?|materials?)|LG Energy Solution|Samsung SDI|SK On|cathodes?|anodes?|LFP|"
              r"autonomous driving|self[- ]driving|FSD|Waymo|Xiaomi|Nio|XPeng|gigafactory|energy storage|Megapack",
    # 政策：關稅／出口管制／補貼
    "關稅／出口管制": r"tariffs?|export controls?|export curbs?|export restrictions?|export bans?|chip exports?|entity list|Section 232|Section 301|"
                      r"trade war|trade deals?|trade truce|CHIPS Act|chip subsid(?:y|ies)|rare earths?|gallium|germanium|"
                      r"Bureau of Industry and Security|Commerce Department|reshoring|onshoring|anti-dumping|Huawei|chip smuggling",
    "量子／太空": r"quantum comput\w+|qubits?|SpaceX",
}
# 大廠名與泛用詞 (分大小寫)：單獨出現不算 (三星家電、蘋果 App、Meta 社群新聞、Electrek 的一般電動車消費新聞太多)，只在摘要命中 EN_KEYWORDS 時加分；
# 文章保留時這些標籤也會寫進「關鍵字」
EN_WEAK = {
    "三星": r"Samsung",
    "蘋果": r"Apple|iPhone|iPad|MacBook|Vision Pro",
    "雲端大廠": r"Microsoft|Google|Alphabet|Amazon|AWS|Meta|Oracle",
    "OpenAI": r"OpenAI|Anthropic|xAI",
    "AI": r"AI",
    "電動車": r"EVs?|electric vehicles?",
    "中國": r"China|Chinese",
    "川普": r"Trump",
    "供應鏈": r"supply chains?|shipments?|suppliers?",
}
# 標題 (或 feed 分類) 出現就丟：折扣、開箱、教學、業配這類與產業無關的；標題已命中「關稅／出口管制」的不受此限
EN_EXCLUDE = (r"deals|deal ships|discounts?|% off|\$[\d,]+ (?:off|less)|sav(?:e|es|ing) \$[\d,]+|on sale|reviews?|hands[- ]on|how to|gift guide|giveaway|"
              r"Black Friday|Cyber Monday|Prime Day|podcast|wordle|crossword|best \w+ (?:of|for|to)|coupon|promo codes?|"
              r"sponsored(?: content)?|partner content")

# ------------------------------------------------------------------ 中文：簡轉繁後的用語對照與補充關鍵字
# OpenCC s2tw 只轉字不轉詞；這裡把陸／港用語改成台灣媒體用語，下游的題材關鍵字才對得到 (繁體來源也套用：法廣、紐時用「特朗普」「英偉達」)
ZH_TERMS = {
    "臺": "台", "發佈": "發布", "芯片": "晶片", "數據中心": "資料中心", "服務器": "伺服器", "內存": "記憶體", "閃存": "快閃記憶體",
    "存儲": "儲存", "人工智能": "人工智慧", "智能手機": "智慧型手機", "智能": "智慧", "軟件": "軟體", "硬件": "硬體", "硬盤": "硬碟",
    "集成電路": "積體電路", "激光": "雷射", "網絡": "網路", "信息": "資訊", "半導體代工": "晶圓代工", "光刻": "微影", "算力": "算力",
    "英偉達": "輝達", "特朗普": "川普", "阿斯麥": "艾司摩爾", "超威半導體": "超微", "奔馳": "賓士", "新能源汽車": "新能源車",
    "自動駕駛汽車": "自駕車", "機械人": "機器人", "無人駕駛": "自動駕駛", "海力士": "海力士", "鎧俠": "鎧俠", "台灣積體電路製造": "台積電",
}
# tw_relevant 沒涵蓋、但國外來源常見且與台股供應鏈有關的詞
ZH_EXTRA = (r"宇樹|Unitree|優必選|波士頓動力|人形機器人|機器人|艾司摩爾|ASML|東京威力|愛德萬|Rapidus|台積電|TSMC|鴻海|富士康|"
            r"電動車|汽車|自駕|自動駕駛|固態電池|稀土|鎵|鍺|HBM|記憶體|DRAM|資料中心|伺服器|矽光子|低軌衛星|星鏈|"
            r"232條款|301條款|反傾銷|補貼|供應鏈|貿易休戰|貿易戰|貿易協[議定]|經貿|出口|台日|台美|台海")
ZH_POLITICIANS = r"川普|拜登|習近平|鮑爾|馬斯克"      # 先從標題拿掉再判斷：只有人名、沒有產業或政策詞的不收

# ------------------------------------------------------------------ 來源
# lang: zh-tw 繁體 / zh-cn 簡體 (轉繁) / en 英文；tz: feed 時間沒帶時區時用；always: 不過濾 (原廠新聞稿，量少)；
# undated: feed 不給時間 (日經亞洲)，發布時間只能用「第一次看到的時間」，預設不抓 (見 rows 的 undated 參數)；
# strip: 摘要要先去掉的 HTML 區塊 (紐時摘要後面跟著圖說)
FEEDS = [
    # --- 外國媒體中文版
    dict(name="共同社", lang="zh-tw", url="https://tchina.kyodonews.net/list/feed/rss4news"),
    dict(name="BBC中文", lang="zh-tw", url="https://feeds.bbci.co.uk/zhongwen/trad/rss.xml"),
    dict(name="法廣", lang="zh-tw", url="https://www.rfi.fr/tw/rss"),
    dict(name="紐約時報中文網", lang="zh-tw", url="https://cn.nytimes.com/rss/zh-hant/", strip=r"<p.*"),
    dict(name="韓聯社", lang="zh-cn", url="https://cn.yna.co.kr/RSS/news.xml"),
    dict(name="德國之聲", lang="zh-cn", url="https://rss.dw.com/xml/rss-chi-all"),
    dict(name="韓國中央日報", lang="zh-cn", url="https://chinese.joins.com/rss/allArticle.xml", tz="Asia/Seoul"),
    dict(name="FT中文網", lang="zh-cn", url="https://www.ftchinese.com/rss/feed"),
    dict(name="日經中文網", lang="zh-cn", url="https://zh.cn.nikkei.com/rss.html"),      # 2026-12-18 實測時系統維護 (504)，未驗證
    # --- 英文：產業／科技媒體
    dict(name="Tom's Hardware", lang="en", url="https://www.tomshardware.com/feeds.xml"),
    dict(name="The Register", lang="en", url="https://www.theregister.com/headlines.atom"),
    dict(name="Ars Technica", lang="en", url="https://feeds.arstechnica.com/arstechnica/index"),
    dict(name="EE Times", lang="en", url="https://www.eetimes.com/feed/"),
    dict(name="Semiconductor Engineering", lang="en", url="https://semiengineering.com/feed/"),
    dict(name="The Elec", lang="en", url="https://www.thelec.net/rss/allArticle.xml", tz="Asia/Seoul"),
    dict(name="IEEE Spectrum", lang="en", url="https://spectrum.ieee.org/feeds/feed.rss"),
    dict(name="TechCrunch", lang="en", url="https://techcrunch.com/feed/"),
    dict(name="The Verge", lang="en", url="https://www.theverge.com/rss/index.xml"),
    dict(name="Electrek", lang="en", url="https://electrek.co/feed/"),
    # --- 英文：財經
    dict(name="CNBC", lang="en", url="https://www.cnbc.com/id/19854910/device/rss/rss.html"),       # Technology
    dict(name="CNBC", lang="en", url="https://www.cnbc.com/id/19832390/device/rss/rss.html"),       # Asia
    dict(name="Bloomberg", lang="en", url="https://feeds.bloomberg.com/technology/news.rss"),       # 官方 feed，只有標題＋摘要 (原文付費，不抓)
    dict(name="SCMP", lang="en", url="https://www.scmp.com/rss/36/feed"),                           # Tech
    dict(name="Nikkei Asia", lang="en", url="https://asia.nikkei.com/rss/feed/nar", undated=True),  # 只有標題與連結，沒有時間
    # --- 英文：原廠新聞稿／政府公報 (一手)
    dict(name="NVIDIA Newsroom", lang="en", url="https://nvidianews.nvidia.com/releases.xml", always=True),
    dict(name="SK hynix Newsroom", lang="en", url="https://news.skhynix.com/feed/", always=True),
    dict(name="Samsung Newsroom", lang="en", url="https://news.samsung.com/global/feed"),
    dict(name="Federal Register (BIS)", lang="en",                                                  # 美國商務部工業安全局：出口管制、232 調查
         url="https://www.federalregister.gov/api/v1/documents.rss?conditions[agencies][]=industry-and-security-bureau"),
]
NO_RETRY = (401, 403, 404, 410)


# ------------------------------------------------------------------ 過濾
def _compile(pattern: str) -> re.Pattern:
    return re.compile(r"(?<![A-Za-z0-9])(?:" + pattern + r")(?![A-Za-z0-9])", re.I)


_EN = {label: _compile(p) for label, p in EN_KEYWORDS.items()}
_EN_WEAK = {label: re.compile(r"(?<![A-Za-z0-9])(?:" + p + r")(?![A-Za-z0-9])") for label, p in EN_WEAK.items()}   # 分大小寫 (AI、Meta、Apple)
POLICY = "關稅／出口管制"
_EN_EXCLUDE = _compile(EN_EXCLUDE)
_ZH_EXTRA = re.compile(ZH_EXTRA, re.I)
_ZH_POL = re.compile(ZH_POLITICIANS)
_ZH_TERMS = re.compile("|".join(sorted(map(re.escape, ZH_TERMS), key=len, reverse=True)))
_S2T = None


def en_labels(text: str) -> list:
    """文字命中的中文題材標籤 (依 EN_KEYWORDS 順序)。"""
    return [label for label, rx in _EN.items() if rx.search(text or "")]


def en_relevant(title: str, summary: str = "", categories: str = "") -> list:
    """英文相關性：回傳要寫進「關鍵字」的中文標籤，空 list 表示不收。
    標題命中 EN_KEYWORDS → 收；只在摘要命中 → 要有兩個標籤，或一個標籤加一個 EN_WEAK。"""
    title, summary = title or "", (summary or "")[:400]
    in_title = en_labels(title)
    if _EN_EXCLUDE.search(title + " | " + (categories or "")) and POLICY not in in_title:
        return []
    in_sum = [x for x in en_labels(summary) if x not in in_title]
    weak = [label for label, rx in _EN_WEAK.items() if rx.search(title + " " + summary)]
    if in_title or len(in_sum) >= 2 or (in_sum and weak):
        return in_title + in_sum + [x for x in weak if x not in in_title + in_sum]
    return []


def to_tw(text: str, simplified: bool = True) -> str:
    """簡體 → 繁體 (OpenCC s2tw)，再把陸／港用語換成台灣用語。simplified=False 時只換用語。"""
    global _S2T
    text = text or ""
    if simplified and text:
        if _S2T is None:
            from opencc import OpenCC      # opencc-python-reimplemented (純 Python)
            _S2T = OpenCC("s2tw")
        text = _S2T.convert(text)
    return _ZH_TERMS.sub(lambda m: ZH_TERMS[m[0]], text)


def zh_relevant(title: str, base=None) -> bool:
    """中文相關性：拿掉政要人名後，沿用 tw_relevant (題材詞／公司名／政策詞) 或命中 ZH_EXTRA。"""
    t = _ZH_POL.sub("", title or "")
    if _ZH_EXTRA.search(t):
        return True
    try:
        return bool((base or D.tw_relevant)(t))
    except Exception as e:  # noqa: BLE001  題材表讀不到時退回 ZH_EXTRA，不讓整個來源掛掉
        D.log(f"  [WARN] tw_relevant 無法使用，只用 ZH_EXTRA: {e}")
        return False


# ------------------------------------------------------------------ 解析
def parse_time(s: str, tz: str | None = None) -> datetime:
    """RFC 822 或 ISO 8601 → 台北時間 naive datetime。沒帶時區的用 tz (預設 UTC)。"""
    s = (s or "").strip()
    try:
        dt = parsedate_to_datetime(s)
    except Exception:  # noqa: BLE001
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz) if tz else timezone.utc)
    return dt.astimezone(TAIPEI).replace(tzinfo=None)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_feed(xml: bytes) -> list:
    """RSS 2.0／RDF (RSS 1.0)／Atom → [{title, link, date, summary, content, categories}]，不看命名空間。"""
    out = []
    for it in ET.fromstring(xml).iter():
        if _local(it.tag) not in ("item", "entry"):
            continue
        d = {"title": "", "link": "", "date": "", "summary": "", "content": "", "categories": []}
        for c in it:
            k, text = _local(c.tag), (c.text or "").strip()
            if k == "title":
                d["title"] = text
            elif k == "link":
                if c.get("href"):                     # Atom
                    if c.get("rel", "alternate") == "alternate" and not d["link"]:
                        d["link"] = c.get("href")
                elif text and not d["link"]:
                    d["link"] = text
            elif k in ("pubDate", "published", "date") or (k == "updated" and not d["date"]):
                d["date"] = text
            elif k in ("description", "summary"):
                d["summary"] = text
            elif k in ("encoded", "content") and text:
                d["content"] = text
            elif k == "category":
                cat = text or c.get("term") or ""
                if cat:
                    d["categories"].append(cat)
        if not d["link"] and (it.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about") or "").startswith("http"):
            d["link"] = it.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about")
        out.append(d)
    return out


def clean_link(link: str) -> str:
    link = D.clean_link(link)
    base, _, query = link.partition("?")
    keep = [q for q in query.split("&") if q and not re.match(r"(maca|ref|source|cmpid|srnd)=", q)]   # 德國之聲、彭博的追蹤參數
    return base + ("?" + "&".join(keep) if keep else "")


def feed_rows(feed: dict, xml: bytes, since: datetime, now: datetime | None = None) -> list:
    """一個 feed 的 XML → 列 (未過濾)。英文列多帶一個暫時欄位 _labels 供過濾用。"""
    now = now or datetime.now(TAIPEI).replace(tzinfo=None)
    zh, simplified = feed["lang"].startswith("zh"), feed["lang"] == "zh-cn"
    rows, seen = [], set()
    for d in parse_feed(xml):
        if d["date"]:
            try:
                pub = parse_time(d["date"], feed.get("tz"))
            except Exception:  # noqa: BLE001
                continue
        elif feed.get("undated"):
            pub = now
        else:
            continue
        link = clean_link(d["link"])
        if pub < since or pub > now + timedelta(hours=1) or not link or link in seen:
            continue
        seen.add(link)
        raw = re.sub(feed["strip"], "", d["summary"], flags=re.S) if feed.get("strip") else d["summary"]
        title = re.sub(r"\s+", " ", D.clean_html(d["title"]))
        desc = re.sub(r"\s*(\[…\]|\[\.\.\.\]|Continue reading →|more…)\s*$", "", D.clean_html(raw))
        body = D.clean_html(d["content"]) or desc
        if zh:
            title, desc, body = (to_tw(x, simplified) for x in (title, desc, body))
        if not title:
            continue
        rows.append({
            "發布時間": pub.strftime("%Y-%m-%d %H:%M:%S"), "來源": feed["name"], "分類": CATEGORY,
            "標題": title, "摘要": desc[:300], "內文": body, "連結": link,
            "個股代號": "", "關鍵字": ",".join(to_tw(c, simplified) if zh else c for c in d["categories"]),
            "抓取時間": D.ts(),
        })
    return rows


def keep_relevant(feed: dict, rows: list) -> list:
    """相關性過濾；英文列把命中的中文標籤加在「關鍵字」最前面。"""
    out = []
    for r in rows:
        if feed["lang"] == "en":
            labels = en_relevant(r["標題"], r["摘要"], r["關鍵字"])
            if not labels and not feed.get("always"):
                continue
            r = {**r, "關鍵字": ",".join(x for x in labels + [r["關鍵字"]] if x)}
        elif not feed.get("always") and not zh_relevant(r["標題"]):
            continue
        out.append(r)
    return out


# ------------------------------------------------------------------ 抓取
def fetch(url: str, retries: int = 2) -> bytes:
    """沿用 download_news 的 SESSION 與退避；401/403/404 代表對方不開放，直接放棄。"""
    last = None
    for attempt in range(1, retries + 1):
        try:
            r = D.SESSION.get(url, timeout=30)
            if r.status_code in NO_RETRY:
                raise PermissionError(f"HTTP {r.status_code} (不開放，不重試)")
            r.raise_for_status()
            return r.content
        except PermissionError:
            raise
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt < retries:
                wait = min(5 * 2 ** attempt, 60)
                D.log(f"  [WARN] 第 {attempt}/{retries} 次失敗: {e}；{wait}s 後重試")
                time.sleep(wait)
    raise RuntimeError(f"GET 失敗 {url[:90]}: {last}")


def rows(since: datetime, apply_filter: bool = True, undated: bool = False, stats: dict | None = None) -> list:
    """所有國外來源自 since (台北時間 naive) 以來的列，格式同 store.FIELDS。單一來源失敗只記錄、不影響其他來源。
    stats (可選) 會填入 {來源: {"fetched", "kept", "error"}}。undated=True 才抓不給時間的 feed (發布時間＝抓取時間)。"""
    out, seen = [], set()
    stats = stats if stats is not None else {}
    for feed in FEEDS:
        st = stats.setdefault(feed["name"], {"fetched": 0, "kept": 0, "error": ""})
        if feed.get("undated") and not undated:
            st["error"] = st["error"] or "略過 (feed 無時間，需 undated=True)"
            continue
        try:
            time.sleep(random.uniform(*D.SLEEP))
            got = feed_rows(feed, fetch(feed["url"]), since)
            keep = keep_relevant(feed, got) if apply_filter else got
            keep = [r for r in keep if r["連結"] not in seen]
            seen.update(r["連結"] for r in keep)
            st["fetched"] += len(got)
            st["kept"] += len(keep)
            st.setdefault("dropped", []).extend(r["標題"] for r in got if r["連結"] not in seen)
            out.extend(keep)
        except Exception as e:  # noqa: BLE001
            st["error"] = f"{type(e).__name__}: {e}"[:200]
            D.log(f"  [ERROR] {feed['name']}: {st['error']}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="國外新聞來源 (官方 RSS)")
    ap.add_argument("--hours", type=int, default=6)
    ap.add_argument("--dry", action="store_true", help="只印統計與標題樣本 (預設行為；與 --write 互斥)")
    ap.add_argument("--write", action="store_true", help="寫入 store (正式資料)")
    ap.add_argument("--all", action="store_true", help="關掉相關性過濾")
    ap.add_argument("--undated", action="store_true", help="包含不給時間的 feed (Nikkei Asia)")
    ap.add_argument("--samples", type=int, default=5)
    a = ap.parse_args()
    if a.dry and a.write:
        ap.error("--dry 與 --write 不能同時用")
    since = datetime.now(TAIPEI).replace(tzinfo=None) - timedelta(hours=a.hours)
    stats: dict = {}
    got = rows(since, apply_filter=not a.all, undated=a.undated, stats=stats)
    for name, st in stats.items():
        print(f"{name}: 抓到 {st['fetched']} 則，過濾後 {st['kept']} 則" + (f"  [{st['error']}]" if st["error"] else ""))
        mine = [r for r in got if r["來源"] == name]
        for r in mine[:a.samples]:
            print(f"    + {r['發布時間'][5:16]} {r['標題'][:90]}" + (f"  〔{r['關鍵字'][:40]}〕" if r["關鍵字"] else ""))
        for t in st.get("dropped", [])[:a.samples]:
            print(f"    - {t[:90]}")
    total = sum(s["fetched"] for s in stats.values())
    failed = [n for n, s in stats.items() if s["error"] and not s["error"].startswith("略過")]
    print(f"合計：近 {a.hours} 小時抓到 {total} 則，過濾後 {len(got)} 則；失敗來源 {len(failed)}：{'、'.join(failed) or '無'}")
    if a.write:
        import store
        print(f"寫入 store：新增 {store.upsert(got)} 則")
    else:
        print("(未寫入；加 --write 才會寫入 store)")
    return 0 if len(failed) < len(stats) else 1


if __name__ == "__main__":
    sys.exit(main())
