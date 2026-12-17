# -*- coding: utf-8 -*-
"""新鮮度規則與盤前晨報的回歸測試 (不讀 D 槽資料；Market 用假物件)。
跑法：.venv/bin/python -m pytest tests/test_news_rules.py  或  .venv/bin/python tests/test_news_rules.py"""
import re
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from event_rules import freshness as F  # noqa: E402
from event_rules import morning_brief as M  # noqa: E402

NAMES = {"2891": "中信金", "2849": "安泰銀", "9921": "巨大", "9914": "美利達", "1583": "程泰", "3045": "台灣大", "6214": "精誠",
         "2330": "台積電", "2409": "友達", "2382": "廣達", "6291": "沛亨", "6404": "通訊", "2303": "聯電", "6770": "力積電",
         "5880": "合庫金", "4743": "合一", "1216": "統一", "2912": "統一超", "5403": "中菲", "5425": "台半", "2801": "彰銀", "2889": "國票金"}
FULL = {"2891": "中國信託金融控股", "2849": "安泰商業銀行", "9921": "巨大機械工業"}
MK = SimpleNamespace(names=NAMES, listed=set(NAMES), fullnames=FULL, fullname_code={v: k for k, v in FULL.items()},
                     fullname_rx=re.compile("|".join(map(re.escape, FULL.values()))))


def ma(title, codes, source="經濟日報"):
    return F._ma_pair(title, codes, MK, source, codes[0])


def gov(title, codes, source="經濟日報"):
    return F._gov_action(title, codes, MK, source, codes[0])


def test_ma_listed_pair_hits():
    pair = ("2849", "2891")
    for t in ["中信金傳合意併購安泰銀 員工貢獻度差3.2倍 整併效益受關注", "快訊／中信金娶安泰銀　聘金310億元",
              "中信金310億吞安泰銀！明年Q3現增　盼1600行員全留", "總金額310億！安泰銀出嫁給中信金了",
              "併購談成了？中信金、安泰銀晚間7點半召開重訊記者會", "中信金與安泰銀合併案 安泰銀工會提四大聲明、訴求",
              "安泰銀董事會通過與中信金股份轉換案，將成為其100%持股子公司", "中信金砸310億取得安泰銀100%股權 首見同股不同價"]:
        assert ma(t, ["2891", "2849"])[0] == pair, t
    assert ma("台灣大公開收購精誠、上限291億元 收購後持股過半", ["3045", "6214"]) == (("3045", "6214"), True)
    assert ma("彰銀、國票金公公併有影 將從市場點名跨進程序啟動", ["2801", "2889"])[0] == ("2801", "2889")


def test_ma_deal_vs_rumor():
    assert ma("中信金宣布310億併購安泰銀　明年3/12召開股東會通過", ["2891", "2849"])[1] is True
    assert ma("中信金傳砸逾300億元併安泰銀 金管會揭四大審查原則", ["2891", "2849"])[1] is False      # 傳聞裡的金額不算成案
    assert ma("中信金、安泰銀 16日擬同步宣布併購喜訊", ["2891", "2849"])[1] is False


def test_ma_mops_needs_listed_counterparty_fullname():
    assert ma("中信金控公告董事會決議取得安泰商業銀行100%股權", ["2891"], "重訊") == (("2849", "2891"), True)
    assert ma("公告本公司董事會決議通過與中國信託金融控股股份有限公司股份轉換事宜", ["2849"], "重訊") == (("2849", "2891"), True)
    assert ma("公告本公司董事會決議召開116年第1次股東臨時會相關事宜", ["2849"], "重訊") is None
    assert ma("公告本公司115年第三季合併財務報告", ["2891"], "重訊") is None


def test_ma_false_positives():
    for t, codes in [
        ("台積電重訊！砸388億買下友達中科廠房　1.4奈米先進製程趕進度", ["2330", "2409"]),       # 買廠房
        ("廣達終止收購友達桃園華亞科技園區廠房", ["2382", "2409"]),
        ("沛亨3億併建毅 補強光通訊布局", ["6291", "6404"]),                                      # 「通訊」撞股名
        ("台積調高報價效應 成熟製程廠漲價再衝一波 聯電、力積電、世界等吞定心丸", ["2303", "6770"]),
        ("合庫金法說會／投信四合一通過 銀行合併不陌生、有合適對象不排斥", ["5880", "4743"]),     # 「合一」撞股名
        ("統一/統一超前10月營收寫同期高；再傳收購案", ["1216", "2912"]),                         # 母子公司同名
        ("00919換股8進8出！新增IC通路雙雄、威剛、技嘉 剔除瑞昱、中信金", ["2891"]),
        ("中信金併購海外銀行 拓展東南亞版圖", ["2891"]),                                        # 對象不是上市櫃公司
    ]:
        assert ma(t, codes) is None, t


def test_gov_action_hits_and_direction():
    for t in ["美國撤除巨大集團暫扣令 台灣廠自行車全面恢復輸美", "巨大集團獲美國海關暨邊境保護局 正式撤除暫扣令",
              "巨大：獲美國CBP正式撤除暫扣令 台灣廠區產品即日起可全面恢復輸美", "巨大台灣廠區輸美禁令獲解除 影響已於前期財報認列",
              "終於解禁！巨大台灣廠恢復全面輸美 鎖死84.9元漲停", "巨大 美國海關暨邊境保護局（CBP）撤除對本公司台灣製造據點暫扣令（WRO）"]:
        g = gov(t, ["9921"])
        assert g and g[0] == "9921" and g[1] is True, t                                         # 解除 → 方向多
    g = gov("美國海關暨邊境保護局（CBP）撤除對本公司台灣製造據點暫扣令（WRO）", ["9921"], "重訊")
    assert g and g[1] is True
    g = gov("程泰大陸廠遭英國列黑名單 集團澄清從未從事違法交易", ["1583"])
    assert g and g[0] == "1583" and g[1] is False                                               # 實施 → 方向空
    assert gov("程泰吳江廠遭英制裁，楊德華：未涉不法、擬提申訴", ["1583"])[1] is False


def test_gov_action_false_positives():
    for t, codes in [
        ("《半導體》陸廠揚杰遭制裁引爆轉單效應 台半漲多受抑", ["5425"]),                          # 被制裁的不是台股
        ("指涉華言論破壞中菲關係 菲防長及其親屬遭北京制裁", ["5403"]),                           # 「中菲」撞股名
        ("台積電2000元保衛戰！Q4營收恐受美禁令衝擊", ["2330"]),                                  # 受影響，不是被點名
        ("美國晶片禁令今正式生效！台積電緊急喊停中國16奈米先進製程訂單", ["2330"]),
        ("新纖：台灣稅率有利輸美　下半年營運優於去年同期", ["9921"]),
    ]:
        assert gov(t, codes) is None, t


def test_roundup_titles_not_scored():
    assert re.search(F.ROUNDUP_RE, "《台股瞭望台》中信金擬併安泰銀 下半年電價凍漲等5則")
    assert not re.search(F.ROUNDUP_RE, "中信金宣布310億併購安泰銀　明年3/12召開股東會通過")


def test_brief_short_title():
    assert M.short_title("《通網股》友訊揮軍主權AI！攜台鋼集團光通訊一條龍搶市") == "友訊揮軍主權AI！攜台鋼集團光通訊一條龍搶市"
    assert M.short_title("公告本公司董事會決議發行無擔保普通公司債") == "董事會決議發行無擔保普通公司債"
    assert M.short_title("湧德 12/16 法說會：湧德表示，26 年前三季營收為新台幣 65.98 億元").startswith("湧德法說：26 年前三季")
    assert M.short_title("係因本公司有價證券於集中交易市場達公布注意交易資訊標準，故公布相關財務業務等重大訊息") == "達注意標準，公布自結財務數字"
    assert M.short_title("巨大 美國海關暨邊境保護局（CBP）撤除對本公司台灣製造據點暫扣令（WRO）", "巨大").startswith("美國海關")


def test_brief_event_line_and_today_sentences():
    nm = {"6585": "鼎基", "1303": "南亞"}
    r = SimpleNamespace(stocks="6585", title="鼎基明年成長樂觀獲利衝新高 切入先進製程、低軌衛星應用", id="https://news.cnyes.com/news/id/1",
                        score=10.0, direction="")
    assert M.event_line(r, nm, True) == "10.0 － 6585｜鼎基明年成長樂觀獲利衝新高 切入先進製程、低軌衛星應用"   # 已推：不附連結
    assert M.event_line(r, nm, False).startswith("補 10.0") and M.event_line(r, nm, False).endswith("<https://news.cnyes.com/news/id/1>")
    r2 = SimpleNamespace(stocks="1303", title="公告本公司董事會決議發行無擔保普通公司債", id="MOPS-1", score=7.5, direction="")
    assert M.event_line(r2, nm, True) == "7.5 － 1303 南亞｜董事會決議發行無擔保普通公司債"
    out = M.today_sentences([
        "中央銀行將於12月17日舉行今年第4季理監事會，國泰金控（2882）15日發布2026年第4季台灣「經濟氣候暨金融情勢」",
        "台灣央行將於12月17日召開今年第四季理監事會", "展望本週，達人點出3大變數，包括12月16日台指期結算、12月17日台灣央行理監事會議",
        "15.「上市上櫃公司買回本公司股份辦法」第十一條規定之轉換或認股辦法:不適用", "元大證申請辭任瑞宇之興櫃股票推薦證券商，12/17起生效",
        "二、本期國庫券決標貼現率為1.495%", "耐特12月17日掛牌上市 拓展半導體及 AI 應用",
        "高性能複合材料廠耐特（8058）將於12月17日正式掛牌上市，承銷價每股59.8元", "《法新社》報導，歐洲央行預計於12月17日召開貨幣政策會議"])
    assert out[0] == "台灣央行將於12月17日召開今年第四季理監事會"
    assert sum("央行" in s and "歐洲" not in s for s in out) == 1 and sum("耐特" in s for s in out) == 1      # 同一件事只留一句
    assert any("歐洲央行" in s for s in out) and not any(re.search("國庫券|辭任|買回", s) for s in out)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"{len(fns)} passed")
