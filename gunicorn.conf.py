"""
gunicorn.conf.py — Pdfmark 生產伺服器設定

架構說明：
  workers=1   MarkerConverter 使用 in-memory queue，多 process 會造成狀態不一致
  threads=16  同一 process 內並發 API 請求（SSE + 狀態查詢 + 上傳可同時進行）
  timeout=120 每次寫出間隔的最長等待秒數；SSE 每 0.5s 送資料，不會觸發
"""

import json
import os

# 讀取 settings.json 取得 host / port（fallback 至安全預設值）
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_SETTINGS = os.path.join(_BASE_DIR, "settings.json")
try:
    with open(_SETTINGS, encoding="utf-8") as _f:
        _cfg = json.load(_f).get("server", {})
    _host = _cfg.get("host", "0.0.0.0")
    _port = int(_cfg.get("port", 5000))
except Exception:
    _host = "0.0.0.0"
    _port = 5000

# ── 綁定位址 ───────────────────────────────────────────────────────────
bind = f"{_host}:{_port}"

# ── Worker 設定 ────────────────────────────────────────────────────────
workers = 1          # in-memory queue：必須唯一 process
threads = 16         # 提高並發上限：SSE 每條串流占用 1 thread，多用戶時需更多餘裕
worker_class = "sync"
timeout = 120        # worker 靜默逾時（SSE 每 0.5s 送資料，不會觸發）
keepalive = 65       # > 60s: 防止路由器/NAT 因 TCP idle 60s 中斷長連線

# ── 進程管理 ───────────────────────────────────────────────────────────
pidfile = os.path.join(_BASE_DIR, "pdfmark.pid")
preload_app = False  # worker 獨立 import，確保 MarkerConverter thread 正常啟動

# ── 日誌 ───────────────────────────────────────────────────────────────
loglevel = "info"
accesslog = "-"   # stdout（方便 journalctl / systemd 收集）
errorlog = "-"    # stderr
access_log_format = '%(h)s "%(r)s" %(s)s %(b)s %(D)sµs'
