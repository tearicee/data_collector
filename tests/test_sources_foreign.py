# -*- coding: utf-8 -*-
"""國外新聞來源 (news/sources_foreign.py) 的回歸測試：解析、時區、簡轉繁、相關性過濾。不連網、不讀寫 D 槽。
跑法：.venv/bin/python tests/test_sources_foreign.py"""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "news"))
import sources_foreign as F  # noqa: E402
import store  # noqa: E402

SINCE, NOW = datetime(2026, 12, 17, 0, 0), datetime(2026, 12, 18, 14, 0)

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>韩联社</title>
<item><title><![CDATA[英伟达芯片出口管制 特朗普称将延长贸易休战]]></title>
  <link>https://example.com/a/1?utm_source=RSS&amp;maca=chi-rss</link>
  <pubDate>Fri, 18 Dec 2026 11:29:34 +0900</pubDate><category>经济</category>
  <description><![CDATA[<p>数据中心服务器内存涨价，台积电受惠。</p>]]></description></item>
<item><title>大熊猫双胞胎启程回国</title><link>https://example.com/a/2</link>
  <pubDate>Fri, 18 Dec 2026 10:00:00 +0900</pubDate><description>动物园</description></item>
<item><title>太旧的新闻 芯片</title><link>https://example.com/a/3</link>
  <pubDate>Tue, 01 Dec 2026 10:00:00 +0900</pubDate></item>
<item><title>没有时间的新闻 芯片</title><link>https://example.com/a/4</link></item>
</channel></rss>""".encode()

RSS_NAIVE = """<rss version="2.0"><channel>
<item><title>Samsung to Expand US Chip Investment to $133 Billion</title>
  <link>https://example.com/k/1</link><pubDate>2026-12-18 08:24:51</pubDate>
  <description><![CDATA[Samsung Electronics will build three more fabs in Texas. [&#8230;]]]></description>
  <content:encoded xmlns:content="http://purl.org/rss/1.0/modules/content/"><![CDATA[<p>Full text here.</p><p>Second paragraph.</p>]]></content:encoded></item>
</channel></rss>""".encode()

ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title type="text">The Verge</title>
<entry><title type="html"><![CDATA[Meta’s massive AI data center tests a new permitting law]]></title>
  <link rel="alternate" type="text/html" href="https://example.com/v/1" />
  <updated>2026-12-17T22:00:00-05:00</updated><published>2026-12-17T21:01:55-05:00</published>
  <category term="AI" /><category term="Energy" />
  <summary type="html"><![CDATA[To power the site, the utility wants seven gas plants.]]></summary></entry>
</feed>""".encode()

RDF = """<?xml version="1.0" encoding="UTF-8"?>
<rdf:RDF xmlns="http://purl.org/rss/1.0/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<item rdf:about="https://example.com/n/1"><title><![CDATA[Foxconn says Nvidia AI chips stolen in Taiwan]]></title>
  <link>https://example.com/n/1</link></item>
</rdf:RDF>""".encode()


def test_parse_time_converts_to_taipei_naive():
    assert F.parse_time("Fri, 18 Dec 2026 01:18 GMT") == datetime(2026, 12, 18, 9, 18)           # CNBC 沒有秒
    assert F.parse_time("Fri, 18 Dec 2026 11:29:34 +0900") == datetime(2026, 12, 18, 10, 29, 34)
    assert F.parse_time("2026-12-17T21:01:55-05:00") == datetime(2026, 12, 18, 10, 1, 55)
    assert F.parse_time("2026-12-18T04:40:46Z") == datetime(2026, 12, 18, 12, 40, 46)
    assert F.parse_time("2026-12-18 08:24:51", "Asia/Seoul") == datetime(2026, 12, 18, 7, 24, 51)  # 沒時區 → 來源時區
    assert F.parse_time("2026-12-18 08:24:51") == datetime(2026, 12, 18, 16, 24, 51)               # 沒指定 → UTC
    assert F.parse_time("Fri, 18 Dec 2026 11:29:34 +0900").tzinfo is None


def test_rss_simplified_is_converted_and_rows_match_store_fields():
    feed = dict(name="韓聯社", lang="zh-cn", url="x")
    rows = F.feed_rows(feed, RSS, SINCE, NOW)
    assert [r["連結"] for r in rows] == ["https://example.com/a/1", "https://example.com/a/2"]     # 太舊與沒時間的不收、追蹤參數去掉
    r = rows[0]
    assert set(r) == set(store.FIELDS)
    assert r["標題"] == "輝達晶片出口管制 川普稱將延長貿易休戰"
    assert r["摘要"] == "資料中心伺服器記憶體漲價，台積電受惠。"
    assert r["發布時間"] == "2026-12-18 10:29:34" and r["來源"] == "韓聯社" and r["分類"] == "國外" and r["關鍵字"] == "經濟"


def test_to_tw_terms_only_for_traditional_sources():
    assert F.to_tw("特朗普：英偉達芯片可售華", simplified=False) == "川普：輝達晶片可售華"
    assert F.to_tw("台积电 台湾 平台 发布 人工智能 机器人") == "台積電 台灣 平台 發布 人工智慧 機器人"
    assert F.to_tw("") == ""


def test_zh_relevant_drops_politician_only_titles():
    base = lambda t: "川普" in t or "輝達" in t          # noqa: E731  假的 tw_relevant (不讀題材表)
    assert not F.zh_relevant("川普的否決被美國國會推翻了", base)
    assert F.zh_relevant("川普表示希望再度延長美中「貿易休戰」", base)
    assert F.zh_relevant("美參議院擬傳喚輝達董事會成員作證", base)
    assert F.zh_relevant("宇樹科技人形機器人量產", lambda t: False)
    assert not F.zh_relevant("大熊貓雙胞胎啟程回國", lambda t: False)

    def broken(t):
        raise RuntimeError("題材表讀不到")
    assert not F.zh_relevant("大熊貓雙胞胎啟程回國", broken) and F.zh_relevant("記憶體漲價", broken)


def test_naive_date_uses_source_tz_and_keeps_feed_fulltext():
    feed = dict(name="The Elec", lang="en", url="x", tz="Asia/Seoul")
    (r,) = F.feed_rows(feed, RSS_NAIVE, SINCE, NOW)
    assert r["發布時間"] == "2026-12-18 07:24:51"
    assert r["摘要"] == "Samsung Electronics will build three more fabs in Texas."
    assert r["內文"] == "Full text here.\nSecond paragraph."
    (k,) = F.keep_relevant(feed, [r])
    assert k["標題"] == "Samsung to Expand US Chip Investment to $133 Billion"                      # 英文標題原文保留
    assert k["關鍵字"].split(",")[:2] == ["半導體", "三星"]


def test_atom_and_rdf():
    (r,) = F.feed_rows(dict(name="The Verge", lang="en", url="x"), ATOM, SINCE, NOW)
    assert r["連結"] == "https://example.com/v/1" and r["發布時間"] == "2026-12-18 10:01:55" and r["關鍵字"] == "AI,Energy"
    assert F.feed_rows(dict(name="Nikkei Asia", lang="en", url="x"), RDF, SINCE, NOW) == []       # 沒時間、未標 undated → 不收
    (n,) = F.feed_rows(dict(name="Nikkei Asia", lang="en", url="x", undated=True), RDF, SINCE, NOW)
    assert n["發布時間"] == "2026-12-18 14:00:00" and n["連結"] == "https://example.com/n/1"


def test_en_relevance():
    keep = ["Micron announces $25 billion HBM packaging facility in New York state",
            "TSMC announces a $22.6 billion 2nm-capable fab in Texas",
            "Tesla suspends Robotaxi in Round Rock, TX after crash",
            "Unitree unveils new humanoid at half the price",
            "Lutnick says he will require tech to ‘brick’ chips and GPUs smuggled into China",
            "Apple and Micron announce $8.5 billion deal for American-made memory",      # deal 單數不算折扣文
            "Trump threatens new tariffs as trade deals stall",                           # 政策詞不受 EN_EXCLUDE 影響
            "STMicro Hopes Its Manufacturing Expertise Will Unlock Optical Connectivity for AI"]
    drop = ["Bing Wallpaper caught interfering with Chrome default search dialog",
            "Samsung To Showcase New Kitchen Lineup at CES 2027",                         # 只有大廠名
            "Apple is capping Siri AI just as it gives users more reasons to try it",
            "Grab a 2TB SSD from MSI for 14 cents per GB right now, saving $160",        # 折扣文
            "Colorado is offering up to $7,500 off a new EV – but there’s a catch",
            "AceMagic Retro X5 2026 review: modern Ryzen muscle",
            "Wawa now offers EV charging at 1 in 4 stores",
            "Trainspotting returns to cinemas"]                                           # 整詞比對：不因 train/AI 誤中
    for t in keep:
        assert F.en_relevant(t), t
    for t in drop:
        assert not F.en_relevant(t), t
    assert F.en_relevant("Micron announces $25 billion HBM packaging facility")[0] == "記憶體"
    # 只在摘要命中：一個標籤不夠，兩個標籤或加上大廠名才收
    assert not F.en_relevant("Quarterly results beat estimates", "The company sells DRAM.")
    assert F.en_relevant("Quarterly results beat estimates", "DRAM demand from data centers surged.") == ["AI伺服器", "記憶體"]
    assert F.en_relevant("OpenAI signs new compute pact", "It will lease data centers in Texas.") == ["AI伺服器", "OpenAI"]
    assert not F.en_relevant("New ASIC for medical devices", "", "Sponsored content")              # feed 分類標業配


def test_keep_relevant_always_and_chinese_filter():
    row = {f: "" for f in store.FIELDS} | {"標題": "What Should Companies Invest in?", "連結": "https://example.com/1"}
    assert F.keep_relevant(dict(name="x", lang="en"), [row]) == []
    assert len(F.keep_relevant(dict(name="NVIDIA Newsroom", lang="en", always=True), [row])) == 1
    zh = [{**row, "標題": "記憶體報價續漲"}, {**row, "標題": "冬天綻放的櫻花"}]
    old, F.D.tw_relevant = F.D.tw_relevant, lambda t: False
    try:
        assert [r["標題"] for r in F.keep_relevant(dict(name="共同社", lang="zh-tw"), zh)] == ["記憶體報價續漲"]
    finally:
        F.D.tw_relevant = old


def test_rows_survives_failing_source_without_network():
    feeds, fetch, sleep = F.FEEDS, F.fetch, F.time.sleep
    F.FEEDS = [dict(name="壞掉", lang="en", url="bad"), dict(name="The Elec", lang="en", url="ok", tz="Asia/Seoul"),
               dict(name="Nikkei Asia", lang="en", url="rdf", undated=True)]

    def fake(url):
        if url == "bad":
            raise PermissionError("HTTP 403")
        return RSS_NAIVE if url == "ok" else RDF
    F.fetch, F.time.sleep = fake, lambda s: None
    try:
        stats = {}
        got = F.rows(datetime(2026, 12, 17), stats=stats)
        assert [r["來源"] for r in got] == ["The Elec"]
        assert "403" in stats["壞掉"]["error"] and stats["The Elec"] | {"dropped": []} == {"fetched": 1, "kept": 1, "error": "", "dropped": []}
        assert stats["Nikkei Asia"]["fetched"] == 0 and "略過" in stats["Nikkei Asia"]["error"]     # 預設不抓沒時間的 feed
    finally:
        F.FEEDS, F.fetch, F.time.sleep = feeds, fetch, sleep


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("全部通過")
