# -*- coding: utf-8 -*-
"""DIGITIMES 原文頁解析的回歸測試 (不連網、不讀 D 槽資料；HTML 是依 2026-12-18 實際頁面結構縮寫的片段)。
跑法：.venv/bin/python -m pytest tests/test_news_digitimes.py  或  .venv/bin/python tests/test_news_digitimes.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "news"))
import download_news as D  # noqa: E402

KEYWORDS = """
<div class="keyword-frame">
  <label class="dt-checkbox item"><a href="/tech/searchdomain/srchlst_main.asp?query=a">台積電</a>
    <input type="checkbox" name="iKeyGroup" value="C1|a"><span class="checkmark"></span></label>
  <label class="dt-checkbox item"><a href="/tech/searchdomain/srchlst_main.asp?query=b">AI晶片</a>
    <input type="checkbox" name="iKeyGroup" value="T1|b"><span class="checkmark"></span></label>
  <label class="dt-checkbox item"><a href="/tech/searchdomain/srchlst_main.asp?query=a">台積電</a>
    <input type="checkbox" name="iKeyGroup" value="C1|a"><span class="checkmark"></span></label>
</div>
<div class="keyword-tip"><a class="add" href="javascript:void(0)">加入已選取到「關鍵字追蹤」</a></div>
"""


def page(article: str) -> str:
    return f"""<html><head><title>t</title></head><body>
<div class="col-md-8 col-12 content"><div class="m-b-20 txt-30 agenda_header"><div class="dt-news-content">
<h1 class="news-title">標題</h1>
<div class="Article clearfix txt-20">
<p class="text-center txt-grey-9 txt-14 clearfix"></p>
{article}
</div>{KEYWORDS}</div></div></div></body></html>"""


LOGIN = """<div class="col-md-12 col-sm-12"><div class="col-md-6 col-sm-12 m-t-10"><h3>會員登入</h3>
<form method="post" id="Login" name="Login" action="/tech/lgn/check.asp?ToUrl=/TECH/DT/N/SHWNWS.ASP">
<input type="email" name="checkid" placeholder="會員請使用「個人帳號」登入"><input type="password" name="checkpwd">
<button type="button">登入</button></form></div>
<div class="form-group"><h3>會員服務申請/試用</h3>申請專線：+886-02-87125398。</div></div>"""
STYLE = "<style>#content> a:hover {text-decoration: none !important;} #xxx {color:blue;}</style>"
TEASER = "美國財政部長表示，美國目前只允許向中國出口特定等級以下的人工智慧（AI）晶片，未來可能隨晶片世代更新而調整。據路..."


def test_member_only_page_keeps_public_teaser_only():
    r = D.parse_page("DIGITIMES", page(f'<p class="main_p">{STYLE} {TEASER}</p><p> </p>{LOGIN}'))
    assert r["paywall"] is True
    assert r["body"] == TEASER                      # 只有導言；登入表單與 CSS 不會混進內文
    assert "會員" not in r["body"] and "{" not in r["body"]
    assert len(r["body"]) < D.MIN_BODY
    assert r["keywords"] == ["台積電", "AI晶片"]     # 公開的關鍵字標籤 (去重、保序)


def test_member_only_page_with_ellipsis_only_gives_empty_body():
    r = D.parse_page("DIGITIMES", page(f'<p class="main_p">{STYLE} ...</p>{LOGIN}'))
    assert r["paywall"] is True and r["body"] == ""  # 呼叫端保留 RSS 摘要


def test_free_page_gives_full_text():
    paras = [f"第{i}段。" + "精誠宣布取得微軟新版專長認證，展現資料移轉與進階分析能力。" * 3 for i in range(1, 5)]
    html = page(f'<p class="main_p">{STYLE} {paras[0]}</p>' + "".join(f"<p>{p}</p>" for p in paras[1:])
                + "<figure><figcaption>圖說不算內文</figcaption></figure>")
    r = D.parse_page("DIGITIMES", html)
    assert r["paywall"] is False
    assert r["body"] == "\n".join(paras) and len(r["body"]) >= D.MIN_BODY
    assert "圖說" not in r["body"]


def test_sources_without_paywall_rule_unaffected():
    r = D.parse_page("中央社", '<html><body><div class="paragraph"><p>第一段</p><p>第二段</p></div>'
                              '<form id="Login"></form></body></html>')
    assert r == {"body": "第一段\n第二段", "paywall": False, "keywords": []}


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
