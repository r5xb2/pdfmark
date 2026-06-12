# Pdfmark — 軟體設計文件 (SDD)

> 版本: 2.3 | 日期: 2026-05-20 | 狀態: 已審核

---

## 1. 專案概述

### 1.1 目標
建立一個基於 Flask 的 Web 介面應用程式，整合雙 PDF 轉換引擎（Marker + MinerU），提供：
- 視覺化操作界面替代 CLI
- 雙引擎選擇：Marker（surya OCR）與 MinerU（pipeline / hybrid-VLM）
- LLM 服務整合（Google Gemini / OpenAI / Claude / Ollama 本機推理）
- 本機與遠端兩種使用模式
- 即時轉換進度追蹤（SSE）
- 轉換歷史管理

### 1.2 使用場景

| 場景 | 說明 |
|------|------|
| **本機用戶** | 在伺服器本機瀏覽器操作，可選擇本機檔案或資料夾，批次挑選多檔，逐一轉換 |
| **遠端用戶** | 透過區域網路瀏覽器連線，上傳檔案後**自動加入 FIFO 佇列**，不分引擎或本機/遠端，任一時刻整個伺服器只有 1 個轉換任務執行，其餘排隊等待，完成後自動下載 |

### 1.3 技術棧

| 層級 | 技術 |
|------|------|
| 後端 | Python 3.10 + Flask 3.x |
| 前端 | HTML5 + CSS3 (Bootstrap 5) + Vanilla JS |
| Marker 引擎 | marker-pdf 1.10.2（`.venv/`，PyTorch 2.7.x+cu126） |
| MinerU 引擎 | mineru 3.1.6（`.venv-mineru/`，PyTorch 2.9.0+cu128，vLLM 0.11.2） |
| GPU | RTX 5090 Laptop 24GB VRAM，sm_120，CUDA 12.8，Driver 580.x |
| 進度通訊 | Server-Sent Events (SSE) |
| 生產伺服器 | Gunicorn（`workers=1, threads=8`），fallback Flask dev server |
| 檔案壓縮 | Python zipfile（標準庫） |

---

## 2. 系統架構

### 2.1 架構圖

```
┌─────────────────────────────────────────────────────────────┐
│                       瀏覽器 (前端)                           │
│  ┌──────────┬──────────┬──────────────────────┬───────────┐ │
│  │  設定面板  │ 檔案選擇  │  轉換控制（引擎選擇）   │ 歷史記錄  │ │
│  └──────────┴──────────┴──────────────────────┴───────────┘ │
│         │            │             ▲                         │
│     HTTP POST    HTTP POST      SSE Stream                   │
└─────────┼────────────┼────────────┼─────────────────────────┘
          ▼            ▼            │
┌─────────────────────────────────────────────────────────────┐
│                    Flask 後端 (app.py)                        │
│  ┌──────────┬──────────┬────────────────────┬─────────────┐ │
│  │ 設定管理  │ 檔案管理  │    轉換路由 & 任務   │  SSE 推送   │ │
│  │/api/     │/api/     │  /api/convert       │/api/convert │ │
│  │config    │files     │  engine=marker|mineru│/<id>/progress│ │
│  └────┬─────┴────┬─────┴──────┬──────────────┴─────────────┘ │
│       │          │            │                               │
│       ▼          ▼    ┌───────┴──────────────────┐           │
│  settings.json  uploads/  │                        │           │
│                      ▼                        ▼           │
│              ┌──────────────┐    ┌─────────────────────┐  │
│              │MarkerConverter│    │  MinerUConverter     │  │
│              │(.venv/)       │    │  (.venv-mineru/)     │  │
│              │FIFO Queue     │    │  FIFO Queue          │  │
│              │Worker Thread  │    │  Worker Thread       │  │
│              │Watchdog       │    │  Watchdog            │  │
│              └──────┬────────┘    └────────┬────────────┘  │
│                     │                       │               │
│              ┌──────▼───────────────────────▼────────┐      │
│              │            converted/                   │      │
│              │  Marker 輸出: <stem>/                   │      │
│              │  MinerU 輸出: <stem>/pipeline/ 或       │      │
│              │              <stem>/hybrid_auto/         │      │
│              └────────────────────────────────────────┘      │
└─────────────────────────────────────────────────────────────┘
```

### 2.2 雙引擎架構

| 面向 | Marker 引擎 | MinerU 引擎 |
|------|-------------|-------------|
| **virtualenv** | `.venv/` | `.venv-mineru/` |
| **CLI 執行檔** | `.venv/bin/marker_single` | `.venv-mineru/bin/mineru` |
| **subprocess 輸出** | stderr（tqdm） | stderr（tqdm + loguru） |
| **進度解析** | `parse_progress()` 共用 | `parse_progress()` 共用 + `_MINERU_STAGE_NAMES` 中文對應 |
| **輸出目錄結構** | `converted/<stem>/` | `converted/<stem>/pipeline/` 或 `<stem>/hybrid_auto/` |
| **輸出偵測方式** | `SAVED_PATTERN` 擷取 + 推測路徑 | `_find_output_dir()` os.walk 尋找含 .md 的子目錄 |
| **watchdog 參數** | `max_seconds=1800, idle_output_seconds=600` | `max_seconds=1000, watchdog_timeout=120` |
| **Ollama VRAM 管理** | `_unload_ollama_model()` 於啟動前呼叫 | hybrid 模式啟動前**無條件**呼叫 |
| **Ollama 自動重啟** | ✓（`[OLLAMA_RESET_NEEDED]` 哨符 + retry 1 次） | ✗（不使用 Ollama） |
| **LLM 整合** | Marker 內建 + `PdfmarkOllamaService` 替代 | MinerU 內建 VLM（hybrid 後端） |
| **殘留進程清理** | `_kill_orphan_marker_processes()` 啟動時呼叫 | `_kill_orphan_mineru_processes()` 啟動時呼叫 |

### 2.3 目錄結構

```
/home/ceai/Project/Pdfmark/
├── app.py                      # Flask 主程式 & 路由入口
├── converter.py                # Marker 引擎封裝（MarkerConverter）
├── mineru_converter.py         # MinerU 引擎封裝（MinerUConverter）
├── config_manager.py           # 設定管理（DEFAULT_SETTINGS + ConfigManager）
├── ollama_service.py           # 自訂 PdfmarkOllamaService（修正 $ref schema）
├── settings.json               # 持久化設定
├── gunicorn.conf.py            # Gunicorn 生產伺服器設定
├── start.sh                    # 啟動腳本（Gunicorn 優先，fallback Flask）
├── stop.sh                     # 優雅停止腳本
├── templates/
│   ├── index.html              # 主頁面
│   └── help.html               # 說明頁面
├── static/
│   ├── css/style.css
│   └── js/app.js               # 前端邏輯
├── uploads/                    # 遠端上傳暫存
├── converted/                  # 轉換結果輸出
├── logs/                       # 轉換 stderr 日誌（<task_id>.conv.log）
├── tests/
│   ├── conftest.py
│   ├── test_app.py
│   ├── test_config_manager.py
│   ├── test_converter.py
│   ├── test_ollama_service.py
│   └── test_mineru_converter.py
└── docs/
    ├── SDD.md                  # 本文件
    └── TDD.md                  # 測試設計文件
```

---

## 3. 模組設計

### 3.1 config_manager.py — 設定管理模組

**職責**：管理 `settings.json` 所有參數的持久化讀寫，提供 Marker / LLM / MinerU 各引擎專屬參數介面。

#### 公開介面

```python
class ConfigManager:
    def __init__(self, settings_path: str)
    def load(self) -> dict                    # 載入（_deep_merge DEFAULT_SETTINGS ← saved）
    def save(self, config: dict) -> None      # 深度合併後寫入 JSON
    def get_config(self) -> dict              # 取得完整設定（lazy load）
    def get_marker_args(self) -> dict         # 產生 marker_single CLI 參數
    def get_llm_cli_args(self) -> dict        # 產生 LLM CLI 參數（含 provider 路由）
    def get_masked_config(self) -> dict       # API Key 以 *** 遮蔽後回傳
    def get_mineru_config(self) -> dict       # 取得 mineru 設定區塊
    def get_mineru_venv_bin(self) -> str      # 回傳 .venv-mineru/bin/mineru 絕對路徑
    def validate_api_key(self, provider: str) -> bool
    @classmethod
    def from_config_dict(cls, config: dict) -> 'ConfigManager'  # 以記憶體 dict 建立唯讀實例
```

`from_config_dict()` 供 Worker Thread 以凍結設定建立唯讀 `ConfigManager`，不讀寫 `settings.json`，確保 `get_marker_args()` / `get_llm_cli_args()` 使用入佇列時快照的設定。

#### settings.json 完整結構

```json
{
  "general": {
    "output_format": "markdown",
    "output_dir": "./converted",
    "page_range": "",
    "force_ocr": false,
    "strip_existing_ocr": false,
    "disable_image_extraction": false,
    "disable_multiprocessing": true,
    "paginate_output": false,
    "html_tables_in_markdown": false,
    "debug": false
  },
  "performance": {
    "torch_device": "cuda",
    "layout_batch_size": 8,
    "detection_batch_size": 8,
    "recognition_batch_size": 16,
    "table_recognition_batch_size": 4,
    "highres_image_dpi": 300,
    "lowres_image_dpi": 96,
    "pdftext_workers": 4
  },
  "llm": {
    "enabled": false,
    "provider": "ollama",
    "max_concurrency": 5,
    "google_gemini": {
      "api_key": "",
      "model_name": "gemma-4-31b-it",
      "timeout": 60,
      "max_retries": 2,
      "max_output_tokens": null,
      "thinking_budget": null
    },
    "openai": {
      "api_key": "",
      "model": "gpt-4o-mini",
      "base_url": "https://api.openai.com/v1",
      "timeout": 30
    },
    "claude": {
      "api_key": "",
      "model_name": "claude-3-7-sonnet-20250219",
      "max_tokens": 8192,
      "timeout": 30
    },
    "ollama": {
      "base_url": "http://localhost:11434",
      "model": "glm-ocr:latest",
      "timeout": 240,
      "num_gpu": -1,
      "num_ctx": 16384,
      "max_image_px": 768,
      "retry_wait_time": 5
    },
    "processors": {
      "llm_image_description": false,
      "llm_table_merge": true,
      "llm_page_correction": true,
      "page_correction_prompt": "...",
      "table_max_rows_per_batch": 20,
      "table_max_rows": 120
    }
  },
  "server": {
    "host": "0.0.0.0",
    "port": 5000,
    "max_upload_size_mb": 200,
    "allowed_extensions": ["pdf", "png", "jpg", "jpeg", "gif",
                           "bmp", "tiff", "webp", "pptx", "docx",
                           "xlsx", "html", "epub"]
  },
  "conversion": {
    "max_seconds": 1800,
    "idle_output_seconds": 600,
    "save_conv_log": true
  },
  "mineru": {
    "enabled": true,
    "default_engine": "marker",
    "default_backend": "pipeline",
    "venv_path": ".venv-mineru",
    "formula_enable": true,
    "table_enable": true,
    "output_dir": "./converted",
    "max_seconds": 1000,
    "watchdog_timeout": 120
  }
}
```

#### DEFAULT_SETTINGS 與深度合併

`DEFAULT_SETTINGS` dict 定義所有預設值。`load()` 以 `_deep_merge(DEFAULT_SETTINGS, saved)` 合併，確保新增設定鍵自動補全，舊版設定檔升級無縫相容。`save()` 同樣以深度合併寫入，不丟失未傳入的鍵。

#### LLM 路由映射

```python
LLM_SERVICE_MAP = {
    "google_gemini": "marker.services.gemini.GoogleGeminiService",
    "openai":        "marker.services.openai.OpenAIService",
    "claude":        "marker.services.claude.ClaudeService",
    "ollama":        "ollama_service.PdfmarkOllamaService",
}
```

`get_llm_cli_args()` 依 `provider` 組裝 `--llm_service`、provider API key / model 等 CLI 參數，並依 `processors.*` 設定附加 `--LLMImageDescriptionProcessor_use_llm` 等開關旗標。

---

### 3.2 converter.py — Marker 轉換引擎模組

**職責**：封裝 `marker_single` subprocess 呼叫，提供 FIFO 佇列、進度解析、Ollama 自動恢復。

#### 共用資料結構（由 mineru_converter.py 匯入使用）

```python
@dataclass
class ConversionTask:
    task_id: str              # UUID hex[:12]
    file_path: str
    file_name: str
    status: str               # pending | running | completed | failed | cancelled
    progress: float           # 0.0 ~ 1.0
    stage: str                # 當前階段中文描述
    detail: str               # "pages_done/pages_total"
    speed: str                # tqdm 速度字串
    output_path: str          # 輸出目錄絕對路徑
    zip_path: str             # 壓縮 zip 路徑
    error: str                # 錯誤訊息
    started_at: datetime | None
    completed_at: datetime | None
    pages_done: int
    pages_total: int
    log_tail: list[str]       # 最後 8 行 stderr，供 UI 診斷
    log_path: str             # logs/<task_id>.conv.log
    retry_count: int          # Ollama 自動重啟重試次數（最多 1）
    quality_warnings: list    # LLM 幻覺偵測警告
    _frozen_config: dict      # 入佇列時的設定快照（內部欄位，不序列化至 to_dict()）
```

`_frozen_config` 於 `enqueue()` 時以 `copy.deepcopy(config_manager.get_config())` 填入，供 Worker Thread 經由 `ConfigManager.from_config_dict()` 建立唯讀視圖使用，確保任務執行期間 `/api/config` 更新不造成競爭。`to_dict()` **不**包含此欄位。

`to_dict()` 回傳包含 `elapsed`（秒）和 `duration` 的序列化 dict，供 SSE / REST API 使用。

#### 共用工具函式（同時被 mineru_converter.py 匯入）

| 函式 | 說明 |
|------|------|
| `parse_progress(line)` | 解析 tqdm 行，回傳 `{stage, progress, detail, pages_done, pages_total, speed}` 或 `None` |
| `is_allowed_file(filename)` | 副檔名白名單驗證 |
| `_unload_ollama_model(base_url, model)` | POST keep_alive=0 → poll /api/ps 等待卸載（最多 30s） |
| `_detect_hallucination(output_path)` | 掃描 .md 檔，偵測 LLM 幻覺佔位符，回傳 `(has_warning, ratio, count)` |
| `_check_table_structure(output_path)` | 掃描 .md 檔，偵測 pipe 表格與 HTML 表格欄數不一致，回傳 `(has_warning, issues)` |
| `_check_html_tables(content, md_file, issues)` | 掃描 HTML `<table>` 區塊欄數一致性（rowspan 感知 + 壞行比例門檻），結果附加至 `issues` |
| `_count_effective_cols_per_row(rows)` | 模擬 HTML table render，含 rowspan carry-over，回傳每行有效欄數列表 |
| `_count_html_row_cols(tr_html)` | 統計 `<tr>` 內容的有效欄數（含 colspan 展開，供測試直接呼叫） |
| `_check_rows(rows, start_line, md_file, issues)` | 統計 pipe 表格行欄數一致性，結果附加至 `issues` |
| `_INIT_KEYWORDS` | `frozenset` 用於初始化階段 stderr 關鍵字偵測 |

#### 進度解析

`TQDM_PATTERN`（含 stage 前綴）和 `SIMPLE_TQDM_PATTERN`（無前綴）兩個正規表示式解析 tqdm 輸出。`\r` 以 `replace('\r', '\n').split('\n')` 處理，相容 tqdm carriage return 覆寫模式。

```
Recognizing Layout:  46%|████▌     | 53/115 [00:31<00:32, 1.93it/s]
```

#### MarkerConverter 架構

```python
class MarkerConverter:
    def __init__(self, config_manager: ConfigManager)

    # 公開 API
    def enqueue(self, file_path: str) -> ConversionTask
    def build_cli_args(self, file_path: str) -> list[str]
    def get_task(self, task_id: str) -> ConversionTask | None
    def get_task_dict(self, task_id: str) -> dict | None    # 含 queue_position
    def get_history(self) -> list[dict]
    def get_active_tasks(self) -> list[dict]
    def compress_output(self, task_id: str) -> str | None
    def cancel_task(self, task_id: str) -> bool
    def delete_task(self, task_id: str) -> bool
```

**Thread Safety**：
- `_lock`：保護 `_worker_thread`（`_ensure_worker` 呼叫時）
- `_tasks_lock`：保護 `self.tasks` dict 寫入（`enqueue` / `delete_task`）
- Worker Thread（單一）：從 `Queue` 依序取出 task_id，FIFO 保證同時僅 1 任務執行

**子進程管理**：
- `stdout=DEVNULL`（避免 pipe buffer deadlock）
- `stderr=PIPE`（讀取 tqdm / loguru 輸出）
- `start_new_session=True`（獨立 process group，`os.killpg` 可一次終止整個子進程樹）
- `env["PYTHONUNBUFFERED"] = "1"`（確保 Python 不緩衝 stderr）
- `env.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")`（降低 CUDA 碎片化）

**Subprocess Watchdog**：
- 閒置計時器：無 stderr 輸出超過 `idle_output_seconds`（預設 600s）→ SIGTERM → 3s 後 SIGKILL
- 硬時限：總執行超過 `max_seconds`（預設 1800s）→ 同上
- Watchdog 執行於獨立 daemon thread（`conv-watchdog-<task_id>`）

**Ollama 自動恢復機制**：
```
任務失敗 且 error 含 [OLLAMA_RESET_NEEDED]
  └→ retry_count < 1
       └→ 呼叫 _reset_ollama_service()（SIGTERM ollama → 輪詢 /api/tags 最多 40s）
            └→ 成功 → 重新呼叫 _run_conversion()（最多 1 次）
            └→ 失敗 → 回報 "Ollama 重啟逾時"
```
`[OLLAMA_RESET_NEEDED]` 哨符在進入 UI 前一定被清除（`finally` 區塊）。

**config_json 旁路機制**：marker CLI parser 以 `if not v: continue` 跳過 `False` 值 bool 參數。解法：將 `False` bool 參數寫入臨時 `/tmp/pdfmark_*.json`，透過 `--config_json` 傳遞，使 `extract_images=False` 等參數正確生效。

**輸出路徑偵測**：
1. 從 stderr 以 `SAVED_PATTERN` 擷取 marker 記錄的 "Saved markdown to ..." 路徑
2. fallback：推測 `<output_dir>/<stem>/` 路徑
3. 兩候選路徑均驗證目錄存在且含非空 `.md` 檔案

**品質警告（LLM 幻覺偵測 + 表格結構）**：
轉換成功後掃描輸出 `.md` 檔案執行兩項品質檢查，結果均記入 `task.quality_warnings`，不標記任務為 `failed`（結果仍可用）：

1. **幻覺偵測** (`_detect_hallucination`)：偵測 `HALLUCINATION_PATTERNS`（共 30 個 LLM 常見佔位符樣式）。若幻覺行佔非空行比例 ≥ 5%，加入警告訊息。

2. **表格結構偵測** (`_check_table_structure`)：同時支援兩種表格格式：
   - **Pipe 表格**（`| col |` 格式）：以 `_check_rows()` 統計每行 `|` 分隔符數量，比對多數決期望值，欄數不一致時加入警告。
   - **HTML 表格**（`html_tables_in_markdown=True` 輸出格式）：以 `_check_html_tables()` 掃描 `<table>` 區塊。使用 `_count_effective_cols_per_row()` 進行 **rowspan carry-over 模擬**——追蹤每欄槽位的 rowspan 剩餘行數，計算「有效欄數 = 實際 `<td>` 數 + rowspan 佔用欄數」，消除合法 rowspan HTML 的偽陽性。僅當表格中壞行比例超過 `_HTML_TABLE_BAD_ROW_RATIO_THRESHOLD`（20%）時才加入警告，以容忍少量轉換噪音。

   **設計決策**：技術型 datasheet 的 register/pin 表格大量使用 `rowspan`；Marker 輸出符合 HTML 規範（後續行省略被覆蓋的 `<td>`），舊版實作誤將此標記為欄數不一致（100% 誤報率）。修正後以 rowspan 模擬 + 比例門檻雙重過濾，僅保留真正的表格重建問題（如 header 欄數與資料欄數不符、表格末尾行資料遺失）。

3. **MD 後處理字元正規化** (`_normalize_md_chars`)：修正已知 OCR / PDF 字型編碼錯誤，原地修改輸出 `.md` 檔案，不影響任務狀態：
   - **Char-level**（`_CHAR_NORMALIZATION_MAP`）：以靜態字典替換 PDF 字型誤將 Cyrillic 碼點映射至相同外觀 Latin 字母的問題（例如 Cyrillic А U+0410 → Latin A，已確認於 2650 NVMe SSD datasheet Inrush current 單位欄）。
   - **Word-level**（`_WORD_NORMALIZATION_PATTERNS`）：以 `\b` word boundary regex 修正 OCR 誤讀（例如 `PCle` → `PCIe`，已確認於 2650 datasheet Table 20 Signal Description 欄）。
   - 替換數量記入 logger INFO，不加入 `quality_warnings`（替換本身是修正而非問題）。
   - 同時在 `MinerUConverter._run_conversion()` 呼叫，兩引擎輸出均受保護。

**Ollama 可恢復錯誤偵測** (`_is_ollama_recoverable_error`)：
從 stderr 最後 60 行中比對 `cuda out of memory`, `ggml_assert`, `llama runner terminated` 等模式，判斷是否可透過重啟 Ollama 恢復。

---

### 3.3 mineru_converter.py — MinerU 轉換引擎模組

**職責**：封裝 `mineru` CLI subprocess，架構與 MarkerConverter 完全相同（FIFO 佇列 + Worker Thread + Watchdog）。

#### MinerUConverter 架構

```python
class MinerUConverter:
    def __init__(self, config_manager: ConfigManager)

    # 公開 API（與 MarkerConverter 介面一致）
    def enqueue(self, file_path: str, backend: str = "pipeline",
                formula: bool = True, table: bool = True) -> ConversionTask
    def get_task(self, task_id: str) -> ConversionTask | None
    def get_task_dict(self, task_id: str) -> dict | None    # 額外含 engine="mineru", backend
    def get_history(self) -> list[dict]                     # 每項含 engine, backend
    def get_active_tasks(self) -> list[dict]
    def cancel_task(self, task_id: str) -> bool
    def delete_task(self, task_id: str) -> bool
    def compress_output(self, task_id: str) -> str | None   # 跳過已存在 zip，跳過 .zip 檔

    # 內部
    def _build_cli_args(self, file_path, output_dir, backend, formula, table) -> list[str]
    def _find_output_dir(self, output_base, file_stem) -> str | None
    def _run_conversion(self, task: ConversionTask) -> None
```

#### MinerU 特有設計

**CLI 建構**：
```bash
.venv-mineru/bin/mineru \
  -p <file_path> \
  -o <output_dir> \
  -b <backend>          # pipeline | hybrid-auto-engine
  -f true|false         # 公式辨識
  -t true|false         # 表格辨識
```

**後端選項**：

| backend | 速度 | VRAM | 品質 | 說明 |
|---------|------|------|------|------|
| `pipeline` | 快 | ~4 GB | 高 | surya OCR 為主，適合一般 PDF |
| `hybrid-auto-engine` | 慢 | ~6 GB | 極高 | VLM（vLLM 推理）逐頁辨識，適合複雜圖表 |

**MinerU stage 名稱中文對應**：
```python
_MINERU_STAGE_NAMES = {
    "Two Step Extraction": "VLM 頁面分析",
    "Layout Predict":      "版面偵測",
    "OCR-det":             "文字偵測",
    "OCR-rec Predict":     "文字辨識",
    "MFR Predict":         "數式辨識",
    "Processing pages":    "後處理",
}
```

**VLM 初始化偵測** (`_VLM_INIT_KEYWORDS`)：hybrid 後端首次執行時 vLLM 初始化約需 60s 無 tqdm 輸出。偵測 "vllm", "torch.compile", "capturing cuda graphs" 等關鍵字，顯示 `"VLM 初始化中（首次需 ~60s）..."` 提示。

**輸出目錄結構與偵測**：MinerU 輸出為 `<output_base>/<stem>/<backend_subdir>/<stem>.md`。`_find_output_dir()` 以 `os.walk` 走訪 stem 目錄，回傳第一個含非空 `.md` 的子目錄。

**任務 backend 儲存**：`ConversionTask` 不含 MinerU 特有欄位，以 `task._mineru_backend`, `task._mineru_formula`, `task._mineru_table` 動態屬性附加（`# type: ignore[attr-defined]`）。

**Watchdog 參數**（MinerU 專屬，獨立於 Marker）：
- `max_seconds`（預設 1000s）：大型文件 hybrid 模式最長執行時間
- `watchdog_timeout`（預設 120s）：subprocess 靜默逾時（VLM init 約 60s，120s 為 2× 緩衝）

**環境變數**：
- `PYTHONUNBUFFERED=1`
- `PYTORCH_ALLOC_CONF=expandable_segments:True`（注意：非棄用的 `PYTORCH_CUDA_ALLOC_CONF`）

**Ollama VRAM 管理**：hybrid 模式啟動前**無條件**呼叫 `_unload_ollama_model()`，不依賴 `llm.enabled` 或 `provider` 設定。原因：前一個 Marker 任務可能已將 Ollama 模型載入 VRAM，但當前任務的凍結設定不一定記錄此狀態；`_unload_ollama_model` 本身為 best-effort，Ollama 未啟動時靜默忽略，無副作用。pipeline 模式不卸載。

---

### 3.4 app.py — Flask 主程式

**職責**：HTTP 路由、SSE 推送、本機/遠端判斷、雙引擎初始化與任務路由。

#### 啟動序列

```python
_kill_orphan_marker_processes()   # pgrep marker_single → SIGTERM → SIGKILL
_kill_orphan_mineru_processes()   # pgrep mineru      → SIGTERM → SIGKILL
config_manager = ConfigManager(SETTINGS_PATH)
config_manager.load()
converter = MarkerConverter(config_manager)
mineru_converter = MinerUConverter(config_manager) if mineru.enabled else None
app = Flask(...)
```

#### 檔案名稱安全化

`safe_unicode_filename(name)` 替代 werkzeug `secure_filename`：
- 保留 Unicode（中日韓字元），不做 ASCII 降級
- 僅替換 `/\\:*?"<>|` 及 C0 控制字元為底線
- NFC Unicode 正規化
- 截斷至 200 字元（保留副檔名）

#### API 端點完整列表

| 方法 | 路徑 | 說明 | 限制 |
|------|------|------|------|
| GET | `/` | 主頁面（傳入 `is_local`, `mineru_enabled`） | — |
| GET | `/help` | 說明頁面 | — |
| GET | `/api/config` | 取得 API Key 遮蔽後的設定 | — |
| POST | `/api/config` | 更新設定（深度合併）| — |
| POST | `/api/files/browse` | 瀏覽本機目錄 | 僅本機 IP |
| POST | `/api/files/upload` | 上傳檔案至 `uploads/` | 200MB 限制 |
| POST | `/api/convert` | 啟動轉換（`engine`, `backend` 路由） | 遠端僅 UPLOAD_DIR |
| GET | `/api/convert/<id>/status` | 查詢任務狀態（雙引擎查詢） | — |
| GET | `/api/convert/<id>/progress` | SSE 進度串流（0.5s 間隔） | — |
| GET | `/api/convert/<id>/download` | 下載 zip（雙引擎查詢） | — |
| DELETE | `/api/convert/<id>` | 取消任務（雙引擎） | — |
| GET | `/api/history` | 合併歷史（雙引擎，依 started_at 降冪） | — |
| DELETE | `/api/history/<id>` | 刪除歷史記錄（雙引擎） | — |
| GET | `/api/tasks/active` | 取得 pending/running 任務（頁面重載恢復用）| — |
| GET | `/api/health` | 健康檢查（含雙引擎 worker 狀態）| — |
| GET | `/api/mineru/status` | MinerU 引擎狀態與設定 | — |
| GET | `/api/ollama/models` | 列出 Ollama 已安裝模型 | — |
| POST | `/api/ollama/test` | 測試 Ollama 連線與模型 | — |

#### 轉換路由邏輯（`/api/convert` POST）

```python
engine = data.get("engine", default_engine)   # "marker" | "mineru"
backend = data.get("backend", default_backend) # "pipeline" | "hybrid-auto-engine"

if engine == "mineru" and mineru_converter is not None:
    task = mineru_converter.enqueue(real, backend=backend, formula=..., table=...)
else:
    task = converter.enqueue(real)
```

#### 雙引擎任務查詢（共用模式）

所有涉及 task_id 的端點採用「先查 Marker，未找到再查 MinerU」模式：
```python
task = converter.get_task(task_id)
if task is None and mineru_converter is not None:
    task = mineru_converter.get_task(task_id)
```

#### 本機 vs 遠端判斷

```python
def is_local_request() -> bool:
    return request.remote_addr in ("127.0.0.1", "::1", "localhost")
```

安全邊界：`/api/files/browse` 限本機；遠端 `/api/convert` 僅允許轉換 `UPLOAD_DIR` 內的已上傳檔案（`os.path.realpath` 驗證）。

檔案系統瀏覽以 `SAFE_BROWSE_ROOTS = [os.path.expanduser("~")]` 限制，`is_safe_path()` 以 `os.path.realpath` 防路徑穿越。

#### `/api/health` 回應範例

```json
{
  "status": "ok",
  "worker_alive": true,
  "queue_depth": 0,
  "running_tasks": 1,
  "pending_tasks": 2,
  "mineru_worker_alive": true,
  "mineru_queue_depth": 0,
  "mineru_running": 0,
  "mineru_pending": 0
}
```

---

### 3.5 ollama_service.py — 自訂 Ollama LLM 服務模組

**職責**：提供修正過的 `PdfmarkOllamaService`，替代 marker-pdf 內建版本，解決 JSON Schema `$ref` 問題並增強 KV cache 保護。

**背景問題**：marker-pdf 內建的 `OllamaService.__call__()` 僅提取 schema 的 `properties` 與 `required`，丟棄 `$defs` 區塊。含巢狀引用的 schema（如 `SectionHeaderSchema → BlockSchema`）產生 `$ref: "#/$defs/..."` 而 Ollama 無法解析，導致 HTTP 500 錯誤。

```python
def _resolve_refs(node, defs) -> dict:
    """遞迴展開 $ref 引用，將 $defs 定義內聯到 schema 中"""

class PdfmarkOllamaService(BaseService):
    ollama_base_url: str
    ollama_model: str

    def __call__(self, prompt, image, block, response_schema, max_retries, timeout):
        # 1. model_json_schema() → _resolve_refs() 展開所有 $ref
        # 2. 多圖時自動縮圖 + 擴大 num_ctx
        # 3. requests.post() 帶 timeout
        # 4. KeyError: 'prompt_eval_count' → 記錄「建議降低 num_ctx 或 max_image_px」
```

**關鍵改進**：

| 項目 | marker 內建 | PdfmarkOllamaService |
|------|------------|---------------------|
| `$ref` 處理 | ✗ 丟棄 `$defs` | ✓ 遞迴內聯 |
| 請求 Timeout | ✗ 無限等待 | ✓ 預設 240 秒（env `OLLAMA_TIMEOUT` 可覆寫）|
| GPU 層數控制 | ✗ | ✓ `OLLAMA_NUM_GPU` env var |
| num_ctx 控制 | ✗ | ✓ `OLLAMA_NUM_CTX` env var（預設 16384）|
| 多圖 KV 保護 | ✗ | ✓ 縮圖 448px + num_ctx 8192（可 env 覆寫）|
| context 溢出提示 | ✗ | ✓ `KeyError: 'prompt_eval_count'` → 記錄具體建議 |

**多圖請求保護機制**：`LLMTableMergeProcessor` 每次送入 2 張圖片比對相鄰表格。高解析度圖的 visual token 計算：`(px/14)² / 4`，雙圖合計可超過 `num_ctx` 導致 GGML assertion → Ollama HTTP 500。

修正：
- `_MAX_IMAGE_PX_MULTI`（預設 448px，env `OLLAMA_MAX_IMAGE_PX_MULTI` 覆寫）：多圖請求先縮圖
- `_NUM_CTX_MULTI`（預設 8192，env `OLLAMA_NUM_CTX_MULTI` 覆寫）：多圖請求擴大 KV cache
- 單圖請求（`LLMTableProcessor`, `LLMImageDescriptionProcessor`）完全不受影響

**KV cache 溢出處理**（`'prompt_eval_count'` KeyError）：
```python
except Exception as e:
    if isinstance(e, KeyError) and "prompt_eval_count" in str(e):
        logger.error("... [提示] KV cache 耗盡，建議降低 num_ctx 或 max_image_px")
    else:
        logger.error("Ollama inference failed ...")
```

---

### 3.6 前端設計（index.html + app.js）

#### 頁面佈局

```
┌──────────────────────────────────────────────────────────┐
│  Pdfmark — PDF 轉換系統              [本機/遠端標示]       │
├──────────────────────────────────────────────────────────┤
│ ┌─────────────────────┐  ┌──────────────────────────────┐│
│ │   設定面板 (左側)    │  │   主操作區 (右側)             ││
│ │                     │  │                              ││
│ │ ▸ 一般設定           │  │  檔案選擇 / 上傳             ││
│ │ ▸ 效能設定           │  │  ┌────────────────────────┐ ││
│ │ ▸ LLM 設定          │  │  │  檔案列表               │ ││
│ │   · Provider        │  │  └────────────────────────┘ ││
│ │   · API Key         │  │                              ││
│ │   · Processors      │  │  轉換控制                    ││
│ │                     │  │  ┌──────────┬─────────────┐ ││
│ │ [💾 儲存設定]        │  │  │ ● Marker │ ○ MinerU    │ ││
│ │                     │  │  └──────────┴─────────────┘ ││
│ │                     │  │  MinerU Backend: [Pipeline▼] ││
│ │                     │  │  [▶ 開始轉換]               ││
│ │                     │  │                              ││
│ │                     │  │  ┌────────────────────────┐ ││
│ │                     │  │  │  📊 轉換進度             │ ││
│ │                     │  │  │  ████████░░ 80%  快速  │ ││
│ │                     │  │  │  階段: 文字辨識  53/115 │ ││
│ │                     │  │  └────────────────────────┘ ││
│ │                     │  │                              ││
│ │                     │  │  ┌────────────────────────┐ ││
│ │                     │  │  │  📜 轉換歷史             │ ││
│ │                     │  │  │  file.pdf ✅ [MinerU]   │ ││
│ │                     │  │  │  [下載] [刪除]           │ ││
│ │                     │  │  └────────────────────────┘ ││
│ └─────────────────────┘  └──────────────────────────────┘│
└──────────────────────────────────────────────────────────┘
```

#### 引擎選擇 UI（僅當 `mineru_enabled=True` 時顯示）

```html
{% if mineru_enabled %}
<div id="engineSelector" class="btn-group" role="group">
  <input type="radio" id="engineMarker" name="engine" value="marker" checked>
  <label for="engineMarker">Marker</label>
  <input type="radio" id="engineMineru" name="engine" value="mineru">
  <label for="engineMineru">MinerU</label>
</div>
<div id="mineruOptions" class="d-none">
  <select id="mineruBackend">
    <option value="pipeline">Pipeline（快速）</option>
    <option value="hybrid-auto-engine">Hybrid VLM（高精度）</option>
  </select>
</div>
{% endif %}
```

#### 前端功能模組

| 模組 | 功能 |
|------|------|
| **ConfigPanel** | 載入/儲存設定、切換 LLM Provider 動態顯示欄位、API Key 遮蔽顯示 |
| **FileSelector** | 本機：資料夾瀏覽 + 勾選 / 遠端：拖曳上傳 |
| **EngineSelector** | Marker / MinerU 切換，MinerU 顯示 backend 下拉 |
| **ConvertControl** | `API.convert(files, engine, backend)` → SSE 即時進度 |
| **HistoryPanel** | 列出已完成轉換，MinerU 任務顯示 badge，下載/刪除 |

#### app.js 關鍵函式

| 函式 | 說明 |
|------|------|
| `getSelectedEngine()` | 讀取 `engineMarker/engineMineru` radio 值 |
| `getSelectedBackend()` | 讀取 `mineruBackend` select 值 |
| `API.convert(files, engine, backend)` | POST `/api/convert` 帶 engine/backend |
| `_restoreEngineSelection()` | DOMContentLoaded 時取 `/api/mineru/status` 恢復選擇狀態 |
| `appendQueueItem(task)` | 為每任務產生進度條 + log_tail 折疊區 |

**VLM 初始化視覺提示**：當 `data.stage.includes('VLM 初始化')` 時，stage 文字以 `<span class="text-warning">` 包裝以醒目提示使用者等待。

**每項任務 mini 進度條**：0% 時保持 Bootstrap `progress-bar-animated`，確保即使進度未更新（模型初始化階段）使用者仍能看到動態反饋。

**歷史記錄 MinerU badge**：`t.engine === 'mineru'` 時顯示 `<span class="badge bg-info">MinerU</span>`，區分兩引擎產生的記錄。

---

## 4. 功能細節

### 4.1 本機檔案選擇

1. 使用者輸入資料夾路徑 → `POST /api/files/browse` → 後端列出支援格式檔案
2. 前端以勾選方式選擇多個檔案
3. 選擇引擎（Marker / MinerU）與 backend
4. 點擊「開始轉換」→ 檔案依序加入各引擎的 FIFO 佇列（**各引擎獨立佇列**）
5. 每個轉換任務獨立追蹤進度

### 4.2 遠端檔案上傳

1. 拖曳或選擇檔案上傳（限制 200MB，副檔名白名單）
2. `safe_unicode_filename()` 保留中文字元並防路徑穿越
3. 儲存至 `uploads/`，自動加 `_1`, `_2` 避免重名
4. 啟動轉換，加入 FIFO 佇列（後端檢查佇列上限，預設 10 個；超過則拒絕並回傳錯誤）
5. 完成後壓縮為 zip，瀏覽器觸發 ZIP 下載（不跳頁）

### 4.3 LLM 設定（Marker 引擎專用）

- Marker 引擎可選 Google Gemini / OpenAI / Claude / Ollama 四種 Provider
- Ollama 使用 `PdfmarkOllamaService` 替代 marker 內建版本
- 啟用 LLM 後自動傳入 `--use_llm`, `--llm_service`, `--ollama_*` 等 CLI 參數
- API Key 以 `***` 遮蔽，不回傳至前端

#### Ollama 設定項目

| 設定 | 說明 |
|------|------|
| `base_url` | 預設 `http://localhost:11434` |
| `model` | 預設 `glm-ocr:latest` |
| `timeout` | 預設 240s（視覺模型推理較慢）|
| `num_gpu` | -1=自動，0=CPU，正整數=自訂層數 |
| `num_ctx` | KV cache 大小（預設 16384）|
| `max_image_px` | 圖片像素上限（預設 768px）|

#### Ollama 測試連線安全機制

「測試連線」按鈕（`id="btnOllamaTest"`）在有任務執行或排隊時自動停用（`disabled`），防止轉換期間觸發 Ollama 連線測試而造成 VRAM 競爭，影響正在執行的轉換任務。按鈕狀態由 `updateOllamaTestBtn()` 在任務加入佇列和離開佇列時即時更新。

### 4.4 MinerU 引擎設定

| 設定 | 說明 | 預設值 |
|------|------|------|
| `enabled` | 是否啟用引擎（關閉則前端只顯示 Marker）| `true` |
| `default_engine` | 前端預設選擇 | `"marker"` |
| `default_backend` | MinerU 預設後端 | `"pipeline"` |
| `venv_path` | virtualenv 路徑 | `".venv-mineru"` |
| `formula_enable` | 公式辨識 `-f` | `true` |
| `table_enable` | 表格辨識 `-t` | `true` |
| `output_dir` | 輸出目錄 | `"./converted"` |
| `max_seconds` | 最長轉換時間 | 1000s |
| `watchdog_timeout` | 靜默逾時 | 120s |

### 4.5 進度追蹤（SSE）

```javascript
// 前端
const source = new EventSource(`/api/convert/${taskId}/progress`);
source.onmessage = (event) => {
    const data = JSON.parse(event.data);
    // data = {
    //   progress: 0.46,       // 0.0 ~ 1.0
    //   stage: "文字辨識",     // 中文階段名稱
    //   detail: "53/115",
    //   speed: "1.93it/s",
    //   pages_done: 53,
    //   pages_total: 115,
    //   log_tail: ["...", "..."],  // 最後 8 行 stderr
    //   elapsed: 31,               // 秒
    //   engine: "mineru",          // MinerU 任務才有
    //   backend: "pipeline",
    //   quality_warnings: []
    // }
    updateProgressBar(data);
};
```

#### 進度追蹤策略（Polling + SSE 混合）

為解決瀏覽器 HTTP/1.1 每個 origin 最多 6 條並發連線的限制（否則超過 5 個排隊任務時 UI 會被阻塞），前端採用以下策略：

| 任務狀態 | 機制 | 說明 |
|----------|------|---------|
| `pending` | 2s 輪詢 `/api/convert/<id>/status` | 不持有長連線，最多同時追蹤 10 個等待任務 |
| `running`（切換時）| 自動升級為 SSE `/api/convert/<id>/progress` | 取得精確毫秒級進度 |
| SSE 斷線 | 降回純輪詢（不再嘗試 SSE）| 遠端連線不穩定時的降級保護 |

SSE 端點每 0.5s 推送一次，直到 `status` 不在 `pending | running` 為止。前端為每任務建立獨立 `setInterval`（每秒更新）以顯示精確經過時間，不依賴 SSE 的 `elapsed` 欄位。

### 4.6 轉換歷史

- 雙引擎歷史合併後依 `started_at` 降冪排列
- 記憶體儲存（應用程式重啟後清空，無持久化）
- 歷史項目欄位：`engine`, `backend`（MinerU 任務額外顯示）、耗時、下載、刪除

---

## 5. 安全設計

| 面向 | 措施 |
|------|------|
| **路徑穿越** | `os.path.realpath()` + `SAFE_BROWSE_ROOTS` 白名單驗證 |
| **檔案類型** | 白名單副檔名（14 種格式），後端雙重驗證 |
| **上傳大小** | Flask `MAX_CONTENT_LENGTH = 200MB` |
| **API Key** | 伺服器端持有，前端只見 `***` |
| **本機/遠端** | 檔案瀏覽 API 僅開放本機 IP；遠端轉換只允許 `UPLOAD_DIR` 內檔案 |
| **Subprocess 注入** | CLI 參數以 list 傳遞（非 shell=True），不拼接字串 |
| **遠端 URL** | 不代理外部 URL，LLM 呼叫由 marker/mineru 自行處理 |
| **Unicode 檔名** | NFC 正規化 + 僅替換危險字元，保留 CJK |

---

## 6. 錯誤處理

| 情境 | 處理方式 |
|------|---------|
| 轉換失敗 | 任務標記 `failed`，SSE 推送 `error` 訊息 |
| Ollama CUDA OOM / crash | `_is_ollama_recoverable_error()` 偵測 → 自動 SIGTERM Ollama → 重啟後重試（最多 1 次） |
| Ollama KV cache 溢出 | `'prompt_eval_count'` KeyError → log 建議降低 `num_ctx` / `max_image_px` |
| MinerU watchdog 逾時 | SIGTERM → 3s 後 SIGKILL；`task.error` 記錄 "逾時中斷: ..." |
| MinerU returncode=0 但無 .md | `task.status = "failed"`，`error` 附帶預期路徑診斷訊息 |
| Worker Thread 意外死亡 | Health Watchdog（30s 輪詢）偵測後自動重啟 |
| 檔案不存在 / 格式不支援 | 直接回傳 `status=failed`（不入佇列） |
| 上傳超大小 | Flask 413 → 前端攔截顯示提示 |
| 非法路徑 | 403 Forbidden |
| LLM 幻覺偵測 | `quality_warnings` 加入警告，不標記 `failed`（結果仍可用） |

---

## 7. 效能考量

- **全域單一轉換鎖**：`_CONVERSION_LOCK`（`threading.Lock`）同時傳入 MarkerConverter 與 MinerUConverter。兩個引擎的 worker thread 在進入 `_run_conversion` 前必須取得此鎖，保證**不分引擎、本機或遠端，整個伺服器同時只有 1 個轉換任務在執行**。等待中的任務顯示 `task.stage = "排隊等待中..."`。
- **各引擎內部依然獨立佇列**：Marker 與 MinerU 各有自己的 FIFO queue，同一引擎內的任務按入佇順序等待共用鎖。
- **GPU VRAM 管理**：hybrid 模式前無條件 `_unload_ollama_model()` 釋放 Ollama 佔用；Marker 啟動前同樣執行。
- **Gunicorn 設定**：`workers=1`（記憶體佇列不支援多 process），`threads=8`（允許 SSE + API 並發）。
- **Subprocess 隔離**：`start_new_session=True`，`os.killpg` 可一次終止整個 CLI 子樹。
- **PYTORCH_ALLOC_CONF**：`expandable_segments:True` 降低 CUDA 記憶體碎片化。

---

## 8. 測試設計

測試以 pytest 執行，共 **168 個測試**，全數通過（運行時間約 14s）。

```bash
cd /home/ceai/Project/Pdfmark
.venv/bin/pytest tests/ -q
```

| 測試檔案 | 測試類別 | 測試數 |
|----------|----------|--------|
| `test_config_manager.py` | 設定讀寫、深度合併、API Key 遮蔽、LLM 參數生成 | 多項 |
| `test_converter.py` | `parse_progress`、`ConversionTask`、`MarkerConverter` 完整流程、T-CV-12 凍結設定、T-CV-13 Ollama 恢復凍結 URL、T-HQ-HTML HTML 表格結構偵測 | 多項 |
| `test_ollama_service.py` | `_resolve_refs`、多圖縮圖保護、num_ctx 選擇、最小像素上限 | 多項 |
| `test_app.py` | Flask API 端點、安全邊界、雙引擎路由 | 多項 |
| `test_mineru_converter.py` | T-MU-01 ~ T-MU-14（enqueue、cancel、stage 對應、端對端、凍結設定、hybrid VRAM 卸載、venv_path 隔離） | 16 項 |

**T-MU-11 測試隔離**：`monkeypatch` 將 `LOGS_DIR` 導向 `tmp_path/logs`，避免汙染 `logs/` 目錄。

**新增測試（Phase 1 後）**：

| 測試 ID | 測試名稱 | 驗證目標 | 對應 SDD |
|---------|----------|----------|----------|
| T-CV-12 | 凍結設定（4 項） | enqueue 時快照、獨立副本、worker 使用凍結設定、to_dict 不暴露 | section 3.2、7 |
| T-CV-13 | Ollama 恢復使用凍結 URL | _reset_ollama_service 使用 task._frozen_config 的 base_url | section 3.2 |
| T-MU-12 | 凍結設定（2 項） | MinerU enqueue 快照、獨立副本 | section 3.3、7 |
| T-MU-13 | hybrid 無條件卸載 Ollama（2 項） | llm.enabled=False 時仍卸載；pipeline 不卸載 | section 3.3 |
| T-MU-14 | _build_cli_args 凍結 venv_path | 修改 live config 不影響已排隊任務的 binary 路徑 | section 7 |
| T-HQ-HTML | HTML 表格結構偵測（12 項）| `_count_html_row_cols` colspan 計算、`_check_table_structure` HTML 欄數不一致偵測、colspan 正確計算、rowspan 合法使用不誤報、rowspan 遺失偵測、壞行比例低於門檻不警告、pipe+HTML 混合、邊界條件 | section 3.2 |

---

## 9. 啟動與部署

### 9.1 啟動

```bash
cd /home/ceai/Project/Pdfmark
bash start.sh
```

啟動邏輯：
1. 偵測並使用 `.venv/bin/python`（專案 virtualenv 優先）
2. 檢查 Flask 依賴存在
3. 檢查 port 5000 未被佔用
4. 優先使用 `gunicorn.conf.py` 啟動 Gunicorn，fallback Flask dev server

### 9.2 停止

```bash
bash stop.sh
```

停止邏輯（依序嘗試）：
1. 讀取 `pdfmark.pid` → SIGTERM → 等待 15s → SIGKILL
2. `pgrep gunicorn.*app:app` fallback
3. `pgrep python.*app.py` fallback

### 9.3 Gunicorn 設定（`gunicorn.conf.py`）

| 參數 | 值 | 原因 |
|------|----|------|
| `bind` | 從 `settings.json` 讀取 | 動態配置 |
| `workers` | 1 | in-memory 佇列不支援多 process |
| `threads` | 8 | SSE + 上傳 + 狀態查詢並發 |
| `timeout` | 120 | SSE 每 0.5s 送資料，不觸發 timeout |
| `pidfile` | `pdfmark.pid` | 供 stop.sh 使用 |

### 9.4 存取位址

- 本機：`http://localhost:5000`

- 區域網路：`http://<server-ip>:5000`
