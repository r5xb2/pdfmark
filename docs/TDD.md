# Marker-PDF Web Converter — 測試設計文件 (TDD)

> 版本: 1.3 | 日期: 2026-05-20 | 狀態: 已審核

---

## 1. 測試策略

### 1.1 測試框架
- **pytest** + **pytest-cov** — 單元測試與覆蓋率
- **Flask test client** — API 整合測試
- **unittest.mock** — 模擬 marker-pdf subprocess 與檔案系統

### 1.2 測試層級

| 層級 | 範圍 | 目標覆蓋率 |
|------|------|-----------|
| 單元測試 | ConfigManager, MarkerConverter, OllamaService | ≥ 90% |
| API 測試 | 所有 Flask 端點 | ≥ 85% |
| 整合測試 | 端對端轉換流程 | 關鍵路徑 |

### 1.3 測試原則
- **先寫測試，再寫實作**（TDD 紅-綠-重構循環）
- 使用 mock 隔離外部依賴（marker-pdf subprocess、檔案系統）
- 每個測試案例獨立，不依賴執行順序
- 使用 pytest fixtures 共用測試資源

---

## 2. 測試案例設計

### 2.1 ConfigManager 測試 (`tests/test_config_manager.py`)

#### T-CM-01: 載入預設設定
```
Given: settings.json 不存在
When:  ConfigManager.load() 被呼叫
Then:  回傳包含所有預設值的 dict
       output_format == "markdown"
       torch_device == "cuda"
       llm.enabled == False
```

#### T-CM-02: 儲存與重新載入設定
```
Given: 修改 output_format 為 "json"
When:  ConfigManager.save() 後再 load()
Then:  output_format == "json"
       其餘設定保持不變
```

#### T-CM-03: 產生 marker-pdf CLI 參數
```
Given: 設定 layout_batch_size=2, highres_image_dpi=150, force_ocr=True
When:  ConfigManager.get_marker_args() 被呼叫
Then:  回傳 dict 包含對應參數：
       {"layout_batch_size": 2, "highres_image_dpi": 150, "force_ocr": True}
```

#### T-CM-04: LLM 設定產生正確 service path
```
Given: llm.enabled=True, provider="google_gemini"
When:  ConfigManager.get_llm_service_path()
Then:  回傳 "marker.services.gemini.GoogleGeminiService"

Given: llm.enabled=True, provider="openai"
Then:  回傳 "marker.services.openai.OpenAIService"

Given: llm.enabled=True, provider="ollama"
Then:  回傳 "ollama_service.PdfmarkOllamaService"

Given: llm.enabled=False
Then:  回傳 None
```

#### T-CM-05: API Key 驗證
```
Given: google_gemini.api_key = "AIza..."
When:  validate_api_key("google_gemini")
Then:  回傳 True

Given: google_gemini.api_key = ""
Then:  回傳 False
```

#### T-CM-06: 部分更新設定
```
Given: 只更新 llm.enabled = True
When:  save() 後 load()
Then:  llm.enabled == True
       其餘所有設定保持原值（深度合併）
```

---

### 2.2 MarkerConverter 測試 (`tests/test_converter.py`)

#### T-CV-01: 組裝 CLI 命令
```
Given: 設定 output_format="markdown", layout_batch_size=2
When:  build_cli_args("/path/to/file.pdf")
Then:  回傳包含：
       ["marker_single", "/path/to/file.pdf",
        "--output_format", "markdown",
        "--layout_batch_size", "2",
        "--output_dir", "./converted",
        "--disable_multiprocessing"]
```

#### T-CV-02: 啟用 LLM 時的 CLI 命令
```
Given: llm.enabled=True, provider="google_gemini", api_key="test-key"
When:  build_cli_args("/path/to/file.pdf")
Then:  包含 "--use_llm"
       包含 "--llm_service", "marker.services.gemini.GoogleGeminiService"
       包含 "--GoogleGeminiService_gemini_api_key", "test-key"
```

#### T-CV-03: 解析 tqdm 進度輸出
```
Given: stderr 行 "Recognizing Layout:  46%|████▌     | 53/115 [00:31<00:32, 1.93it/s]"
When:  _parse_progress(line)
Then:  回傳 {"stage": "Recognizing Layout", "progress": 0.46,
              "detail": "53/115", "speed": "1.93it/s"}

Given: stderr 行 "一般文字非進度行"
When:  _parse_progress(line)
Then:  回傳 None
```

#### T-CV-04: 成功轉換流程 (mock subprocess)
```
Given: mock subprocess 回傳 exit code 0, stderr 有進度輸出
When:  convert("/path/to/file.pdf", task_id, callback)
Then:  task.status == "completed"
       task.output_path 指向有效路徑
       callback 被呼叫多次（進度更新）
```

#### T-CV-05: 轉換失敗處理
```
Given: mock subprocess 回傳 exit code 1, stderr 有錯誤訊息
When:  convert("/path/to/file.pdf", task_id, callback)
Then:  task.status == "failed"
       task.error 包含錯誤訊息
```

#### T-CV-06: 壓縮輸出
```
Given: 轉換完成，輸出目錄包含 .md 和圖片
When:  compress_output(output_dir)
Then:  回傳 .zip 路徑
       zip 包含所有輸出檔案
       zip 大小 > 0
```

#### T-CV-07: 不支援的檔案格式
```
Given: file_path 為 "file.exe"
When:  convert() 被呼叫
Then:  回傳 task.status == "failed"
       task.error 包含格式不支援訊息
```

#### T-CV-08: FIFO 任務順序
```
Given: 連續 enqueue 3 個任務 (first.pdf, second.pdf, third.pdf)
When:  Worker 處理完畢
Then:  所有任務 status == "completed"
       started_at 時間戳遞增（FIFO 順序正確）
```

#### T-CV-09: 多執行緒安全 enqueue
```
Given: 10 個執行緒同時呼叫 enqueue()
When:  所有執行緒完成
Then:  converter.tasks 中有 10 筆記錄
       所有 task_id 唯一（無衝突）
```

#### T-CV-10: get_task_dict 回傳 queue_position
```
Given: 兩個 pending 任務已加入 Queue（任務 A 先於任務 B）
When:  get_task_dict(A) 和 get_task_dict(B)
Then:  A["queue_position"] == 1
       B["queue_position"] == 2

Given: 一個 running 任務
When:  get_task_dict()
Then:  回傳 dict 中 queue_position 為 None

Given: 不存在的 task_id
When:  get_task_dict("no-such-id")
Then:  回傳 None
```

---

#### T-HQ-HTML: HTML 表格結構偵測（`_check_html_tables`、`_count_html_row_cols`）

```
T-HQ-HTML-01: _count_html_row_cols 基本計數
Given: tr_html = "<td>A</td><td>B</td><td>C</td>"
When:  _count_html_row_cols(tr_html)
Then:  回傳 3

T-HQ-HTML-02: colspan 展開計算
Given: tr_html = '<td colspan="3">Merged</td><td>Single</td>'
Then:  回傳 4（3+1）

T-HQ-HTML-03: th 與 td 混合計數
Given: tr_html = "<th>H1</th><th>H2</th>"
Then:  回傳 2

T-HQ-HTML-04: 一致 HTML 表格無警告
Given: 3 欄 header + 2 列資料（均 3 欄）
When:  _check_table_structure(out_dir)
Then:  has_warn is False, issues == []

T-HQ-HTML-05: Header 欄數少於資料欄 → 偵測到問題
Given: header 2 欄，資料行 3 欄（×2）
When:  _check_table_structure(out_dir)
Then:  has_warn is True, issues 含「HTML表格」「1 行欄數不一致」「期望 3 欄」

T-HQ-HTML-06: colspan 使總欄數符合期望 → 無警告
Given: header 3 欄；資料行 colspan=2 + 1 = 3 欄
Then:  has_warn is False

T-HQ-HTML-07: rowspan 遺失儲存格 → 偵測到問題
Given: header 3 欄；row2 3 欄（無 rowspan）；row3 只有 2 欄
When:  _check_table_structure(out_dir)
Then:  has_warn is True（bad ratio = 1/3 ≈ 33% > 20% 閾值）

T-HQ-HTML-08: pipe + HTML 混合，只有 HTML 表格有問題
Given: 正確 pipe 表格 ＋ HTML 表格（header 2 欄，資料 3 欄）
Then:  issues 長度 == 1，含「HTML表格」

T-HQ-HTML-09: 單行 HTML 表格不崩潰不產生誤報
Given: 只有一個 <tr>（header）
Then:  has_warn is False

T-HQ-HTML-10: pipe-only 檔案：HTML 檢查器不誤報
Given: 只有 pipe 表格，無 <table> 標籤
Then:  has_warn is False, issues == []

T-HQ-HTML-11: 合法 rowspan HTML 不誤報（rowspan carry-over）
Given: header 4 欄；row2 含 rowspan="3"（4 有效欄）；row3、row4 各 3 個 <td>
       有效欄 = 3 explicit + 1 carryover = 4 → 與 header 一致
When:  _check_table_structure(out_dir)
Then:  has_warn is False（rowspan carry-over 修正偽陽性）

T-HQ-HTML-12: 壞行比例低於閾值 → 不警告
Given: 1 header + 8 個正常行 + 1 個壞行（2 欄）
       bad ratio = 1/10 = 10% < 20% 閾值
When:  _check_table_structure(out_dir)
Then:  has_warn is False
```

#### T-HQ-NORM: MD 後處理字元正規化（`_normalize_md_chars`）

```
T-HQ-NORM-01: Cyrillic А (U+0410) 被替換為 Latin A
Given: .md 含 "2А" (Cyrillic А)
Then:  "2A" (Latin A)，return count == 1

T-HQ-NORM-02: OCR 誤讀 'PCle' 被替換為 'PCIe'
Given: .md 含兩行 "PCle TX Lane 0" / "PCle RX Lane 1"
Then:  全部替換為 PCIe，count == 2

T-HQ-NORM-03: 'cable'、已正確的 'PCIe' 不被修改
Given: .md 含 "cable PCIe Gen4 signal"
Then:  內容不變，count == 0

T-HQ-NORM-04: 跨多個 .md 檔案累計替換數量正確
Given: a.md 含 2 個 Cyrillic А；b.md 含 1 個 PCle
Then:  count == 3

T-HQ-NORM-05: output_path 無 .md 時回傳 0，不報錯
Given: 目錄只有 data.json
Then:  count == 0
```

---

### 2.3 Flask API 測試 (`tests/test_app.py`)

#### T-API-01: 首頁載入
```
When:  GET /
Then:  status 200
       回應包含 "Marker-PDF Web Converter"
```

#### T-API-02: 取得設定
```
When:  GET /api/config
Then:  status 200
       JSON 包含 general, performance, llm, server 區塊
       API Key 欄位以 "***" 遮蔽
```

#### T-API-03: 更新設定
```
When:  POST /api/config {"general": {"output_format": "json"}}
Then:  status 200
       重新 GET /api/config 確認 output_format == "json"
```

#### T-APP-RESET: 設定恢復預設值 (`POST /api/config/reset`)
```
T-APP-RESET-01: POST /api/config/reset 回傳 DEFAULT_SETTINGS
Given: 事先透過 POST /api/config 修改 debug=True
When:  POST /api/config/reset
Then:  status 200，body.status == "ok"
       body.config.general.debug == DEFAULT_SETTINGS["general"]["debug"]

T-APP-RESET-02: reset 後 GET /api/config 確認持久化
When:  POST /api/config/reset，再 GET /api/config
Then:  general.debug == DEFAULT_SETTINGS["general"]["debug"]
       performance.torch_device == DEFAULT_SETTINGS["performance"]["torch_device"]
```

#### T-API-04: 瀏覽本機目錄 (本機請求)
```
Given: 模擬本機 IP 請求
When:  POST /api/files/browse {"path": "/home/cetest/my-project/Pdfmark"}
Then:  status 200
       JSON files 陣列包含 .pdf 檔案
       每個檔案有 name, path, size, modified 欄位
```

#### T-API-05: 瀏覽本機目錄 (遠端請求被拒絕)
```
Given: 模擬遠端 IP 請求
When:  POST /api/files/browse
Then:  status 403
       回應訊息提示「僅限本機存取」
```

#### T-API-06: 上傳檔案
```
Given: 一個測試用 PDF 檔案
When:  POST /api/files/upload (multipart/form-data)
Then:  status 200
       回傳上傳路徑
       檔案存在於 uploads/ 目錄
```

#### T-API-07: 上傳非法格式被拒
```
Given: 一個 .exe 檔案
When:  POST /api/files/upload
Then:  status 400
       回應訊息提示「不支援的檔案格式」
```

#### T-API-08: 啟動轉換
```
Given: 有效的檔案路徑
When:  POST /api/convert {"files": ["/path/to/file.pdf"]}
Then:  status 200
       回傳 task_id (UUID 格式)
```

#### T-API-09: 查詢任務狀態
```
Given: 一個已啟動的 task_id
When:  GET /api/convert/{task_id}/status
Then:  status 200
       JSON 包含 status, progress, stage 欄位
```

#### T-API-10: SSE 進度串流
```
Given: 一個正在執行的 task_id (mock)
When:  GET /api/convert/{task_id}/progress
Then:  Content-Type 為 "text/event-stream"
       收到多個 "data:" 事件
       最終事件 status 為 "completed"
```

#### T-API-11: 下載轉換結果
```
Given: 一個已完成的 task_id，輸出有檔案
When:  GET /api/convert/{task_id}/download
Then:  status 200
       Content-Type 為適當的檔案類型 (zip 或 application/octet-stream)
```

#### T-API-12: 下載不存在的任務
```
When:  GET /api/convert/nonexistent-id/download
Then:  status 404
```

#### T-API-13: 轉換歷史
```
Given: 已完成 2 個轉換
When:  GET /api/history
Then:  status 200
       JSON 陣列長度 == 2
       每筆包含 task_id, filename, status, duration
```

#### T-API-14: 刪除歷史記錄
```
Given: 存在歷史記錄 task_id
When:  DELETE /api/history/{task_id}
Then:  status 200
       再次 GET /api/history 不包含該 task_id
```

#### T-API-15: 路徑穿越防護
```
When:  POST /api/files/browse {"path": "/etc/passwd"}
Then:  status 403

When:  POST /api/files/browse {"path": "../../etc/shadow"}
Then:  status 403
```

#### T-API-16: 多檔批次佇列（本機）
```
Given: 本機模式，選擇 3 個檔案
When:  POST /api/convert {"files": ["a.pdf", "b.pdf", "c.pdf"]}
Then:  回傳 3 個 task_id
       任一時刻只有 1 個 task 為 running
       其餘為 pending
```

#### T-API-17: 遠端多檔 FIFO 排隊
```
Given: 遠端模式，檔案在 UPLOAD_DIR 內
When:  連續呼叫兩次 POST /api/convert（各含 1 個檔案）
Then:  每次回傳 1 個 task_id，均無 error
       兩個 task_id 不同且均已在 converter.tasks 中
       （Worker 確保 FIFO：第一個提交的先執行）
```

#### T-API-18: 遠端 UPLOAD_DIR 安全邊界
```
Given: 遠端模式
When:  POST /api/convert 指定 UPLOAD_DIR 以外的路徑
Then:  tasks[0] 包含 error "遠端模式僅允許轉換已上傳的檔案"
       converter.tasks 中無新任務增加

Given: 本機模式
When:  POST /api/convert 指定任意合法路徑
Then:  成功建立任務（不受 UPLOAD_DIR 限制）
```

#### T-API-19: /api/tasks/active 回傳 queue_position
```
Given: 兩個 pending 任務已加入 Queue
When:  GET /api/tasks/active
Then:  回傳含兩個 pending 任務的列表
       任務分別有 queue_position == 1 和 queue_position == 2
```

---

### 2.4 Ollama 服務測試 (`tests/test_ollama_service.py`)

#### T-OL-01: `_resolve_refs` $ref 遞迴解析
```
Given: schema 含 {"$ref": "#/$defs/Foo"}, defs 含 Foo 定義
When:  _resolve_refs(node, defs)
Then:  $ref 被內聯為 Foo 的完整定義

Given: 巢狀 $ref (Outer 引用 Inner)
Then:  遞迴展開至最底層

Given: 無 $ref 的 schema
Then:  原樣回傳

Given: $ref 指向不存在的定義
Then:  保留原始 $ref 不拋出例外
```

#### T-OL-02: Ollama 設定預設值
```
Given: settings.json 不存在
When:  ConfigManager.load()
Then:  ollama.model == "qwen2.5vl:latest"
       ollama.timeout == 120
       ollama.num_gpu == -1
       ollama.base_url == "http://localhost:11434"
```

#### T-OL-03: Ollama 服務路徑指向自訂服務
```
Given: llm.enabled=True, provider="ollama"
When:  get_llm_service_path()
Then:  回傳 "ollama_service.PdfmarkOllamaService"
```

#### T-OL-04: Ollama CLI 參數使用 bare 選項
```
Given: llm.enabled=True, provider="ollama", model="gemma4:e4b"
When:  get_llm_cli_args()
Then:  包含 ollama_model == "gemma4:e4b"          (bare 選項，非 OllamaService_ 前綴)
       包含 ollama_base_url == "http://..."        (bare 選項)
       不包含 OllamaService_ollama_model           (錯誤前綴，marker 會拒絕)
       不包含 OllamaService_ollama_num_gpu         (不存在的 CLI 選項)
       不包含 timeout                              (由 OLLAMA_TIMEOUT env var 傳遞)
       包含 use_llm == True
       包含 llm_service == "ollama_service.PdfmarkOllamaService"
       包含 max_concurrency == 1

原因：
  - marker 只接受 --OllamaService_{field} 的預設服務 CLI 選項
  - --ollama_base_url / --ollama_model 是 marker 提供的 bare 選項，
    assign_config() 會將 config["ollama_base_url"] 直接套用到 PdfmarkOllamaService
  - num_gpu / timeout 透過 OLLAMA_NUM_GPU / OLLAMA_TIMEOUT env var 傳遞
```

#### T-OL-05: Ollama 設定部分更新
```
Given: 只更新 ollama.model = "gemma4:e4b"
When:  save() 後 load()
Then:  ollama.model == "gemma4:e4b"
       ollama.timeout == 120 (保持預設)
       ollama.num_gpu == -1 (保持預設)
```

#### T-OL-06: PdfmarkOllamaService 實例預設值
```
When:  PdfmarkOllamaService()
Then:  ollama_model == "qwen2.5vl:latest"
       ollama_base_url == "http://localhost:11434"
```

#### T-OL-07: 多圖請求自動套用較小 cap（Fix A）
```
Given: _MAX_IMAGE_PX_MULTI = 448（預設）
When:  svc(prompt, [2000x1500_img, 2000x1500_img], None, schema)
Then:  payload["images"] 中的每張圖片解碼後 longest side ≤ 448px
```

```
Given: 兩張 200x150 小圖（已小於 448px）
When:  svc(prompt, [200x150_img, 200x150_img], None, schema)
Then:  圖片尺寸不被放大，longest side ≤ 200px
```

#### T-OL-08: 多圖請求自動使用 _NUM_CTX_MULTI（Fix B）
```
Given: _NUM_CTX_MULTI = 8192（預設）
When:  svc(prompt, [img1, img2], None, schema)
Then:  payload["options"]["num_ctx"] == 8192
```

```
Given: patch ollama_service._NUM_CTX_MULTI = 16384
When:  svc(prompt, [img1, img2], None, schema)
Then:  payload["options"]["num_ctx"] == 16384
```

#### T-OL-09: 單圖請求不受多圖邏輯影響（Fix A+B 無副作用）
```
Given: 單張 2000x1500 圖
When:  svc(prompt, single_img, None, schema)
Then:  payload["images"][0] 解碼後 longest side ≤ _MAX_IMAGE_PX（1280px）
       且 longest side > _MAX_IMAGE_PX_MULTI（448px）  # 未套用多圖 cap
       payload["options"]["num_ctx"] == 4096（非 _NUM_CTX_MULTI）
```

---

## 3. 測試 Fixtures (`tests/conftest.py`)

```python
@pytest.fixture
def app():
    """建立 Flask 測試應用"""

@pytest.fixture
def client(app):
    """Flask 測試客戶端"""

@pytest.fixture
def config_manager(tmp_path):
    """使用暫時目錄的 ConfigManager"""

@pytest.fixture
def sample_pdf(tmp_path):
    """建立最小化的測試 PDF 檔"""

@pytest.fixture
def mock_subprocess():
    """模擬 marker_single subprocess"""
```

---

## 4. 執行方式

```bash
# 安裝測試依賴
pip install pytest pytest-cov

# 執行全部測試
cd /home/cetest/my-project/Pdfmark
pytest tests/ -v

# 執行特定模組測試
pytest tests/test_config_manager.py -v
pytest tests/test_converter.py -v
pytest tests/test_app.py -v

# 含覆蓋率報告
pytest tests/ -v --cov=. --cov-report=term-missing
```

---

## 5. 驗收標準

| 條件 | 要求 |
|------|------|
| 所有測試通過 | ✅ 0 failures |
| 覆蓋率 | ≥ 85% |
| 本機檔案瀏覽 | 可正確列出 PDF 檔案 |
| 遠端上傳轉換 | 上傳 → 轉換 → 壓縮 → 下載完整流程 |
| LLM 設定 | 各 provider 參數正確傳遞 |
| Ollama 整合 | $ref 修正、模型切換、連線測試正常 |
| 進度追蹤 | SSE 即時更新百分比與階段 |
| 安全性 | 路徑穿越測試全部阻擋 |
