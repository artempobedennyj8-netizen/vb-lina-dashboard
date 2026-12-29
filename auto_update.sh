#!/bin/zsh
set -euo pipefail

export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
DIR="/Users/artempobedennyj/Documents/Antigravity/мастерская/agency-dashboard"
LOG="$DIR/raw/auto_update.log"

mkdir -p "$DIR/raw"
{
  echo "=========================================="
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Старт автообновления дашборда (ВК)"
  /opt/homebrew/bin/python3 "$DIR/sync_and_build.py" --sync-all
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Готово!"
} >> "$LOG" 2>&1
