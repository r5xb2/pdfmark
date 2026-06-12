# 改善計畫：Micron 4600 NVMe SSD Datasheet 轉換品質

> **狀態：待審核** — 所有改動需經人工確認後方可實施。  
> **建立日期：** 2026-05-05  
> **目標文件：** `4600_nvme_ssd_datasheet_revC_ASUS.md`  
> **已排除方案：** glm-ocr LLM 模式（實測結果更差）、disable_llb（無顯著改善）

---

## 1. 已確認的品質問題

| # | 問題類型 | 位置（行） | 原始錯誤內容 | 正確應為 |
|---|---------|-----------|------------|---------|
| P1 | ToC 標題重複 | 行 102 | `Physical ConfigurationPhysical Configuration` | `Physical Configuration` |
| P2 | 水印洩漏為標題 | 行 104 | `# NDA Customers Only` | （應刪除） |
| P3 | SMART 表格標題 OCR 錯亂 | 行 624 | `SWART/TICATET TITLOTTIALISTI (LOG TACTITICE OZIT)` | `SMART/Health Information (Log Identifier 02h)` |
| P4 | 字詞無空格連接 | 行 485 | `Bit8=0thecontrollerdoesnotsupporttheSetCopycommand` | `Bit 8=0 the controller does not support the Set Copy command` |
| P5 | 跨頁表格標題重複 | 全文多處 | `# 4600 PCIe NVMe NAND Flash SSD [章節名]` | 頁眉文字不應成為 heading |

**整體評估：**  
- 大部分技術數值表格（Performance、LBA、TBW、Power、SMART 內容行、Signal Assignments、M.2 Dimensions）轉換**正確**。  
- 問題集中於：**版面偵測錯誤**（頁眉被識別為標題）、**圖片中的裝飾性文字 OCR 失敗**（SMART 表頭）。  
- 先前分析中的 `John Doe / First Name` 假資料在**目前最佳版本中已不存在**，為上次轉換的偶發性問題。

---

## 2. 根本原因分析

### 2.1 問題 P1：ToC 標題重複（`Physical ConfigurationPhysical Configuration`）

**成因：** Marker 的 Layout 模型將 PDF 頁眉（page header，固定印在每頁右上角的 `Physical Configuration`）與當頁的章節標題**合併辨識為同一個 heading block**。由於此頁眉出現在每頁，但只有章節首頁的 heading 才是真實標題，Layout 模型未能區分。

**根本原因：**
- Marker 的 `LayoutBuilder` 依賴 surya 版面偵測，尚未對重複頁眉做特殊處理。
- `highres_image_dpi=300` 讓頁眉與標題的像素位置非常接近，更容易被視為同一個 block。

### 2.2 問題 P2：水印洩漏（`NDA Customers Only`）

**成因：** 此文件在每頁底部印有 `NDA Customers Only` 版權水印（灰色小字）。Marker 的 OCR 將其識別為文字，且 layout 模型將其歸類為標題層級。

**根本原因：**
- 水印文字出現在固定 y 座標（頁面底部），但 layout 分類器沒有過濾「固定位置重複出現的文字」的機制。
- PDF 文字層（text layer）可能已包含此文字，`force_ocr=false` 時直接讀取文字層，無法過濾水印。

### 2.3 問題 P3：SMART 表格標題 OCR 嚴重錯誤

**成因：** `SMART/Health Information (Log Identifier 02h)` 表格的**標題行**在 PDF 中採用特殊裝飾性字型（加粗、全大寫、含特殊框線）。OCR 模型（surya）在高 DPI 圖像上讀取此類字型時出現嚴重字元誤判。

**根本原因：**
- `highres_image_dpi=300` 產生的 3× 放大圖像，讓字型的筆畫與邊框元素重疊，導致 surya 的文字辨識錯誤。
- OCR 結果的 confidence score 不夠高，但 Marker 仍使用此輸出而未標記為低品質。

### 2.4 問題 P4：字詞無空格連接

**成因：** 在某些 Identify Controller 欄位的描述中，多行文字在合併時失去空格。

**根本原因：**
- `TableProcessor` 在合併跨行的表格儲存格文字時，未在行尾加入空格。
- 此為 Marker library 的已知缺陷（upstream issue）。

### 2.5 問題 P5：頁眉重複出現為 heading

**成因：** 每頁的「4600 PCIe NVMe NAND Flash SSD [章節名]」在 PDF 中是頁眉（running header）。Marker 未過濾重複的頁眉文字，直接輸出為 markdown 標題。

**根本原因：** 同 P1，Layout 模型無頁眉過濾邏輯。

---

## 3. 改善策略清單

### 策略 A：後處理清理腳本（Post-processing Script）

**類型：** 新增後處理程式碼（`postprocess.py`）  
**風險：** 低（不影響轉換流程，僅在輸出後修正）  
**效果預期：** P1、P2、P5 完全修正；P3 標題錯誤修正；P4 部分改善  
**需要開發：** 是（約 100–150 行 Python）  

**具體修正規則：**

| 規則 | 對應問題 | 方法 |
|------|---------|------|
| 移除重複標題頁眉 | P1、P5 | regex 比對 `^# 4600 PCIe NVMe NAND Flash SSD` 的重複行，與下一行標題合併時刪除 |
| 移除水印標題 | P2 | 刪除 `^# NDA Customers Only$` 行（也包含 `## NDA...`） |
| 修正 SMART 表頭 | P3 | 以 regex 比對 `SWART.*TITLOTTIALISTI.*LOG.*OZIT` 並替換為正確文字 |
| ToC 標題去重 | P1 | 比對 `([A-Z][a-zA-Z ]+)\1` 型態的字串並去重 |
| 字詞加空格 | P4 | 在 camelCase/大小寫轉換點插入空格（需謹慎，避免破壞技術名詞） |

**不適合的清理（勿做）：**
- 不修改技術數值表格內容（可能引入新錯誤）
- 不處理 `<math>` 標籤（已正確轉換）

---

### 策略 B：降低 highres_image_dpi（300 → 192）

**類型：** 參數調整（`settings.json`）  
**風險：** 中（可能影響 OCR 正確率，需重新轉換驗證）  
**效果預期：** 可能緩解 P3（SMART 表頭 OCR 錯誤），因為降低 DPI 可減少字型筆畫與邊框重疊  
**需要開發：** 否（修改 `settings.json` 即可）  

**設定變更：**
```json
"performance": {
  "highres_image_dpi": 192
}
```

**風險說明：** DPI 從 300 降至 192 可能使精細表格（如 Signal Assignments 的多欄表格）品質下降。需對比驗證。

---

### 策略 C：啟用 force_ocr

**類型：** 參數調整（`settings.json`）  
**風險：** 中高（大幅改變轉換方式，所有頁面強制 OCR，速度減慢 2–3×）  
**效果預期：** 可能改善 P2（水印）、P5（頁眉），因為純 OCR 不讀 PDF text layer，layout 分類有機會不同  
**需要開發：** 否

**設定變更：**
```json
"general": {
  "force_ocr": true
}
```

**風險說明：** 目前文件有良好的 PDF text layer（技術數值正確），強制 OCR 可能使精確的十六進位數值（如 `01090000h`）產生 OCR 誤判。

---

### 策略 D：啟用 LLM 頁面修正（Google Gemini）

**類型：** LLM 設定啟用（`settings.json`）  
**風險：** 中（需 API key，有呼叫費用，速度較慢）  
**效果預期：** P3 SMART 表頭可由 LLM 修正；P4 字詞空格可修正；P1、P2、P5 若 prompt 正確可修正  
**需要開發：** 需調整 `page_correction_prompt`

**設定變更：**
```json
"llm": {
  "enabled": true,
  "provider": "google_gemini",
  "processors": {
    "llm_page_correction": true,
    "llm_table_merge": false,
    "llm_image_description": false,
    "page_correction_prompt": "<見下方優化 prompt>"
  }
}
```

**優化 page_correction_prompt（專為技術規格書設計）：**
```
Task: Review and correct the extracted Markdown text from a hardware datasheet page.

Rules:
1. Fix OCR errors in table headers and technical terms (e.g. corrupted ALL-CAPS headers in register/SMART tables).
2. Remove repeated page headers in the format "4600 PCIe NVMe NAND Flash SSD [Section Name]" that appear as headings — they are running headers, not section titles.
3. Remove watermark lines: "NDA Customers Only".
4. Fix word spacing: add spaces between concatenated words in technical descriptions (e.g. "thecontrollerdoes" → "the controller does").
5. Do NOT change hex values (0xNN, NNh), register names, bit field descriptions, or table cell values.
6. Do NOT add content not visible in the original. If no corrections are needed, output "no_corrections".
```

**注意：** 此策略速度較慢（需 API 呼叫），且 Google Gemini API key 已在 settings.json 中設定（請確認有效）。

---

### 策略 E：擴充 HALLUCINATION_PATTERNS 偵測清單

**類型：** 程式碼修改（`converter.py`）  
**風險：** 極低（僅影響品質警告，不影響轉換輸出）  
**效果預期：** 使系統能更準確地偵測類似 `John Doe / First Name` 型態的假資料  
**需要開發：** 是（修改 `converter.py` 中的 `HALLUCINATION_PATTERNS`）

**新增偵測模式：**
```python
HALLUCINATION_PATTERNS: frozenset[str] = frozenset([
    # 現有模式 ...
    # 新增：假佔位資料
    "First Name", "Last Name", "John Doe", "Jane Doe",
    "John", "Doe",  # 單字出現在整行時
    "| First Name | Last Name | Age |",
    "| John | Doe | 25 |",
])
```

---

## 4. 建議實驗順序

以下是按風險由低到高、效果由確定到不確定的建議測試順序：

| 步驟 | 策略 | 動作 | 成功標準 |
|------|------|------|---------|
| Step 1 | 策略 E | 擴充幻覺偵測清單 | 日後若出現 John Doe 假資料，系統能警告 |
| Step 2 | 策略 A | 開發並測試後處理腳本 | P1、P2、P3、P5 問題在輸出中消失 |
| Step 3 | 策略 B | 將 highres_image_dpi 改為 192 並重新轉換 | P3 SMART 表頭是否改善（對比 300 DPI 版本） |
| Step 4 | 策略 C | 啟用 force_ocr 並重新轉換 | 水印與頁眉問題是否減少（對比無 force_ocr 版本） |
| Step 5 | 策略 D | 啟用 Google Gemini LLM 頁面修正 | 全面品質提升（最後手段，速度最慢） |

> **注意：** Step 2（後處理腳本）效果最直接且可控，**建議優先實施**，可獨立解決 P1、P2、P3、P5 四個主要問題。

---

## 5. 驗證計畫

### 5.1 驗證指標定義

| 指標 | 計算方式 | 基準值（目前） | 目標值 |
|------|---------|-------------|-------|
| **水印標題數** | grep `NDA Customers Only` 行數 | 1 | 0 |
| **SMART 表頭正確性** | grep 是否含 `SMART/Health Information` | 0（錯誤） | 1（正確） |
| **ToC 重複標題數** | grep `Physical ConfigurationPhysical` 行數 | 1 | 0 |
| **頁眉重複標題** | grep `^# 4600 PCIe NVMe NAND Flash SSD` 行數 | 多行 | ≤ 文件總章節數 |
| **假資料出現次數** | grep `First Name\|John Doe\|SWART/TICATET` 行數 | 2（SMART 錯誤） | 0 |
| **關鍵技術數值保留** | 驗證以下值仍存在 | 正確 | 仍正確 |
| **表格完整性（目視）** | 人工抽查 5 個表格 | 5/5 正確 | 5/5 正確 |

**關鍵技術數值保留清單（需在改善後確認仍正確）：**

| 數值/內容 | 所在章節 | 驗證方式 |
|---------|---------|---------|
| `Gen4 x4` | Performance 表格 | grep |
| `7,200 MB/s` | Sequential Read | grep |
| `0Ah` 命令 OpCode | Commands 表格 | grep |
| `D4h` SMBus 位址 | SMBus 表格 | grep |
| `22.00 mm` × `80.00 mm` | M.2 尺寸表格 | grep |
| `256 bits` AES key | TCG 表格 | grep |
| `Version 2.02` TCG Opal | TCG 表格 | grep |

### 5.2 自動化驗證腳本

改善實施後，使用以下 shell 命令進行快速驗證：

```bash
#!/bin/bash
# 驗證腳本：validate_4600_conversion.sh
FILE="converted/4600_nvme_ssd_datasheet_revC_ASUS/4600_nvme_ssd_datasheet_revC_ASUS.md"

echo "=== 品質問題偵測 ==="
echo -n "P1 ToC重複標題: "; grep -c "Physical ConfigurationPhysical" "$FILE" || echo "0"
echo -n "P2 水印標題: "; grep -c "NDA Customers Only" "$FILE" || echo "0"
echo -n "P3 SMART表頭錯誤: "; grep -c "SWART/TICATET" "$FILE" || echo "0"
echo -n "P3 SMART表頭正確: "; grep -c "SMART/Health Information" "$FILE" || echo "0"
echo -n "假資料(John/FirstName): "; grep -cE "John Doe|First Name|SWART" "$FILE" || echo "0"

echo ""
echo "=== 關鍵技術數值保留確認 ==="
echo -n "Gen4 x4: "; grep -c "Gen4 x4" "$FILE" || echo "缺失!"
echo -n "7200 MB/s: "; grep -cE "7[,.]?200 ?MB/s" "$FILE" || echo "缺失!"
echo -n "SMBus 位址 D4h: "; grep -c "D4h" "$FILE" || echo "缺失!"
echo -n "M.2 寬度 22mm: "; grep -c "22.00" "$FILE" || echo "缺失!"
echo -n "AES 256 bits: "; grep -c "256 bits" "$FILE" || echo "缺失!"
```

### 5.3 人工驗證清單

改善後需人工目視確認以下段落：

- [ ] **目錄（Contents）**：每個章節名稱是否正確，無重複字
- [ ] **Table 18：SMART/Health Information**：表格標題是否正確，內容行是否完整
- [ ] **頁眉文字**：文件中的 `# 4600 PCIe NVMe NAND Flash SSD XXX` 標題是否合理（章節開頭才有，不重複出現）
- [ ] **Table 21：M.2 Dimensions**：4 個容量（512、1024、2048、4096 GB）的尺寸數值是否正確
- [ ] **Identify Controller 描述文字**：bit field 描述是否有空格分隔

### 5.4 版本對比方法

每次實驗完成後，建立新子目錄儲存輸出，並執行對比：

```bash
# 對比幻覺標記數量
for PATTERN in "NDA Customers Only" "SWART/TICATET" "Physical ConfigurationPhysical" "John Doe" "First Name"; do
  echo "=== $PATTERN ==="
  for DIR in converted/*/; do
    MD=$(ls "$DIR"*.md 2>/dev/null | head -1)
    [ -z "$MD" ] && continue
    COUNT=$(grep -c "$PATTERN" "$MD" 2>/dev/null || echo 0)
    echo "  $DIR: $COUNT"
  done
done
```

---

## 6. 已排除方案（勿再嘗試）

| 方案 | 排除原因 |
|------|---------|
| **glm-ocr LLM 模式** | 實測結果更差（用戶確認），產生更多假資料 |
| **disable_llb（停用文字層）** | 與目前版本比較無顯著差異，改善幅度不足 |
| **qwen2.5vl 本地模型** | VRAM 不足（RTX 3070 8GB），與 surya 同跑會 OOM |
| **表格直接人工編輯** | 不可擴展，且本計畫目標為系統性改善 |

---

## 7. 資源需求與風險評估

| 策略 | 開發時間估計 | 計算資源 | API 費用 | 整體風險 |
|------|-----------|---------|---------|---------|
| A（後處理腳本） | 2–4 小時 | 極低 | 無 | 低 |
| B（DPI 調整） | 0 | 中（需重新轉換） | 無 | 低–中 |
| C（force_ocr） | 0 | 高（速度慢 2–3×） | 無 | 中 |
| D（Google Gemini） | 1–2 小時（prompt 調整） | 中 | 有（按頁計費） | 中 |
| E（幻覺偵測擴充） | 0.5 小時 | 極低 | 無 | 極低 |

---

## 8. 實施審核確認清單

> 以下項目需人工逐一確認後，方可實施對應策略：

- [ ] **Step 2（策略 A）** 後處理腳本：確認正規表示式不會誤刪正常技術內容
- [ ] **Step 3（策略 B）** DPI 調整：確認 192 DPI 測試結果優於目前 300 DPI
- [ ] **Step 4（策略 C）** force_ocr：確認 OCR 不劣化十六進位數值的正確性
- [ ] **Step 5（策略 D）** LLM 啟用：確認 Google Gemini API key 有效且費用可接受

---

## 附錄：目前 settings.json 關鍵設定（基準值）

```json
{
  "general": {
    "force_ocr": false,
    "strip_existing_ocr": false,
    "html_tables_in_markdown": true,
    "disable_multiprocessing": true
  },
  "performance": {
    "highres_image_dpi": 300,
    "lowres_image_dpi": 96,
    "layout_batch_size": 8,
    "detection_batch_size": 8,
    "recognition_batch_size": 16,
    "table_recognition_batch_size": 4
  },
  "llm": {
    "enabled": false,
    "provider": "ollama",
    "ollama": {
      "model": "glm-ocr:latest"
    }
  }
}
```
