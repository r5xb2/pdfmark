# 改善計畫：HTML 表格品質警告偽陽性修正

**文件版本：** 1.0  
**建立日期：** 2026-05-19  
**問題追蹤：** HTML 表格結構檢查器（`_check_html_tables()`）對所有 datasheet 轉換產生品質警告  

---

## 1. 問題描述

### 1.1 現象

在本次 session 加入 `_check_html_tables()` 後，所有 9 份已轉換 datasheet 均觸發品質警告，警告率 9/9（100%）。使用者進行任何 datasheet 轉換後均會看到品質警告，無論轉換品質實際好壞。

### 1.2 品質警告來源分析

| 偵測機制 | 觸發率 | 原因 |
|---------|--------|------|
| 幻覺字串偵測（`_HALLUCINATION_PATTERNS`） | 0/9（0%） | 正常，未觸發 |
| HTML 表格結構檢查（`_check_html_tables()`） | 9/9（100%） | **本次問題來源** |

各檔案問題數（當前版本 vs 修正後預估）：

| Datasheet | 當前檢查器（表格數） | Rowspan 修正後 |
|-----------|------------------|--------------|
| 2650 NVMe | 10 | 8 |
| 3610 NVMe | 6 | 5 |
| 4600 NVMe | 7 | 4 |
| BG6 KBG6 | 40 | 26 |
| BM9C1a | 16 | 10 |
| BM9H1 | 18 | 11 |
| SN5100 | 10 | 5 |
| SN8050 | 13 | 8 |
| UG1 | 51 | 25 |

---

## 2. 根本原因分析

### 2.1 主要根因：Rowspan 未補償（偽陽性）

HTML `<table>` 規格中，`rowspan="N"` 表示該儲存格視覺上跨 N 行，但 HTML 原始碼中**後續 N-1 行不會補上佔位的 `<td>`**。這是正確的 HTML 行為。

Marker 在將 PDF 轉換為 Markdown 時，輸出帶有 `rowspan` 屬性的 HTML 表格，格式完全符合規範：

```html
<!-- PDF 原始表格：第1欄「0」垂直合併 6 行 -->
<tr><td rowspan="6">0</td><td>31:8</td><td>Reserved</td><td></td></tr>   ← 4 欄
<tr>                       <td>7:4</td> <td>PLN Pulse Width</td><td>...</td></tr>  ← 只有 3 個 <td>
<tr>                       <td>3</td>   <td>Reserved</td>       <td></td></tr>
...（後續 3 行相同）
```

**當前 `_count_html_row_cols()` 完全不處理 rowspan：**
- 第 1 行：計算 4 欄（正確）
- 第 2～6 行：計算 3 欄（被標記為錯誤，但實際上是正確 HTML）
- 結果：5 個有效行全部觸發「欄數不一致」警告

技術型 datasheet（NVMe register table、pin table）幾乎每個表格都使用 rowspan，因此**幾乎每份文件的每個 register 表格都被誤報**。

### 2.2 次要根因：仍有真正的欄數不一致問題

部分警告是**真陽性**（True Positive）——轉換過程確實遺失了表格資料：

| 類型 | 範例（BM9C1a） | 原因 |
|------|------------|------|
| Header 欄數少於資料欄 | Line 119: header 2 欄，資料 3 欄 | marker 合併了 header 欄 |
| 資料行欄數不足 | Line 999: 期望 6 欄，實際 2 欄 | marker 未完整還原複雜表格結尾 |
| colspan 造成行欄數異常 | Line 591: 期望 4 欄，實際 8 欄 | 複雜寄存器圖解表格重排失敗 |

---

## 3. 問題分類

```
當前品質警告
├── 偽陽性（False Positive）── 約 30~50%
│   └── 原因：rowspan 造成後續行 <td> 數少於 header
│       → 正確 HTML 行為，不應警告
│
└── 真陽性（True Positive）── 約 50~70%
    ├── Header 欄數與資料欄數不符（marker 重建錯誤）
    ├── 表格末尾行資料丟失
    └── 複雜 colspan+rowspan 重疊造成行錯亂
```

> **注意：** 即使修正 rowspan 偽陽性後，仍有真正的欄數不一致問題。但由於這些問題的根本原因是 PDF→HTML 轉換引擎（Marker）的重建能力限制，並非 PdfMark 應用程式本身的問題，需要另行評估是否要警告使用者。

---

## 4. 改善選項分析

### 選項 A：修正 `_check_html_tables()` 加入 Rowspan 追蹤（建議）

**做法：** 在逐行掃描時，用一個 dict 追蹤哪些欄位目前被上方的 rowspan 佔用，計算「有效欄數 = 實際 `<td>` 數 + rowspan 佔用數」。

```python
def _count_html_row_cols_with_carryover(rows):
    """模擬 HTML table render，傳回每行的有效欄數列表。"""
    carryover = {}   # {col_slot: remaining_rows}
    results = []
    for row_html in rows:
        # 計算本行之前仍有效的 rowspan 佔用
        carryover_count = len([s for s, c in carryover.items() if c >= 1])
        cells = list(_HTML_CELL_RE.finditer(row_html))
        raw_cols = sum(
            int(_HTML_COLSPAN_RE.search(m.group(1)).group(1))
            if _HTML_COLSPAN_RE.search(m.group(1)) else 1
            for m in cells
        )
        effective = raw_cols + carryover_count
        # 更新下一行的 carryover
        new_carryover = {slot: cnt - 1 for slot, cnt in carryover.items() if cnt > 1}
        slot = 0
        for m in cells:
            while slot in new_carryover:
                slot += 1
            rs = _HTML_ROWSPAN_RE.search(m.group(1))
            if rs and int(rs.group(1)) > 1:
                new_carryover[slot] = int(rs.group(1)) - 1
            slot += 1
        carryover = new_carryover
        results.append(effective)
    return results
```

**優點：**
- 正確消除 rowspan 偽陽性
- 仍能偵測真正的欄數不一致（如 header 欄數少）
- 比例可從 40 個問題降至 26 個（BG6），51 個降至 25 個（UG1）

**缺點：**
- 邏輯稍複雜
- 槽位追蹤（slot tracking）在 colspan + rowspan 交叉時有邊界情況
- **修正後各檔案仍有 4～26 個表格有問題** → 仍會觸發品質警告，只是數量較少

**預估效果：** 減少約 30～50% 的誤報，但無法完全消除品質警告。

---

### 選項 B：加入「問題行比例」門檻（建議與選項 A 合併）

**做法：** 只有當一個表格中**超過 X% 的行**欄數不一致時才警告，少量不一致行視為轉換噪音。

```python
# 例如：一個表格中壞行占比 > 20% 才警告
_HTML_TABLE_BAD_ROW_RATIO_THRESHOLD = 0.20
```

**優點：**
- 過濾「一個表格只有 1～2 行輕微偏差」的情況
- 降低總體警告量

**缺點：**
- 可能漏掉只有少數行但資料重要的真正問題

---

### 選項 C：暫時停用 HTML 表格結構檢查（不建議）

**做法：** 從 `_check_table_structure()` 移除 `_check_html_tables()` 呼叫。

**優點：** 立刻消除所有誤報。

**缺點：**
- 完全放棄本次實作的偵測能力
- 真正的表格結構問題無法被偵測

---

### 選項 D：改變警告層級（中期方案）

**做法：** 區分兩種嚴重程度：
- `WARNING`（現有）：**Header 欄數與資料欄數不符**（高信度真陽性）
- `INFO`（新增）：**部分資料行欄數不一致**（可能偽陽性）

---

## 5. 建議實施計畫

### Phase 1：修正核心演算法（修正偽陽性）

**目標：** 消除 rowspan 偽陽性，讓檢查器只報告真正的問題。

**工作項目：**

| # | 工作 | 影響範圍 |
|---|------|--------|
| 1.1 | 在 `converter.py` 加入 `_HTML_ROWSPAN_RE` 常數 | converter.py |
| 1.2 | 新增 `_count_effective_cols_per_row(rows)` 函式，實作 rowspan 追蹤 | converter.py |
| 1.3 | 修改 `_check_html_tables()` 使用新函式取代舊的逐行 `_count_html_row_cols()` | converter.py |
| 1.4 | 加入壞行比例門檻（`_HTML_TABLE_BAD_ROW_RATIO_THRESHOLD = 0.20`） | converter.py |
| 1.5 | 更新受影響的測試案例（`TestHTMLTableStructureCheck`） | test_converter.py |
| 1.6 | 補充新的 rowspan 相關測試案例 | test_converter.py |

**驗收標準：** 執行測試後 166+ 個測試全部通過；對 9 份 datasheet 執行品質檢查，確認僅真正有問題的表格被標記。

---

### Phase 2：評估剩餘真陽性（討論後決定）

在 Phase 1 實施後，重新統計各檔案剩餘警告數量，判斷：

1. 剩餘警告是否為使用者有意義的資訊？
2. 是否需要在 UI 端提供更詳細的說明（「表格重建不完整」）？
3. 是否需要針對特定 PDF 版型調整門檻？

---

### Phase 3：SDD 更新

- 版本號從 2.1 升至 2.2
- 更新 `_check_html_tables()` 函式說明
- 新增 rowspan 追蹤邏輯說明
- 更新測試案例計數

---

## 6. 風險評估

| 風險 | 機率 | 影響 | 對策 |
|------|------|------|------|
| Rowspan 槽位追蹤在 colspan+rowspan 交叉時出錯 | 中 | 低（頂多仍有偽陽性） | 加強邊界測試 |
| Phase 1 後部分真陽性仍被忽略（比例門檻過高） | 低 | 中 | 可調整門檻為 10% |
| 修改後測試需要更新 | 確定 | 低 | 已規劃於 1.5/1.6 |

---

## 7. 不在此計畫範圍內

- 修改 Marker 引擎本身的 HTML 輸出邏輯
- 對 `rowspan` 遺失資料進行自動補全
- 針對具體 datasheet（BM9C1a Table 7 MTBF）的個別問題修正

---

## 附錄：各 Datasheet 問題統計（2026-05-19）

### 當前 vs 預估修正後（按表格數計）

```
Datasheet   | 當前 | rowspan修正 | 建議門檻後(估)
2650        |  10  |     8       |   3~5
3610        |   6  |     5       |   2~3
4600        |   7  |     4       |   1~2
BG6         |  40  |    26       |  10~15
BM9C1a      |  16  |    10       |   4~6
BM9H1       |  18  |    11       |   4~6
SN5100      |  10  |     5       |   2~3
SN8050      |  13  |     8       |   3~4
UG1         |  51  |    25       |  10~15
```

> 最終「建議門檻後」數字需在 Phase 1 實施後實測確認。
