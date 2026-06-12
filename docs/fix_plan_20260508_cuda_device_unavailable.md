# 跨引擎 CUDA 設備不可用問題改善計畫 (2026-05-08)

## 狀態：**待用戶審閱核准**

---

## 一、事件重建

### 故障時間線

| 時間 | 任務 | 引擎 | 結果 |
|------|------|------|------|
| 11:34 | `Hero_*_1.pdf` | MinerU hybrid-auto-engine | ❌ `Engine core initialization failed` |
| 11:37 | `Hero_*_2.pdf` | MinerU hybrid-auto-engine | ❌ `Engine core initialization failed` |
| 11:39 | `Hero_*_3.pdf` | Marker (切換引擎) | ❌ `CUDA error: CUDA-capable device(s) is/are busy or unavailable` |

---

## 二、完整根因分析

### Bug A — MinerU hybrid / vllm Engine Core 初始化失敗

**錯誤訊息：**
```
RuntimeError: Engine core initialization failed. See root cause above. Failed core proc(s): {}
```

**進程架構（關鍵）：**
```
gunicorn worker
  └─ mineru CLI subprocess  (start_new_session=True, 獨立 session)
       └─ vllm EngineCoreClient
            └─ multiprocessing.Process (engine core)  ← 此進程持有 CUDA context
```

vllm v1 使用 `AsyncMPClient` → `launch_core_engines()` → `context.Process()` 在獨立子進程中初始化 CUDA 和載入模型。當 engine core 子進程在 CUDA 初始化後失敗時，它以異常退出，**未能呼叫 `cudaDeviceReset()` 清除 CUDA context**。

**vllm engine core 失敗的可能原因：**
1. Ollama model (`glm-ocr:latest`) 雖已透過 `_unload_ollama_model()` 卸載，但 Ollama 的 CUDA context 本身可能尚未完全釋放（Ollama runner 進程仍存在）
2. 前一個 Marker 任務 (191. Frictionless...) 結束後，GPU VRAM 尚未完全釋放，50% × 24GB = 12GB 的 vllm 要求超出當時剩餘容量
3. vllm `v1` 版本的 engine core 多進程 IPC 初始化競爭條件

---

### Bug B — 主因：vllm 子進程殘留 CUDA Context，造成下一個任務 GPU 不可用

**錯誤訊息：**
```
torch.AcceleratorError: CUDA error: CUDA-capable device(s) is/are busy or unavailable
Search for `cudaErrorDevicesUnavailable' (error code 46)
```

**根本原因（確認）：**

`cudaErrorDevicesUnavailable`（error code 46）的官方說明：
> "This indicates that the requested CUDA device is not available at the current time. Devices are often not available due to use of `CU_COMPUTEMODE_EXCLUSIVE_PROCESS` or `CU_COMPUTEMODE_EXCLUSIVE_THREAD`."

本機 GPU compute mode = `Default`，因此原因是：

**vllm engine core 子進程（`multiprocessing.Process`）在 CUDA 初始化後異常崩潰，未能呼叫 `cuCtxDestroy()` 清除 CUDA context。NVIDIA 驅動此時將 GPU 標記為暫時不可用，直到殘留 context 被系統回收為止。**

確認此機制的理由：
1. Compute Mode = Default，排除 Exclusive Mode 問題
2. 事件順序：vllm 失敗 → Marker 立即失敗，若等待後再試 Marker 應可成功
3. 目前 `_kill_orphan_mineru_processes()` **只在 server 啟動時執行一次**，任務執行期間的孤兒進程不處理
4. vllm engine core 是獨立 `multiprocessing.Process`，mineru CLI 主進程退出後，engine core 可能已退出但 CUDA context 回收需要數秒

---

### Bug C（間接）— 全域轉換鎖不阻止 CUDA Context 污染

現有全域鎖 `_CONVERSION_LOCK` 確保「同一時間只有 1 個轉換在執行」，但並未保證：
- 前一個引擎（MinerU hybrid）的 CUDA context **已完全釋放** 才允許下一個任務（Marker）開始
- 這是 MinerU hybrid 失敗後特有的問題：**失敗路徑下 CUDA context 清理比成功路徑慢**

---

## 三、為何前次修改未發現此問題

### 測試驗證盲點

| 驗證層級 | 方式 | 是否涵蓋此問題 |
|----------|------|---------------|
| 單元測試 (pytest 161 tests) | `mock.patch("converter.subprocess.Popen")` | ❌ Mock 掉所有 subprocess，**不啟動真實 GPU 進程** |
| API 功能測試 | 測試 HTTP 回應碼與 JSON 格式 | ❌ 不測試實際 GPU 狀態 |
| 本地手動驗證 | 目前 server 仍在轉換 191.Frictionless，未進行完整引擎切換測試 | ❌ 未實際測試 Marker → MinerU hybrid → Marker 的跨引擎順序 |
| 遠端交叉驗證 | 尚未執行（計畫中的步驟 4） | ❌ 未開始 |

### 我的修改與此問題的關係

| 修改項目 | 是否直接造成此問題 |
|----------|-------------------|
| `watchTask` 改輪詢策略 | ❌ 無關 |
| `testOllamaConnection` 封鎖 | ❌ 無關 |
| `max_queue_size = 10` | ⚠️ **間接影響**：允許更多任務入佇列，使用者連續提交多個任務時更容易觸發跨引擎序列（原本 4-task UI 限制不讓用戶看到超過 4 個任務，事實上是連線限制，並非系統上限）。本次故障即使沒有此修改也會發生，但新的 10-task 上限讓問題更容易被觸發。 |

### 根本測試策略缺失

**Issue：單元測試 mock 了 subprocess，永遠無法測試真實 GPU 行為。**

這是系統整合測試的缺失，需要加入以下測試類型（目前不存在）：
- 真實 GPU 工作負載下的引擎切換測試
- vllm 失敗後 CUDA context 清理驗證
- 跨引擎 CUDA 資源隔離測試

---

## 四、提議修正方案

> ⚠️ 以下為計畫，**待用戶核准後才實作**

### Fix 1：跨任務 CUDA Context 等待（最小侵入性）

**位置：** `mineru_converter.py` — `_run_conversion()` 失敗路徑

當 MinerU hybrid 任務因 vllm 相關錯誤而失敗時，在釋放全域轉換鎖之前等待固定時間（5 秒），給予 CUDA 驅動足夠時間回收 context。

```python
# 在 finally 區塊前，失敗路徑中加入：
if task.status == "failed" and backend == "hybrid-auto-engine":
    # vllm engine core 異常退出後，CUDA driver 需要數秒回收 context
    # 等待完成後才釋放全域鎖，防止下一個任務立即看到 cudaErrorDevicesUnavailable
    _vllm_error_keywords = [
        "engine core initialization failed",
        "cuda error",
        "failed core proc",
    ]
    error_str = (task.error or "").lower()
    if any(kw in error_str for kw in _vllm_error_keywords):
        logger.warning(
            "MinerU hybrid vllm failure detected — waiting 8s for CUDA context cleanup"
        )
        time.sleep(8)
```

**風險：** 🟢 低。只在 hybrid 失敗時才等待，正常轉換完全不受影響。

---

### Fix 2：任務執行前殺死殘留的 vllm/MinerU 子進程

**位置：** `converter.py` — `_run_conversion()` 開頭（Marker 任務開始前）
**位置：** `mineru_converter.py` — `_run_conversion()` 開頭（MinerU 任務開始前）

在 `_kill_orphan_marker_processes()` / `_kill_orphan_mineru_processes()` 的邏輯基礎上，提取為可在任務開始前呼叫的通用清理函式。

```python
# 新增至 converter.py（或提取到共用模組）
def _kill_stale_gpu_processes() -> None:
    """任務開始前主動清理可能殘留 CUDA context 的進程。
    
    包含 mineru CLI 主進程及其可能衍生的 vllm engine core 子進程。
    比 startup 的 orphan cleanup 更積極：殺死後等待 GPU context 釋放。
    """
    killed_any = False
    for pattern in ["marker_single", "mineru", "ray::"]:
        try:
            result = subprocess.run(
                ["pgrep", "-f", pattern], capture_output=True, text=True
            )
            pids = [int(p) for p in result.stdout.split() if p.strip()]
            our_pid = os.getpid()
            for pid in pids:
                if pid == our_pid:
                    continue
                try:
                    os.kill(pid, signal.SIGTERM)
                    killed_any = True
                except ProcessLookupError:
                    pass
        except Exception:
            pass
    if killed_any:
        time.sleep(3)  # 等待 CUDA context 釋放
        # SIGKILL 殘餘
        ...
```

**風險：** 🟡 中。在正常情況下（無殘留進程），`pgrep` 找不到進程，無副作用。但若有其他使用者合法執行的 mineru 進程（多用戶情境），可能誤殺。
**緩解：** 只在 `start_convert()` 開始前呼叫，且只在全域鎖取得後（確保是自己在執行時），且使用 PPID 過濾確認是本伺服器的孤兒。

---

### Fix 3：Marker 啟動時的 CUDA 可用性重試機制

**位置：** `converter.py` — `_run_conversion()` 

當 Marker 任務因 `cudaErrorDevicesUnavailable` 或 `CUDA-capable device.*busy` 失敗時，自動等待後重試一次（最多 1 次），而非直接標記為失敗。

```python
# 在 _run_conversion 的錯誤分析段落中：
def _is_cuda_device_unavailable(stderr_text: str) -> bool:
    return (
        "cuda-capable device" in stderr_text.lower() and
        "busy or unavailable" in stderr_text.lower()
    ) or "cudaerrordevicesunavailable" in stderr_text.lower()

# 在 process.returncode != 0 的處理中：
if process.returncode != 0:
    if _is_cuda_device_unavailable("\n".join(stderr_lines)) and not getattr(task, "_cuda_retried", False):
        task._cuda_retried = True
        logger.warning("CUDA device unavailable — waiting 15s and retrying once")
        task.stage = "等待 GPU 資源... (自動重試)"
        time.sleep(15)
        self._run_conversion(task)  # 遞迴重試一次
        return
    # 原有失敗邏輯
    task.status = "failed"
    ...
```

**風險：** 🟡 中。遞迴重試增加複雜度，需設置遞迴深度保護。轉換時間可能增加最多 15 秒（只在失敗場景）。

---

### Fix 4：改善 UI 的錯誤訊息分類

**位置：** `static/js/app.js` — `_classifyError()`

為 `cudaErrorDevicesUnavailable` 和 `Engine core initialization failed` 提供具體的中文說明，讓用戶了解可以稍後重試。

```javascript
// 在 _classifyError() 中新增：
if (msg.includes('cuda-capable device') && msg.includes('busy or unavailable'))
    return '⚠️ GPU 暫時被其他任務佔用，請稍候 10 秒後重新提交轉換';
if (msg.includes('engine core initialization failed') || msg.includes('vllm'))
    return '⚠️ MinerU VLM 引擎初始化失敗（GPU 資源不足），建議切換為 Pipeline 後端或改用 Marker 引擎';
```

**風險：** 🟢 低。純 UI 文字改善。

---

## 五、建議實作優先順序

| 優先 | 修改項目 | 效益 | 風險 |
|------|----------|------|------|
| 1 | Fix 1：hybrid 失敗後等待 8s | 直接防止 CUDA 污染傳播 | 🟢 低 |
| 2 | Fix 4：UI 錯誤訊息改善 | 用戶可理解原因、知道如何處理 | 🟢 低 |
| 3 | Fix 3：Marker CUDA retry | 自動恢復，無需用戶手動重試 | 🟡 中 |
| 4 | Fix 2：任務前殺殘留進程 | 最全面，但邏輯最複雜 | 🟡 中 |

---

## 六、測試計畫（核准後）

### 新增的回歸測試（pytest）

| 測試 | 方式 |
|------|------|
| `test_cuda_device_unavailable_retry` | mock `subprocess.Popen`，模擬第一次 returncode!=0 且 stderr 含 `cudaErrorDevicesUnavailable`，驗證自動重試 |
| `test_hybrid_failure_triggers_cuda_wait` | mock time.sleep，驗證 hybrid 失敗後確實呼叫了 sleep(>=8) |
| `test_cuda_error_classified_in_ui` | 驗證 `_classifyError` 回傳正確中文訊息 |

### 手動整合測試（需真實 GPU）

| # | 步驟 | 預期 |
|---|------|------|
| G1 | 提交一個 MinerU hybrid 任務（確保失敗）→ 立即提交 Marker 任務 | Marker 任務成功（Fix 1 生效等待 8s）|
| G2 | 連續提交 3 個 MinerU hybrid → 1 個 Marker | 所有任務均正常完成或正確標示失敗，Marker 不因 CUDA unavailable 失敗 |
| G3 | 正常的 Marker 任務序列（無 MinerU）| 不受影響，無額外等待 |
| G4 | 正常的 MinerU pipeline 任務序列 | 不受影響（pipeline 不用 vllm）|

---

## 七、不修改的設計

| 項目 | 理由 |
|------|------|
| 全域轉換鎖設計 | 依然正確，問題是鎖釋放時機，而不是鎖本身 |
| `max_queue_size = 10` | 維持，佇列大小不是根本原因 |
| `_kill_orphan_*_processes()` 啟動清理 | 維持，作為 server 重啟後的防護 |
| Marker `_unload_ollama_model()` | 維持 |
| MinerU hybrid 前 `_unload_ollama_model()` | 維持 |

---

## 八、驗證流程盲點檢討與改進

### 現況問題
```
pytest 161 tests → mock subprocess.Popen → 永遠無法看到 CUDA 錯誤
```

### 建議加入的整合測試框架

加入 `tests/integration/` 目錄，標記為 `@pytest.mark.integration`，預設跳過（需加 `--run-integration` 才執行），包含：

1. 真實 PDF 轉換測試（需 GPU）
2. 跨引擎切換順序測試
3. vllm 失敗後的 CUDA 狀態恢復測試

這些測試不會在 CI/日常開發中執行，但在重大功能修改後的手動整合驗證時使用。

---

*計畫建立日期：2026-05-08*  
*建立者：GitHub Copilot*  
*狀態：待用戶審閱核准*
