# Ollama + Marker-PDF 整合方案分析與計畫

> 版本: 1.0 | 日期: 2026-04-17 | 狀態: 待審核

---

## 1. 背景與目標

### 1.1 問題描述
使用者先前嘗試使用 Ollama 搭配 marker-pdf 進行含大量圖片的 PDF 轉換，但遇到「非常久都無法轉換完成」的問題。經深入分析後發現兩個核心問題。

### 1.2 目標
找出 Ollama 與 marker-pdf 的最佳組合方案，使影像型 PDF 能透過本地 LLM 獲得更好的轉換品質（圖片描述、表格辨識、公式處理等）。

---

## 2. 環境資訊

| 項目 | 規格 |
|------|------|
| GPU | NVIDIA RTX 5090 Laptop GPU, 24GB VRAM |
| OS | Pop!_OS 22.04 LTS |
| marker-pdf | 1.10.2 |
| Ollama | 最新版本，執行於 localhost:11434 |
| Python | 3.10.12 (venv) |

### 2.1 已安裝的 Ollama 模型

| 模型 | 大小 | 視覺能力 | 結構化輸出 | 適用性 |
|------|------|----------|------------|--------|
| qwen2.5vl:latest | 6.0GB | ✅ 支援 | ✅ 支援 | **✅ 推薦** |
| gemma4:e4b | 9.6GB | ✅ 支援 | ✅ 支援 | ✅ 可用（較慢） |
| qwen3-vl:latest | 6.1GB | ✅ 支援 | ❌ 不支援 `format` schema | ❌ 不相容 |
| qwen3.5:27b | 17GB | ❌ 純文字 | ✅ 支援 | ❌ 無視覺 |

---

## 3. 根因分析

### 3.1 問題一：JSON Schema `$ref` 未解析（嚴重性：Critical）

**現象**：marker 呼叫 Ollama 的 `/api/generate` 時，所有包含巢狀 Pydantic 模型的 LLM processor 都會收到 HTTP 500。

**根因**：marker 的 `OllamaService.__call__()` 從 Pydantic 的 `model_json_schema()` 只取出 `properties` 和 `required`，但丟棄 `$defs` 區段。當 schema 包含巢狀模型（如 `SectionHeaderSchema` 引用 `BlockSchema`）時，`properties` 中的 `$ref: "#/$defs/BlockSchema"` 無法解析，Ollama 回報 `"invalid JSON schema in format"`。

**受影響的 Processor**：任何使用巢狀 Pydantic schema 的 LLM processor（至少包含 `LLMSectionHeaderProcessor`、`LLMTableProcessor` 等）。

**marker 原始碼位置**：
```python
# marker/services/ollama.py（行 48-53）
schema = response_schema.model_json_schema()
format_schema = {
    "type": "object",
    "properties": schema["properties"],    # ← 取出 properties
    "required": schema["required"],         # ← 取出 required
    # ❌ 遺漏了 "$defs" — 導致 $ref 無法解析
}
```

**驗證結果**：
```
[OLLAMA_DEBUG] status=500, body={"error":"invalid JSON schema in format"}
```

### 3.2 問題二：請求無 timeout（嚴重性：Medium）

**現象**：當 Ollama 推論卡住時，marker 的 `requests.post()` 無限等待。

**根因**：`OllamaService` 的 `requests.post()` 未傳入 `timeout` 參數。

### 3.3 問題三（已確認非根因）：VRAM 衝突

先前假設 surya 模型（~15GB）與 Ollama 視覺模型競爭 VRAM 導致 500 錯誤。

**實際驗證結果**：修復 `$ref` schema 後，RTX 5090 24GB 可以同時容納 surya 模型 + Ollama qwen2.5vl，Ollama 自動進行部分 GPU offload（24/29 層在 GPU）。

---

## 4. 效能測試結果

### 4.1 端對端轉換測試（2 頁 pynvme_flyer.pdf）

| 配置 | 總時間 | LLM 時間 | 備註 |
|------|--------|----------|------|
| 無 LLM | 9.5s | 0s | 基線 |
| qwen2.5vl + GPU（自動） | **17.2s** | **7.85s** | ✅ 推薦方案 |
| gemma4:e4b + GPU（自動）| 20.9s | 11.72s | 較慢 |
| qwen2.5vl + CPU-only | 81.6s | 71.9s | 備用方案 |
| gemma4:e4b + CPU-only | ~190s+ | ~180s | 不實用 |

### 4.2 獨立 Ollama 推論測試

| 模型 | 模式 | 圖片描述時間 | 結構化輸出 |
|------|------|-------------|-----------|
| qwen2.5vl | GPU | ~10.2s | ✅ |
| gemma4:e4b | GPU | ~4.1s | ✅ |
| qwen2.5vl | CPU | ~33s | ✅ |
| gemma4:e4b | CPU | ~180s | ✅ |

### 4.3 大型 PDF 時間估算

marker 有 11 個 LLM processor，實際觸發數量取決於 PDF 內容：
- **純文字 PDF**：僅 SectionHeaderProcessor，每次 LLM 呼叫 ~8s，影響較小
- **含表格/圖片 PDF**：TableProcessor + ImageDescProcessor + SectionHeaderProcessor 等，每頁可能 3-5 次 LLM 呼叫
- **估算**：50 頁含豐富內容的 PDF，LLM 模式約需 15-25 分鐘（GPU）、2-4 小時（CPU-only）

---

## 5. 解決方案

### 5.1 建立自訂 `OllamaService`

在專案中建立 `ollama_service.py`，繼承 marker 的 `OllamaService` 並修復以下問題：

1. **`$ref` 解析**：遞迴內聯 `$defs` 引用
2. **Timeout**：傳入可設定的 timeout 給 `requests.post()`
3. **num_gpu 選項**：支援強制 CPU-only 或指定 GPU 層數

```python
# ollama_service.py（概念設計）
class PdfmarkOllamaService(BaseOllamaService):
    def __call__(self, prompt, image, block, response_schema, ...):
        schema = response_schema.model_json_schema()
        defs = schema.get("$defs", {})
        format_schema = _resolve_refs({
            "type": "object",
            "properties": schema["properties"],
            "required": schema["required"],
        }, defs)
        
        payload = { "model": ..., "format": format_schema, ... }
        if num_gpu >= 0:
            payload["options"] = {"num_gpu": num_gpu}
        
        response = requests.post(url, json=payload, timeout=req_timeout)
```

### 5.2 更新 `config_manager.py`

- 新增 Ollama 設定欄位：`num_gpu`（預設 -1，即自動）
- 將 Ollama 的 service path 指向 `ollama_service.PdfmarkOllamaService`
- 預設模型改為 `qwen2.5vl:latest`
- `max_concurrency` 設為 1（本地 Ollama 不宜並行）
- `timeout` 設為 120 秒

### 5.3 更新 `converter.py`

- 將 `OLLAMA_NUM_GPU_LAYERS` 環境變數加入 subprocess 環境
- 確保 `PYTHONPATH` 包含專案根目錄，使自訂 module 可被 marker 載入

### 5.4 更新 `settings.json` 預設值

```json
{
  "llm": {
    "enabled": false,
    "provider": "ollama",
    "max_concurrency": 1,
    "ollama": {
      "base_url": "http://localhost:11434",
      "model": "qwen2.5vl:latest",
      "timeout": 120,
      "num_gpu": -1
    }
  }
}
```

### 5.5 前端 UI 調整

- 在 LLM 設定區新增 `num_gpu` 控制（下拉選單：自動 / CPU-only / 自訂層數）
- 新增 Ollama 連線測試按鈕
- LLM 模式啟用時，顯示預估時間增加的提示

---

## 6. 實作順序

| 步驟 | 內容 | 檔案 |
|------|------|------|
| 1 | 建立 `ollama_service.py` — 自訂 OllamaService | `ollama_service.py` |
| 2 | 更新 `config_manager.py` — 支援新設定欄位 | `config_manager.py` |
| 3 | 更新 `converter.py` — PYTHONPATH + 環境變數 | `converter.py` |
| 4 | 更新 `settings.json` — 預設值 | `settings.json` |
| 5 | 更新前端 — num_gpu 控制 + 連線測試 | `templates/index.html`, `static/js/app.js` |
| 6 | 新增測試 | `tests/test_ollama_service.py` |
| 7 | 更新 SDD v1.2 | `docs/SDD.md` |
| 8 | 建立 TDD | `docs/TDD.md` |

---

## 7. 風險與限制

| 風險 | 影響 | 緩解策略 |
|------|------|----------|
| marker 更新覆蓋 OllamaService | 無影響，因為我們用自訂 class | 無需額外處理 |
| marker 更改 LLM service 介面 | 自訂 class 可能崩潰 | pip freeze 鎖定版本 |
| Ollama 推論時間過長 | 大型 PDF 轉換耗時數十分鐘 | timeout 機制 + 前端提示 |
| VRAM 不足（非 RTX 5090 環境） | Ollama 載入失敗 | num_gpu=0 自動降級至 CPU |
| qwen2.5vl 不支援特定語言 | 部分 PDF 內容辨識不佳 | 可切換其他模型 |

---

## 8. 結論與建議

### 推薦方案
- **模型**：`qwen2.5vl:latest`（6GB，最佳速度/品質平衡）
- **執行模式**：GPU 自動（RTX 5090 24GB 完全足夠同時跑 surya + Ollama）
- **並行數**：`max_concurrency=1`
- **核心修復**：建立自訂 `PdfmarkOllamaService` 解決 `$ref` schema 問題

### 預期效果
- 簡單 PDF：無 LLM ~10s → 有 LLM ~17s（+70%）
- 複雜影像 PDF：顯著改善表格結構、圖片描述、公式辨識品質
- 自動降級：VRAM 不足時可切換 CPU-only 模式
