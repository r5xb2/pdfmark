# Pdfmark 改善計畫

> 狀態：**待確認** — 本文件僅為計畫草稿，所有修改需經人工確認後才實施。
>
> 建立時間：2026-04-17

---

## 1. 現狀分析

### 1.1 目前傳遞的 CLI 參數

下表列出 `converter.py` / `config_manager.py` 目前會自動透過 `marker_single` 傳遞的參數：

| 類別 | 參數 | 說明 |
|------|------|------|
| 輸出 | `--output_format`, `--output_dir`, `--page_range` | 輸出格式與目錄 |
| OCR | `--force_ocr`, `--strip_existing_ocr`, `--disable_image_extraction` | OCR 控制 |
| 系統 | `--disable_multiprocessing`, `--paginate_output`, `--debug` | 系統設定 |
| DPI | `--DocumentBuilder_highres_image_dpi 150`, `--DocumentBuilder_lowres_image_dpi 96` | 解析度 |
| Batch | `--LayoutBuilder_layout_batch_size 4`, `--LineBuilder_detection_batch_size 4`, `--OcrBuilder_recognition_batch_size 8`, `--TableProcessor_table_rec_batch_size 2` | 批次大小 |
| 效能 | `--DocumentProvider_pdftext_workers 4` | PDF 文字解析工人數 |
| LLM | `--use_llm`, `--llm_service ollama_service.PdfmarkOllamaService`, `--ollama_base_url`, `--ollama_model` | Ollama 整合 |
| 並行 | `--max_concurrency 1` | Ollama 強制單執行緒（避免 VRAM 衝突） |

額外以環境變數傳遞（不走 CLI，由 `ollama_service.py` 讀取）：

| 環境變數 | 預設值 | 說明 |
|----------|--------|------|
| `OLLAMA_NUM_GPU` | -1（全部） | GPU 層數 |
| `OLLAMA_TIMEOUT` | 120 | 每次請求逾時（秒） |
| `OLLAMA_NUM_CTX` | 4096 | KV 快取大小 |
| `OLLAMA_MAX_IMAGE_PX` | 1280 | 送給 Ollama 的圖片最大邊長 |

### 1.2 錯誤摘要（來自 journalctl + log_tail）

| 錯誤訊息 | 頻率 | 嚴重性 | 根本原因 |
|----------|------|--------|----------|
| `ggml.c:4081: GGML_ASSERT(a->ne[2] * 4 == b->ne[0]) failed` | 每次轉換出現 2–4 次 | 高 | `LLMTableProcessor` 送出過大圖片造成 qwen2.5vl RoPE 計算溢位 |
| `llama runner terminated error="exit status 2"` | 同上（同一事件） | 高 | 承上，runner 崩潰後 Ollama 自動重啟 |
| `POST /api/generate → 500` | 同上 | 高 | 承上，返回給 OllamaService 的 HTTP 500 |
| `Ollama inference failed: 500` | 同上 | 高 | `ollama_service.py` 捕捉後回傳空 `{}` |
| `Table parsing warning: too many columns found` | 多次，幾乎每頁 | 低 | `TableProcessor` 偵測到過寬表格，為 INFO 層級，不影響結果 |

**500 錯誤的副作用：**
- 每次 LLM runner 崩潰後 Ollama 需 2–4 秒重啟
- 批次速度從正常的 ~7.5 s/it 降至 ~14.8 s/it（幾乎慢 2×）
- 崩潰頁面的表格以空 `{}` 回傳 → 輸出品質下降

### 1.3 已知的修復（本工作階段已套用，次次轉換才生效）

- `ollama_service.py` → `_cap_image()` 將圖片最長邊限制為 `OLLAMA_MAX_IMAGE_PX`（預設 1280px）後再送 Ollama，直接防止 RoPE 溢位。

---

## 2. `--html_tables_in_markdown` 參數分析

### 2.1 功能說明

```
--html_tables_in_markdown
    Return tables formatted as HTML, instead of in markdown
    Default is False. (Applies to: MarkdownRenderer)
```

`MarkdownRenderer` 在輸出 `.md` 檔時，將表格改用 `<table>…</table>` HTML 語法取代 GFM `| col |` 格式。

### 2.2 適用時機

| 場景 | Markdown 表格 | HTML 表格 |
|------|--------------|-----------|
| 簡單 2–4 欄、無合併儲存格 | ✅ 可讀性高 | 過於冗長 |
| 多欄（5+ 欄）、含 colspan/rowspan | ❌ GFM 不支援合併 | ✅ 完整表達 |
| 表格超出頁面寬度 | ❌ 排版混亂 | ✅ 橫向卷軸 |
| 規格書（如 NVMe Spec, HDMI Spec） | ❌（目前 too many columns 警告） | ✅ |

**結論：** 本專案的 PDF 多為技術規格書，包含大量多欄表格與合併儲存格，**建議開啟 `--html_tables_in_markdown`**。

### 2.3 潛在問題

- 部分 Markdown 預覽工具不渲染 HTML `<table>`（純文字閱讀器）
- 若後續有 Markdown to PDF 流程，需確認 pandoc/mkdocs 支援內嵌 HTML
- **→ 應設計為 UI 可選項**，不宜強制開啟

---

## 3. 其他可加入的參數探索

### 3.1 LLM Processor 個別開關

`--use_llm` 目前僅啟用 `LLMTableProcessor`（marker 預設行為）。以下處理器預設關閉，可依需求開啟：

| 參數 | 說明 | 適合開啟條件 |
|------|------|-------------|
| `--LLMImageDescriptionProcessor_use_llm` | 為圖片產生 alt-text 描述 | PDF 含大量圖表/圖片 |
| `--LLMEquationProcessor_use_llm` | 用 LLM 重新辨識數學公式 | PDF 含複雜公式 |
| `--LLMMathBlockProcessor_use_llm` | 處理獨立數學區塊 | 同上 |
| `--LLMSectionHeaderProcessor_use_llm` | 用 LLM 修正章節標題層級 | 標題層次混亂的 PDF |
| `--LLMPageCorrectionProcessor_use_llm` | 逐頁校正 OCR 錯誤 | 掃描品質較差的 PDF |
| `--LLMComplexRegionProcessor_use_llm` | 處理複雜版面區塊 | 多欄雜誌、廣告版面 |
| `--LLMFormProcessor_use_llm` | 識別並轉換表單欄位 | PDF 含填寫式表單 |
| `--LLMTableMergeProcessor_use_llm` | 合併跨頁/相鄰表格 | 表格被分割到多頁 |
| `--LineMergeProcessor_use_llm` | 用 LLM 決定是否合併行 | 報告雙欄版面 |
| `--LLMHandwritingProcessor_use_llm` | 辨識手寫文字 | 含手寫批注的 PDF |

**注意：** 每啟用一個額外 Processor，Ollama 推斷次數增加，整體時間等比例延長。本機單 GPU 建議最多同時開啟 2–3 個額外 Processor，且 `--max_concurrency` 維持 1。

### 3.2 LLMTableProcessor 細部調整

| 參數 | 目前預設 | 建議調整值 | 說明 |
|------|---------|-----------|------|
| `--LLMTableProcessor_max_rows_per_batch` | 60 | 40 | 減少每批次行數，降低單次 LLM 推斷的 token 量，減少 RoPE 溢位機率 |
| `--LLMTableProcessor_max_table_rows` | 175 | 120 | 超過此行數的表格直接跳過 LLM 處理，避免超長請求 |
| `--LLMTableProcessor_max_table_iterations` | 2 | 2（不變） | 重試次數適當 |
| `--LLMTableProcessor_image_expansion_ratio` | 0.01 | 0（與 table_image_expansion_ratio 合一） | 減少圖片邊緣擴充 |

### 3.3 重試與逾時

| 參數 | 目前值 | 建議 | 說明 |
|------|-------|------|------|
| `--max_retries` | 2（marker 預設） | 2（不變） | Ollama runner 崩潰後需 2–4 秒重啟，2 次重試已足夠 |
| `--retry_wait_time` | 3 | **5** | 給 Ollama runner 多 2 秒完成重啟，降低重試時仍 500 的機率 |
| `--timeout`（CLI，傳給 BaseService）| 30 | — | 目前透過 `OLLAMA_TIMEOUT=120` 覆蓋，此 CLI 值不影響 PdfmarkOllamaService |

### 3.4 輸出品質相關

| 參數 | 說明 | 建議 |
|------|------|------|
| `--keep_pageheader_in_output` | 保留頁首 | 技術文件通常不需要；保持 False |
| `--keep_pagefooter_in_output` | 保留頁尾 | 同上 |
| `--add_block_ids` | 在輸出加入 block ID（方便追蹤來源頁） | 可加入為可選項 |
| `--page_separator` | 頁分隔符（預設 `---…---` 48 個 `-`） | 可自訂，或加入 UI |
| `--paginate_output` | 已暴露 | — |
| `--disable_links` | 停用超連結提取 | 可加入為進階選項 |
| `--strip_existing_ocr` | 已暴露 | — |

### 3.5 DocumentBuilder DPI 設定

- **現況：** `highres_image_dpi=150`, `lowres_image_dpi=96`  
- **help 的旗標名稱：** `--DocumentBuilder_highres_image_dpi`、`--DocumentBuilder_lowres_image_dpi`  
- **現況問題：** `config_manager.py` 目前傳遞 `--highres_image_dpi`（無前綴），需確認是否正確對應  
- **建議：** 驗證參數名稱，若需加入 `DocumentBuilder_` 前綴需修正

---

## 4. 改善計畫項目

### 項目 A：驗證 `_cap_image` 修復效果（已完成，待驗證）

| | |
|---|---|
| **優先順序** | P0 — 緊急，影響穩定性 |
| **改動描述** | 已於 `ollama_service.py` 加入 `_cap_image()`，下次轉換起生效 |
| **驗證方式** | 執行一次全文轉換，確認 journalctl 中不再出現 `GGML_ASSERT` 及 `llama runner terminated` |
| **如仍失敗** | 將 `max_image_px` 由 1280 降至 960，或對 `--LLMTableProcessor_image_expansion_ratio` 設為 0 |
| **需要修改的檔案** | 無（已完成） |

---

### 項目 B：加入 `--html_tables_in_markdown` UI 選項

| | |
|---|---|
| **優先順序** | P1 — 高，改善技術規格書輸出品質 |
| **改動描述** | 在「一般設定」區加入 `html_tables_in_markdown` 布林值選項，預設 False |
| **需要修改的檔案** | `config_manager.py`、`converter.py`、`templates/index.html`、`static/js/app.js`、`settings.json` |
| **UI 設計** | 複選框 "以 HTML 格式輸出表格（適合複雜多欄表格）" |
| **CLI 傳遞方式** | `bool_flags` 中加入 `html_tables_in_markdown`，設為 True 時追加 `--html_tables_in_markdown` |
| **注意** | 此旗標由 `MarkdownRenderer` 處理，僅在 `output_format=markdown` 時有效 |

---

### 項目 C：加入進階 LLM Processor 個別開關

| | |
|---|---|
| **優先順序** | P2 — 中，提升輸出品質但增加轉換時間 |
| **改動描述** | 在 LLM 設定區加入額外 Processor 開關，至少包含以下三項判為最常用：`LLMImageDescriptionProcessor`、`LLMTableMergeProcessor`、`LLMPageCorrectionProcessor` |
| **需要修改的檔案** | `config_manager.py`（`DEFAULT_SETTINGS` + `get_llm_cli_args`）、`converter.py`（`bool_flags`）、`templates/index.html`（UI）、`static/js/app.js`（populate/save）、`settings.json` |
| **UI 設計** | 折疊式「進階 LLM 處理器」子區塊，各項目複選框 + 使用說明 tooltip |
| **預估時間增加** | 每個啟用的 Processor 約增加 15–40% 轉換時間（依文件而異） |

---

### 項目 D：調整 `--retry_wait_time` 預設值

| | |
|---|---|
| **優先順序** | P2 — 中，降低 500 錯誤重試時再次失敗的機率 |
| **改動描述** | 將 `retry_wait_time` 加入 LLM 設定，Ollama 預設值設為 5 秒（其他 provider 維持 3 秒） |
| **需要修改的檔案** | `config_manager.py`、`converter.py`（`get_llm_cli_args` 追加 `retry_wait_time`）、`templates/index.html`、`static/js/app.js` |
| **CLI 傳遞方式** | `--retry_wait_time 5`（bare option，適用 OllamaService/BaseService） |
| **注意** | 目前 `PdfmarkOllamaService` 未使用 BaseService 的 retry 機制；需確認是否由 marker core 在 `process_images` 層重試 |

---

### 項目 E：修正 DPI 參數名稱（潛在 bug）

| | |
|---|---|
| **優先順序** | P1 — 高（若確認為 bug） |
| **問題說明** | `config_manager.py` 的 `get_marker_args` 輸出 `highres_image_dpi` 與 `lowres_image_dpi`，但 `marker_single --help` 顯示的旗標為 `--DocumentBuilder_highres_image_dpi` 及 `--DocumentBuilder_lowres_image_dpi` |
| **影響** | 若參數名稱錯誤，DPI 設定不生效；marker 預設為 highres=192, lowres=96；目前設定 highres=150 可能未實際生效 |
| **驗證方式** | 在 `converter.py` 的 `build_cli_args` 加入 debug print，或查看轉換 log 確認參數是否被接受 |
| **修正方式** | 若確認名稱錯誤，在 `config_manager.py` 將輸出 key 改為 `DocumentBuilder_highres_image_dpi` |

---

### 項目 F：暴露 LLMTableProcessor 細部參數

| | |
|---|---|
| **優先順序** | P3 — 低 |
| **改動描述** | 在進階設定區加入 `max_rows_per_batch`（預設 40）、`max_table_rows`（預設 120），比原始預設值更保守，減少 LLM 推斷 token 量 |
| **需要修改的檔案** | 同項目 C |

---

## 5. 實作優先順序總覽

```
P0（本次轉換觀察）── 項目 A：驗證 cap_image 效果
   ↓
P1（確認後立即執行）── 項目 E：修正 DPI 參數名稱（若確認為 bug）
                     ── 項目 B：html_tables_in_markdown UI 開關
   ↓
P2（第二批）────────── 項目 D：retry_wait_time 調整
                     ── 項目 C：進階 LLM Processor 開關
   ↓
P3（第三批）────────── 項目 F：LLMTableProcessor 細部參數
```

---

## 6. 預期效益

| 項目 | 改善前 | 改善後 |
|------|--------|--------|
| LLM 500 錯誤率 | ~2–4 次/次轉換 | 0（項目 A 已套用） |
| 轉換速度（LLM 模式） | ~14.8 s/it（含重啟延遲） | ~7.5 s/it（無崩潰） |
| 技術規格書表格品質 | 多欄表格格式破損 | HTML 表格正確渲染（項目 B） |
| 圖片說明 | 無（圖片無 alt-text） | 自動產生說明（項目 C，可選） |
| 跨頁表格 | 裂成兩個獨立表格 | 自動合併（項目 C，可選） |

---

## 7. 不納入計畫的項目（評估後排除）

| 參數 | 排除原因 |
|------|----------|
| `--max_concurrency` > 1（Ollama）| 本機單 GPU 無法並行，強制 1 |
| `--LLMHandwritingProcessor_use_llm` | 本專案 PDF 無手寫內容 |
| `--LLMFormProcessor_use_llm` | 目前處理的規格書無填寫式表單 |
| `--page_separator` 自訂 | 現有預設值（48 個 `-`）已足夠 |
| `--add_block_ids` | 純技術追蹤用，UI 複雜度不值得 |
| `--vertex_*` / `--azure_*` | 無對應雲端服務帳號 |

---

## 8. 排隊問題緊急分析（2026-04-20）

> 本章節針對用戶回報的兩個新問題進行根本原因分析，並列出系統性修復計畫。
> **狀態：已實施（2026-04-20）** — 84/84 測試通過

---

### 8.1 問題 1：遠端上傳檔案無法依 FIFO 排隊

#### 根本原因（三層）

**層 1 — 後端硬性限制 (`app.py`)**
```python
# app.py L~200（start_convert）
if not is_local_request() and len(files) > 1:
    return jsonify({"error": "遠端模式僅支援單檔轉換"}), 400
```
只要是遠端請求，直接拒絕多檔批次，無論伺服器Queue是否空閒。

**層 2 — 前端覆寫邏輯 (`app.js` → `uploadFile()`)**
```javascript
selectedFiles = [res.path];   // 覆寫，非累加
```
每次上傳後，`selectedFiles` 被替換為 **只包含最新上傳檔案的陣列**，之前排隊的檔案完全消失。

**層 3 — 前端阻塞邏輯 (`app.js` → `startConvert()`)**
```javascript
btn.disabled = true;  // 一旦轉換開始，Convert 鈕禁用
```
轉換執行期間，UI 完全阻塞新任務提交。即使手動上傳第二個檔案，也無法送入伺服器Queue。

**結論**：三層問題疊加，導致遠端用戶永遠只能「先完成 → 再上傳 → 再轉換」的串行操作，而非「邊轉換邊排隊」的 FIFO 模式。

---

### 8.2 問題 2：完成後佇列檔案不自動轉換

#### 根本原因

後端的 `Queue` + `_worker_loop` **本身正確**，可處理 FIFO：
```python
def _worker_loop(self):
    while True:
        task_id = self._queue.get()   # 阻塞等待，FIFO 正確
        if task and task.status == "pending":
            self._run_conversion(task)
        self._queue.task_done()
```

問題在於：**由於 8.1 的三層限制，伺服器 Queue 從未同時有超過 1 個任務**。Worker 完成 task_1 後，queue 為空，自然沒有「下一個任務」可自動執行。

**這是問題 1 的直接延伸症狀，修復問題 1 即消除此問題。**

---

### 8.3 系統性問題清單

| # | 類別 | 位置 | 問題描述 | 嚴重性 |
|---|------|------|---------|--------|
| S-01 | Thread Safety | `converter.py` | `self.tasks` dict 在 `enqueue`/`cancel_task`/`delete_task` 皆無鎖保護，Flask 多執行緒可能產生 race condition | 中 |
| S-02 | SSE 錯誤回復 | `app.js` `watchTask()` | `es.onerror` 只關閉 SSE 不重試，`btnConvert` 永遠不恢復（若 SSE 斷線，UI 卡死） | 高 |
| S-03 | 任務狀態恢復 | `app.js` `loadActiveTasks()` | 若 SSE 斷線後 reload 頁面，`loadActiveTasks()` 會正確還原，但已有 SSE 連線的任務若斷線無恢復機制 | 中 |
| S-04 | 遠端多任務下載衝突 | `app.js` `onTaskDone()` | `if (!IS_LOCAL)` 自動下載 ZIP，若未來允許多任務批次，會觸發多次 `window.location.href` 跳轉 | 低（現況單任務無問題） |
| S-05 | Cancel pending task Queue殘留 | `converter.py` `cancel_task()` | pending 任務取消後 task_id 仍留在 Queue，Worker 撈到後檢查 status 正確跳過，但 `queue.task_done()` 正常呼叫，屬正確行為但設計易混淆 | 低 |
| S-06 | Queue 位置不可見 | `converter.py` + `app.js` | 等待中(pending)任務無法顯示「排隊第幾位」，UX 不友好 | 低 |

---

### 8.4 改善方案（項目 G：遠端 FIFO 排隊）

**設計決策：採用「上傳即自動入隊」(Auto-enqueue on upload) 模式**

- 遠端用戶上傳檔案後，前端**立即**呼叫 `/api/convert` 提交任務
- 後端 Worker 處理 FIFO Queue（已正確實作）
- UI 顯示所有任務的即時狀態（pending/running/completed）
- 不需要用戶手動點 Convert 鈕（遠端模式隱藏此按鈕邏輯上可簡化）

#### 8.4.1 後端修改（最小化）

**`app.py`** — 移除遠端單檔限制：
```python
# 刪除此條件（或修改語意）：
if not is_local_request() and len(files) > 1:
    return jsonify({"error": "遠端模式僅支援單檔轉換"}), 400
```
改為：允許遠端提交多個 files，**但每個 file 必須已存在於 UPLOAD_DIR**（安全邊界不變）。

**`converter.py`** — 加入 `_tasks_lock`（修復 S-01）：
```python
self._tasks_lock = threading.Lock()
# 所有 tasks 讀寫使用此 Lock
```

**`converter.py`** — `ConversionTask.to_dict()` 加入 `queue_position`（修復 S-06）：
由 `MarkerConverter` 計算各 pending 任務在 queue 中的順序後寫入。

#### 8.4.2 前端修改（最小化）

**`app.js`** — `uploadFile()` 改為上傳後自動提交：
```javascript
// 舊：
selectedFiles = [res.path];
// 新（遠端模式）：
await autoEnqueue(res.path);  // 直接呼叫 API.convert([res.path])
```

**`app.js`** — `watchTask()` onerror 加入降級輪詢（修復 S-02）：
```javascript
es.onerror = () => {
    es.close();
    // 改為輪詢 /api/convert/{id}/status，每 2 秒一次
    startPollingFallback(taskId);
};
```

**`app.js`** — `onTaskDone()` 修復 S-04（遠端多任務下載）：
只有在所有任務都完成時才觸發一次下載，或改為顯示下載連結按鈕。

---

### 8.5 實作步驟（按優先順序）

```
步驟 1 — converter.py: 加入 _tasks_lock，修復 thread safety（S-01）
步驟 2 — converter.py: to_dict() 加入 queue_position（S-06）
步驟 3 — app.py: 移除遠端單檔限制，改為路徑安全驗證
步驟 4 — app.js: uploadFile() 改為 auto-enqueue（解決問題 1+2）
步驟 5 — app.js: watchTask() onerror 加入輪詢降級（S-02）
步驟 6 — app.js: onTaskDone() 修復遠端多任務下載（S-04）
```

---

### 8.6 TDD 測試計畫（新增/修改的測試）

| 測試 ID | 描述 | 檔案 |
|---------|------|------|
| T-CV-08 | FIFO 順序：3 個任務依序入隊，依序處理 | `test_converter.py` |
| T-CV-09 | thread-safe enqueue：多執行緒同時 enqueue 不衝突 | `test_converter.py` |
| T-CV-10 | `to_dict()` 包含 `queue_position` 欄位 | `test_converter.py` |
| T-API-17 | 遠端模式提交多檔：返回多個 task_id | `test_app.py` |
| T-API-18 | 遠端模式路徑安全驗證：上傳目錄以外路徑被拒絕 | `test_app.py` |
| T-API-19 | `active_tasks` 回傳含 `queue_position` | `test_app.py` |

---

### 8.7 不動到的功能（確保品質不退化）

以下功能**完全不修改**，只新增測試確認：
- 本地模式（local）的所有行為
- 取消任務（cancel）
- 歷史記錄（history）
- 下載 ZIP（download）
- SSE 進度串流（正常情況）
- 設定管理（config）
- 檔案瀏覽（browse）

## 9. LLMTableMergeProcessor Ollama 500 錯誤分析與修正計畫

### 9.1 問題現象

- 轉換 `Datacenter_NVMe_SSD_Specification_v2.7_Final.pdf` 等大型技術規格 PDF 時
- 任務在 `LLMTableMergeProcessor running 第 0/39 頁` 停滯超過 31 分鐘
- 日誌反覆出現 `Ollama inference failed: 500 Server Error: Internal Server Error for url: http://localhost:11434/api/generate`
- 前 29 分鐘靜默（Ollama model runner 崩潰後重新載入），後 2 分鐘快速 500 循環

### 9.2 根因分析（已驗證）

**來源確認：**

1. `LLMTableMergeProcessor.process_rewriting()` 每次比對相鄰表格時呼叫：
   ```python
   response = self.llm_service(prompt, [start_image, curr_image], curr_block, MergeSchema)
   ```
   同時傳入 **兩張圖片** + **完整兩個 HTML 表格**（透過 `table_merge_prompt`）

2. **Visual token 計算（qwen2.5vl，patch_size=14px，merge_size=2）：**

   | 圖片 cap | patches/張 | tokens/張 | 2 張合計 |
   |---------|------------|-----------|---------|
   | 1280px（現行）| 92×92=8464 | 2116 | **4232** |
   | 896px | 64×64=4096 | 1024 | 2048 |
   | 640px | 46×46=2116 | 529 | 1058 |
   | 448px（建議）| 32×32=1024 | 256 | **512** |

3. **現行 `OLLAMA_NUM_CTX=4096` 根本不夠：**
   - 兩張 1280px 圖：4232 visual tokens，已超過 4096 → 立即 GGML KV cache 溢出
   - 加上 HTML 表格文字（NVMe spec 表格可達 30,000~100,000 字元 ≈ 10,000+ tokens）
   - 加上 prompt 模板（~300 tokens）
   - **總需求：14,000~35,000+ tokens，為 num_ctx 的 3~8 倍**

4. **Ollama 500 錯誤根本原因：**
   GGML assertion failure（內部 KV cache / RoPE 斷言失敗），導致 llama runner 崩潰 → HTTP 500

5. **31 分鐘凍結機制：**
   - LLMTableMergeProcessor 啟動後第一個 LLM 請求觸發 Ollama model runner 崩潰
   - Ollama 重新從磁碟載入 qwen2.5vl（大型模型，耗時 20~30 分鐘）
   - 載入期間 HTTP 請求阻塞，無錯誤日誌輸出
   - 模型載入後，請求處理 → 再次崩潰 → 快速 500 循環

6. **`_cap_image` 已正確套用，但 cap 上限（1280px）對多圖請求仍然太大：**
   - `format_image_for_llm()` → `self.process_images()` → `_cap_image(1280px)` → 2116 tokens/張
   - 單圖請求（LLMTableProcessor）：2116 tokens < 4096 → 正常
   - 雙圖請求（LLMTableMergeProcessor）：4232 tokens > 4096 → 失敗

7. **`MergeSchema` 無 `$defs`，schema 格式正確**（非 $ref 問題）

### 9.3 修正方案（最小更改原則）

**只修改 `ollama_service.py`，不動 marker processor 程式碼。**

#### Fix A：多圖請求自動套用更小的圖片 cap

在 `__call__()` 中，若傳入圖片清單長度 > 1，改用 `OLLAMA_MAX_IMAGE_PX_MULTI`（預設 448px）：

```python
# 448px cap → 256 tokens/image → 2 images = 512 visual tokens
_MAX_IMAGE_PX_MULTI = int(os.environ.get("OLLAMA_MAX_IMAGE_PX_MULTI", "448"))
```

修改 `process_images` 方法接受可選 cap 覆寫，或在 `__call__()` pre-process image list：
```python
image_list = image if isinstance(image, list) else ([image] if image else [])
multi_image = len(image_list) > 1
cap_px = _MAX_IMAGE_PX_MULTI if multi_image else _MAX_IMAGE_PX
# 重新 cap 圖片
image = [_cap_image(img, cap_px) for img in image_list] if image_list else image
```

#### Fix B：多圖請求自動使用較大的 num_ctx

```python
_NUM_CTX_MULTI = int(os.environ.get("OLLAMA_NUM_CTX_MULTI", "8192"))
num_ctx = _NUM_CTX_MULTI if multi_image else int(os.environ.get("OLLAMA_NUM_CTX", "4096"))
```

效果：  
- 512 visual tokens（兩張 448px 圖）+ 7000 tokens 文字 = 7512，可容納於 8192

#### Fix C：超長 prompt 自動截斷（防護層）

```python
_MAX_PROMPT_CHARS = int(os.environ.get("OLLAMA_MAX_PROMPT_CHARS", "6000"))
if len(prompt) > _MAX_PROMPT_CHARS:
    prompt = prompt[:_MAX_PROMPT_CHARS] + "\n[...truncated...]"
    logger.warning("Ollama prompt truncated to %d chars", _MAX_PROMPT_CHARS)
```

效果：6000 字元 ≈ 1500 tokens，確保文字部分不超出剩餘 context 預算

### 9.4 VRAM 影響評估

| 情境 | KV cache 大小（約估） | 影響 |
|------|----------------------|------|
| 單圖請求（num_ctx=4096）| ~512 MB | 不變 |
| 多圖請求（num_ctx=8192）| ~1 GB | 增加 512 MB |
| qwen2.5vl 7B 模型本體 | ~8 GB | 不變 |

**結論：VRAM 增加約 512 MB（僅於多圖 LLM 請求期間），可接受**

### 9.5 受影響範圍

| 功能 | 影響 |
|------|------|
| `LLMTableProcessor`（單圖）| 無影響 |
| `LLMImageDescriptionProcessor`（單圖）| 無影響 |
| `LLMTableMergeProcessor`（雙圖）| Fix A/B/C 全部生效，修正 500 |
| 圖片轉換品質（448px vs 1280px）| 448px 仍足以判斷表格合併方向 |

### 9.6 TDD 測試計畫

新增至 `tests/test_ollama_service.py`：

| ID | 描述 | 驗證重點 |
|----|------|---------|
| T-OL-04 | 多圖請求（2 張）自動套用 `_MAX_IMAGE_PX_MULTI` cap | image 被縮小至 448px |
| T-OL-05 | 多圖請求時 payload `options.num_ctx` 改用 `_NUM_CTX_MULTI` | num_ctx = 8192 |
| T-OL-06 | 單圖請求時 `_MAX_IMAGE_PX` / `OLLAMA_NUM_CTX` 維持不變 | 不受多圖邏輯干擾 |
| T-OL-07 | prompt 超過 `_MAX_PROMPT_CHARS` 時自動截斷並記錄 warning | prompt 長度 <= max_chars |

### 9.7 實作步驟

1. 修改 `ollama_service.py`：
   - 頂層加入 `_MAX_IMAGE_PX_MULTI`、`_NUM_CTX_MULTI`、`_MAX_PROMPT_CHARS` 常數
   - `__call__()` 預先處理 image list，偵測 `multi_image` 旗標
   - 依 `multi_image` 選擇正確的 cap 和 num_ctx
   - 在送出 `prompt` 之前執行截斷判斷

2. 新增 `tests/test_ollama_service.py` 對應測試案例 T-OL-04~T-OL-07

3. 執行全部 88 個既有測試，確保不退化

4. 更新 `docs/SDD.md`、`docs/TDD.md`

### 9.8 不動的項目

- `converter.py`（無需異動）
- `app.py`（無需異動）
- `marker` 源碼（`llm_table_merge.py` 等不可修改）
- `settings.json`（不新增 UI 設定，以 env var 覆寫即可）
