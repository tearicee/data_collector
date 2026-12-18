# -*- coding: utf-8 -*-
"""政府新聞稿來源 (news/sources_gov.py) 的解析與相關性過濾測試：不連網、不讀寫 D 槽。
跑法：.venv/bin/python tests/test_sources_gov.py"""
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "news"))
import sources_gov as G  # noqa: E402
import store  # noqa: E402

NOW = datetime(2026, 12, 18, 14, 0)
SINCE = datetime(2026, 12, 16, 14, 0)

RSS_GMT = """\ufeff<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>本院新聞</title>
<item><title><![CDATA[出席數位韌性論壇 卓揆：三大面向推動AI發展]]></title>
 <link>https://www.ey.gov.tw/Page/9277F759E41CCD91/aaa?utm_source=rss</link>
 <description><![CDATA[<p>行政院長今（17）日表示，政府將推動AI發展。<br />&nbsp;</p><p>第二段</p>]]></description>
 <pubDate>Thu, 17 Dec 2026 09:28:15 GMT</pubDate></item>
<item><title>太舊的一則</title><link>https://www.ey.gov.tw/Page/x/old</link><description>舊</description>
 <pubDate>Tue, 15 Dec 2026 09:28:15 GMT</pubDate></item>
<item><title>日期壞掉的一則</title><link>https://www.ey.gov.tw/Page/x/bad</link><pubDate>not a date</pubDate></item>
</channel></rss>""".encode("utf-8")

RSS_CST = """<?xml version="1.0" encoding="utf-8" ?><rss version="2.0"><channel>
<item><title><![CDATA[公告受理補助申請]]></title>
<link><![CDATA[https://www.ida.gov.tw/ctlr?PRO=news.NewsView&id=43480&lang=0]]></link>
<pubDate>Fri, 18 Dec 2026 11:45:45 CST</pubDate><description><![CDATA[body]]></description></item></channel></rss>""".encode("utf-8")

RSS_DATE_ONLY = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>
<item><title><![CDATA[本國銀行115年10月底辦理中小企業放款情形]]></title><pubDate>Thu, 17 Dec 2026 00:00:00 GMT</pubDate>
<link><![CDATA[https://www.fsc.gov.tw/ch/home.jsp?id=96&amp;parentpath=0,2&amp;dataserno=202612170002&amp;dtable=News]]></link>
<description><![CDATA[<p>放款餘額持續成長</p>]]></description></item>
<item><title>今天發的</title><pubDate>Fri, 18 Dec 2026 00:00:00 GMT</pubDate><link>https://www.fsc.gov.tw/a</link><description>x</description></item>
<item><title>前天早上發的也算 (只有日期，以日為單位比)</title><pubDate>2026-12-16</pubDate><link>https://www.fsc.gov.tw/b</link><description>x</description></item>
<item><title>更早的不要</title><pubDate>2026-12-15</pubDate><link>https://www.fsc.gov.tw/c</link><description>x</description></item>
</channel></rss>""".encode("utf-8")

MOEA_LIST_HTML = """<html><body><table id="holderContent_grdNews"><tr><th>發布年月</th><th>新聞標題</th></tr>
<tr><td><div class="div-begin-date"><span class="begin-date-mm">12月</span><span class="begin-date-dd">16</span><span class="begin-date-yy">2026</span></div></td>
<td><a id="t0" href="../news/News.aspx?kind=1&amp;menu_id=40&amp;news_id=124874">經濟部召開115年第3次電價審議會決議 115年下半年電價不調整</a><br/>
<span class="org-name">能源署</span></td></tr>
<tr><td><div class="div-begin-date"><span class="begin-date-mm">12月</span><span class="begin-date-dd">17</span><span class="begin-date-yy">2026</span></div></td>
<td><a href="../news/News.aspx?kind=1&amp;menu_id=40&amp;news_id=124881">台糖加油站捐點送愛 已募百萬物資</a><span class="org-name">台糖公司</span></td></tr>
</table></body></html>"""

MOEA_DETAIL_HTML = """<html><body><div class="div-sub-info"><div class="div-title-line"></div>
<div class="div-begin-date"> 2026-12-16 16:47 </div><div class="div-org-name"> 能源署 </div></div>
<div id="divPageDetail_Content"><div class="div-content-white100"><div class="div-flex-info"><div class="div-left-info">
經濟部今（16）日召開電價費率審議會。<br/><br/>決議115年下半年電價不調整。<script>var a=1;</script></div></div></div></div></body></html>"""

MODA_LIST_HTML = """<ul><li class="list-group-item"><a href="/press/press-releases/21822" class="listCon" title="x">
<div class="listDate">2026-12-15</div><div class="listUnit">數位策略司\t</div>
<div class="col-12"><b class="title5">
  數發部攜手勞動部落實AI風險分類框架　協作治理助企業與勞工放心用AI </b></div></a>
<div class="listTag2"><a href="javascript:;">AI</a></div></li>
<li><a href="/press/press-releases/372">新聞發布</a></li></ul>"""

MODA_DETAIL_HTML = """<html><head><script type="application/ld+json">{"@type":"NewsArticle","datePublished":"2026-12-15T08:50:43+08:00",
"dateModified":"2026-12-16T09:08:56+08:00"}</script></head><body><div class="article1 cpArticle"><p>第一段</p><p>第二段</p></div></body></html>"""

EA_LIST_HTML = """<div class="DataTable_Text"><a id="a1" href="../../populace/news/News.aspx?kind=1&amp;menu_id=41&amp;news_id=34685">離岸風電區塊開發第3期選商結果出爐</a>
<span id="d1">(115-12-15)</span></div>"""

EA_DETAIL_HTML = """<div id="divNewsDetail"><div class="divTitle">離岸風電區塊開發第3期選商結果出爐</div>
<div style="text-align: right;">發布日期：115-12-15 <span style="white-space:nowrap;">下午</span> 04:47</div><div class="divBlank"></div>
<div style="clear: both; margin-top: 5px;">經濟部今日公布選商結果。<br/><br/>共 3.6GW。</div></div>"""


def test_rss_gmt_pubdate_fulltext_and_since():
    rows = G.parse_rss(RSS_GMT, "行政院", SINCE, NOW)
    assert len(rows) == 1                                                  # 舊的、日期壞掉的都不收
    r = rows[0]
    assert list(r) == store.FIELDS and r["來源"] == "行政院" and r["分類"] == "政策"
    assert r["發布時間"] == "2026-12-17 17:28:15"                           # GMT → 台灣時間
    assert r["連結"] == "https://www.ey.gov.tw/Page/9277F759E41CCD91/aaa"  # 去掉 utm
    assert r["內文"] == "行政院長今（17）日表示，政府將推動AI發展。\n第二段" and r["摘要"] == r["內文"][:300]


def test_rss_cst_means_taiwan_time_and_link_params_kept():
    r = G.parse_rss(RSS_CST, "經濟部產業發展署", SINCE, NOW)[0]
    assert r["發布時間"] == "2026-12-18 11:45:45"                           # 不是美國中部時間 (那會變成隔天 01:45)
    assert r["連結"].endswith("PRO=news.NewsView&id=43480&lang=0") and r["標題"] == "公告受理補助申請"


def test_rss_date_only_never_stamped_earlier_than_reality():
    rows = G.parse_rss(RSS_DATE_ONLY, "金管會", SINCE, NOW, date_only=True)
    got = {r["標題"][:4]: r for r in rows}
    assert len(rows) == 3 and "更早的不" not in got
    assert got["本國銀行"]["發布時間"] == "2026-12-17 23:59:00"               # 過去的日期：該日最後一刻
    assert got["今天發的"]["發布時間"] == "2026-12-18 14:00:00"               # 當天：抓取當下
    assert got["本國銀行"]["連結"].count("&amp;") == 0 and "dataserno=202612170002" in got["本國銀行"]["連結"]
    assert G.parse_rss(RSS_GMT, "國科會", SINCE, NOW, strip_date=True)[0]["標題"].endswith("AI發展")


def test_list_and_detail_parsers():
    items = G.moea_list(MOEA_LIST_HTML)
    assert [(i["日期"], i["單位"]) for i in items] == [(date(2026, 12, 16), "能源署"), (date(2026, 12, 17), "台糖公司")]
    assert items[0]["連結"] == "https://www.moea.gov.tw/Mns/populace/news/News.aspx?kind=1&menu_id=40&news_id=124874"
    pub, body = G.moea_detail(MOEA_DETAIL_HTML)
    assert pub == datetime(2026, 12, 16, 16, 47) and body == "經濟部今（16）日召開電價費率審議會。\n決議115年下半年電價不調整。"
    m = G.moda_list(MODA_LIST_HTML)
    assert len(m) == 1 and m[0]["日期"] == date(2026, 12, 15) and m[0]["單位"] == "數位策略司"
    assert m[0]["標題"].startswith("數發部攜手勞動部") and m[0]["連結"] == "https://moda.gov.tw/press/press-releases/21822"
    assert G.moda_detail(MODA_DETAIL_HTML) == (datetime(2026, 12, 15, 8, 50, 43), "第一段\n第二段")
    e = G.ea_list(EA_LIST_HTML)
    assert e[0]["日期"] == date(2026, 12, 15) and e[0]["連結"].endswith("/ECW/populace/news/News.aspx?kind=1&menu_id=41&news_id=34685")
    assert G.ea_detail(EA_DETAIL_HTML) == (datetime(2026, 12, 15, 16, 47), "經濟部今日公布選商結果。\n共 3.6GW。")   # 下午 04:47、標題與日期列不進內文
    assert G.roc_date("115年12月16日") == date(2026, 12, 16) and G.ea_detail("<p>改版了</p>") == (None, "")


def test_relevance_filter():
    keep = ["經濟部召開115年第3次電價審議會決議 115年下半年電價不調整", "離岸風電區塊開發第3期選商結果出爐",
            "中央銀行理監事聯席會議決議新聞稿", "財政部公告對自韓國及中國大陸產製進口冷軋扁軋非方向性電磁鋼品課徵反傾銷稅",
            "公告受理本署116年度「協助傳統產業技術開發計畫」之計畫補助申請", "加強國安與產業優勢之營業秘密保護 國家核心關鍵技術清單預告增修為46項",
            "美方公布14國「結構性產能過剩」301調查報告", "國科會跨部會規劃「臺灣智慧國家行動方案」 十年帶動千億美元投資",
            "出席數位韌性論壇 卓揆：三大面向推動AI發展", "國安基金已進場護盤穩定臺股，請投資人保持信心",
            "機器人產業頒獎典禮上宣布 智慧機器人研發補助草案預告"]                                     # 典禮但帶實質政策詞
    drop = ["經濟部產業發展署(產業政策組)科員職缺1名徵才公告", "115年12月2年期定期存單開標結果", "金融監督管理委員會證券期貨局每日新聞（115年12月17日）",
            "歲末年終辦理尾牙及餽贈禮品，注意相關進項稅額不得申報扣抵", "115年金質好客民宿80家入選 年度大賞自然輕奢", "表揚全國績優志工 卓揆：為社會注入更多愛與信任",
            "卓揆代表總統頒贈褒揚令緬懷呂昱前輩", "經濟部表揚「AI轉型百強」展現傳產轉型力", "郵政壽險通過ISO 22301重新驗證審查 展現營運韌性之成果",
            "行政院新提名公平會委員人選案 已函請立法院審議", "行憲紀念日連假怕塞在國5？搭乘國道客運最高省60分鐘！", ""]
    assert [t for t in keep if not G.relevant(t)] == []
    assert [t for t in drop if G.relevant(t)] == []


def _fake_fetch(pages, calls):
    class R:
        def __init__(self, b):
            self.content = b if isinstance(b, bytes) else b.encode("utf-8")

    def fetch(url, retries=2):
        calls.append(url)
        for key, body in pages:
            if key in url:
                if isinstance(body, Exception):
                    raise body
                return R(body)
        raise RuntimeError("測試沒有準備這個網址 " + url)
    return fetch


def test_collect_isolates_failures_dedups_and_filters_without_network():
    calls, saved = [], (G.fetch, G.RSS_FEEDS, G.ORDER)
    feed = RSS_GMT.replace("出席數位韌性論壇 卓揆：三大面向推動AI發展".encode(), "經濟部召開115年第3次電價審議會決議　115年下半年電價不調整".encode())
    G.RSS_FEEDS = [("行政院", "https://ey.test/rss", {}), ("金管會", "https://fsc.test/rss", {"date_only": True}), ("財政部", "https://mof.test/rss", {})]
    G.ORDER = ["經濟部", "行政院", "金管會", "財政部", "數位發展部"]
    G.fetch = _fake_fetch([("NewsList.aspx", MOEA_LIST_HTML), ("news_id=124874", MOEA_DETAIL_HTML), ("ey.test", feed),
                           ("fsc.test", G.Blocked("HTTP 403 站方拒絕")), ("mof.test", b"<html>not xml"), ("moda.gov.tw", RuntimeError("timeout"))], calls)
    try:
        rows = G.rows(datetime(2026, 12, 16, 14, 0))
        st = G.LAST_STATS
        assert [(r["來源"], r["發布時間"], r["關鍵字"]) for r in rows] == [("經濟部", "2026-12-16 16:47:00", "能源署")]
        assert all(list(r) == store.FIELDS for r in rows)
        assert st["經濟部"]["原始"] == 2 and st["經濟部"]["濾除"] == ["台糖加油站捐點送愛 已募百萬物資"] and st["經濟部"]["全文"] == 0
        assert not any("news_id=124881" in u for u in calls)                 # 濾掉的不花請求抓原文
        assert st["行政院"]["重複"] == 1 and st["行政院"]["保留"] == 0             # 同標題 (空白不同) 跨機關只留先到的
        assert sorted(f.split(":")[0] for f in G.LAST_FAILED) == ["數位發展部", "財政部", "金管會"]   # 各自失敗、互不影響
        assert "403" in st["金管會"]["錯誤"]
        both = G.rows(datetime(2026, 12, 16, 14, 0), all_items=True, only={"經濟部"})
        assert len(both) == 2 and both[1]["內文"] == "" and both[1]["發布時間"] >= "2026-12-17 23:59:00"   # 原文抓不到仍留標題，時間不早於實際
        assert G.rows(datetime(2026, 12, 16, 14, 0), only={"經濟部"}, known_links={rows[0]["連結"]}) == []      # 已存的連結不再抓
    finally:
        G.fetch, G.RSS_FEEDS, G.ORDER = saved


def test_detail_older_than_since_is_dropped_and_cap_respected():
    calls, saved = [], G.fetch
    G.fetch = _fake_fetch([("NewsList.aspx", MOEA_LIST_HTML), ("news_id=", MOEA_DETAIL_HTML)], calls)
    try:
        assert G.rows(datetime(2026, 12, 16, 17, 0), only={"經濟部"}) == []        # 列表只有日期 12-16，原文頁 16:47 早於 since
        got = G.rows(datetime(2026, 12, 16, 0, 0), all_items=True, only={"經濟部"}, max_detail=1)
        assert len(got) == 1 and G.LAST_STATS["經濟部"]["未抓"] == 1
    finally:
        G.fetch = saved


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"{len(fns)} passed")
