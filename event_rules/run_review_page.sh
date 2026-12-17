#!/bin/bash
# ============================================================
# 族群人工檢視頁面 (http://localhost:8765) 的啟動與定時開啟
#   --keepalive   服務沒在跑就啟動 (cron 每 15 分鐘；Windows 重開機或 WSL 重啟後自動恢復)
#   --open        確保服務在跑 → 在 Windows 開瀏覽器 → Discord 發一則進度提醒
#                 cron 14:05 週一~五：DAILY_UNTIL (含) 之前每天開；之後只有週一開
#                 (使用者 2026-12-18：成員歸屬與候選成員先集中整理約一週，之後每週看一次新增的)
#   --open-now    不看日期，直接開 (手動用)
# 每次點選都即時存檔，頁面關掉不影響；服務只綁本機。
# ============================================================
DC_ROOT=/home/tearicee/data_collector
PY="$DC_ROOT/.venv/bin/python"
PORT=8765
URL="http://localhost:$PORT"
LOG=/mnt/d/mops/news/logs/review_server.log
DAILY_UNTIL=2026-12-26
mkdir -p /mnt/d/mops/news/logs

alive() { (exec 3<>/dev/tcp/127.0.0.1/$PORT) 2>/dev/null; }
ensure() {
    alive && return 0
    cd "$DC_ROOT" || return 1
    setsid nohup "$PY" -m event_rules.review_server --port $PORT >> "$LOG" 2>&1 < /dev/null &
    for _ in 1 2 3 4 5 6 7 8 9 10; do sleep 1; alive && return 0; done
    echo "$(date '+%F %T') 檢視頁面服務啟動失敗" >> "$LOG"; return 1
}

case "${1:---keepalive}" in
    --keepalive) ensure ;;
    --open|--open-now)
        if [ "$1" = "--open" ] && [ "$(date +%F)" \> "$DAILY_UNTIL" ] && [ "$(date +%u)" != "1" ]; then exit 0; fi
        ensure || exit 1
        (cd /mnt/c && /mnt/c/Windows/System32/cmd.exe /c start "" "$URL") >/dev/null 2>&1
        MSG=$(cd "$DC_ROOT" && "$PY" - "$URL" <<'PYEOF' 2>/dev/null
import json, sys, urllib.request
p = json.load(urllib.request.urlopen(sys.argv[1] + "/api/state", timeout=60))["progress"]
d, t = sum(v["done"] for v in p.values()), sum(v["total"] for v in p.values())
print(f"**族群人工檢視** {sys.argv[1]}　整體 {d}/{t}（{round(d / t * 100) if t else 100}%）｜" + "、".join(f"{v['label']} {v['done']}/{v['total']}" for v in p.values()))
PYEOF
)
        if [ -n "$MSG" ]; then
            TMP=$(mktemp); echo "$MSG" > "$TMP"
            "$PY" "$DC_ROOT/event_rules/push_discord.py" --mode text --key "review-open-$(date +%F)" --text-file "$TMP" >> "$LOG" 2>&1
            rm -f "$TMP"
        fi ;;
    *) echo "用法: $0 [--keepalive|--open|--open-now]"; exit 2 ;;
esac
