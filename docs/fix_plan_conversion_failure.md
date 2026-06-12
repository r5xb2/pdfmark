# 轉換失敗 & 誤報成功 完整分析與改善計畫

> 狀態：**待確認** — 本文件為計畫草稿，所有修改需經人工確認後才實施。
>
> 建立時間：2026-05-04  
> 分析依據：`logs/*.conv.log`（共 328 個 log 文件，178 個失敗，150 個成功）

---

## 1. 問題統計

| 指標 | 數量 |
|------|------|
| 總 log 文件數 | 328 |
| 成功（有 `Saved markdown to`） | 150 |
| 失敗（無 `Saved markdown to`） | **178** |
| 失敗中 Python Traceback | 116 |
| 失敗中 CUDA OOM | 13 |
| 失敗中 CLI 參數錯誤（舊版） | 14 |
| `marker` 宣稱成功但目錄已消失 | **69** |

> **核心問題：有 69 個案例，marker 說已存檔，但輸出目錄不存在。**
> 這代表不管是 marker 內部錯誤還是其他原因，我們的程式碼都把它當成成功。

---

## 2. 失敗原因分析（為什麼轉換失敗）

### 2.1 CUDA OOM（13 個，主要觸發場景）

**錯誤訊息範例：**
```
torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 704.00 MiB.
GPU 0 has a total capacity of 23.40 GiB of which 478.12 MiB is free.
```

**根本原因：**
- `layout_batch_size=8`, `recognition_batch_size=16`, `highres_image_dpi=300` — 這組設定消耗 VRAM 大幅增加
- 同時有 Ollama 模型（`qwen2.5vl:latest`）佔用部分 VRAM
- 大型 PDF（數百頁）在 `Detecting bboxes` 階段超過 GPU 可用記憶體

**退出行為：** Python exception → `returncode != 0` → 被正確標記為 `failed` ✅

---

### 2.2 PDFium 錯誤（多個）

**錯誤訊息範例：**
```
pypdfium2._helpers.misc.PdfiumError: Failed to load document (PDFium: Data format error).
```

**根本原因：**
- PDF 文件本身損壞、加密、或格式不符合規範
- marker 在讀取 PDF 時即拋出 Python exception

**退出行為：** Python exception → `returncode != 0` → 被正確標記為 `failed` ✅

---

### 2.3 CLI 參數錯誤（14 個，歷史問題）

**錯誤訊息範例：**
```
Error: No such option: --table_recognition_batch_size
```

**根本原因：**
- 舊版 config_manager 傳遞了 `--table_recognition_batch_size`（錯誤名稱）
- 正確名稱應為 `--table_rec_batch_size`

**現況：** ✅ 已在 `config_manager.py` 第208行修正（對應 `table_rec_batch_size`）  
**退出行為：** CLI 錯誤 → `returncode=2` → 被正確標記為 `failed` ✅

---

### 2.4 TORCH_USE_CUDA_DSA 裝置斷言錯誤（多個）

**錯誤訊息範例：**
```
Compile with `TORCH_USE_CUDA_DSA` to enable device-side assertions.
```

**根本原因：**
- CUDA kernel 在 GPU 端發生計算錯誤
- 多數是 Ollama 與 surya 模型爭用 VRAM 時產生

**退出行為：** CUDA abort → `returncode != 0` → 被正確標記為 `failed` ✅

---

### 2.5 Python RecursionError（少數）

```
RecursionError: maximum recursion depth exceeded in comparison
```

**根本原因：** marker 內部資料結構遞歸過深，特定 PDF 結構觸發

**退出行為：** Python exception → `returncode != 0` → 被正確標記為 `failed` ✅

---

## 3. 誤報成功的根本原因（為什麼失敗了卻顯示成功）

### 3.1 Bug 1（最關鍵）：`returncode==0` 無條件報告成功

**位置：** `converter.py`，`_run_conversion` 方法

**問題程式碼：**
```python
if process.returncode == 0:
    task.status = "completed"       # ← 立即標記成功，完全不驗證輸出
    task.progress = 1.0
    task.stage = "完成"
    # ...
    stem = os.path.splitext(task.file_name)[0]
    task.output_path = os.path.join(output_dir, stem)  # ← 只是「推算」路徑
```

**marker_single 以 exit 0 退出但不寫輸出的場景（真實發生的案例）：**
- marker 內部 LLM processor 全部失敗，但整體流程視為「完成」（LLM 錯誤是 warning，不中止 marker）
- marker 在後期處理（post-process）遇到非致命錯誤，仍以 exit 0 退出
- marker 成功轉換，但寫出路徑與我們預期的路徑不同（例如 marker 內部對檔名做了不同的正規化）

**後果：**
1. `task.status = "completed"` — UI 顯示「完成」（橘色成功圖示）
2. 用戶點下載 → `os.path.isdir(task.output_path)` 失敗 → 回傳 `"輸出目錄不存在"` 錯誤

**實際確認的案例（部分）：**
```
MISSING: /home/ceai/Project/Pdfmark/converted/PTM觸診法-皮膚刺激-貼付技術_dual
MISSING: /home/ceai/Project/Pdfmark/converted/SCS PelvicChapter2006 (副本)
MISSING: /home/ceai/Project/Pdfmark/converted/Manual Level 1
MISSING: /home/ceai/Project/Pdfmark/converted/筋膜手法治疗内部功能失调
... (共 69 個)
```

---

### 3.2 Bug 2：`SAVED_PATTERN` 定義了但從未使用

**位置：** `converter.py` 第57行

```python
# 已定義，但在 _run_conversion 的 stderr 迴圈中從未被呼叫：
SAVED_PATTERN = re.compile(r"\[INFO\] marker: Saved markdown to (.+)")
```

**問題：**
- 這個 regex 原本是要從 stderr 捕獲 marker 實際存檔的路徑
- 如果正確使用，就能：(a) 確認 marker 真的存檔了；(b) 取得實際路徑而非推算值
- 但目前整個函式中從未被呼叫，完全失效

---

### 3.3 Bug 3：輸出路徑用 stem 推算，可能與實際不符

**位置：** `converter.py` 第649行

**問題程式碼：**
```python
stem = os.path.splitext(task.file_name)[0]
task.output_path = os.path.join(output_dir, stem)
```

**具體案例 — BIOMECHANICAL+MODEL：**
- 源文件：`BIOMECHANICAL+MODEL .pdf`（名稱帶尾隨空格）
- `stem` 計算：`"BIOMECHANICAL+MODEL "`（帶空格，正確）
- marker 建立的目錄：`converted/BIOMECHANICAL+MODEL /`（帶空格，存在）
- marker log 記錄：`Saved markdown to .../BIOMECHANICAL+MODEL`（**無空格**，是 marker 自己的輸出修剪問題）
- **`task.output_path` 在此案例中是正確的**，但若用 `SAVED_PATTERN` 捕獲的路徑則是錯的

**因此：`SAVED_PATTERN` 捕獲的路徑不一定與實際目錄吻合（marker 可能對路徑做 strip/normalize）。必須同時驗證推算路徑和捕獲路徑。**

---

## 4. 改善計畫

### 修改範圍

**只修改 `converter.py`，不動其他任何檔案。**

---

### 改動 1：在 stderr 迴圈中啟用 `SAVED_PATTERN`

在 `_run_conversion` 中的 `for raw_line in process.stderr:` 迴圈開始前加入：

```python
saved_md_path: str | None = None   # 從 marker log 捕獲的實際存檔路徑
```

在迴圈中，`parse_progress` 判斷之後加入（約3行）：

```python
m_saved = SAVED_PATTERN.match(line)
if m_saved:
    saved_md_path = m_saved.group(1).strip()
```

**影響：** 零影響現有功能，僅新增一個局部變數。

---

### 改動 2：`returncode==0` 後加入三重輸出驗證

將現有的「returncode==0 成功」分支（約12行）改為帶驗證的版本（約30行）：

**現有程式碼：**
```python
if process.returncode == 0:
    task.status = "completed"
    task.progress = 1.0
    task.stage = "完成"
    output_dir = cfg["general"].get("output_dir", "./converted")
    if not os.path.isabs(output_dir):
        output_dir = os.path.normpath(os.path.join(BASE_DIR, output_dir))
    stem = os.path.splitext(task.file_name)[0]
    task.output_path = os.path.join(output_dir, stem)
```

**改為：**
```python
if process.returncode == 0:
    # 計算推算輸出路徑（現有邏輯不變）
    output_dir = cfg["general"].get("output_dir", "./converted")
    if not os.path.isabs(output_dir):
        output_dir = os.path.normpath(os.path.join(BASE_DIR, output_dir))
    stem = os.path.splitext(task.file_name)[0]
    guessed_path = os.path.join(output_dir, stem)

    # 確定實際輸出路徑：優先使用 SAVED_PATTERN 捕獲的路徑（目錄部分），
    # fallback 到推算路徑。因為 marker log 可能會做 strip，兩者都需驗證。
    candidate_paths = []
    if saved_md_path:
        # marker log 中的路徑本身就是目錄（marker prints the directory, not file）
        candidate_paths.append(saved_md_path.strip())
    candidate_paths.append(guessed_path)

    actual_output_path = None
    for candidate in candidate_paths:
        if not candidate:
            continue
        # 驗證：目錄存在 + 含有 .md 文件 + .md 文件非空
        if os.path.isdir(candidate):
            md_files = [
                f for f in os.listdir(candidate)
                if f.endswith(".md") and os.path.getsize(os.path.join(candidate, f)) > 0
            ]
            if md_files:
                actual_output_path = candidate
                break

    if actual_output_path:
        task.status = "completed"
        task.progress = 1.0
        task.stage = "完成"
        task.output_path = actual_output_path
    else:
        # marker 以 exit 0 退出但沒有產生有效輸出（已知會發生的 bug）
        task.status = "failed"
        task.stage = "失敗"
        missing_hint = guessed_path if not saved_md_path else f"{saved_md_path} / {guessed_path}"
        task.error = (
            f"marker_single 退出碼 0，但未找到有效的輸出 .md 文件。"
            f"預期路徑：{missing_hint}"
        )
        logger.error(
            "Task %s: returncode=0 but no valid .md output found. "
            "saved_md_path=%r guessed=%r",
            task.task_id, saved_md_path, guessed_path,
        )
```

---

## 5. 修改的檔案

| 檔案 | 修改類型 | 說明 |
|------|----------|------|
| `converter.py` | 修改 | 僅修改 `_run_conversion` 方法：新增 `saved_md_path` 捕獲 + 改寫 `returncode==0` 分支 |

**不需要修改：** `app.py`、`config_manager.py`、`templates/`、`static/`、`tests/`

---

## 6. 驗證步驟（實作後執行）

### Step 1：正常 PDF（確認既有功能不受影響）
- 上傳一個可正常轉換的 PDF
- 確認 status = `"completed"`，可成功下載
- 確認 `logs/<task_id>.conv.log` 中有 `[INFO] marker: Saved markdown to ...` 行

### Step 2：損壞/空白 PDF（確認錯誤偵測）
- 上傳一個空白 PDF 或故意損壞的檔案
- 確認 status = `"failed"` 並顯示明確錯誤訊息（非「轉換完成」）

### Step 3：marker exit 0 但無輸出（模擬誤報場景）
- 使用現有 `tests/test_converter.py` 的 mock 測試確認
- 執行 `python -m pytest tests/ -v`，確認全部通過

### Step 4：批次轉換（確認多任務不相互干擾）
- 提交 3-5 個 PDF 同時轉換
- 確認成功的標記成功、失敗的標記失敗

---

## 7. 改動 3：損壞 PDF 的 UI 使用者提示優化

### 7.1 現況問題

失敗任務目前 UI 表現：
- 進度欄顯示 `❌`
- 游標移到任務名稱上才能看到錯誤訊息（`title` 屬性 tooltip）
- Toast 通知只顯示 `data.error` 第一行（技術性訊息，如 `marker_single 退出碼 0，但未找到有效的輸出 .md 文件`）
- 歷史記錄列表無錯誤摘要

**使用者看到的是** `❌` 圖示 + 技術性英文/混雜錯誤訊息，不清楚是 PDF 問題還是系統問題、是否需要重試。

---

### 7.2 失敗類型分類（用於 UI 提示）

根據錯誤訊息內容可分三類：

| 類型 | 錯誤訊息特徵 | 原因 | 可否重試 |
|------|-------------|------|---------|
| **PDF 本身損壞** | `PdfiumError`, `Data format error`, `Failed to load document` | 文件格式問題 | ❌ 重試無效 |
| **系統資源不足** | `CUDA out of memory`, `OutOfMemoryError` | GPU VRAM 不足 | ✅ 降低設定後重試 |
| **輸出遺失** | `未找到有效的輸出 .md 文件` | marker exit 0 但無輸出 | ✅ 可重試 |
| **其他系統錯誤** | 其他 | 未知 | ⚠️ 不確定 |

---

### 7.3 改動內容（`static/js/app.js`）

**改動 3a：失敗任務顯示內嵌錯誤摘要（隊列區塊）**

在 `updateQueueItem` 函式中，失敗時除了現有的 `title` tooltip 外，同時在任務行下方顯示一行簡短的友善提示文字。

現有程式碼（第594–595行）：
```javascript
if (data.status === 'failed' && data.error) {
  el.querySelector('.queue-name').title = data.error;
}
```

改為同時顯示一行友善提示（在 `.queue-stage` 中）：
```javascript
if (data.status === 'failed' && data.error) {
  el.querySelector('.queue-name').title = data.error;
  // 顯示友善錯誤分類提示
  const stageEl = el.querySelector('.queue-stage');
  if (stageEl) {
    stageEl.textContent = _classifyError(data.error);
    stageEl.style.color = '#dc3545';  // 紅色
    stageEl.style.display = '';
    const barWrap = el.querySelector('.queue-item-bar-wrap');
    if (barWrap) barWrap.style.display = '';  // 確保容器可見
  }
}
```

新增 `_classifyError(errorMsg)` 輔助函式：
```javascript
function _classifyError(errorMsg) {
  if (!errorMsg) return '轉換失敗（未知原因）';
  const msg = errorMsg.toLowerCase();
  if (msg.includes('pdfiumerror') || msg.includes('data format error') || msg.includes('failed to load document'))
    return '⚠️ PDF 檔案損壞或格式不支援，請確認文件是否完整';
  if (msg.includes('out of memory') || msg.includes('outofmemoryerror'))
    return '⚠️ GPU 記憶體不足，請降低批次大小後重試';
  if (msg.includes('未找到有效的輸出'))
    return '⚠️ 轉換結果遺失，請重新提交轉換';
  return '⚠️ 轉換失敗，請查看詳細記錄';
}
```

**改動 3b：歷史記錄顯示失敗原因摘要**

在 `loadHistory` 函式的歷史列表 `innerHTML` 中，失敗任務增加一行錯誤摘要。

現有程式碼（約第700行）：
```javascript
div.innerHTML = `<span class="history-status">${statusIcon}</span>
  <span class="history-name" title="${t.file_name}">${t.file_name}</span>
  <span class="history-duration">${dur}</span>
  ...`;
```

改為失敗時加入摘要（緊接在 `history-name` 後）：
```javascript
const errSummary = (t.status === 'failed' && t.error)
  ? `<span class="history-error-hint" title="${t.error.replace(/"/g,"'")}">${_classifyError(t.error)}</span>`
  : '';
```

並在 HTML 中插入 `${errSummary}`。

**改動 3c：Toast 通知顯示友善訊息（非純技術錯誤）**

在 `onTaskDone` 函式（第633行）：

現有：
```javascript
const firstLine = (data.error || '未知錯誤').split('\n')[0];
showToast(`轉換失敗: ${data.file_name} — ${firstLine}`, 'error');
```

改為：
```javascript
const friendlyMsg = _classifyError(data.error || '');
showToast(`轉換失敗: ${data.file_name} — ${friendlyMsg}`, 'error');
```

---

### 7.4 CSS 新增（`static/css/style.css`）

新增兩個 class（約5行）：
```css
.history-error-hint {
  display: block;
  font-size: 0.75rem;
  color: #dc3545;
  margin-top: 2px;
}
```

---

### 7.5 修改的檔案

| 檔案 | 修改類型 | 說明 |
|------|----------|------|
| `static/js/app.js` | 修改 | 新增 `_classifyError()` + 修改 `updateQueueItem`、`onTaskDone`、`loadHistory` 共三處 |
| `static/css/style.css` | 修改 | 新增 `.history-error-hint` CSS class（5行） |

---

## 8. 不在本計畫範圍內的項目

| 項目 | 原因 |
|------|------|
| CUDA OOM 的根治（降低 batch size） | 屬於效能調優，不是 bug fix；已在其他改善計畫討論 |
| 批次轉換失敗後的自動重試 | 新功能，不在必要修改範圍 |
| `TIME_PATTERN` 未使用的清理 | 不影響功能，非必要改動 |
| Ollama 重試機制 | 現有功能已有，不修改 |

---

## 8. 風險評估

| 風險 | 機率 | 影響 | 緩解措施 |
|------|------|------|----------|
| SAVED_PATTERN 路徑與推算路徑都不匹配，真正成功的任務被誤判為失敗 | 低 | 高 | 使用兩個候選路徑驗證（log path + guessed path），只要一個存在且有 .md 就算成功 |
| marker 未來改變 log 格式，SAVED_PATTERN 失效 | 中 | 低 | 仍有推算路徑 fallback，SAVED_PATTERN 失效只影響路徑精確性，不影響基本驗證 |
| .md 文件很小（幾乎空白）被誤判為成功 | 低 | 中 | 目前驗證 `size > 0`，足以排除完全空檔；如需進一步可改為 > 100 bytes |
