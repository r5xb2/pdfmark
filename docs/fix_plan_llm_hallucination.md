# 改善計畫：LLM 幻覺內容偵測與使用者通知

**建立日期：** 2026-05-04  
**分析對象：** `（台版）拮抗鬆弛術.pdf`（轉換 Log: `4f294dfe2505.conv.log`）

---

## 1. 問題描述

### 1.1 現象

轉換後的 `.md` 檔中夾雜大量無意義的英文佔位樣板，且**重複 39 次以上**：

```markdown
# Title
## Subtitle
### Section
- Item 1
- Item 2
- Item 3
#### Subsection
- Item A
- Item B
- Item C
**Note:** This is a note.
...
```

以及幻覺性數學公式：

```latex
\begin{equation}
\frac{d}{dx} \left( \frac{1}{x} \right) = -\frac{1}{x^2}
\end{equation}
```

### 1.2 量化數據

| 指標 | 數值 |
|------|------|
| 總行數 | 4,563 |
| **幻覺佔位行** | **954（20.9%）** |
| 真實書本內容行 | 1,720（37.7%） |
| 空行 | 1,889（41.4%） |
| LLM 頁面處理總頁數 | 54 |
| Ollama HTTP 500 錯誤頁數 | 10（18.5%） |

---

## 2. 根本原因分析

### 2.1 原因一：`LLMPageCorrectionProcessor` 對所有頁面呼叫 LLM（主因）

設定中 `llm_page_correction: true`，marker 會對每一頁 OCR 結果呼叫 Ollama（`qwen2.5vl:latest`）進行「修正」。

此書為醫學解剖手法書：
- **頭 1/3 頁面**：封面、版權、目錄、序文（文字多）→ LLM 正確修正  
- **後 2/3 頁面**：解剖圖、手法圖示（圖片為主，中文標注少）→ LLM 看不懂，**幻覺生成**英文佔位樣板

marker library 的行為：
```
OCR 結果（圖片頁）→ 送給 qwen2.5vl → 模型無法閱讀圖示 → 輸出 # Title / ## Subtitle ... → 寫入 .md
```

### 2.2 原因二：Ollama HTTP 500（次因）

10/54 次（18.5%）呼叫收到 `500 Internal Server Error`：

```
[ERROR] marker: Ollama inference failed — returning empty result.
        model=qwen2.5vl:latest  error=500 Server Error
```

VRAM 壓力（同一 GPU 跑 surya 模型 + qwen2.5vl）導致 Ollama 崩潰，返回空字串，marker 將該頁內容清空或保留幻覺佔位。

### 2.3 原因三：marker 不驗證 LLM 輸出品質（外部限制）

marker library 直接以 LLM 回覆取代 OCR 結果，**不比對**原文相似度、**不偵測**幻覺內容。這是上游 library 的設計缺陷，我們**無法修改其內部邏輯**。

### 2.4 問題類型判斷

```
不是 PDF 損壞問題         ← PDF 正常，OCR 本身可讀
不是 OCR 問題             ← 前幾章內容正確輸出
是 LLM 後處理幻覺問題    ← qwen2.5vl 遇到圖片頁產生虛假輸出
```

---

## 3. 改善策略

### 3.1 介入範圍限制

| 可修改 | 不可修改 |
|--------|---------|
| `converter.py`：後處理階段 | marker library 內部 |
| `app.py`：API 回應 | Ollama 模型行為 |
| `static/js/app.js`：UI | LLM 推論邏輯 |
| `static/css/style.css`：樣式 | |

**介入時機：** marker 執行完成後（`process.returncode == 0` 且輸出目錄已驗證存在）。

### 3.2 方案選擇

| 方案 | 說明 | 風險 | 採用 |
|------|------|------|------|
| A. 後處理偵測 + UI 警告 | 掃描輸出 .md，偵測幻覺比例，顯示黃色警告 | 低 | **✅ 採用** |
| B. 自動移除幻覺行 | 從 .md 刪除偵測到的幻覺行 | 高（可能誤刪真實內容） | ❌ |
| C. 轉換前圖片密度檢查 | 分析 PDF 圖片比例，自動建議設定 | 中（依賴 pdfplumber） | ❌（未來再議） |

---

## 4. 具體改動設計

### 4.1 幻覺偵測演算法

**偵測原理：** 特定的幻覺樣板行在真實書籍中幾乎不可能出現。

```python
HALLUCINATION_PATTERNS = frozenset([
    "# Title", "## Subtitle", "### Section", "#### Subsection",
    "### Another Section", "#### Another Subsection",
    "### Final Section", "#### Final Subsection",
    "- Item 1", "- Item 2", "- Item 3",
    "- Item 4", "- Item 5", "- Item 6",
    "- Item A", "- Item B", "- Item C",
    "- Item D", "- Item E", "- Item F",
    "- Item G", "- Item H", "- Item I",
    "- Item P", "- Item Q", "- Item R",
    "- Item X", "- Item Y", "- Item Z",
    "**Note:** This is a note.",
    "**Important:** This is an important note.",
    "**Final Note:** This is the final note.",
    "**Bold Text**", "*Italic Text*",
    "**Another Bold Text**", "*Another Italic Text*",
    "[1] Reference text", "[2] Another reference text",
])

HALLUCINATION_RATIO_THRESHOLD = 0.05  # 非空行中超過 5% 為幻覺行 → 發出警告
```

**偵測函式（新增至 `converter.py`）：**

```python
def _detect_hallucination(output_path: str) -> tuple[bool, float, int]:
    """
    掃描輸出目錄中的 .md 文件，偵測 LLM 幻覺佔位內容。
    
    Returns:
        (has_warning, ratio, hallucination_count)
        - has_warning: 是否超過閾值
        - ratio: 幻覺行 / 非空行 比例
        - hallucination_count: 絕對幻覺行數
    """
    md_files = [
        os.path.join(output_path, f)
        for f in os.listdir(output_path)
        if f.endswith(".md")
    ]
    if not md_files:
        return False, 0.0, 0
    
    total_non_empty = 0
    hallucination_count = 0
    
    for md_file in md_files:
        try:
            with open(md_file, encoding="utf-8") as f:
                for line in f:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    total_non_empty += 1
                    if stripped in HALLUCINATION_PATTERNS:
                        hallucination_count += 1
        except OSError:
            pass
    
    if total_non_empty == 0:
        return False, 0.0, 0
    
    ratio = hallucination_count / total_non_empty
    return ratio >= HALLUCINATION_RATIO_THRESHOLD, ratio, hallucination_count
```

### 4.2 `ConversionTask` 新增欄位（`converter.py`）

```python
@dataclass
class ConversionTask:
    # ... 現有欄位 ...
    quality_warnings: list[str] = field(default_factory=list)  # 新增
```

### 4.3 `_run_conversion()` 呼叫偵測（`converter.py`）

在 `actual_output_path` 確認後，加入偵測呼叫：

```python
if actual_output_path:
    task.status = "completed"
    task.progress = 1.0
    task.stage = "完成"
    task.output_path = actual_output_path
    
    # 品質檢查：偵測 LLM 幻覺內容
    has_warn, ratio, count = _detect_hallucination(actual_output_path)
    if has_warn:
        msg = (
            f"偵測到疑似 LLM 幻覺內容（{count} 行，佔非空行 {ratio*100:.1f}%）。"
            f"建議關閉「頁面 LLM 校正」後重新轉換。"
        )
        task.quality_warnings.append(msg)
        logger.warning("Task %s: %s", task.task_id, msg)
```

### 4.4 `get_task_dict()` 回傳新欄位（`converter.py`）

在序列化 dict 中加入 `quality_warnings`：

```python
d["quality_warnings"] = task.quality_warnings  # 新增
```

### 4.5 UI 顯示（`static/js/app.js`）

**新增 `updateQueueItem` 中的品質警告顯示：**

```javascript
if (data.status === 'completed' && data.quality_warnings && data.quality_warnings.length > 0) {
  const barWrap = el.querySelector('.queue-item-bar-wrap');
  const stageEl = el.querySelector('.queue-stage');
  if (barWrap && stageEl) {
    barWrap.style.display = '';
    stageEl.textContent = '⚠️ 轉換完成，但偵測到品質問題';
    stageEl.className = 'queue-stage quality-warning';
  }
}
```

**新增 `onTaskDone` 中的品質警告 Toast：**

```javascript
if (data.status === 'completed') {
  if (data.quality_warnings && data.quality_warnings.length > 0) {
    showToast(`⚠️ 轉換完成（含品質警告）: ${data.file_name}`, 'warning');
  } else {
    showToast(`轉換完成: ${data.file_name} (耗時 ${formatElapsed(data.elapsed)})`, 'success');
  }
}
```

**新增 `loadHistory` 中的警告標記：**

```javascript
const warnSummary = (t.status === 'completed' && t.quality_warnings && t.quality_warnings.length > 0)
  ? `<span class="history-quality-warn" title="${t.quality_warnings[0].replace(/"/g,"'")}">⚠️ 品質警告</span>`
  : '';
```

### 4.6 CSS（`static/css/style.css`）

```css
.history-quality-warn {
  display: inline-block;
  font-size: 0.72rem;
  color: #856404;
  background: #fff3cd;
  border: 1px solid #ffc107;
  border-radius: 3px;
  padding: 0 4px;
  margin-left: 6px;
}
.queue-stage.quality-warning {
  color: #856404;
}
```

---

## 5. 修改的檔案清單

| 檔案 | 修改類型 | 說明 |
|------|----------|------|
| `converter.py` | 修改 | 新增 `HALLUCINATION_PATTERNS` 常數、`_detect_hallucination()` 函式、`ConversionTask.quality_warnings` 欄位、`_run_conversion()` 呼叫偵測、`get_task_dict()` 序列化 |
| `static/js/app.js` | 修改 | `updateQueueItem`、`onTaskDone`、`loadHistory` 各加入品質警告顯示邏輯 |
| `static/css/style.css` | 修改 | 新增 `.history-quality-warn`、`.queue-stage.quality-warning` |

---

## 6. TDD 驗證計畫

### 6.1 `tests/test_converter.py` 新增測試

**測試 T-HQ-01：偵測到幻覺時 `quality_warnings` 非空**

```python
def test_hallucination_detected_when_ratio_exceeds_threshold(tmp_path):
    # 建立含 >5% 幻覺行的 .md 文件
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    lines = ["# Title\n", "## Subtitle\n", "- Item 1\n", "- Item 2\n", "- Item 3\n"] * 10
    lines += ["這是真實的書本內容。\n"] * 5
    (out_dir / "test.md").write_text("".join(lines), encoding="utf-8")
    
    has_warn, ratio, count = _detect_hallucination(str(out_dir))
    assert has_warn is True
    assert ratio > 0.05
    assert count > 0
```

**測試 T-HQ-02：真實內容不觸發警告**

```python
def test_no_hallucination_warning_for_normal_content(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    lines = ["# 第一章 發現之旅\n", "拮抗鬆弛術是一種...\n"] * 50
    (out_dir / "test.md").write_text("".join(lines), encoding="utf-8")
    
    has_warn, ratio, count = _detect_hallucination(str(out_dir))
    assert has_warn is False
    assert count == 0
```

**測試 T-HQ-03：空目錄不觸發警告**

```python
def test_no_hallucination_warning_for_empty_dir(tmp_path):
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    has_warn, ratio, count = _detect_hallucination(str(out_dir))
    assert has_warn is False
```

**測試 T-HQ-04：`ConversionTask` 在偵測後記錄 `quality_warnings`**

```python
@patch("converter.subprocess.Popen")
def test_task_quality_warnings_populated_on_hallucination(mock_popen, converter, tmp_path):
    # mock Popen 建立含幻覺的輸出目錄
    # 驗證 task.quality_warnings 非空
    ...
```

**測試 T-HQ-05：正常轉換不產生警告**

```python
@patch("converter.subprocess.Popen")
def test_task_quality_warnings_empty_on_clean_output(mock_popen, converter, sample_pdf):
    # mock Popen 建立正常內容的輸出目錄
    # 驗證 task.quality_warnings == []
    ...
```

**測試 T-HQ-06：`get_task_dict()` 包含 `quality_warnings` 欄位**

```python
def test_get_task_dict_includes_quality_warnings(converter, tmp_path):
    ...
    d = converter.get_task_dict(task_id)
    assert "quality_warnings" in d
    assert isinstance(d["quality_warnings"], list)
```

### 6.2 回歸測試

全部現有 130 個測試必須繼續通過。

---

## 7. 設計原則確認

| 原則 | 符合狀況 |
|------|---------|
| 絕對不影響現有功能 | ✅ 只新增後處理掃描，不修改轉換流程 |
| 只修改必要的 code | ✅ 4 個函式/位置的最小修改 |
| 偵測失敗不影響轉換結果 | ✅ `_detect_hallucination()` 有 OSError 防護，失敗時靜默略過 |
| 閾值保守（5%） | ✅ 減少誤報；真實內容中幻覺樣板行幾乎不會佔 5% |
| 不修改 marker library | ✅ 所有改動在 app 層 |

---

## 8. 閾值討論

**當前閾值：5%（非空行中超過 5% 為幻覺行）**

| 文件類型 | 預期幻覺行比例 | 是否觸發警告 |
|----------|-------------|------------|
| 正常文字書（LLM 正常運作） | < 0.1% | ❌（正確）|
| 本次案例（拮抗鬆弛術） | 20.9% | ✅（正確） |
| 含少量英文佔位符的真實文件 | 1-3% | ❌（正確，保守不誤報） |
| 誤報風險：包含「# Title」等標題的英文技術文件 | 可能 0-1% | ❌（仍在閾值以下） |

---

## 9. 不在本計畫範圍

| 項目 | 原因 |
|------|------|
| 自動刪除幻覺行 | 破壞性操作，需使用者確認 |
| 轉換前圖片密度分析 | 需額外依賴（pdfplumber），另立計畫 |
| 修改 marker LLMPageCorrectionProcessor 行為 | 上游 library，不可改動 |
| 自動切換成不使用 LLM 的模式重試 | 新功能，超出 bug fix 範圍 |
