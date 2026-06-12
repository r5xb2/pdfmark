# 開發計畫：Prompt 多重預設選擇 + 表格正確性策略

**版本**：1.1  
**日期**：2026-05-18  
**狀態**：已確認，實施中

---

## 一、背景與問題診斷

### 1.1 當前緊急 Bug（已確認）

今日（2026-05-18）轉換 `2605.06642v1.pdf` 時，LLM 步驟出現 18+ 個 400 錯誤：

```
Generated JSON does not match the expected schema.
Missing properties: 'analysis', 'correction_type', 'blocks'
```

**根本原因**：`settings.json` 中的 `page_correction_prompt` 是 Datasheet 專用的，要求模型輸出：
```json
{ "source_file": "...", "pages_extracted": [...], ... }
```
但 marker 的 `LLMPageCorrectionProcessor` 期望的是：
```json
{ "analysis": "...", "correction_type": "...", "blocks": [...] }
```

模型完全遵從了使用者的 prompt，但格式對不上，導致每頁全數失敗。這個 prompt 適合 Datasheet，不適合學術論文。

### 1.2 其他已知問題

| 問題 | 現象 | 原因 |
|------|------|------|
| qwen3-32b 完全不能用 | 所有 LLM 步驟失敗 | Groq 不支援此模型的 `json_schema` 格式 |
| 表格 token 超限 | `max completion tokens reached` | 大型表格超出模型 completion limit |
| Ollama timeout | 240s 超時 | gemma4:e4b 處理大型表格慢 |

---

## 二、需求分析

### 2.1 使用者需求

1. 網頁 UI 可選擇 Prompt 預設（通用型 / Datasheet / 論文・協會規範）
2. 建立各類文件的最佳轉換策略
3. MinerU 是否需要 prompt 設定
4. 最終目標：**內容正確 + 表格結構正確**的 MD 輸出

### 2.2 MinerU Prompt 分析結論

**MinerU 不需要也無法設定自訂 prompt。**

MinerU 的 VLM（InternVL2 / vllm-async-engine）使用內建指令，不對外暴露 prompt 介面。使用者可以控制的只有：
- 後端選擇（`pipeline` vs `hybrid-auto-engine`）
- 是否啟用公式辨識（`-f`）
- 是否啟用表格辨識（`-t`）

**因此本計畫 MinerU 部分聚焦在「建議哪種文件用哪個後端」，不加入 prompt UI。**

---

## 三、Prompt Schema 限制（重要技術約束）

在設計任何自訂 prompt 前，**必須遵守** marker 的 JSON schema 要求：

### LLMPageCorrectionProcessor 期望格式
```json
{
  "analysis": "...",
  "correction_type": "reorder|rewrite|no_corrections",
  "blocks": [
    { "id": "/page/N/Type/N", "block_type": "Text|Table|...", "html": "<p>...</p>" }
  ]
}
```

### LLMEquationProcessor 期望格式
```json
{ "corrected_equation": "<math ...>...</math>" }
```

### LLMSectionHeaderProcessor 期望格式
```json
{
  "correction_type": "...",
  "blocks": [ { "id": "...", "block_type": "SectionHeader", "html": "<h2>...</h2>" } ]
}
```

**重點**：自訂 prompt 只能影響 marker 如何分析和回傳這些欄位的**內容**，不能改變欄位名稱。任何要求輸出不同 JSON 結構的 prompt 都會導致 400 錯誤。

---

## 四、開發計畫

### Phase 0：緊急修復（實施前立即可做）

**目標**：將 `settings.json` 中的 `page_correction_prompt` 從 Datasheet 版改為通用防幻覺版，消除論文轉換的 JSON 錯誤。

**驗證**：重新轉換 `2605.06642v1.pdf`，確認 LLM 步驟 0 個 400 錯誤。

---

### Phase 1：Prompt 預設系統（核心功能）

#### 1.1 預設定義（在 config_manager.py 中硬編碼）

**預設 1：通用型（General）**
```
（空字串）
```
不傳任何自訂 prompt，marker 使用內建行為。
- 適合：一般 PDF、混合內容文件
- 優點：零 schema 衝突風險，最穩定

**預設 2：Datasheet**
```
Reformat and correct the extracted blocks from this hardware datasheet page.
Focus on:
- Preserve all register names, hex values, bit fields exactly as shown (e.g. 0x1A, STATUS_REG, bit[7:0]).
- Keep all numeric specifications (voltages, currents, frequencies, timing) unchanged.
- Correct table cell alignment errors but do not change cell content.
- If the page is primarily a diagram or photograph with minimal text, set correction_type to "no_corrections".
Do NOT add, invent, or summarize any content. Only correct formatting errors.
```

**預設 3：論文・協會規範（Academic）**
```
Reformat and correct the extracted blocks from this academic paper or technical standard.
Focus on:
- Correct equation formatting if LaTeX is malformed.
- Fix section header levels (h1/h2/h3) based on document structure.
- Preserve all citations, reference numbers, and footnotes exactly as written.
- Do not alter technical terminology or abbreviations.
- If the page is primarily figures or diagrams, set correction_type to "no_corrections".
Do NOT paraphrase, summarize, or add content not present in the original.
```

#### 1.2 資料模型變更

在 `settings.json` 的 `llm.processors` 下新增：
```json
"prompt_preset": "general"
```
值域：`"general"` | `"datasheet"` | `"academic"` | `"custom"`

- 選 `general`：`page_correction_prompt` 送空字串（不傳 prompt 給 marker）
- 選 `datasheet` / `academic`：取 config_manager 中的硬編碼 preset 文字
- 選 `custom`：使用 `page_correction_prompt` 欄位的值（保留現有行為）

#### 1.3 UI 變更（index.html）

在「逐頁校正」checkbox 下方、textarea 上方，新增一個 `<select>` 下拉：
```
文件類型 / Prompt 預設
  ○ 通用型（不傳 Prompt）
  ○ Datasheet（表格/規格值優先）
  ○ 論文・協會規範（公式/引用優先）
  ○ 自訂（手動編輯）
```
- 選非「自訂」時：textarea 顯示預設內容（唯讀提示，實際值由 preset 決定）
- 選「自訂」時：textarea 可直接編輯
- 儲存設定時：`prompt_preset` 寫入 settings.json

#### 1.4 後端變更（config_manager.py）

在 `build_marker_args()` 中：
1. 讀取 `prompt_preset`
2. 根據 preset 選擇 prompt 文字（hardcoded dict）
3. `general` 時不傳 `LLMPageCorrectionProcessor_block_correction_prompt`
4. 其他情況沿用現有的 `args["LLMPageCorrectionProcessor_block_correction_prompt"] = ...` 邏輯

---

### Phase 2：文件類型最佳組合建議（UI 提示）

在引擎選擇器旁或文件類型下拉旁，加一個靜態說明文字：

| 文件類型 | 建議引擎 | 建議 Prompt | 建議後端 |
|----------|----------|-------------|----------|
| 一般 PDF | Marker | 通用型 | — |
| 硬件 Datasheet（複雜表格）| Marker | Datasheet | — |
| 學術論文（含公式）| MinerU | N/A（MinerU 內建）| hybrid |
| 掃描品質差 PDF | Marker | 通用型 + Force OCR | — |

此為**純文字提示**，不改變轉換邏輯，符合 CLAUDE.md「最小化改動」原則。

---

### Phase 3：表格正確性強化策略

#### 3.1 Marker 路徑

| 問題 | 對策 |
|------|------|
| Token 超限 | 降低 `LLMTableProcessor_max_rows_per_batch`（建議 10-15）|
| Groq 模型不支援 json_schema | 改用 `llama-3.3-70b-versatile`（Groq 支援清單）|
| 複雜合併儲存格 | 啟用 `html_tables_in_markdown`（已啟用）|
| 跨頁表格切斷 | 啟用 `LLMTableMergeProcessor`（已啟用）|

#### 3.2 MinerU 路徑

| 場景 | 建議 |
|------|------|
| 中文表格 / 科技文件 | 使用 `hybrid-auto-engine`（VLM 理解最強）|
| 英文論文 / 快速轉換 | 使用 `pipeline` 後端 |
| 啟用 `-t` flag | 表格辨識品質顯著提升 |

#### 3.3 後處理驗證（Phase 3，**必做**）

在輸出 MD 後，自動掃描：
- 表格欄數是否一致（每行是否有相同數量的 `|`）
- 是否存在空白儲存格過多（可能是 OCR 失敗）
- 輸出 `table_qa_warning` 到轉換結果

`max_rows_per_batch` 確認改為 **15**（原 20/40）。

---

### Phase 4：pdfplumber 表格抽取（實驗性）

#### 4.1 構想

pdfplumber 使用 native PDF 解析（非 OCR）直接抽取表格，對排版完整的 PDF 效果最佳：
- 不需要 GPU，不需要 LLM
- 可精確讀取 cell 內容及邊界
- 對掃描版（image-only PDF）效果差

#### 4.2 可能整合流程

1. 轉換前用 pdfplumber 掃描 PDF 是否有 native 表格（`page.find_tables()`）
2. 若有，抽取為 Markdown 表格
3. 在 marker/MinerU 輸出後，比對並替換表格區段（按頁碼對應）
4. 或：直接用 pdfplumber 輸出作為表格 ground truth，跳過 LLM 表格處理

#### 4.3 限制與風險

- 合併儲存格（rowspan/colspan）在 pdfplumber 中較難處理
- 頁碼對應需要精確定位（marker 輸出沒有頁碼標記時困難）
- 跨頁表格需特殊處理

#### 4.4 實驗計畫

先安裝 pdfplumber，對 `2650_nvme_ssd_ASUS.pdf` 運行 `page.find_tables()` 確認抽取品質。
如果 precision > 90%，再評估整合入主流程。

**此 Phase 為實驗性，不在本次 PR 範圍內。**

---

## 五、MinerU 建議摘要

MinerU 不需要 prompt 介面，但需要向使用者清楚說明後端選擇差異：

- **pipeline**：快速（<2分鐘），適合排版簡單的 PDF，表格識別用傳統 OCR
- **hybrid-auto-engine**：慢（首次約60s + 轉換時間），適合複雜表格/圖表，VLM 理解力強

**建議在 MinerU 後端選擇器旁加入這個說明**（已有部分說明，確認是否足夠）。

---

## 六、驗證計畫

每個 Phase 完成後，必須通過以下驗證才視為完成：

### Phase 0 驗證
- [ ] 轉換 `2605.06642v1.pdf`（學術論文），LLM 步驟錯誤數 = 0
- [ ] 確認 MD 輸出存在且非空

### Phase 1 驗證
- [ ] **通用型**：轉換學術論文，log 無 JSON schema 錯誤
- [ ] **Datasheet**：轉換 `2650_nvme_ssd_ASUS.pdf`，log 無 JSON schema 錯誤，register/hex 值保留正確
- [ ] **論文**：轉換 `2605.06642v1.pdf`，公式、引用完整
- [ ] **自訂**：輸入自訂 prompt，confirm 儲存後重新轉換，設定生效
- [ ] 切換 preset 時，textarea 內容跟著更新
- [ ] `prompt_preset` 欄位正確寫入 `settings.json`

### Phase 2 驗證
- [ ] 建議文字顯示正確，不影響現有功能

### Phase 3 驗證（選做）
- [ ] 轉換含複雜表格的 Datasheet，表格欄位對齊正確
- [ ] `max_rows_per_batch=10` 時，token 超限錯誤消失

---

## 七、實施限制（依 CLAUDE.md）

- 每個 Phase 為獨立 PR，不混合改動
- Preset 文字**硬編碼**在 config_manager.py，不另建 yaml/json 設定（避免過度設計）
- 不改動現有 `page_correction_prompt` 欄位語意（保持後向相容）
- 不新增資料庫或外部儲存
- 不修改 marker CLI 原始碼

---

## 八、實施順序與估計規模

| Phase | 修改檔案 | 預估行數 |
|-------|----------|----------|
| 0（緊急）| `settings.json` | 1 個字串替換 |
| 1.1-1.2 | `config_manager.py` | ~30 行 |
| 1.3 | `templates/index.html` | ~25 行 |
| 1.4 | `static/js/app.js` | ~20 行 |
| 2 | `templates/index.html` | ~10 行（純文字）|
| 3（選做）| `converter.py` | ~30 行 |

**Phase 0 可立即執行（不破壞任何現有功能）。**

---

## 九、問題與決策待確認

1. **Phase 3 後處理掃描**是否納入本次計畫範圍？（建議列為可選）
2. Datasheet preset 的 prompt 文字是否符合您的需求？（可在實施前調整）
3. 是否希望 Academic preset 也加入對數學符號的特別指示？
4. `max_rows_per_batch` 是否要改為預設 10（更穩定）還是維持 20？

---

**請確認此計畫後，再開始實施。**
