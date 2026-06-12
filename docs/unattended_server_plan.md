# Pdfmark 無人轉換伺服器改善計畫 v2.0

> v1 建立：2026-04-22　　v2 更新：2026-04-22  
> 硬體：RTX 5090 24GB VRAM  
> 狀態：**v1 已全部實施完成 ✅，v2 待確認後實施**

---

## 1. 問題陳述

| 症狀 | 直接原因 |
|------|----------|
| `-2020_1.pdf` 轉換失敗 | LLM 推理時間過長，subprocess 掛起 |
| 後續所有轉換停頓 | Worker 線程被掛起的 subprocess 永久阻塞 |
| Flask 開發伺服器用於生產 | 無 worker 管理、無訊號處理、單執行緒瓶頸 |
| 使用者不理解設定選項 | 無任何說明頁面，設定面板無文字解說 |

---

## 2. 根本原因分析

| ID | 嚴重性 | 描述 |
|----|--------|------|
| RC-1 | ★★★ | `_run_conversion` 以 `for raw_line in process.stderr` 讀取輸出，subprocess 掛起時此迴圈永遠等待，worker 線程被永久阻塞，queue 中所有後續任務停滯 |
| RC-2 | ★★☆ | `_worker_loop` 無 `try/except`，`_run_conversion` 例外直接殺死 worker 線程，已入列任務永遠不被處理 |
| RC-3 | ★★☆ | 無任務層級的轉換逾時上限，單次 HTTP 逾時 120s 無法防止整體掛起 |
| RC-4 | ★☆☆ | `task.log_tail` 只保留最後 8 行，失敗後無法事後診斷確切原因 |
| RC-5 | ★★☆ | Flask 開發伺服器用於生產：無 PID 管理、崩潰不自動重啟、WSGI 非多執行緒安全 |
| RC-6 | ★☆☆ | 無說明頁面，設定面板無提示，使用者不知道各選項意義及建議值 |

---

## 3. 已完成項目（v1，105 個測試全部通過）

| 項目 | 名稱 | 修改檔案 | 狀態 |
|------|------|---------|------|
| A | subprocess 逾時 Watchdog（RC-1、RC-3） | `converter.py`, `settings.json`, `config_manager.py` | ✅ |
| B | Worker 例外防護（RC-2） | `converter.py` | ✅ |
| C | Worker 健康監看線程（RC-2 二次防護） | `converter.py` | ✅ |
| D | 完整轉換日誌存檔（RC-4） | `converter.py` | ✅ |
| E | `/api/health` 監控端點 | `app.py` | ✅ |
| F | RTX 5090 24GB 穩定優先設定 | `settings.json`, `ollama_service.py` | ✅ |

---

## 4. 待實施項目（v2）

---

### 項目 G — Gunicorn 生產伺服器（P1，修復 RC-5）

**動機**：Flask 內建開發伺服器 (`app.run()`) 不適合生產用途：
- 單執行緒，無法並發處理多個 HTTP 請求
- 無 PID 管理、崩潰不自動重啟 worker
- 無訊號處理（`SIGHUP` graceful reload 等）
- 無訪問 log 格式化

**Gunicorn 架構選型（配合 in-memory queue）**：

> ⚠️ `MarkerConverter` 使用 in-memory queue 和 `threading.Thread`，**必須 `workers=1`**。  
> 若多 workers 則每個 process 各有獨立 queue，任務狀態將不一致。

| 參數 | 值 | 說明 |
|------|-----|------|
| `workers` | **1** | in-memory queue 必須唯一 process |
| `threads` | 8 | 同一 process 內並發 API 請求（SSE + 狀態查詢 + 上傳同時進行） |
| `worker_class` | `sync` | 標準同步 worker，配合 threads 即可處理 SSE |
| `timeout` | 120 | 活躍請求中每次寫出間隔的最長等待秒數（SSE 每 0.5s 送資料，不影響） |
| `keepalive` | 5 | HTTP keep-alive 秒數 |
| `preload_app` | `False` | Worker 獨立 import app，確保 MarkerConverter 的 thread 在 worker process 中正常啟動 |
| `loglevel` | `info` | |
| `accesslog` / `errorlog` | `-` (stdout/stderr) | 方便 journalctl / supervisor 收集 |

**配套措施**：

```
A. gunicorn.conf.py       — 所有參數集中管理，讀取 settings.json 的 host/port
B. start.sh 更新          — 偵測 gunicorn 是否在 venv 中，優先使用，無則 fallback 至 python app.py
C. .venv 安裝 gunicorn     — pip install gunicorn
D. PID 檔管理             — gunicorn.conf.py 設定 pidfile = "/tmp/pdfmark.pid"
E. stop.sh                — 讀取 PID 檔，送 SIGTERM → graceful shutdown；3s 後無回應再 SIGKILL
F. app.py _if __name__ 區塊保留  — 讓不使用 gunicorn 的環境仍可 python app.py 啟動
```

**SSE 相容性驗證**：
- Gunicorn sync + threads 處理 SSE：每個 SSE 連線佔用 1 thread，8 threads 足夠（轉換任務永遠只有 1 個在跑）
- `/api/convert/<id>/progress` 的 `generate()` 每 0.5s yield → Gunicorn timeout 不會觸發

**修改檔案**：`gunicorn.conf.py`（新增）、`start.sh`（更新）、`stop.sh`（新增）、`app.py`（微調）

---

### 項目 H — 說明頁面（P2，修復 RC-6）

**動機**：使用者第一次使用不清楚各設定意義，尤其是 5090 穩定組合的理由。

**實作方式**：
- 新增路由 `GET /help` → `render_template("help.html")`
- `templates/help.html`：Bootstrap 排版，與 `index.html` 共用 navbar
- `index.html` navbar 新增「說明」連結

**說明頁面內容規劃**：

| 章節 | 內容 |
|------|------|
| 快速開始 | 三步驟：選檔 → 設定 → 轉換 |
| 本機 vs 遠端模式 | 權限差異、哪些功能可用 |
| 設定面板逐項說明 | 每個選項的功能與建議值（含 5090 穩定組合） |
| 5090 24GB 穩定組合 | 為何選擇 `max_image_px=768`, `num_ctx=8192` |
| Ollama 設定 | 如何確認模型連線、常見錯誤排除 |
| 轉換失敗排除 | 常見錯誤碼、log 位置 (`logs/<task_id>.conv.log`) |

**修改檔案**：`app.py`（+1 route）、`templates/help.html`（新增）、`templates/index.html`（navbar 連結）

---

## 5. RTX 5090 24GB 穩定優先設定（已實施，補充說明）

### 5.1 穩定優先哲學

> **目標**：確保連續、無人值守的批次轉換不因 CUDA OOM 或 KV Cache 溢位而中斷，  
> 犧牲少量品質換取 **零崩潰** 的可靠性。

### 5.2 VRAM 使用分布

| 元件 | 預估 VRAM |
|------|----------|
| surya 模型組（layout + detection + recognition + table） | ~10 GB |
| gemma4:e4b (int4，12B 參數) | ~8 GB |
| num_ctx=8192 KV cache | ~0.5 GB |
| 批次影像 buffer | ~1–2 GB |
| **合計** | **~19.5–20.5 GB** |
| **剩餘 headroom** | **~3.5–4.5 GB** ✅ |

### 5.3 關鍵參數說明

| 參數 | 值 | 為何這樣選 |
|------|-----|-----------|
| `max_image_px` | **768** | SigLIP 256-px tile，768px ≈ 9 tiles → 2304 visual tokens。1280px 會產生 25 tiles → 6400 tokens，與 `num_ctx=4096` 嚴重衝突必卡死 |
| `num_ctx` | **8192** | 2304 visual tokens + prompt + response 約 4000 tokens，8192 有 2× headroom |
| `_MAX_IMAGE_PX_MULTI` | 1024 | 多圖請求（LLMTableMergeProcessor 等），24GB 可支撐更高解析度 |
| `_NUM_CTX_MULTI` | 32768 | 多圖 context，充足緩衝 |
| `idle_output_seconds` | 600 | gemma4 複雜表格最慢約 3 分鐘，600s 留足 2× 餘裕 |
| `max_seconds` | 1800 | 最複雜規格書（500+ 頁）的整體安全上限 |

### 5.4 若要升級到最高品質模式

> 只有確認 VRAM 充足且需要最高識別品質時才考慮：

| 參數 | 穩定模式（現行） | 高品質模式 |
|------|----------------|-----------|
| `max_image_px` | 768 | 1280 |
| `num_ctx` | 8192 | 16384 |
| 預估 VRAM | ~20 GB | ~22.5 GB |

---

## 6. 驗證計畫

### 6.1 v1 驗證（已通過）

```bash
.venv/bin/python -m pytest tests/ -q
# 結果：105 passed, 1 warning ✅
```

### 6.2 v2 新增驗證

#### 項目 G（Gunicorn）

| 步驟 | 指令 / 方式 | 預期結果 |
|------|------------|---------|
| G-1 安裝確認 | `pip show gunicorn` | 已安裝，版本 21+ |
| G-2 啟動測試 | `bash start.sh` | 輸出 Gunicorn master PID，服務正常回應 |
| G-3 SSE 測試 | 上傳 PDF → 開啟進度頁面 → 確認進度條更新 | 進度正常推進，無 timeout 錯誤 |
| G-4 Graceful shutdown | `bash stop.sh` | 轉換中的任務等待完成（或 SIGTERM 中斷）後 worker 退出 |
| G-5 崩潰自動重啟 | `kill -9 <worker_pid>` | Gunicorn master 秒級重啟新 worker，/api/health 持續回應 |
| G-6 API 並發 | 同時送 10 個 /api/health 請求 | 全部 200，無 blocked 現象 |
| G-7 舊 fallback | 移除 gunicorn → bash start.sh | 輸出警告並 fallback 至 python app.py |

#### 項目 H（說明頁面）

| 步驟 | 指令 / 方式 | 預期結果 |
|------|------------|---------|
| H-1 路由存在 | `curl http://127.0.0.1:5000/help` | 200，HTML 內含「說明」標題 |
| H-2 Navbar 連結 | 開啟主頁 | Navbar 有「說明」連結，點擊跳至 /help |
| H-3 5090 說明 | 查看說明頁面 | 包含 `max_image_px=768` + `num_ctx=8192` 的理由說明 |
| H-4 新測試 | pytest tests/test_app.py::TestHelpPage | 2 tests passed |

### 6.3 整合壓力測試（手動）

```bash
# 測試 1：Gunicorn + 批次轉換無停頓
bash start.sh
# 上傳 3 個 PDF → 等待全部轉換完成 → 確認 queue 正常清空

# 測試 2：VRAM 監控（確認穩定組合不超限）
watch -n 2 nvidia-smi --query-gpu=memory.used,memory.free --format=csv
# 穩定組合目標：< 22GB；若達到 23GB 以上需降低 max_image_px

# 測試 3：Gunicorn 崩潰復原
kill -9 $(pgrep -f "gunicorn: worker")
sleep 3
curl http://127.0.0.1:5000/api/health
# 預期：200 {"status":"ok","worker_alive":true}
```

---

## 7. 實施順序（待確認後執行）

```
[步驟 1] 安裝 gunicorn 到 .venv
[步驟 2] 新增 gunicorn.conf.py
[步驟 3] 更新 start.sh + 新增 stop.sh
[步驟 4] app.py 微調（移除 __main__ 區塊中不必要的 threaded=True）
[步驟 5] 新增 /help 路由 + help.html 模板 + navbar 連結
[步驟 6] 新增 test_app.py::TestHelpPage（2 個測試）
[步驟 7] 執行 pytest 確認 107/107 passed
[步驟 8] 手動執行 bash start.sh 驗證 Gunicorn 啟動
[步驟 9] 執行 bash stop.sh 驗證 graceful shutdown
```

---

## 8. 回退計畫

| 修改 | 回退方式 |
|------|---------|
| Gunicorn (start.sh) | start.sh 內建 fallback：偵測不到 gunicorn 自動改用 `python app.py` |
| gunicorn.conf.py | 刪除後 start.sh fallback 自動生效 |
| help.html | 刪除 help.html → /help 返回 404，不影響主功能 |
| settings.json | `git checkout settings.json` |
| converter.py watchdog | 設定 `conversion.idle_output_seconds=9999` 暫時停用 |

---

## 9. 未納入本計畫的討論項目（說明原因）

| 討論項目 | 決策 |
|---------|------|
| Redis / 資料庫 queue | 超出範圍；in-memory 對單機足夠，Gunicorn workers=1 解決多 process 問題 |
| Nginx 反向代理 | 本機工具用途，不需要 TLS / 負載均衡，直接綁定即可 |
| Docker 容器化 | 需要 GPU passthrough，RTX 5090 + CUDA 12.8 容器化額外複雜度高，非當前優先項目 |
| 前端框架重寫 | 現有 Bootstrap + vanilla JS 可維護，不值得重寫成本 |

---

*v1 已實施（項目 A–F，105 tests passed）。v2 項目 G–H 待使用者確認後開始導入。*
