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
