#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
開盤跳空檢討 (永豐 Shioaji 快照)
================================================================
09:05 抓全市場快照 → 算每檔開盤跳空 (開盤價 / 參考價 − 1；參考價 = 現價 − 漲跌，非昨日收盤價) → 扣掉大盤與類股後找異常 → 對照前一日
13:30 起到今早的新聞/重訊評分，分三類：
  命中          有新聞且系統事件分 ≥ 7
  有新聞系統低分 有新聞但事件分 < 7      ← 規則要檢討
  無新聞大漲跌   找不到相關新聞/重訊     ← 另存一檔，獨立研究 (籌碼/法人/其他因素)
異常門檻：相對跳空 = 個股跳空 − 類股跳空中位數；|相對跳空| ≥ max(GAP_MIN, GAP_SIGMA × 類股跳空標準差)
輸出：D:/mops/news/open_snapshots/開盤快照_YYYY-MM-DD.parquet (全市場原始快照)
      D:/mops/news/review/跳空檢討_YYYY-MM-DD.csv、無新聞大漲跌_YYYY-MM-DD.csv
      Discord 一則當日摘要 (經 guarded_send)
執行：daily_script/.venv-intraday/bin/python news/open_gap_review.py   (shioaji 只裝在那個 venv)
金鑰：SJ_API_KEY / SJ_SEC_KEY，讀 daily_script/src/notifiers/disposal_intraday/.env (其次 daily_script/.env)
"""
import glob
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
DC_ROOT = HERE.parent
sys.path.insert(0, str(DC_ROOT))
SNAP_DIR = Path("/mnt/d/mops/news/open_snapshots")
REVIEW_DIR = Path("/mnt/d/mops/news/review")
SCORED = "/mnt/d/mops/news/scored/新鮮度_*.parquet"
INDUSTRY = "/mnt/d/mops/MopsIndustry/*/MopsIndustry_*.parquet"
STOCK_INFO = "/mnt/d/finmind_data/TaiwanStockInfo/TaiwanStockInfo.parquet"
# 永豐金鑰與 shioaji 都在 daily_script (盤中處置模組)；不再讀已淘汰的 daily_notify.old
ENV_FILES = [Path("/home/tearicee/daily_script/src/notifiers/disposal_intraday/.env"),
             Path("/home/tearicee/daily_script/.env")]
GAP_MIN, GAP_SIGMA, SCORE_HIT = 3.0, 2.0, 7.0
PEER_PREV, PEER_GAP, PEER_GROUP_MAX = 9.0, 4.0, 40   # 同族群動態：昨日漲 ≥9% (漲停) 或今早跳空 ≥4% 的同子題材成員；子題材超過 40 檔太泛不看
PRICE = "/mnt/d/finmind_data/TaiwanStockPrice/*/TaiwanStockPrice_{day}.parquet"


def load_keys() -> tuple:
    env = {}
    for f in ENV_FILES:
        if f.exists():
            for line in f.read_text().splitlines():
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    env.setdefault(k.strip(), v.strip().strip('"'))
    key, sec = env.get("SJ_API_KEY") or env.get("SHIOAJI_API_KEY"), env.get("SJ_SEC_KEY") or env.get("SHIOAJI_SECRET_KEY")
    if not (key and sec):
        raise SystemExit("找不到 SJ_API_KEY / SJ_SEC_KEY")
    return key, sec


def take_snapshot(day: str, name: str = "開盤快照") -> pd.DataFrame:
    import shioaji as sj
    key, sec = load_keys()
    api = sj.Shioaji(simulation=True)
    api.login(api_key=key, secret_key=sec)
    try:
        uni = [c for c in api.contracts.list(sj.SecurityType.Stock)
               if re.fullmatch(r"[1-9]\d{3}", c.code) and str(c.exchange).split(".")[-1] in ("TSE", "OTC")]
        rows = []
        for i in range(0, len(uni), 500):
            for s in api.snapshots(uni[i:i + 500]):
                d = dict(s.__dict__)
                d["ts"] = pd.Timestamp(d["ts"], unit="ns")   # Shioaji 的 ts 已是台灣時間
                for k in ("exchange", "tick_type", "change_type"):   # enum → 字串
                    d[k] = str(d[k]).split(".")[-1]
                for k, v in list(d.items()):
                    if not isinstance(v, (int, float, str, pd.Timestamp)) and v is not None:
                        d[k] = str(v)
                rows.append(d)
    finally:
        api.logout()
    df = pd.DataFrame(rows)
    # 參考價 = 現價 − 漲跌 (交易所口徑；除權息、減資、面額變更當天已是調整後的參考價，不是昨日收盤價)
    df["reference"] = (df["close"] - df["change_price"]).round(2)
    df["snapshot_day"] = day
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    df.to_parquet(SNAP_DIR / f"{name}_{day}.parquet", compression="zstd", index=False)
    return df


def peer_moves(df: pd.DataFrame, prev_trade: pd.Timestamp):
    """code → 「子題材：成員 昨+9.9% / 今+4.5%」。無新聞的大漲跌常是同族群龍頭漲停後的外溢 (律勝跟台郡/台虹，2026-10-19)，
    用使用者對照表的子題材找同族群成員，昨日漲停或今早也跳空的列出來。"""
    from event_rules import rules as R
    prev = {}
    px = glob.glob(PRICE.format(day=prev_trade.strftime("%Y-%m-%d")))
    if px:
        p = pd.read_parquet(px[0], columns=["stock_id", "close", "spread"])
        prev = dict(zip(p["stock_id"], (p["spread"] / (p["close"] - p["spread"]) * 100).round(1)))
    gap, names = dict(zip(df["code"], df["跳空%"])), dict(zip(df["code"], df["名稱"]))
    subs = {k: v for k, v in R.THEME_STOCKS.items() if R.THEME_PARENT.get(k, k) != k and len(v) <= PEER_GROUP_MAX}
    groups = {}                                      # 名稱互為前綴的子題材視為同一條鏈 (PCB-軟板 ↔ PCB-軟板材料FCCL)；併完超過上限就只用自己
    for k, v in subs.items():
        kin = [k2 for k2 in subs if k2 != k and (k2.startswith(k) or k.startswith(k2))]
        union = list(dict.fromkeys(v + [m for k2 in kin for m in subs[k2]]))
        groups[k] = union if len(union) <= PEER_GROUP_MAX else v

    def moves(code: str) -> str:
        seen, out = set(), []                        # 每檔同族群成員只列一次 (FOPLP 有 70 個子題材，不能每個都重複列)
        for k, members in groups.items():
            if code not in members:
                continue
            hits = []
            for m in members:
                a, b = prev.get(m), gap.get(m)
                if m == code or m in seen or not ((a is not None and a >= PEER_PREV) or (b is not None and b >= PEER_GAP)):
                    continue
                seen.add(m)
                hits.append(names.get(m, m) + (f" 昨{a:+.1f}%" if a is not None and a >= PEER_PREV else "")
                            + (f" 今{b:+.1f}%" if b is not None and b >= PEER_GAP else ""))
            if hits:
                out.append(f"{k}：{'、'.join(hits[:5])}")
            if len(out) >= 3:
                break
        return "；".join(out)
    return moves


def analyze(df: pd.DataFrame, day: str) -> tuple:
    df = df[(df["open"] > 0) & (df["reference"] > 0)].copy()
    df = df[df["ts"].astype(str).str[:10] == day]      # 今天還沒成交的個股 (停牌、尚未開出) 快照是舊的，不算
    df["跳空%"] = ((df["open"] / df["reference"] - 1) * 100).round(2)
    f = sorted(glob.glob(INDUSTRY))
    ind = pd.read_parquet(f[-1]) if f else pd.DataFrame(columns=["stock_id", "category"])
    info = pd.read_parquet(STOCK_INFO).sort_values("date").drop_duplicates("stock_id", keep="last")
    df["產業"] = df["code"].map(dict(zip(ind["stock_id"].astype(str), ind["category"]))).fillna("")
    df["名稱"] = df["code"].map(dict(zip(info["stock_id"], info["stock_name"]))).fillna("")
    market_gap = df["跳空%"].median()
    g = df.groupby("產業")["跳空%"]
    df["類股跳空%"] = g.transform("median").round(2)
    df["類股標準差"] = g.transform("std").fillna(df["跳空%"].std()).round(2)
    df["相對跳空%"] = (df["跳空%"] - df["類股跳空%"]).round(2)
    thr = (GAP_SIGMA * df["類股標準差"]).clip(lower=GAP_MIN)
    flagged = df[df["相對跳空%"].abs() >= thr].copy()

    # 前一日 13:30 → 今早 的事件
    sc = pd.concat(pd.read_parquet(x) for x in sorted(glob.glob(SCORED))[-2:])
    prev_close = None
    today = pd.Timestamp(day)
    # 前一交易日看價格檔 (不能用有事件的日子：週末也有重訊，會把視窗起點算成週日而漏掉週五晚上的新聞)
    px_days = sorted(x[-18:-8] for x in glob.glob(PRICE.format(day="*")))
    prev_trade = pd.Timestamp(max((d for d in px_days if d < day), default=(today - pd.Timedelta(days=1)).strftime("%Y-%m-%d")))
    win = sc[(sc["time"] >= prev_trade + pd.Timedelta(hours=13, minutes=30)) & (sc["time"] < today + pd.Timedelta(hours=9))]
    moves = peer_moves(df, prev_trade)
    rows, nonews = [], []
    for r in flagged.reindex(flagged["相對跳空%"].abs().sort_values(ascending=False).index).to_dict("records"):
        ev = win[win["stocks"].astype(str).str.contains(rf"(?:^|,){r['code']}(?:,|$)")]
        base = {"日期": day, "代號": r["code"], "名稱": r["名稱"], "產業": r["產業"], "跳空%": r["跳空%"],
                "類股跳空%": r["類股跳空%"], "相對跳空%": r["相對跳空%"], "類股標準差": r["類股標準差"],
                "大盤跳空%": round(market_gap, 2), "開盤價": r["open"], "參考價": r["reference"], "量比": r["volume_ratio"],
                "同族群動態": moves(r["code"])}
        if ev.empty:
            nonews.append(base)
            continue
        top = ev.sort_values("event_score", ascending=False).iloc[0]
        rows.append({**base, "類別": "命中" if top["event_score"] >= SCORE_HIT else "有新聞系統低分",
                     "最高事件分": top["event_score"], "新聞數": len(ev), "標題": top["title"], "方向": top["direction"],
                     "評分理由": top["reasons"], "連結或MOPS鍵": top["id"], "我的評價": ""})
    return pd.DataFrame(rows), pd.DataFrame(nonews), round(market_gap, 2)


def fill_close() -> int:
    """收盤後把當日收盤漲跌幅回填到跳空檢討兩個 CSV (看跳空是延續還是回落)。"""
    files = sorted(glob.glob("/mnt/d/finmind_data/TaiwanStockPrice/*/TaiwanStockPrice_*.parquet"))
    for kind in ("跳空檢討", "無新聞大漲跌"):
        for path in sorted(REVIEW_DIR.glob(f"{kind}_*.csv"))[-3:]:
            day = path.stem[-10:]
            px = [f for f in files if f.endswith(f"{day}.parquet")]
            df = pd.read_csv(path, dtype=str, keep_default_na=False)
            if not px or df.empty or "收盤漲跌%" in df:
                continue
            p = pd.read_parquet(px[0], columns=["stock_id", "close", "spread"])
            pct = (p["spread"] / (p["close"] - p["spread"]) * 100).round(2)
            m = dict(zip(p["stock_id"], pct))
            df.insert(df.columns.get_loc("相對跳空%") + 1, "收盤漲跌%", df["代號"].map(m))
            df.to_csv(path, index=False, encoding="utf-8-sig")
            print(f"{path.name} 已回填收盤漲跌")
    return 0


def close_snapshot() -> int:
    """收盤後 (約 14:00) 再抓一次快照，把當日收盤漲跌幅填進今天的兩個 CSV。
    使用者 2026-12-18：跳空檢討改成盤後看；FinMind 日線要傍晚才有，所以盤後這一輪用永豐快照的收盤價。"""
    day = datetime.now().strftime("%Y-%m-%d")
    paths = [p for p in (REVIEW_DIR / f"跳空檢討_{day}.csv", REVIEW_DIR / f"無新聞大漲跌_{day}.csv") if p.exists()]
    if not paths:
        print(f"{day} 沒有跳空檢討檔 (非交易日或 09:15 那輪沒跑)，略過")
        return 0
    df = take_snapshot(day, "收盤快照")
    df = df[(df["reference"] > 0) & (df["ts"].astype(str).str[:10] == day)]
    m = dict(zip(df["code"].astype(str), ((df["close"] / df["reference"] - 1) * 100).round(2)))
    for path in paths:
        d = pd.read_csv(path, dtype=str, keep_default_na=False)
        if d.empty:
            continue
        v = d["代號"].map(m)
        if "收盤漲跌%" in d:
            d["收盤漲跌%"] = v
        else:
            d.insert(d.columns.get_loc("相對跳空%") + 1, "收盤漲跌%", v)
        d.to_csv(path, index=False, encoding="utf-8-sig")
        print(f"{path.name} 已用收盤快照回填收盤漲跌 ({int(v.notna().sum())}/{len(d)} 檔)")
    return 0


def main() -> int:
    if "--fill-close" in sys.argv:
        return fill_close()
    if "--close-snapshot" in sys.argv:
        return close_snapshot()
    day = datetime.now().strftime("%Y-%m-%d")
    path = SNAP_DIR / f"開盤快照_{day}.parquet"
    df = pd.read_parquet(path) if path.exists() and "--reuse" in sys.argv else take_snapshot(day)
    if (df["ts"].astype(str).str[:10] == day).sum() < 100:
        print(f"{day} 快照不是今天的 (最新 {df['ts'].max()})：非交易日或尚未開盤，略過")
        return 0
    rev, nonews, mkt = analyze(df, day)
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    rev.to_csv(REVIEW_DIR / f"跳空檢討_{day}.csv", index=False, encoding="utf-8-sig")
    nonews.to_csv(REVIEW_DIR / f"無新聞大漲跌_{day}.csv", index=False, encoding="utf-8-sig")
    n_hit = int((rev.get("類別") == "命中").sum()) if len(rev) else 0
    n_low = len(rev) - n_hit
    lines = [f"**{day} 開盤跳空檢討**（大盤跳空 {mkt:+.2f}%；異常 {len(rev) + len(nonews)} 檔：命中 {n_hit}、有新聞系統低分 {n_low}、無新聞 {len(nonews)}）"]
    for r in rev.head(8).to_dict("records"):
        lines.append(f"{r['類別']}｜{r['代號']} {r['名稱']} {r['相對跳空%']:+.1f}%｜<{r['最高事件分']}> {str(r['標題'])[:40]}")
    for r in nonews.head(5).to_dict("records"):
        lines.append(f"無新聞｜{r['代號']} {r['名稱']} {r['相對跳空%']:+.1f}%（{r['產業']}）"
                     + (f"｜同族群 {str(r['同族群動態'])[:60]}" if r.get("同族群動態") else ""))
    msg = "\n".join(lines)
    print(msg)
    if "--no-push" not in sys.argv:   # 這支跑在只有 shioaji 的 venv，推播交給 data_collector 的 venv
        import subprocess
        tmp = REVIEW_DIR / f".gap_msg_{day}.txt"
        tmp.write_text(msg, encoding="utf-8")
        subprocess.run([str(DC_ROOT / ".venv/bin/python"), str(DC_ROOT / "event_rules/push_discord.py"),
                        "--mode", "text", "--key", f"gap-{day}", "--text-file", str(tmp)], check=False)
        tmp.unlink(missing_ok=True)
    try:
        from common import heartbeat
        heartbeat.write("open_gap_review", heartbeat.STATUS_OK, 0, f"異常 {len(rev) + len(nonews)}",
                        stats={"hit": n_hit, "low": n_low, "nonews": len(nonews)})
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
