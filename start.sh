#!/usr/bin/env bash
# start.sh — 啟動 Marker-PDF Web Converter（GPU 模式）
# 對應 SDD 第 8 節啟動方式
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PYTHON_BIN=""

# ── 優先使用專案內的 venv ─────────────────────────────────────
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python"
  export PATH="$SCRIPT_DIR/.venv/bin:$PATH"
elif [ -f "$HOME/miniconda/etc/profile.d/conda.sh" ]; then
  export PATH="$HOME/miniconda/bin:$PATH"
  # shellcheck disable=SC1090
  source "$HOME/miniconda/etc/profile.d/conda.sh"
  conda activate marker_env
  PYTHON_BIN="$(command -v python)"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
fi

if [ -z "$PYTHON_BIN" ]; then
  echo "Error: 找不到可用的 Python 執行環境" >&2
  exit 1
fi

if ! "$PYTHON_BIN" -c "import flask" >/dev/null 2>&1; then
  echo "Error: 缺少 Flask 依賴，無法啟動。請先安裝專案依賴後再執行。" >&2
  exit 1
fi

PORT="5000"
if command -v ss >/dev/null 2>&1; then
  PORT_PID="$(ss -ltnp "( sport = :${PORT} )" 2>/dev/null | sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p' | head -n1)"
  if [ -n "$PORT_PID" ]; then
    PORT_CMDLINE="$(ps -p "$PORT_PID" -o args= 2>/dev/null || true)"
    if printf '%s' "$PORT_CMDLINE" | grep -q "app.py"; then
      echo "Marker-PDF Web Converter already running on http://127.0.0.1:${PORT}/ (pid ${PORT_PID})"
      exit 0
    fi
    echo "Error: 連接埠 ${PORT} 已被其他程序佔用 (pid ${PORT_PID})" >&2
    echo "請先停止該程序，或修改 settings.json 的 server.port。" >&2
    exit 1
  fi
fi

# ── GPU 設定 ────────────────────────────────────────────────
export TORCH_DEVICE="${TORCH_DEVICE:-cuda}"
echo "TORCH_DEVICE=$TORCH_DEVICE"

if command -v nvidia-smi >/dev/null 2>&1; then
  nvidia-smi --query-gpu=name,index,memory.total --format=csv,noheader
fi

# ── 啟動伺服器（優先使用 Gunicorn，fallback 至 Flask 開發伺服器）────
GUNICORN_BIN="$(dirname "$PYTHON_BIN")/gunicorn"

if [ -x "$GUNICORN_BIN" ] && [ -f "$SCRIPT_DIR/gunicorn.conf.py" ]; then
  echo "啟動 Gunicorn 生產伺服器..."
  exec "$GUNICORN_BIN" \
    --config "$SCRIPT_DIR/gunicorn.conf.py" \
    app:app
else
  echo "⚠️  找不到 Gunicorn，使用 Flask 開發伺服器（僅適合測試）"
  exec "$PYTHON_BIN" app.py
fi
