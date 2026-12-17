#!/bin/bash
# ============================================================
# 跳空檢討盤後版 (cron 14:00 週一~五)：使用者 2026-12-18「跳空檢討改為盤後發送，約 14:00 比較能專注處理」
#   1. 永豐收盤快照 → 回填今天 跳空檢討 / 無新聞大漲跌 的收盤漲跌%   (shioaji 只在 daily_script/.venv-intraday)
#   2. 依族群彙總 → review/跳空族群彙總_日期.csv，並送一則 Discord 摘要 (data_collector venv)
# 09:15 的 run_gap_review.sh 只負責抓開盤快照與產生檢討檔，不再推播。
# ============================================================
DC_ROOT=/home/tearicee/data_collector
PY_SJ=/home/tearicee/daily_script/.venv-intraday/bin/python
PY="$DC_ROOT/.venv/bin/python"
mkdir -p /mnt/d/mops/news/logs
cd "$DC_ROOT" && "$DC_ROOT/common/run_with_alert.sh" gap_review_post -- bash -c "
    '$PY_SJ' news/open_gap_review.py --close-snapshot || echo '收盤快照失敗，彙總仍照常送出 (沒有收盤欄)'
    '$PY' news/gap_by_theme.py --push
" >> /mnt/d/mops/news/logs/gap_review.log 2>&1
