#!/bin/bash
# ============================================================
# 全上市櫃「董監事持股明細」每月抓取器 - cron 啟動腳本
# 每月 20 號下載上市(TWSE)+上櫃(TPEx) t187ap11 董監持股明細，
# 存 D 槽 CSV (utf-8-sig)，再備份到 Google Drive。
#
# 透過 common/run_with_alert.sh 包裝：
#   - 失敗自動 Discord 告警 + 寫入執行層心跳 (cadence=monthly，健檢不會每天判逾期)
#
# cron（每月 20 號 20:00）：
#   0 20 20 * * /home/tearicee/data_collector/insider_holding/run_insider_holding.sh
# ============================================================

DC_ROOT=/home/tearicee/data_collector
PROJECT_DIR="$DC_ROOT/insider_holding"
VENV_PYTHON="$DC_ROOT/.venv/bin/python"
LOG_DIR=/mnt/d/mops/insider_holding/logs
LOG_FILE="$LOG_DIR/cron.log"

mkdir -p "$LOG_DIR"
cd "$PROJECT_DIR" || exit 1

{
    echo "==================== $(date '+%Y-%m-%d %H:%M:%S') 啟動 ===================="

    # 1) 下載 + 存 D 槽（run_with_alert 失敗時發 Discord 告警）
    "$DC_ROOT/common/run_with_alert.sh" --cadence monthly insider_holding -- \
        "$VENV_PYTHON" "$PROJECT_DIR/download_insider_holding.py"
    rc=$?

    # 2) 下載成功才備份到 Google Drive
    if [ "$rc" -eq 0 ]; then
        "$PROJECT_DIR/backup_to_gdrive.sh"
    else
        echo "$(date '+%Y-%m-%d %H:%M:%S') [WARN] 下載失敗 (rc=$rc)，略過 gdrive 備份"
    fi

    echo "==================== $(date '+%Y-%m-%d %H:%M:%S') 結束 (rc=$rc) ===================="
} >> "$LOG_FILE" 2>&1
