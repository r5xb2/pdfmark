# GPU 不可用問題 — 根本原因分析與修復計畫

**日期**：2026-06-04  
**狀態**：待用戶審閱核准  
**環境**：RTX 5090 Laptop GPU / Driver 580.159.03 / Pop!_OS / Kernel 6.17.9

---

## 一、現象

```
CUDA error: CUDA-capable device(s) is/are busy or unavailable
cudaErrorDevicesUnavailable (error code 46)
```

- `.venv` 和 `.venv-mineru` 兩個 Python 環境均無法使用 GPU
- `torch.cuda.is_available()` 回傳 True，但實際建立 tensor 就報錯
- `nvidia-smi` 可正常顯示 GPU 資訊（顯示功能正常）
- `nvidia-smi --gpu-reset` 失敗：`GPU Reset couldn't run because GPU 00000000:02:00.0 is the primary GPU`

---

## 二、根本原因分析

### 2.1 觸發事件（第一層：Xid 62 → Xid 154）

開機後約 **23 分 50 秒**（09:02:09），核心日誌出現：

```
NVRM: Xid (PCI:0000:02:00): 62, ...
NVRM: Xid (PCI:0000:02:00): 154, GPU recovery action changed from 0x0 (None) to 0x1 (GPU Reset Required)
```

| 項目 | 說明 |
|------|------|
| **Xid 62** | GPU 內部通道失效（Illegal/Failed channel reset），GPU 與驅動的通道通訊中斷 |
| **Xid 154** | 驅動偵測到 Xid 62 後，將 GPU 狀態設為「必須重置」 |
| **觸發時間** | 無 CUDA 應用程式在執行，僅有 Firefox + GNOME Shell（使用 WebGL / 顯示路徑） |
| **觸發程式** | 推測為 Firefox WebGL 加速觸發某個 GPU 通道，誘發驅動層面的錯誤 |

### 2.2 GSP 停用的影響（第二層）

使用者執行了：
```bash
sudo kernelstub -a "nvidia.NVreg_EnableGpuFirmware=0"
```

目的是解決之前的當機問題。目前確認 GSP 已停用：
```
/proc/driver/nvidia/params → EnableGpuFirmware: 0
kernel cmdline → nvidia.NVreg_EnableGpuFirmware=0
```

**RTX 5090 Blackwell 架構的問題**：

Blackwell（GB202）架構高度依賴 GSP（GPU System Processor）韌體執行：
- GPU 通道（Channel）的分配與管理
- 電源狀態轉換（C-state / P-state）
- 硬體錯誤的自動偵測與恢復

停用 GSP 後，這些工作由 CPU 側的 Open Kernel Module 接手。但在 Blackwell 架構上，CPU 路徑（non-GSP path）的穩定性遠不如 GSP 路徑，在非 CUDA 的 GPU 通道（顯示、WebGL）上尤其容易誘發 Xid 62。

### 2.3 GPU Reset 無法執行（第三層）

筆電型 RTX 5090 是系統唯一的 GPU，同時作為顯示輸出（Xorg 佔用 234 MiB）。NVIDIA 驅動的 `--gpu-reset` 只允許對「非主要 GPU」執行，因此無法在不重新開機的情況下清除 `NV_ERR_RESET_REQUIRED` 狀態。

### 2.4 惡化因素

`/etc/modprobe.d/nvidia-graphics-drivers-kms.conf` 中設有：
```
options nvidia NVreg_PreserveVideoMemoryAllocations=1
```

此設定讓 GPU 記憶體在 suspend/resume 時保存，與 GSP 停用組合後，可能加劇通道狀態的不一致性（雖然本次觸發與 suspend/resume 無關）。

### 2.5 錯誤鏈摘要

```
GSP 停用 → Blackwell non-GSP 路徑不穩定
  ↓
Firefox WebGL 分配 GPU 通道 → Xid 62（通道失效）
  ↓
Xid 154（驅動將 GPU 標記為 Reset Required）
  ↓
nvidia-smi --gpu-reset 失敗（主要 GPU，不可 hot-reset）
  ↓
所有 CUDA 操作返回 cudaErrorDevicesUnavailable (error 46)
  ↓
Pdfmark 的 marker_single / MinerU 無法使用 GPU
```

---

## 三、修復計畫

### Phase 1 — 立即恢復（需用戶手動執行）

**唯一可清除目前 reset-required 狀態的方法是重新開機。**

```bash
sudo reboot
```

重開機後，GPU 計算功能應恢復正常。但若不解決根本原因，問題將在下次 Firefox WebGL 或 CUDA 操作觸發後再次發生。

**驗證方式（重開機後）**：
```bash
cd /home/ceai/Project/Pdfmark
.venv/bin/python -c "import torch; t = torch.tensor([1.0]).cuda(); print('GPU OK:', torch.cuda.get_device_name(0))"
```

---

### Phase 2 — 根本原因修復（二選一，需用戶決定）

#### 選項 A：重新啟用 GSP（建議優先嘗試）

**前提**：需先確認「之前的當機問題」症狀。如果原始當機是 Xid 13（ECC memory error）或 Xid 79（GPU crash），GSP 重啟後可能再次觸發。  
如果原始當機是 Xid 62 本身，那麼 GSP 停用根本沒有解決問題，應重啟 GSP。

**操作**：
```bash
# 移除 GSP 停用的 kernelstub 參數
sudo kernelstub -d "nvidia.NVreg_EnableGpuFirmware=0"
sudo reboot
```

**驗證**：
```bash
cat /proc/driver/nvidia/params | grep EnableGpuFirmware
# 預期: EnableGpuFirmware: 1
```

**優點**：讓 Blackwell 使用設計的 GSP 路徑，通道穩定性最佳  
**風險**：若原始當機問題是 GSP 相關 bug，則可能重現

---

#### 選項 B：保持 GSP 停用 + 緩解措施（保守方案）

保持 `NVreg_EnableGpuFirmware=0`，加入以下緩解措施降低 Xid 62 觸發機率：

**B-1：停用 Firefox 硬體加速**（移除 WebGL 對 GPU 通道的存取）
```
Firefox → about:config → layers.acceleration.force-enabled = false
Firefox → 設定 → 一般 → 效能 → 取消勾選「使用硬體加速（如果可用）」
```

**B-2：啟用 NVIDIA Persistence Daemon**（減少 GPU context 頻繁建立/銷毀）
```bash
sudo systemctl enable nvidia-persistenced
sudo systemctl start nvidia-persistenced
```

**B-3：移除 PreserveVideoMemoryAllocations**（降低 GPU 記憶體狀態不一致的風險）
```bash
sudo sed -i 's/^options nvidia NVreg_PreserveVideoMemoryAllocations=1/# options nvidia NVreg_PreserveVideoMemoryAllocations=1/' \
    /etc/modprobe.d/nvidia-graphics-drivers-kms.conf
sudo update-initramfs -u
sudo reboot
```

**注意**：移除 `PreserveVideoMemoryAllocations` 後，suspend/resume 時 GPU 記憶體不再保存，每次喚醒後 GPU 應用程式需要重新載入。

**優點**：不更動 GSP 設定，保持現有對原始問題的緩解  
**風險**：仍在 non-GSP 路徑上運行，未來可能再次觸發 Xid 62

---

### Phase 3 — Pdfmark 應用程式層面的容錯（不影響系統設定）

無論選擇 A 或 B，建議在 Pdfmark 加入 GPU 健康狀態預先檢測，在轉換開始前驗證 GPU 可用，若不可用則立即給出清楚的錯誤訊息（現有的 `_is_cuda_device_unavailable` 只在轉換失敗後才偵測）。

---

## 四、需用戶回答的問題

在實施 Phase 2 前，需要釐清：

1. **之前的當機問題症狀**：是整個系統凍結？還是只有應用程式崩潰？Xid 代碼是什麼（可查 `dmesg`）？
2. **當機發生場景**：是在執行 CUDA 運算時？還是只是正常使用桌面時？
3. **Phase 2 偏好**：傾向選項 A（重新啟用 GSP）還是選項 B（保持停用 + 緩解措施）？

---

## 五、成功標準

| 驗證項目 | 指令 | 預期結果 |
|----------|------|----------|
| GPU 計算可用 | `.venv/bin/python -c "import torch; torch.tensor([1.]).cuda()"` | 無錯誤 |
| 核心無 Xid 154 | `sudo dmesg | grep "Xid.*154"` | 無輸出 |
| 轉換成功 | Pdfmark 提交一個 PDF | 成功完成 |
| 無殘留進程 | 轉換結束後 `pgrep -a marker_single` | 無輸出 |

---

## 六、不在本計畫範圍內

- 驅動版本升降級（580.159.03 目前是最新穩定版）
- CUDA toolkit 重新安裝（環境本身正常，問題是硬體層面的重置狀態）
- `venv` / `venv-mineru` 任何 Python 套件更動
