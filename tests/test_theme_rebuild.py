# -*- coding: utf-8 -*-
"""族群日誌重建的回歸測試 (合成股價，不讀 D 槽行情)。跑法：.venv/bin/python tests/test_theme_rebuild.py"""
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from event_rules import theme_rebuild as T  # noqa: E402

DAYS = list(pd.bdate_range("2026-01-01", periods=40))
CODES = [str(1000 + i) for i in range(200)]


def panel():
    rng = np.random.default_rng(0)
    pct = pd.DataFrame(rng.normal(0, 1.0, (len(DAYS), len(CODES))), index=DAYS, columns=CODES)
    amt = pd.DataFrame(1e8, index=DAYS, columns=CODES)
    return pct, amt


def test_limit_type_group_is_ranked_first_and_members_listed():
    pct, amt = panel()
    baskets = {"甲族群": CODES[:6], "乙族群": CODES[6:30], "丙族群": CODES[30:40]}
    d = DAYS[30]
    pct.loc[d, CODES[:4]] = 9.9                      # 甲：6 檔裡 4 檔漲停 (鎖死、金額沒放大也算)
    pct.loc[d, CODES[6:8]] = 9.9                     # 乙：24 檔裡只有 2 檔 → 大族群要 ≥3 檔，不上榜
    daily, members, flags, *_ = T.rebuild(pct, amt, baskets, str(DAYS[25].date()))
    top = daily[daily["日期"] == d]
    assert top.iloc[0]["母題材"] == "甲族群" and top.iloc[0]["型態"] == "漲停型" and top.iloc[0]["漲停數"] == 4
    assert "乙族群" not in set(top["母題材"])
    assert set(members[(members["日期"] == d) & (members["母題材"] == "甲族群")]["代號"]) == set(CODES[:4])
    assert flags.set_index("日期").at[d, "強勢族群"] == 1


def test_soft_strong_needs_amount_and_volume_type_group():
    pct, amt = panel()
    baskets = {"甲族群": CODES[:10], "乙族群": CODES[10:20]}
    d = DAYS[30]
    pct.loc[d, CODES[:3]] = 7.5                      # 漲 7.5% 但金額沒放大 → 不算強勢股
    daily, *_ = T.rebuild(pct, amt, baskets, str(DAYS[25].date()))
    assert "甲族群" not in set(daily[daily["日期"] == d]["母題材"])
    amt.loc[d, CODES[:3]] = 3e8                      # 金額 3 倍 → 算
    daily, *_ = T.rebuild(pct, amt, baskets, str(DAYS[25].date()))
    assert "甲族群" in set(daily[daily["日期"] == d]["母題材"])
    pct.loc[d, CODES[10:20]] = 5.5                   # 乙：全體漲 5.5%、金額占比放大，沒有人漲停 → 量增型
    amt.loc[d, CODES[10:20]] = 4e8
    daily, *_ = T.rebuild(pct, amt, baskets, str(DAYS[25].date()))
    row = daily[(daily["日期"] == d) & (daily["母題材"] == "乙族群")]
    assert len(row) == 1 and row.iloc[0]["型態"] == "量增型"


def test_weak_day_flag():
    pct, amt = panel()
    d = DAYS[30]
    pct.loc[d] = -2.0
    _, _, flags, *_ = T.rebuild(pct, amt, {"甲族群": CODES[:6]}, str(DAYS[25].date()))
    assert flags.set_index("日期").at[d, "強勢族群"] == -1


def test_reaction_days():
    days = [pd.Timestamp("2026-12-15"), pd.Timestamp("2026-12-16"), pd.Timestamp("2026-12-17")]
    t = pd.Series(pd.to_datetime(["2026-12-16 09:00", "2026-12-16 13:30", "2026-12-16 22:00", "2026-12-13 10:00", "2026-12-17 14:00"]))
    out = T.reaction_days(t, days)
    assert out[0] == days[1] and out[1] == days[2] and out[2] == days[2] and out[3] == days[0] and pd.isna(out[4])


def test_load_manual_alias_shift_and_bad_rows():
    days = [pd.Timestamp("2025-03-07"), pd.Timestamp("2025-03-10"), pd.Timestamp("2025-03-11")]
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp)
        hdr = "日期,主觀多空,主流,二線主流,,,強勢族群,鎖漲停,除權息殖利率,利多上漲,利空上漲,指數調整多方,機構評等(多),漲停板空弱勢,利多下跌,利空下跌,黑K,指數調整空方,機構評等(空),策略多空\n"
        (p / "大盤多空_族群.csv").write_text(hdr + "2025-03-10,多,光通訊+軍工,被動元件,,,1,-1,,,,,,,,,,,,\n2025-03-11,空,None,,,,-1,0,,,,,,,,,,,,\n", encoding="utf-8-sig")
        (p / "族群類股觀察.csv").write_text("日期,族群,股票,備註,這邊資料要往前shift1交易日\n2025-03-10,機殼,2059,,\n"
                                         ",,,,,,,,,,2025-03-11,軍工,8222,歐洲提高關稅,3112\n", encoding="utf-8-sig")
        log, mem, bad = T.load_manual(p, days, {"2059", "8222"})
    r = log.iloc[0]
    assert list(r["題材"]) == ["矽光子", "軍工", "被動"] and list(r["層級"]) == ["主流", "主流", "二線"] and r["強勢族群"] == 1 and r["鎖漲停"] == -1
    assert list(log.iloc[1]["題材"]) == [] and log.iloc[1]["強勢族群"] == -1
    m = mem.set_index("代號")
    assert m.at["2059", "日期"] == days[0] and m.at["2059", "族群"] == "AI伺服器-機殼"      # 往前 1 個交易日、套別名
    assert m.at["8222", "日期"] == days[1]
    assert set(bad["值"]) == {"歐洲提高關稅", "3112"}


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"{len(fns)} passed")
