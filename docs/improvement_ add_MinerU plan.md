# MinerU 雙引擎整合計畫

> 版本: 2.0 | 日期: 2026-05-06 | 狀態: 待審核
> 依據: RTX 5090 Laptop (sm_120) 實機驗證結果，對齊 SDD v1.2 / TDD v1.1

---

## 1. 現況確認（Phase 1 已完成）

| 驗證項目 | 結果 | 備註 |
|----------|------|------|
| `.venv-mineru` 獨立虛擬環境 | ✅ 完成 | 完全隔離，無 PyTorch 版本衝突 |
| `mineru 3.1.6` + `torch 2.9.0+cu128` | ✅ 完成 | RTX 5090 sm_120 compatible |
| `python3.10-dev` 系統套件 | ✅ 完成 | triton `driver.c` 編譯必要條件 |
| Pipeline 模式轉換 | ✅ 驗證 | 35頁, 661行 MD, 38圖, ~45s |
| **Hybrid 模式轉換** | ✅ **驗證** | 35頁, 719行 MD, 39圖, ~58s |
| vLLM FLASH_ATTN backend | ✅ 正常 | sm_120 在 vLLM 0.11.2 完整支援 |
| VLM 模型 VRAM 佔用 | ✅ 量測 | 2.16 GiB（24GiB 內充裕）|
| torch.compile 快取 | ✅ 確認 | 路徑 `~/.cache/vllm/torch_compile_cache/` |

**重要修復紀錄（勿刪）**: Hybrid 失敗的根本原因是 `python3.10-dev` 未安裝（而非 triton/sm_120 問題），修復指令：`sudo apt install python3.10-dev`

---

## 2. 架構決策（最終確認）

### D1: 雙 venv 完全隔離
Marker 在 `.venv`（torch 2.7+cu126）；MinerU 在 `.venv-mineru`（torch 2.9+cu128）。
**無需處理依賴衝突**，兩者完全獨立。

### D2: Subprocess + stdout/stderr tqdm 解析（同 Marker 架構）
`MinerUConverter` 以 subprocess 執行 `.venv-mineru/bin/mineru` CLI，**直接複用** converter.py 現有的 `parse_progress()` 函式解析 tqdm 進度行。

MinerU 的 tqdm 輸出格式與 Marker **完全相同**，現有 `TQDM_PATTERN` regex 可直接使用：
```
Two Step Extraction: 100%|████████| 35/35 [00:45<00:00, 1.30s/it]
Layout Predict: 100%|████████| 35/35 [00:01<00:00, 19.44it/s]
OCR-det: 100%|████████| 47/47 [00:01<00:00, 31.74it/s]
```

**選擇 subprocess（而非 mineru-api 持久服務）的理由**：
- 完全複用現有 `MarkerConverter` 的 FIFO 佇列、watchdog、進度解析架構
- vLLM torch.compile 快取持久化，第一次後暖機從 ~56s 降至 ~2s
- 無需維護額外的 HTTP 服務程序

### D3: 引擎選擇為每請求參數（預設 `marker`）
每個 `POST /api/convert` 請求可攜帶 `engine: "marker" | "mineru"` 與
`backend: "pipeline" | "hybrid-auto-engine"` 參數，覆蓋全域預設值。

### D4: VRAM 管理策略

| 情境 | 行動 | 原因 |
|------|------|------|
| MinerU hybrid 轉換前 | 呼叫 `_unload_ollama_model()` | 避免三者同時滿載（Surya 4GB + VLM 2.16GB + Ollama 8GB > 24GB 邊界） |
| MinerU pipeline 轉換前 | 不需卸載 Ollama | Pipeline 無 VLM，Surya 4GB + Ollama 8GB = 12GB，24GB 充裕 |
| MinerU subprocess 完成後 | VLM 自動釋放 | subprocess 結束即回收 VRAM |
| 引擎由 hybrid → Marker | 無需額外操作 | subprocess 結束後 VRAM 已釋放 |
| VRAM 不足（第二次 hybrid 連續跑）| 清晰錯誤訊息 | 提示「請等前一任務完成後再試」|

---

## 3. 實作計畫

### Phase 2: `mineru_converter.py`（新增檔案）

**職責**：封裝 MinerU 轉換流程，提供與 `MarkerConverter` 相同的外部介面。

#### 3.1 類別設計

```python
class MinerUConverter:
    """MinerU 轉換引擎封裝，透過 subprocess 執行 mineru CLI"""

    STAGE_NAMES = {
        "Two Step Extraction": "VLM 頁面分析",
        "Layout Predict":      "版面偵測",
        "OCR-det":             "文字偵測",
        "OCR-rec Predict":     "文字辨識",
        "MFR Predict":         "數式辨識",
        "Processing pages":    "後處理",
    }

    def __init__(self, config_manager: ConfigManager)
    def enqueue(self, file_path: str, backend: str = "pipeline",
                formula: bool = True, table: bool = True) -> ConversionTask
    def get_task(self, task_id: str) -> ConversionTask | None
    def get_task_dict(self, task_id: str) -> dict | None   # 含 queue_position
    def cancel_task(self, task_id: str) -> bool
    def get_history(self) -> list[dict]
    def get_active_tasks(self) -> list[dict]
    def compress_output(self, task_id: str) -> str | None
    def delete_task(self, task_id: str) -> bool
```

#### 3.2 CLI 指令組裝

```python
def _build_cli_args(self, file_path: str, output_dir: str,
                    backend: str, formula: bool, table: bool) -> list[str]:
    venv_bin = os.path.join(BASE_DIR, ".venv-mineru", "bin", "mineru")
    return [
        venv_bin,
        "-p", file_path,
        "-o", output_dir,
        "-b", backend,
        "-f", "true" if formula else "false",
        "-t", "true" if table else "false",
    ]
```

#### 3.3 進度解析（複用現有邏輯）

```python
from converter import parse_progress, ConversionTask

def _worker(self) -> None:
    while True:
        task = self._queue.get()
        # 若 hybrid，先卸載 Ollama
        if task.backend == "hybrid-auto-engine":
            _unload_ollama_model(base_url, model)
        # 啟動 subprocess，解析 stdout/stderr
        for line in proc.stdout:          # 與 Marker 完全相同的解析邏輯
            p = parse_progress(line)
            if p:
                task.stage = STAGE_NAMES.get(p["stage"], p["stage"])
                task.progress = p["progress"]
                ...
```

#### 3.4 輸出路徑偵測

MinerU 輸出目錄結構：`<output_dir>/<filename>/<backend>/` 或 `<output_dir>/<filename>/`
（需在轉換後用 `os.walk` 找到 `.md` 檔案所在目錄）

#### 3.5 VLM 暖機狀態顯示

首次執行 hybrid 時，vLLM 初始化需 ~56s。此期間解析到的 log 行：
```
Initializing a V1 LLM engine ...
Starting to load model ...
torch.compile takes 12.51 s in total
Capturing CUDA graphs ...
```
→ 將 stage 設為 `"VLM 初始化中（首次需 ~60s）"`, progress 維持 0.05

---

### Phase 3: `config_manager.py` 擴充

在 `DEFAULT_SETTINGS` 新增 `mineru` 區塊：

```python
"mineru": {
    "enabled": True,
    "default_engine": "marker",        # "marker" | "mineru"
    "default_backend": "hybrid-auto-engine",
    "venv_path": ".venv-mineru",       # 相對於 BASE_DIR
    "formula_enable": True,
    "table_enable": True,
    "output_dir": "./converted",
    "max_seconds": 600,                # 轉換最長時間（hybrid 含 warm-up）
    "watchdog_timeout": 120,           # 無輸出允許時間（VLM 推理期間較長）
}
```

新增方法：
- `get_mineru_config() -> dict`
- `get_mineru_venv_bin() -> str`  — 回傳 `.venv-mineru/bin/mineru` 絕對路徑

---

### Phase 4: `app.py` 擴充

1. **延遲初始化** `MinerUConverter`（僅在設定 enabled=True 時建立）：
   ```python
   from mineru_converter import MinerUConverter
   mineru_converter: MinerUConverter | None = None
   if config_manager.get_config().get("mineru", {}).get("enabled"):
       mineru_converter = MinerUConverter(config_manager)
   ```

2. **`POST /api/convert`** 新增引擎路由：
   ```python
   engine = data.get("engine",
       config_manager.get_config().get("mineru", {}).get("default_engine", "marker"))
   backend = data.get("backend",
       config_manager.get_config().get("mineru", {}).get("default_backend", "pipeline"))

   if engine == "mineru" and mineru_converter:
       task = mineru_converter.enqueue(real, backend=backend)
   else:
       task = converter.enqueue(real)         # 現有 Marker 路徑，完全不動
   ```

3. **新增端點**：
   - `GET /api/mineru/status` — 回傳 MinerU 是否可用、venv 是否存在
   - `GET /api/convert/<task_id>/status` — **已存在，無需修改**（相同 ConversionTask 格式）
   - `GET /api/convert/<task_id>/progress` — **SSE 不需修改**

4. **`/api/tasks/active`** — **無需修改**（需合併兩個 converter 的 active tasks）：
   ```python
   all_active = converter.get_active_tasks()
   if mineru_converter:
       all_active += mineru_converter.get_active_tasks()
   return jsonify(all_active)
   ```

---

### Phase 5: 前端 UI 擴充

#### index.html — 引擎選擇器（加入轉換選項區）
```html
<div id="engine-selector" class="mb-3">
  <label class="form-label fw-bold">轉換引擎</label>
  <div class="btn-group w-100" role="group">
    <input type="radio" class="btn-check" name="engine" id="engine-marker" value="marker" checked>
    <label class="btn btn-outline-primary" for="engine-marker">Marker</label>
    <input type="radio" class="btn-check" name="engine" id="engine-mineru" value="mineru">
    <label class="btn btn-outline-success" for="engine-mineru">MinerU</label>
  </div>
</div>

<!-- MinerU 後端選擇（MinerU 選中時才顯示）-->
<div id="mineru-options" class="mb-3 d-none">
  <label class="form-label">MinerU 後端</label>
  <select class="form-select" id="mineru-backend">
    <option value="hybrid-auto-engine">Hybrid（VLM，精度最高）</option>
    <option value="pipeline">Pipeline（快速，無 VLM）</option>
  </select>
</div>
```

#### app.js — 引擎切換邏輯
- 監聽 engine radio 變更：切換顯示 `#mineru-options` / Marker LLM 選項
- 轉換請求攜帶 `engine` 和 `backend` 欄位
- 進度顯示：hybrid 初始化階段顯示特殊提示文字

---

## 4. 驗證計畫（TDD 對齊）

### 單元測試 `tests/test_mineru_converter.py`

#### T-MU-01: MinerUConverter 初始化
```
Given: config_manager 預設設定
When:  MinerUConverter(config_manager) 建立
Then:  tasks == {}
       _queue 為空
       _worker_thread 尚未啟動（lazy start）
```

#### T-MU-02: CLI 指令組裝 — pipeline
```
Given: file="/tmp/test.pdf", output="/tmp/out", backend="pipeline"
When:  _build_cli_args() 被呼叫
Then:  指令包含 [".venv-mineru/bin/mineru", "-p", "/tmp/test.pdf",
               "-o", "/tmp/out", "-b", "pipeline",
               "-f", "true", "-t", "true"]
```

#### T-MU-03: CLI 指令組裝 — hybrid
```
Given: backend="hybrid-auto-engine", formula=False
When:  _build_cli_args() 被呼叫
Then:  指令包含 "-b", "hybrid-auto-engine"
       指令包含 "-f", "false"
```

#### T-MU-04: 進度解析 — MinerU tqdm 行（複用 parse_progress）
```
Given: line = "Two Step Extraction:  45%|████▌     | 16/35 [00:20<00:25, 1.30s/it]"
When:  parse_progress(line) 被呼叫
Then:  result["stage"] == "Two Step Extraction"
       result["progress"] == 0.45
       result["pages_done"] == 16
       result["pages_total"] == 35

# 中文化後
When:  STAGE_NAMES.get(result["stage"]) 被呼叫
Then:  回傳 "VLM 頁面分析"
```

#### T-MU-05: 進度解析 — Layout / OCR tqdm 行
```
Given: line = "Layout Predict: 100%|████████| 35/35 [00:01<00:00, 19.44it/s]"
When:  parse_progress(line)
Then:  result["stage"] == "Layout Predict"
       result["progress"] == 1.0

Given: line = "OCR-det: 100%|████████| 47/47 [00:01<00:00, 31.74it/s]"
When:  parse_progress(line)
Then:  result["stage"] == "OCR-det"
       result["pages_total"] == 47
```

#### T-MU-06: 成功轉換流程（mock subprocess）
```
Given: mock subprocess exit code 0
       stdout 含 tqdm 進度行序列（Two Step Extraction → Layout → OCR-det → OCR-rec → 完成）
       output 目錄含 .md 檔案
When:  MinerUConverter.enqueue() + worker 處理
Then:  task.status == "completed"
       task.progress == 1.0
       task.output_path 指向包含 .md 的目錄
       task.started_at 非 None
       task.completed_at > task.started_at
```

#### T-MU-07: 轉換失敗處理
```
Given: mock subprocess exit code 1
       stderr 含 "Engine core initialization failed"
When:  worker 處理
Then:  task.status == "failed"
       task.error 包含錯誤摘要
```

#### T-MU-08: VRAM 管理 — hybrid 前卸載 Ollama（mock）
```
Given: config llm.enabled=True, llm.provider="ollama"
       backend="hybrid-auto-engine"
When:  enqueue() 後 worker 啟動任務
Then:  _unload_ollama_model() 被呼叫一次
       呼叫時機在 subprocess 啟動之前
```

#### T-MU-09: VRAM 管理 — pipeline 不卸載 Ollama
```
Given: config llm.enabled=True
       backend="pipeline"
When:  enqueue() 後 worker 啟動任務
Then:  _unload_ollama_model() 不被呼叫
```

#### T-MU-10: get_task_dict 含 queue_position（與 Marker 一致）
```
Given: 兩個 pending 任務 A（先）和 B（後）
When:  get_task_dict(A) 和 get_task_dict(B)
Then:  A["queue_position"] == 1
       B["queue_position"] == 2

Given: 一個 running 任務
When:  get_task_dict()
Then:  queue_position == None
```

#### T-MU-11: 壓縮輸出
```
Given: task.status == "completed", output_path 含 .md 和圖片
When:  compress_output(task_id)
Then:  回傳 .zip 路徑
       zip 大小 > 0
       zip 包含 .md 檔案
```

### API 層測試（擴充 `tests/test_app.py`）

#### T-API-MU-01: 引擎選擇 — MinerU
```
Given: POST /api/convert {"files": [...], "engine": "mineru", "backend": "pipeline"}
When:  請求送出
Then:  status 200
       task["task_id"] 非空
       任務加入 mineru_converter 佇列（mock 驗證）
```

#### T-API-MU-02: 引擎選擇 — Marker（預設，不應影響原有行為）
```
Given: POST /api/convert {"files": [...]}（無 engine 參數）
When:  請求送出
Then:  任務加入 marker converter（原有 MarkerConverter）
       T-CV-01 ~ T-CV-10 所有原有測試通過（回歸測試）
```

#### T-API-MU-03: MinerU 狀態端點
```
When:  GET /api/mineru/status
Then:  status 200
       JSON 包含 {"enabled": bool, "venv_exists": bool,
                  "backends": ["pipeline", "hybrid-auto-engine"]}
```

#### T-API-MU-04: SSE 進度（跨引擎格式相容）
```
Given: MinerU 任務 task_id = "xxx"，狀態 running
When:  GET /api/convert/xxx/progress (SSE)
Then:  回傳的事件格式與 Marker 完全相同：
       {"task_id", "status", "progress", "stage", "pages_done", "pages_total",
        "detail", "speed", "elapsed", "started_at", ...}
```

#### T-API-MU-05: 不合法引擎值被忽略
```
Given: POST /api/convert {"engine": "INVALID_ENGINE"}
When:  請求送出
Then:  fallback 至 "marker"（預設引擎），不拋出 500 錯誤
```

---

## 5. 手動驗收測試（Manual Acceptance Tests）

### MAT-01: Pipeline — 中文文件品質
- 輸入: `uploads/Print-童話.傷寒救急2025.pdf`
- 引擎: MinerU / backend: `pipeline`
- 驗收標準: 中文字元正確、無亂碼、MD 可正常閱讀

### MAT-02: Hybrid — 科學文獻品質（基準文件）
- 輸入: `uploads/4600_nvme_ssd_datasheet_revC_ASUS.pdf`
- 引擎: MinerU / backend: `hybrid-auto-engine`
- 驗收標準: ≥ 719行 MD, ≥ 39圖, 表格完整, 前次驗證結果的重現性

### MAT-03: 引擎切換不中斷
1. Marker 轉換一個 PDF → 等待完成
2. 選擇 MinerU pipeline 轉換另一個 PDF → 等待完成
3. 選擇 MinerU hybrid 轉換 → 等待完成（觀察 VRAM 使用）
4. 切換回 Marker → 轉換成功
- 驗收標準: 全程 VRAM ≤ 24GB，`nvidia-smi` 無 OOM

### MAT-04: 進度條 UI 正確性
- 輸入: 任意 PDF，引擎 MinerU hybrid
- 驗收標準:
  - 首次啟動顯示「VLM 初始化中（首次需 ~60s）」
  - VLM 分析階段進度條推進（不卡在 0%）
  - 完成後下載按鈕正常出現

### MAT-05: 遠端模式安全性
- 從遠端 IP 提交 MinerU 任務（僅 `uploads/` 內檔案）
- 驗收標準: 無法轉換 `uploads/` 外的檔案（403），`engine` 非法值被忽略

### MAT-06: Marker 回歸（無影響）
- 用 Marker + Ollama 模式轉換現有已知可通過的 PDF
- 驗收標準: 行為與實作前完全相同

---

## 6. 涉及檔案清單

| 檔案 | 類型 | 異動內容 |
|------|------|---------|
| `mineru_converter.py` | **新增** | `MinerUConverter` 完整實作 |
| `converter.py` | **微幅修改** | 匯出 `_unload_ollama_model`、`parse_progress` 供 mineru_converter 使用 |
| `config_manager.py` | **修改** | 新增 `mineru` 預設設定區塊、`get_mineru_config()`、`get_mineru_venv_bin()` |
| `settings.json` | **修改** | 新增 `mineru` 設定 |
| `app.py` | **修改** | 延遲初始化 MinerUConverter、路由引擎選擇、`/api/tasks/active` 合併、`/api/mineru/status` |
| `templates/index.html` | **修改** | 引擎選擇器 UI、MinerU backend 下拉選單 |
| `static/js/app.js` | **修改** | 引擎選擇邏輯、切換顯示 MinerU/Marker 選項、VLM 暖機提示 |
| `static/css/style.css` | **微幅修改** | 引擎選擇器樣式 |
| `tests/test_mineru_converter.py` | **新增** | T-MU-01 ~ T-MU-11 |
| `tests/test_app.py` | **修改** | T-API-MU-01 ~ T-API-MU-05 |

---

## 7. 實作順序（依賴關係）

```
Phase 2a: converter.py 匯出修改（小）
    ↓
Phase 2b: mineru_converter.py 實作
    ↓
Phase 3:  config_manager.py + settings.json
    ↓
Phase 4:  app.py 路由整合
    ↓
Phase 5:  前端 UI（index.html + app.js + style.css）
    ↓
Phase 6:  測試（test_mineru_converter.py + test_app.py 擴充）
    ↓
驗收測試（MAT-01 ~ MAT-06）
```

---

**等待您審核後開始實作。**