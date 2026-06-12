# 改善計畫：MD 後處理字元正規化 + 設定恢復預設值

**版本**：1.0  
**日期**：2026-05-20  
**狀態**：已確認，實施中

---

## 一、分析結論

| 項目 | 分析結論 | 建議 |
|------|---------|------|
| (1) 單位/字元正規化 | ✅ 已確認 bug（U+0410 Cyrillic А、`PCle`），`converter.py` 無後處理 | **導入** |
| (2) 缺失標題注入 | ⚠️ 部分源自 PDF 本身重複編號；meta→MD 位置對應複雜脆弱 | **延後** |
| (3) colspan/rowspan 修復 | 偵測已完整；data values 已驗證 100% 正確；自動修復風險高 | **不導入** |
| (5) 設定恢復預設值 | `DEFAULT_SETTINGS` 已存在，只缺 API endpoint + UI 按鈕 | **導入** |

---

## 二、項目 1：MD 後處理字元正規化

### 2.1 問題確認

| 問題 | 位置 | 根因 | 影響 |
|------|------|------|------|
| Cyrillic А (U+0410) 取代 Latin A | `2650_nvme_ssd_ASUS.md` line 742，Inrush current 單位 | PDF 字體編碼錯誤 | AI 讀取單位時字串比對失敗 |
| `PCle` 取代 `PCIe` | `2650_nvme_ssd_ASUS.md` line 1129，Signal Description 欄 | OCR 字母 I 辨識成 l | 關鍵詞搜尋失敗、spec 抽取誤判 |

### 2.2 實作方案

新增兩個模組級常數與一個函式到 `converter.py`：

```python
_CHAR_NORMALIZATION_MAP: dict[str, str] = {
    '\u0410': 'A',  # Cyrillic А → Latin A (confirmed: PDF font encoding error)
    '\u0412': 'B',  # Cyrillic В → Latin B (preventive)
    '\u0421': 'C',  # Cyrillic С → Latin C (preventive)
    '\u0415': 'E',  # Cyrillic Е → Latin E (preventive)
    '\u041a': 'K',  # Cyrillic К → Latin K (preventive)
    '\u041c': 'M',  # Cyrillic М → Latin M (preventive)
    '\u041e': 'O',  # Cyrillic О → Latin O (preventive)
    '\u0420': 'R',  # Cyrillic Р → Latin R (preventive)
    '\u0422': 'T',  # Cyrillic Т → Latin T (preventive)
    '\u0425': 'X',  # Cyrillic Х → Latin X (preventive)
}

_WORD_NORMALIZATION_PATTERNS: list[tuple] = [
    (re.compile(r'\bPCle\b'), 'PCIe'),  # OCR misread: capital I → lowercase l
]

def _normalize_md_chars(output_path: str) -> int:
    """Replace known bad characters/words in .md files under output_path.
    Returns total number of substitutions made.
    """
```

呼叫位置：`_run_conversion()` 內，`task.status = "completed"` 後，quality warnings 之後。

防護設計：
- 只改 `.md`，不碰 `_meta.json` 或其他格式
- Char-level 替換限「外觀相同的 Cyrillic 字母→Latin」，不通用 transliterate
- Word-level 用 `\b` word boundary，`PCle` 不會誤改 `cable`

### 2.3 mineru_converter.py

相同函式，呼叫點在 MinerU 的 `_run_conversion()` 完成後（與 Marker 相同位置）。  
函式定義只在 `converter.py`，`mineru_converter.py` import 使用。

### 2.4 成功驗證標準

```
Step 1: pytest tests/test_converter.py -k normalize → 5 tests pass
Step 2: python3 -c "
  with open('converted/2650_nvme_ssd_ASUS/2650_nvme_ssd_ASUS.md') as f:
      c = f.read()
  assert '\u0410' not in c
  assert 'PCle' not in c
  print('OK')
"
```

### 2.5 新增測試（5 個）

| 測試 ID | 名稱 | 內容 |
|---------|------|------|
| T-HQ-NORM-01 | `test_cyrillic_A_replaced` | 含 U+0410 的 .md → 全部替換為 Latin A |
| T-HQ-NORM-02 | `test_PCle_replaced` | 含 `PCle` → 替換為 `PCIe` |
| T-HQ-NORM-03 | `test_no_false_positive` | `cable`、已正確的 `PCIe` 不被修改 |
| T-HQ-NORM-04 | `test_returns_count` | 回傳正確替換數量 |
| T-HQ-NORM-05 | `test_no_md_returns_zero` | output_path 無 .md 時回傳 0，不報錯 |

---

## 三、項目 5：設定恢復預設值

### 3.1 問題確認

`POST /api/config` 可儲存任意設定，但無一鍵恢復機制。誤調後只能手動刪除 `settings.json`。

### 3.2 實作方案（4 處改動）

#### A. `config_manager.py` — 新增 `reset_to_defaults()` 方法

```python
def reset_to_defaults(self) -> dict:
    """Overwrite settings.json with DEFAULT_SETTINGS and return the new config."""
    self._config = copy.deepcopy(DEFAULT_SETTINGS)
    self.save()
    return copy.deepcopy(self._config)
```

#### B. `app.py` — 新增端點 `POST /api/config/reset`

```python
@app.route("/api/config/reset", methods=["POST"])
def reset_config():
    cfg = config_manager.reset_to_defaults()
    return jsonify({"status": "ok", "config": cfg})
```

#### C. `templates/index.html` — 在「儲存設定」按鈕旁新增按鈕

```html
<button id="btnResetConfig" class="btn btn-outline-warning btn-sm ms-2"
        onclick="resetConfig()">恢復預設值</button>
```

#### D. `static/js/app.js` — 新增 `resetConfig()` 函式

```javascript
function resetConfig() {
  if (!confirm('確定要恢復所有設定為預設值嗎？此操作無法復原。')) return;
  fetch('/api/config/reset', { method: 'POST' })
    .then(r => r.json())
    .then(data => { applyConfig(data.config); showToast('設定已恢復為預設值', 'success'); });
}
```

### 3.3 成功驗證標準

```
Step 1: pytest tests/test_app.py -k reset_config → 2 tests pass
Step 2: 瀏覽器點「恢復預設值」→ confirm → UI 所有欄位恢復初始值
Step 3: cat settings.json | python3 -m json.tool → 等同 DEFAULT_SETTINGS
```

### 3.4 新增測試（2 個）

| 測試 ID | 名稱 | 內容 |
|---------|------|------|
| T-APP-RESET-01 | `test_reset_config_returns_defaults` | POST /api/config/reset → 200，body.config == DEFAULT_SETTINGS |
| T-APP-RESET-02 | `test_reset_config_persists` | reset 後 GET /api/config → 同 DEFAULT_SETTINGS |

---

## 四、項目 2 延後理由

- PDF 本身 Table 2 重複編號（22×30 性能表與 Standard LBA Settings 同號）→ 非轉換 bug
- meta.json block.title → MD HTML table 位置對應需要複雜解析，邊際情況多
- 建議：字元正規化上線、後處理架構確認穩定後再評估

## 五、項目 3 不導入理由

- `_count_effective_cols_per_row()` + 20% bad-row 閾值偵測已完整
- 22 張表格 data values 全部驗證正確（100%）
- colspan header 視覺合併缺失僅影響美觀，自動修復有破壞正確表格的風險

---

## 六、實施順序

```
1. ✅ 確認計畫
2. ⬜ 字元正規化：converter.py + mineru_converter.py + 5 tests
3. ⬜ 設定恢復：config_manager.py + app.py + index.html + app.js + 2 tests
4. ⬜ 更新 SDD v2.3 + TDD v1.3
```

預估改動量：`converter.py` +~25 行、`mineru_converter.py` +~3 行、`config_manager.py` +6 行、`app.py` +5 行、`index.html` +1 行、`app.js` +8 行、測試 +7 個。
