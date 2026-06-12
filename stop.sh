#!/usr/bin/env bash
# stop.sh — 優雅停止 Pdfmark 伺服器
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PID_FILE="$SCRIPT_DIR/pdfmark.pid"

# ── 方式 1：透過 PID 檔（Gunicorn 正常啟動情況）────────────────────────
if [ -f "$PID_FILE" ]; then
  PID="$(cat "$PID_FILE")"
  if kill -0 "$PID" 2>/dev/null; then
    echo "正在停止 Pdfmark (pid $PID)..."
    kill -TERM "$PID"
    # 等待最多 15 秒讓當前轉換任務完成
    for i in $(seq 1 15); do
      sleep 1
      if ! kill -0 "$PID" 2>/dev/null; then
        echo "Pdfmark 已停止。"
        rm -f "$PID_FILE"
        exit 0
      fi
    done
    echo "15 秒後仍未停止，強制終止..."
    kill -KILL "$PID" 2>/dev/null || true
    rm -f "$PID_FILE"
    echo "已強制停止。"
    exit 0
  else
    echo "PID 檔存在但 process 已不存在，清除殘留 PID 檔。"
    rm -f "$PID_FILE"
  fi
fi

# ── 方式 2：查找 gunicorn master process（PID 檔遺失時備用）──────────
GUNICORN_PID="$(pgrep -f "gunicorn.*app:app" 2>/dev/null | head -n1 || true)"
if [ -n "$GUNICORN_PID" ]; then
  echo "正在停止 Gunicorn (pid $GUNICORN_PID)..."
  kill -TERM "$GUNICORN_PID"
  sleep 3
  if kill -0 "$GUNICORN_PID" 2>/dev/null; then
    kill -KILL "$GUNICORN_PID" 2>/dev/null || true
  fi
  echo "已停止。"
  exit 0
fi

# ── 方式 3：查找 Flask 開發伺服器 fallback ────────────────────────────
FLASK_PID="$(pgrep -f "python.*app.py" 2>/dev/null | head -n1 || true)"
if [ -n "$FLASK_PID" ]; then
  echo "正在停止 Flask 開發伺服器 (pid $FLASK_PID)..."
  kill -TERM "$FLASK_PID"
  sleep 2
  echo "已停止。"
  exit 0
fi

echo "找不到執行中的 Pdfmark 伺服器。"
exit 1
