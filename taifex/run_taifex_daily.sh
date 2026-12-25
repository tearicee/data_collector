#!/bin/bash
# ============================================================
# 期交所每日資料 - cron 啟動腳本
# 1. 從期交所 OpenAPI 下載最新一個交易日的期貨 + 選擇權每筆成交 (download_taifex_daily.py)
#    OpenAPI 更新時間不固定 (約 06:30 後)，還沒更新時腳本會自己每 10 分鐘重抓，最晚等到約 10:00
# 2. 同步到 Google Drive 的 Taifex 資料夾
#
# 經 run_with_alert：抓不到 (被擋、格式改了、等到逾時還是舊資料) 就發 Discord 告警並寫心跳 taifex_daily。
# OpenAPI 只留最新一個交易日，漏掉就補不回來，所以一定要告警。
#
# 註：Python 腳本內建 FileHandler 會自行寫入 taifex_download.log，
#     這裡把 wrapper 轉出的輸出丟掉，避免日誌重複。
# ============================================================

SCRIPT_DIR=/home/tearicee/data_collector/taifex
VENV_PY=/home/tearicee/data_collector/.venv/bin/python   # 共用 data_collector/.venv

/home/tearicee/data_collector/common/run_with_alert.sh taifex_daily -- \
    "$VENV_PY" "$SCRIPT_DIR/download_taifex_daily.py" > /dev/null 2>&1
rc=$?

"$SCRIPT_DIR/backup_taifex_to_gdrive.sh"

exit "$rc"
