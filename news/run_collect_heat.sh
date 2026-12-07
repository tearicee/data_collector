#!/bin/bash
# 熱度快照收集（每 30 分鐘）：經 run_with_alert.sh 執行，失敗同一天只告警一次。
# 2026-12-06 02:40 本月熱度 parquet 寫壞，之後每輪都讀不過，36 小時沒人知道——因為原本 cron 直接跑 python、沒有告警。
DC_ROOT=/home/tearicee/data_collector
LOG_DIR=/mnt/d/mops/news/logs
mkdir -p "$LOG_DIR"
cd "$DC_ROOT" || exit 1
"$DC_ROOT/common/run_with_alert.sh" --once-per-day heat_collect -- \
    "$DC_ROOT/.venv/bin/python" news/collect_heat.py >> "$LOG_DIR/heat.log" 2>&1
