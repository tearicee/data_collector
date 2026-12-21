# -*- coding: utf-8 -*-
"""新關鍵字偵測與跳空族群彙總的回歸測試 (不讀 D 槽新聞/行情)。跑法：.venv/bin/python tests/test_keyword_gap.py"""
import sys
import tempfile
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from event_rules import keyword_emergence as K  # noqa: E402
from news import gap_by_theme as G  # noqa: E402

NAMES = {"6590": "普鴻", "8272": "全景軟體", "3529": "力旺", "2330": "台積電", "9921": "巨大"}


import contextlib


@contextlib.contextmanager
def _tmp_manual_files():
    """把 族群調整 / 決策紀錄 / 補充關鍵字 三個檔的預設路徑導到暫存目錄 (測試不可碰 D 槽的正式檔)。"""
    from event_rules import theme_adjust as A
    with tempfile.TemporaryDirectory() as tmp:
        adj, dec, kwp = Path(tmp) / "族群調整.csv", Path(tmp) / "決策紀錄.csv", Path(tmp) / "題材關鍵字_補充.csv"
        new = {A.append_adjust: ("", adj), A.remove_adjust: (adj,), A.Decisions.__init__: (dec,), A.ensure_template: (adj,), A.Adjustments.__init__: (adj,),
               A.load_keywords: (kwp,), A.keyword_origins: (kwp,), A.append_keyword: ("", kwp), A.remove_keyword: (kwp,),
               A.load_events: (Path(tmp) / "人工事件.csv",), A.append_event: ((), "", "", Path(tmp) / "人工事件.csv"), A.remove_event: (Path(tmp) / "人工事件.csv",)}
        saved = {f: f.__defaults__ for f in new}
        for f, d in new.items():
            f.__defaults__ = d
        try:
            yield adj, dec, kwp
        finally:
            for f, d in saved.items():
                f.__defaults__ = d


def test_tokenizer_keeps_new_terms_drops_names_and_price_words():
    tok = K.make_tokenizer(NAMES)
    t = tok("《資服股》普鴻挾後量子密碼題材 漲停鎖死 股價創歷史新高")
    assert "普鴻" not in t and not any(K.PRICE_RE.search(w) for w in t)
    assert any("量子" in w for w in t)
    t2 = tok("美國撤除巨大集團暫扣令 台灣廠自行車全面恢復輸美")
    assert any("暫扣" in w for w in t2) and "巨大" not in t2 and "美國" not in t2
    assert "PQC" in tok("全景軟體pqc業務看俏，需求有望延續至2035年")


def _news(asof):
    rows = []
    for d in range(100, 6, -1):                       # 基準期：每天 5 則一般新聞 (其中 1 則帶台積電)
        day = asof - pd.Timedelta(days=d)
        rows += [{"發布時間": day + pd.Timedelta(hours=h), "來源": f"媒體{h % 4}", "標題": f"台積電法說釋出展望 第{d}天第{h}則" if h == 0 else f"一般財經消息 第{d}天第{h}則",
                  "個股代號": "2330" if h == 0 else "", "連結": f"http://x/{d}/{h}"} for h in range(5)]
    for i in range(12):                               # 近期：後量子密碼 12 則、4 家媒體，點名普鴻/全景軟體
        s = ("6590", "普鴻") if i % 2 else ("8272", "全景軟體")
        rows.append({"發布時間": asof - pd.Timedelta(hours=i * 3 + 1), "來源": f"媒體{i % 4}", "標題": f"{s[1]}搶攻後量子密碼遷移商機 金融業導入第{i}波",
                     "個股代號": s[0], "連結": f"http://y/{i}"})
    return pd.DataFrame(rows)


def test_detect_finds_burst_term_and_links_specific_stocks():
    asof = pd.Timestamp("2026-12-08 20:00")
    out = K.detect(_news(asof), asof, NAMES)
    assert len(out) >= 1
    top = out.sort_values("近期篇數", ascending=False).iloc[0]
    assert "量子" in top["話題"] + top["別名"] and top["近期篇數"] == 12 and top["媒體家數"] == 4 and top["熱度倍數"] >= 5
    assert set(top["連結個股"].split(",")) == {"6590", "8272"}           # 台積電沒有跟這個詞一起出現
    assert not out["話題"].str.contains("法說|展望").any()                  # 平常就有的詞不算浮現


def test_gap_summary_groups_by_family_and_keeps_each_stock_once():
    with tempfile.TemporaryDirectory() as tmp:
        G.REVIEW_DIR = Path(tmp)
        cols = "日期,代號,名稱,產業,相對跳空%,收盤漲跌%,類別,最高事件分,標題\n"
        (Path(tmp) / "跳空檢討_2026-12-17.csv").write_text(cols + "2026-12-17,1001,甲一,電子,6.0,7.0,命中,8.5,甲一接獲大單\n2026-12-17,1002,甲二,電子,5.0,4.0,有新聞系統低分,2.0,甲二法說\n", encoding="utf-8-sig")
        (Path(tmp) / "無新聞大漲跌_2026-12-17.csv").write_text("日期,代號,名稱,產業,相對跳空%,收盤漲跌%\n2026-12-17,1003,甲三,電子,4.0,3.0\n2026-12-17,2001,無主一,生技,7.0,6.0\n"
                                                         "2026-12-17,2002,無主二,生技,5.0,2.0\n2026-12-17,3001,孤單,鋼鐵,-6.0,-7.0\n", encoding="utf-8-sig")
        fams = {"1001": {"A題材", "B題材"}, "1002": {"A題材"}, "1003": {"A題材", "B題材"}}
        log = pd.DataFrame({"日期": [pd.Timestamp("2026-12-16")], "名次": [2], "母題材": ["A題材"]})
        out = G.summarize("2026-12-17", fams, log)
    up = out[out["方向"] == "上"].set_index("族群")
    assert up.at["A題材", "檔數"] == 3 and up.at["A題材", "命中"] == 1 and up.at["A題材", "無新聞"] == 1 and up.at["A題材", "前一日族群名次"] == 2
    assert "B題材" not in up.index and up.at["未歸類：生技", "檔數"] == 2          # 每檔只歸一次；沒題材的依產業
    assert out[out["方向"] == "下"].iloc[0]["族群"] == "單獨異動"
    assert up.at["A題材", "代表新聞"].startswith("[8.5] 甲一接獲大單") and (out["我的評價"] == "").all()


def test_adjustments_add_remove_dated_and_new_group():
    from event_rules.theme_adjust import Adjustments
    from event_rules import theme_rebuild as T
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "族群調整.csv"
        p.write_text("代號,題材,動作,起日,迄日,備註\n1003,甲族群,加入,,,漏掉的\n1001,甲族群,移除,2026-12-17,2026-12-17,當天無關\n"
                     "2001,自建族群,加入,,,\n2002,自建族群,加入,,,\n9999,甲族群,刪掉,,,動作寫錯\n", encoding="utf-8-sig")
        adj = Adjustments(p)
    assert len(adj.rows) == 4 and len(adj.bad) == 1
    base = ["1001", "1002"]
    assert adj.members("甲族群", base, "2026-12-16") == ["1001", "1002", "1003"]
    assert adj.members("甲族群", base, "2026-12-17") == ["1002", "1003"]             # 只移除那一天
    assert adj.members("自建族群", [], "2026-12-17") == ["2001", "2002"] and adj.members("沒調整的", base, "2026-12-17") == base
    cols = {"1001", "1002", "1003", "2001", "2002"}
    baskets, dated = T.apply_adjustments({"甲族群": base}, adj, cols)
    assert baskets["自建族群"] == ["2001", "2002"] and "甲族群" in dated and dated["甲族群"](pd.Timestamp("2026-12-17")) == ["1002", "1003"]
    fams = G.family_map("2026-12-17", adj)
    assert fams["2001"] == {"自建族群"} and "甲族群" in fams["1003"] and "甲族群" not in fams.get("1001", set())


def test_review_decisions_write_adjust_and_undo():
    from event_rules import theme_adjust as A, review_server as S
    with _tmp_manual_files() as (adj, dec, kwp):
        assert S.decide({"kind": "候選", "key": "機器人|2374", "decision": "加入"}) == {"ok": True, "written": 1}
        assert S.decide({"kind": "候選", "key": "機器人|2374", "decision": "加入"})["written"] == 0          # 不重複寫
        assert S.decide({"kind": "關鍵字", "key": "精品", "decision": "雜訊"})["ok"]
        assert S.decide({"kind": "關鍵字", "key": "台鋼", "decision": "題材", "theme": "台鋼集團", "stocks": ["2332", "6142"]})["written"] == 3   # 2 檔 + 補充關鍵字
        assert not S.decide({"kind": "未歸類", "key": "4174", "decision": "歸類"})["ok"]                    # 沒選族群
        assert not S.decide({"kind": "亂填", "key": "x", "decision": "加入"})["ok"]
        assert S.decide({"kind": "未歸類", "key": "4174", "decision": "待觀察", "note": "20"})["ok"]
        d = A.Decisions()
        assert d.noise_terms() == {"精品"} and d.latest()[("未歸類", "4174")]["備註"] == "20"
        assert {(c, t, x) for c, t, x, _, _ in A.Adjustments().rows} == {("2374", "機器人", "加入"), ("2332", "台鋼集團", "加入"), ("6142", "台鋼集團", "加入")}
        assert A.load_keywords() == {"台鋼": "台鋼集團"}
        assert S.undo()["undone"].startswith("未歸類｜4174") and S.undo()["undone"].startswith("關鍵字｜台鋼")
        assert {(c, t) for c, t, _, _, _ in A.Adjustments().rows} == {("2374", "機器人")} and A.load_keywords() == {}   # 復原連調整檔、補充關鍵字一起還原
        assert ("關鍵字", "台鋼") not in A.Decisions().latest()


def test_family_level_removal_applies_to_child_baskets():
    from event_rules.theme_adjust import Adjustments
    from event_rules import theme_rebuild as T, rules as R
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "a.csv"
        p.write_text("代號,題材,動作,起日,迄日,備註\n1002,大族群,移除,,,\n", encoding="utf-8-sig")
        adj = Adjustments(p)
    old = dict(R.THEME_PARENT)
    R.THEME_PARENT.update({"大族群-甲": "大族群", "大族群-乙": "大族群"})
    try:
        b, _ = T.apply_adjustments({"大族群-甲": ["1001", "1002", "1003"], "大族群-乙": ["1002", "1004", "1005"], "別的": ["1002", "1009"]}, adj, {"1001", "1002", "1003", "1004", "1005", "1009"})
    finally:
        R.THEME_PARENT.clear(); R.THEME_PARENT.update(old)
    assert b["大族群-甲"] == ["1001", "1003"] and b["大族群-乙"] == ["1004", "1005"] and b["別的"] == ["1002", "1009"]


def test_business_items_from_mops_main_business():
    from event_rules.company_profile import business_items
    assert business_items("各種積體電路及模組之設計、製造、測試及銷售、各種積體電路應用軟體之研究、開發及銷售")[:3] == ["積體電路", "模組", "積體電路應用軟體"]
    assert business_items("1.CC01080電子零組件製造業 2.F401010國際貿易業 3.I301010資訊軟體服務業") == ["電子零組件", "資訊軟體"]
    assert business_items("新藥研發") == ["新藥"] and business_items("") == []
    assert "前各項" not in "".join(business_items("光電繼電器、光耦合器等電子零組件製造買賣。前各項有關進出口貿易業務。"))


def test_keyword_term_can_be_corrected_and_is_learned():
    from event_rules import theme_adjust as A, review_server as S
    with _tmp_manual_files():
        r = S.decide({"kind": "關鍵字", "key": "數據採", "decision": "題材", "theme": "機器人", "term": "數據採集中心", "stocks": ["6215", "6438", "2049"]})
        assert r == {"ok": True, "written": 4}                                       # 3 檔個股 (含手動加的 2049) + 1 個補充關鍵字
        assert A.load_keywords() == {"數據採集中心": "機器人"} and A.keyword_origins() == {"數據採集中心", "數據採"}
        assert A.Decisions().latest()[("關鍵字", "數據採")]["備註"] == "詞=數據採集中心"
        tok = K.make_tokenizer(NAMES)                                                 # 修正後的詞之後會被當成一個完整的詞
        assert "數據採集中心" in tok("和椿打造機器人數據採集中心 明年量產")
        assert S.undo()["ok"] and A.load_keywords() == {} and not A.Adjustments().rows


def test_event_decision_goes_to_calendar_and_mutes_only_temporarily():
    from event_rules import theme_adjust as A, review_server as S, event_calendar as C
    with _tmp_manual_files():
        old, S.THEMES_DIR = S.THEMES_DIR, Path(tempfile.mkdtemp())            # 不讀 D 槽的新關鍵字歷史
        try:
            assert S.decide({"kind": "關鍵字", "key": "換股", "decision": "事件", "date": "2026-12-22", "stocks": ["2330", "9921"]})["ok"]
            ev = A.load_events()
            assert len(ev) == 1 and ev[0]["日期"] == "2026-12-22" and ev[0]["事件"] == "換股" and ev[0]["個股"] == "2330,9921"
            now, ev_day = pd.Timestamp.now(), pd.Timestamp("2026-12-22")
            dec = A.Decisions()
            assert "換股" in dec.noise_terms(ev_day) and "換股" in dec.noise_terms(ev_day + pd.Timedelta(days=A.EVENT_MUTE_DAYS - 1))
            assert "換股" not in dec.noise_terms(ev_day + pd.Timedelta(days=A.EVENT_MUTE_DAYS + 1))   # 不再永久封鎖；從事件日期起算 (回補舊事件不會靜音到未來)
            row = dec.latest("關鍵字")[("關鍵字", "換股")]
            assert not S._event_expired(row, ev_day) and S._event_expired(row, ev_day + pd.Timedelta(days=A.EVENT_MUTE_DAYS + 1))
            assert A.event_mute_until({"時間": "2026-12-18 09:50:00", "調整列": "[]"}) == pd.Timestamp("2026-12-18 09:50:00") + pd.Timedelta(days=A.EVENT_MUTE_DAYS)   # 舊紀錄沒有事件日期
            m = C.manual_events(pd.Timestamp("2026-12-21"), pd.Timestamp("2026-12-27"), NAMES)
            assert len(m) == 1 and m.iloc[0]["類型"] == "人工事件" and "換股（台積電、巨大）" in m.iloc[0]["事件"]
            assert C.manual_events(pd.Timestamp("2026-12-28"), pd.Timestamp("2027-01-03"), NAMES).empty
            assert "換股" in C.fmt(m, pd.DataFrame(), pd.Timestamp("2026-12-21"), pd.Timestamp("2026-12-27"), now)
            S.decide({"kind": "關鍵字", "key": "換股", "decision": "事件", "date": "2026-12-23", "term": "東元換股", "stocks": ["2330"]})   # 改日期重按：只留新的
            ev = A.load_events()
            assert [(e["日期"], e["事件"], e["話題"]) for e in ev] == [("2026-12-23", "東元換股", "換股")]
            assert S.undo()["ok"] and A.load_events() == [] and "換股" not in A.Decisions().noise_terms(ev_day)      # 復原：事件列拿掉、該詞回到未決定
            assert S.decide({"kind": "回補", "key": "颱風來襲", "decision": "事件", "date": "2026-10-22"})["ok"]            # 回補清單的決定記在「關鍵字」類
            assert ("關鍵字", "颱風來襲") in A.Decisions().latest("關鍵字") and "颱風來襲" not in A.Decisions().noise_terms(now)   # 兩個月前的事件，現在不靜音
            assert S.batch({"decision": "雜訊", "items": [{"key": "前三季"}, {"key": "每股盈餘"}]})["n"] == 2 and {"前三季", "每股盈餘"} <= A.Decisions().noise_terms(now + pd.Timedelta(days=400))
            assert S.batch({"decision": "事件", "items": [{"key": "庫藏股", "date": "2026-11-23", "stocks": ["2330"]}, {"key": "降評", "date": "2026-11-09", "stocks": []}]})["n"] == 2
            assert {(e["日期"], e["事件"], e["個股"]) for e in A.load_events()} >= {("2026-11-23", "庫藏股", "2330"), ("2026-11-09", "降評", "")}
            assert not S.batch({"decision": "題材", "items": [{"key": "x"}]})["ok"] and not S.batch({"decision": "雜訊", "items": []})["ok"]
            assert all(A.ROUTINE_RE.search(w) for w in ["前三季EPS", "月營收月減", "永續獎", "財務報告"]) and not any(A.ROUTINE_RE.search(w) for w in ["玻纖布", "電力島", "颱風來襲", "太空AI"])
            S.decide({"kind": "關鍵字", "key": "精品獎", "decision": "雜訊"})
            assert "精品獎" in A.Decisions().noise_terms(now + pd.Timedelta(days=400)) and len(A.load_events()) == 3   # 雜訊仍永久、不寫事件檔
        finally:
            S.THEMES_DIR = old


def test_shelved_terms_return_only_when_linked_to_hot_groups_after_cooldown():
    from event_rules import theme_adjust as A, review_server as S
    with _tmp_manual_files():
        old, S.THEMES_DIR = S.THEMES_DIR, Path(tempfile.mkdtemp())
        try:
            assert S.decide({"kind": "關鍵字", "key": "庫藏股", "decision": "事件", "date": "2026-11-23", "stocks": ["2330"]})["ok"] and len(A.load_events()) == 1
            assert S.decide({"kind": "回補", "key": "庫藏股", "decision": "備查"})["ok"] and A.load_events() == []      # 事件改判備查：行事曆上那列拿掉
            assert S.batch({"decision": "備查", "items": [{"key": "降評"}]})["n"] == 1
            dec, now = A.Decisions(), pd.Timestamp.now()
            assert set(dec.shelved_terms()) == {"庫藏股", "降評"} and not {"庫藏股", "降評"} & dec.noise_terms(now + pd.Timedelta(days=400))   # 備查不是雜訊
            out = pd.DataFrame({"話題": ["庫藏股", "降評", "玻纖布"], "近5日在上榜族群的檔數": [3, 3, 0]})
            assert list(K.apply_shelved(out, now + pd.Timedelta(days=3))["話題"]) == ["玻纖布"]                                   # 冷卻期內：再熱也不列
            late = K.apply_shelved(out.assign(近5日在上榜族群的檔數=[3, 1, 0]), now + pd.Timedelta(days=A.EVENT_MUTE_DAYS + 1))
            assert list(late["話題"]) == ["庫藏股", "玻纖布"] and list(late["備查再現"]) == [True, False]                          # 冷卻期後：和上榜族群有關的才回來
            row = dec.latest("關鍵字")[("關鍵字", "庫藏股")]
            assert not S._event_expired(row, now) and S._event_expired(row, now.normalize() + pd.Timedelta(days=A.EVENT_MUTE_DAYS + 1))
        finally:
            S.THEMES_DIR = old


def test_event_link_connects_member_events_and_recalls_recorded_events():
    from event_rules import theme_adjust as A, event_link as L, event_calendar as C
    with _tmp_manual_files():
        members = {"機器人": {"9921", "6590"}, "資安": {"6590"}}
        me = pd.DataFrame([{"日期": pd.Timestamp("2026-12-22"), "類型": "法說會", "個股": "6590", "名稱": "普鴻", "目的": "", "熱度": 3.0, "主旨": "", "發布時間": pd.Timestamp("2026-12-18")},
                           {"日期": pd.Timestamp("2026-12-23"), "類型": "法說會", "個股": "2330", "名稱": "台積電", "目的": "", "熱度": 9.0, "主旨": "", "發布時間": pd.Timestamp("2026-12-18")}])
        A.append_event("2026-12-24", "換股", ["9921"], "某某換股案", "換股")
        man = C.manual_events(pd.Timestamp("2026-12-21"), pd.Timestamp("2027-01-03"), NAMES)
        lk = L.links(me, man, members)
        assert set(zip(lk["族群"], lk["類型"], lk["個股"])) == {("機器人", "法說會", "6590"), ("資安", "法說會", "6590"), ("機器人", "人工事件", "9921")}   # 台積電不在任何族群 → 不連
        txt = L.fmt({"links": lk, "triggers": {"機器人": ["上榜 12/18 第1名"], "軟體": ["上榜 12/15 第2名"]}, "recalls": [], "lo": pd.Timestamp("2026-12-21"), "hi": pd.Timestamp("2027-01-03")})
        assert "**機器人**（上榜 12/18 第1名）" in txt and "12/22 法說會：普鴻" in txt and "12/24 人工事件：換股（巨大）" in txt
        assert "升溫但視窗內沒有連到事件：軟體" in txt and "**資安**" not in txt              # 資安沒升溫、只有 1 件 → 不列
        t0 = pd.Timestamp(A.load_events()[0]["時間"])
        titles = pd.DataFrame({"標題": ["甲乙換股案過關", "丙丁宣布換股", "舊聞：換股", "無關"],
                               "發布時間": [t0 + pd.Timedelta(hours=1), t0 + pd.Timedelta(hours=2), t0 - pd.Timedelta(days=1), t0 + pd.Timedelta(hours=3)]})
        rc = L.recalls(t0 + pd.Timedelta(days=1), titles, NAMES)
        assert len(rc) == 1 and rc[0]["事件"] == "換股" and rc[0]["篇數"] == 2 and rc[0]["個股"] == "巨大"     # 記錄之前的舊聞不算


def test_group_overrides_change_family_only_in_group_layer():
    from event_rules import theme_adjust as A, rules as R
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "族群歸屬調整.csv"
        p.write_text("子題材,族群,備註\n裝潢,家居/家具,\n", encoding="utf-8-sig")
        old = dict(R.THEME_PARENT)
        R.THEME_PARENT.update({"裝潢": "金融/營建", "金融": "金融/營建"})
        try:
            assert A.family_of("裝潢", p) == "家居/家具"            # 調整檔優先
            assert A.family_of("金融", p) == "金融/營建"            # 沒列的維持對照表母題材
            assert A.family_of("全新題材", p) == "全新題材" and A.family_of("裝潢", Path(tmp) / "沒有這個檔.csv") == "金融/營建"
            assert R.THEME_PARENT["裝潢"] == "金融/營建"            # 新聞評分用的對照表不被改動
        finally:
            R.THEME_PARENT.clear(); R.THEME_PARENT.update(old)


def test_english_titles_excluded_from_keyword_detection(monkey=None):
    import pandas as pd
    asof = pd.Timestamp("2026-12-08 20:00")
    nw = _news(asof)
    eng = pd.DataFrame([{"發布時間": asof - pd.Timedelta(hours=i + 1), "來源": f"外媒{i % 4}", "標題": f"TSMC announces billion dollar fab expansion plan {i}",
                         "個股代號": "", "連結": f"http://e/{i}"} for i in range(12)])
    tmp = pd.concat([nw, eng], ignore_index=True)
    old = K.glob.glob, pd.read_parquet
    K.glob.glob = lambda pat: ["x_2026-12.parquet"] if "新聞標籤" in pat else old[0](pat)
    K.pd.read_parquet = lambda f, columns=None: tmp[columns] if columns else tmp
    try:
        got = K.load_news(asof)
    finally:
        K.glob.glob, K.pd.read_parquet = old
    assert not got["標題"].str.contains("announces").any() and got["標題"].str.contains("後量子").any()
    out = K.detect(got, asof, NAMES)
    assert not out["話題"].str.contains("ANNOUNCES|BILLION|TSMC").any()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"{len(fns)} passed")
