"""MinerU 轉換引擎封裝

透過 subprocess 執行 mineru CLI，複用 converter.py 中的：
  - ConversionTask  (任務資料結構)
  - parse_progress()  (tqdm 進度解析，格式與 Marker 相容)
  - _unload_ollama_model()  (轉換前釋放 Ollama VRAM)
  - _INIT_KEYWORDS  (初始化階段關鍵字)
  - is_allowed_file()  (副檔名驗證)

架構與 MarkerConverter 相同：FIFO Queue + 單一 worker thread + watchdog。
"""

import contextlib
import copy
import logging
import os
import signal
import subprocess
import threading
import time
import uuid
import zipfile
from datetime import datetime
from queue import Queue

from config_manager import ConfigManager
from converter import (
    LOGS_DIR,
    ConversionTask,
    _INIT_KEYWORDS,
    _kill_stale_gpu_processes,
    _normalize_md_chars,
    _unload_ollama_model,
    is_allowed_file,
    parse_progress,
)

logger = logging.getLogger("pdfmark.mineru")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# MinerU tqdm stage 名稱對應中文顯示
_MINERU_STAGE_NAMES: dict[str, str] = {
    "Two Step Extraction": "VLM 頁面分析",
    "Layout Predict":      "版面偵測",
    "OCR-det":             "文字偵測",
    "OCR-rec Predict":     "文字辨識",
    "MFR Predict":         "數式辨識",
    "Processing pages":    "後處理",
}

# VLM / vLLM 初始化階段關鍵字（hybrid 後端首次執行時約 60s 無 tqdm 輸出）
_VLM_INIT_KEYWORDS: frozenset[str] = frozenset([
    "initializing", "v1 llm engine", "starting to load model",
    "loading safetensors", "torch.compile", "capturing cuda graphs",
    "warmup", "init engine", "loading weights",
    "vllm", "engine core", "model loading", "cuda graph",
])


class MinerUConverter:
    """MinerU 轉換引擎封裝，透過 subprocess 執行 mineru CLI。

    架構與 MarkerConverter 相同：FIFO 佇列 + 單一 worker thread。
    進度解析複用 converter.parse_progress()（tqdm 格式相容）。
    """

    def __init__(self, config_manager: ConfigManager,
                 conversion_lock: "threading.Lock | None" = None):
        self.config_manager = config_manager
        self.tasks: dict[str, ConversionTask] = {}
        self._queue: Queue = Queue()
        self._worker_thread: threading.Thread | None = None
        self._lock = threading.Lock()          # protects _worker_thread
        self._tasks_lock = threading.Lock()    # protects tasks dict mutations
        self._processes: dict[str, subprocess.Popen] = {}
        # 全域轉換鎖：若提供，確保整個伺服器同時只有 1 個轉換任務在執行。
        self._conversion_lock = conversion_lock
        self._start_health_watchdog()

    # ── Worker Management ──────────────────────────────────────────────────

    def _start_health_watchdog(self) -> None:
        """背景 watchdog：worker thread 非預期死亡時自動重啟。"""
        self._watchdog_stop = threading.Event()

        def _watchdog_loop():
            while not self._watchdog_stop.wait(30):
                with self._lock:
                    if (
                        self._worker_thread is not None
                        and not self._worker_thread.is_alive()
                    ):
                        logger.warning("MinerU worker thread died — restarting automatically")
                        self._worker_thread = threading.Thread(
                            target=self._worker_loop, daemon=True
                        )
                        self._worker_thread.start()

        t = threading.Thread(
            target=_watchdog_loop, daemon=True, name="mineru-worker-health-watchdog"
        )
        t.start()

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker_thread is None or not self._worker_thread.is_alive():
                self._worker_thread = threading.Thread(
                    target=self._worker_loop, daemon=True
                )
                self._worker_thread.start()

    def _worker_loop(self) -> None:
        while True:
            task_id = self._queue.get()
            if task_id is None:
                break
            task = self.tasks.get(task_id)
            if task and task.status == "pending":
                # ── 全域轉換鎖：等待其他引擎的轉換完成後才開始 ───────────
                _lock_ctx = (
                    self._conversion_lock
                    if self._conversion_lock is not None
                    else contextlib.nullcontext()
                )
                if self._conversion_lock is not None and self._conversion_lock.locked():
                    task.stage = "排隊等待中..."

                with _lock_ctx:
                    try:
                        self._run_conversion(task)
                    except Exception as exc:
                        logger.error(
                            "MinerU worker: unexpected exception for task %s: %s",
                            task_id, exc, exc_info=True,
                        )
                        if task.status not in ("completed", "cancelled"):
                            task.status = "failed"
                            task.error = f"[Worker 內部例外] {exc}"
                            task.completed_at = datetime.now()
            self._queue.task_done()

    # ── Public API ─────────────────────────────────────────────────────────

    def enqueue(
        self,
        file_path: str,
        backend: str = "pipeline",
        formula: bool = True,
        table: bool = True,
    ) -> ConversionTask:
        """加入轉換任務至 FIFO 佇列並回傳 ConversionTask 物件。"""
        task_id = uuid.uuid4().hex[:12]
        file_name = os.path.basename(file_path)

        if not os.path.isfile(file_path):
            task = ConversionTask(
                task_id=task_id, file_path=file_path, file_name=file_name,
                status="failed", error=f"檔案不存在: {file_path}",
            )
            with self._tasks_lock:
                self.tasks[task_id] = task
            return task

        if not is_allowed_file(file_name):
            task = ConversionTask(
                task_id=task_id, file_path=file_path, file_name=file_name,
                status="failed", error=f"不支援的檔案格式: {file_name}",
            )
            with self._tasks_lock:
                self.tasks[task_id] = task
            return task

        task = ConversionTask(
            task_id=task_id, file_path=file_path, file_name=file_name,
        )
        # MinerU-specific 參數附加至任務（dataclass 允許動態屬性）
        task._mineru_backend = backend   # type: ignore[attr-defined]
        task._mineru_formula = formula   # type: ignore[attr-defined]
        task._mineru_table = table       # type: ignore[attr-defined]
        # 立即快照目前設定，後續 _run_conversion 使用此副本，
        # 避免任務等待期間其他使用者透過 /api/config 修改全域設定造成競爭。
        task._frozen_config = copy.deepcopy(self.config_manager.get_config())

        with self._tasks_lock:
            self.tasks[task_id] = task
        self._queue.put(task_id)
        self._ensure_worker()
        return task

    def get_task(self, task_id: str) -> ConversionTask | None:
        return self.tasks.get(task_id)

    def get_task_dict(self, task_id: str) -> dict | None:
        """回傳任務資訊 dict，pending 任務附加 queue_position。"""
        task = self.tasks.get(task_id)
        if not task:
            return None
        d = task.to_dict()
        if task.status == "pending":
            with self._queue.mutex:
                queue_list = list(self._queue.queue)
            try:
                d["queue_position"] = queue_list.index(task_id) + 1
            except ValueError:
                d["queue_position"] = None
        d["engine"] = "mineru"
        d["backend"] = getattr(task, "_mineru_backend", "pipeline")
        return d

    def get_history(self) -> list[dict]:
        return [
            {**t.to_dict(), "engine": "mineru",
             "backend": getattr(t, "_mineru_backend", "pipeline")}
            for t in self.tasks.values()
            if t.status in ("completed", "failed")
        ]

    def get_active_tasks(self) -> list[dict]:
        """回傳 pending/running 任務列表（頁面重載後 UI 恢復用）。"""
        with self._queue.mutex:
            queue_list = list(self._queue.queue)
        result = []
        for t in self.tasks.values():
            if t.status in ("pending", "running"):
                d = t.to_dict()
                if t.status == "pending":
                    try:
                        d["queue_position"] = queue_list.index(t.task_id) + 1
                    except ValueError:
                        d["queue_position"] = None
                d["engine"] = "mineru"
                d["backend"] = getattr(t, "_mineru_backend", "pipeline")
                result.append(d)
        return result

    def cancel_task(self, task_id: str) -> bool:
        task = self.tasks.get(task_id)
        if not task:
            return False
        if task.status == "pending":
            task.status = "cancelled"
            task.stage = "已取消"
            task.error = "使用者取消"
            task.completed_at = datetime.now()
            return True
        if task.status == "running":
            proc = self._processes.get(task_id)
            if proc:
                try:
                    pgid = os.getpgid(proc.pid)
                    os.killpg(pgid, signal.SIGTERM)
                    def _force_kill(pgid=pgid):
                        try:
                            os.killpg(pgid, signal.SIGKILL)
                        except OSError:
                            pass
                    threading.Timer(2.0, _force_kill).start()
                except OSError:
                    proc.kill()
            task.stage = "取消中..."
            return True
        return False

    def delete_task(self, task_id: str) -> bool:
        with self._tasks_lock:
            if task_id in self.tasks:
                task = self.tasks[task_id]
                if task.status in ("completed", "failed", "cancelled"):
                    del self.tasks[task_id]
                    return True
        return False

    def compress_output(self, task_id: str) -> str | None:
        task = self.tasks.get(task_id)
        if not task or not task.output_path or not os.path.isdir(task.output_path):
            return None
        if task.zip_path and os.path.isfile(task.zip_path):
            return task.zip_path

        zip_path = task.output_path.rstrip("/") + ".zip"
        try:
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for root, _dirs, files in os.walk(task.output_path):
                    for fname in files:
                        if fname.endswith(".zip"):
                            continue
                        fpath = os.path.join(root, fname)
                        arcname = os.path.relpath(fpath, os.path.dirname(task.output_path))
                        zf.write(fpath, arcname)
            task.zip_path = zip_path
            return zip_path
        except OSError as exc:
            logger.warning("compress_output failed for %s: %s", task_id, exc)
            return None

    # ── Internal Helpers ───────────────────────────────────────────────────

    def _build_cli_args(
        self, file_path: str, output_dir: str,
        backend: str, formula: bool, table: bool,
        mineru_cfg: dict | None = None,
    ) -> list[str]:
        # 優先使用呼叫端傳入的凍結設定，避免讀取 live config_manager
        if mineru_cfg is None:
            mineru_cfg = self.config_manager.get_config().get("mineru", {})
        venv_path = mineru_cfg.get("venv_path", ".venv-mineru")
        if not os.path.isabs(venv_path):
            venv_path = os.path.join(BASE_DIR, venv_path)
        venv_bin = os.path.join(venv_path, "bin", "mineru")

        return [
            venv_bin,
            "-p", file_path,
            "-o", output_dir,
            "-b", backend,
            "-f", "true" if formula else "false",
            "-t", "true" if table else "false",
        ]

    def _find_output_dir(self, output_base: str, file_stem: str) -> str | None:
        """MinerU 輸出目錄搜尋：結構為 <output_base>/<stem>/<backend_subdir>/。

        直接走訪 stem 目錄，找到含 .md 文件的最深子目錄即回傳。
        """
        stem_dir = os.path.join(output_base, file_stem)
        if not os.path.isdir(stem_dir):
            return None
        for root, _dirs, files in os.walk(stem_dir):
            md_files = [
                f for f in files
                if f.endswith(".md") and os.path.getsize(os.path.join(root, f)) > 0
            ]
            if md_files:
                return root
        return None

    def _run_conversion(self, task: ConversionTask) -> None:
        task.status = "running"
        task.started_at = datetime.now()

        backend = getattr(task, "_mineru_backend", "pipeline")
        formula = getattr(task, "_mineru_formula", True)
        table = getattr(task, "_mineru_table", True)


        # ── 使用入佇列時凍結的設定，防止並發使用者修改 /api/config 造成競爭 ──
        cfg = task._frozen_config if task._frozen_config else self.config_manager.get_config()
        mineru_cfg = cfg.get("mineru", {})

        # 解析輸出目錄（使用 MinerU 專屬設定，不依賴 general.output_dir）
        output_dir = mineru_cfg.get("output_dir", "./converted")
        if not os.path.isabs(output_dir):
            output_dir = os.path.normpath(os.path.join(BASE_DIR, output_dir))
        os.makedirs(output_dir, exist_ok=True)

        max_secs = int(mineru_cfg.get("max_seconds", 1000))
        watchdog_timeout = int(mineru_cfg.get("watchdog_timeout", 120))
        save_log = cfg.get("conversion", {}).get("save_conv_log", True)

        # Fix 2: 任務開始前清除殘留的 marker_single / mineru 進程
        _kill_stale_gpu_processes()

        # Hybrid 模式開始前必然釋放 Ollama VRAM（best-effort，避免 vLLM + Ollama 並存 CUDA OOM）。
        # 不依賴 llm.enabled / provider 設定：前一個 Marker 任務可能已將模型載入 VRAM，
        # 但本任務的凍結設定未必記錄此狀態。_unload_ollama_model 本身安全無副作用。
        ollama_cfg = cfg.get("llm", {}).get("ollama", {})
        if backend == "hybrid-auto-engine":
            _unload_ollama_model(
                ollama_cfg.get("base_url", "http://localhost:11434"),
                ollama_cfg.get("model", ""),
            )

        cmd = self._build_cli_args(task.file_path, output_dir, backend, formula, table,
                                   mineru_cfg=mineru_cfg)

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env.setdefault("PYTORCH_ALLOC_CONF", "expandable_segments:True")

        stderr_lines: list[str] = []   # 提前定義，確保 finally 中可引用
        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                cwd=BASE_DIR,
                start_new_session=True,
            )
            self._processes[task.task_id] = process

            # ── Subprocess Watchdog ───────────────────────────────────────
            _timeout_reason: list[str] = []
            _watchdog_stop = threading.Event()
            last_output_time: list[float] = [time.monotonic()]
            hard_deadline = time.monotonic() + max_secs

            def _kill_process_group(reason: str) -> None:
                _timeout_reason.append(reason)
                task.stage = f"逾時中斷: {reason}"
                try:
                    pgid = os.getpgid(process.pid)
                    os.killpg(pgid, signal.SIGTERM)
                    def _force(pgid=pgid):
                        try:
                            os.killpg(pgid, signal.SIGKILL)
                        except OSError:
                            pass
                    threading.Timer(3.0, _force).start()
                except OSError:
                    try:
                        process.kill()
                    except OSError:
                        pass

            def _watchdog_loop() -> None:
                while not _watchdog_stop.wait(5):
                    now = time.monotonic()
                    idle = now - last_output_time[0]
                    if idle >= watchdog_timeout:
                        _kill_process_group(
                            f"subprocess 靜默超過 {watchdog_timeout}s"
                        )
                        return
                    if now >= hard_deadline:
                        _kill_process_group(
                            f"轉換時間超過最長限制 {max_secs}s"
                        )
                        return

            watchdog_t = threading.Thread(
                target=_watchdog_loop, daemon=True,
                name=f"mineru-watchdog-{task.task_id}",
            )
            watchdog_t.start()
            # ─────────────────────────────────────────────────────────────

            task.stage = "初始化中..."
            is_hybrid = backend == "hybrid-auto-engine"
            first_tqdm_seen = False

            for raw_line in process.stderr:
                last_output_time[0] = time.monotonic()
                for line in raw_line.replace("\r", "\n").split("\n"):
                    line = line.strip()
                    if not line:
                        continue
                    stderr_lines.append(line)

                    progress = parse_progress(line)
                    if progress:
                        first_tqdm_seen = True
                        raw_stage = progress["stage"]
                        task.progress = progress["progress"]
                        task.stage = _MINERU_STAGE_NAMES.get(raw_stage, raw_stage)
                        task.detail = progress["detail"]
                        task.speed = progress["speed"]
                        task.pages_done = progress["pages_done"]
                        task.pages_total = progress["pages_total"]
                    else:
                        if not first_tqdm_seen:
                            lower = line.lower()
                            if is_hybrid and any(kw in lower for kw in _VLM_INIT_KEYWORDS):
                                task.stage = "VLM 初始化中（首次需 ~60s）..."
                            elif any(kw in lower for kw in _INIT_KEYWORDS):
                                task.stage = "模型載入中..."
                            else:
                                task.stage = "初始化中..."
                        task.log_tail = (task.log_tail + [line])[-8:]

            _watchdog_stop.set()

            if save_log and stderr_lines:
                os.makedirs(LOGS_DIR, exist_ok=True)
                log_file = os.path.join(LOGS_DIR, f"{task.task_id}.conv.log")
                try:
                    with open(log_file, "w", encoding="utf-8") as lf:
                        lf.write(
                            f"# MinerU Task: {task.task_id}  "
                            f"File: {task.file_name}  Backend: {backend}\n"
                        )
                        lf.write(f"# CMD: {' '.join(cmd)}\n\n")
                        lf.write("\n".join(stderr_lines))
                    task.log_path = log_file
                except OSError as exc:
                    logger.warning("Could not write MinerU conv log: %s", exc)

            task.stage = "後處理中..."
            task.speed = ""
            process.wait()
            self._processes.pop(task.task_id, None)

            if process.returncode == 0:
                stem = os.path.splitext(task.file_name)[0]
                actual_output_path = self._find_output_dir(output_dir, stem)

                if actual_output_path:
                    task.status = "completed"
                    task.progress = 1.0
                    task.stage = "完成"
                    task.output_path = actual_output_path
                    # Post-processing: fix OCR/encoding errors in .md output
                    norm_count = _normalize_md_chars(actual_output_path)
                    if norm_count:
                        logger.info(
                            "Task %s: normalized %d char/word(s) in MD output",
                            task.task_id, norm_count,
                        )
                else:
                    task.status = "failed"
                    task.stage = "失敗"
                    task.error = (
                        f"mineru 退出碼 0，但未找到有效的輸出 .md 文件。"
                        f"預期路徑：{os.path.join(output_dir, stem)}"
                    )
            elif process.returncode in (-signal.SIGTERM, -signal.SIGKILL):
                if _timeout_reason:
                    task.status = "failed"
                    task.error = f"逾時中斷: {_timeout_reason[0]}"
                    task.stage = "失敗"
                else:
                    task.status = "cancelled"
                    task.stage = "已取消"
            else:
                task.status = "failed"
                task.stage = "失敗"
                error_tail = "\n".join(stderr_lines[-20:]).strip()
                task.error = (
                    f"mineru 退出碼: {process.returncode}\n{error_tail}"
                    if error_tail else f"mineru 退出碼: {process.returncode}"
                )
                if backend == "hybrid-auto-engine":
                    _vllm_err_kws = [
                        "engine core initialization failed",
                        "cuda error",
                        "failed core proc",
                        "cudaerrordevicesunavailable",
                    ]
                    if any(kw in (task.error or "").lower() for kw in _vllm_err_kws):
                        # Fix 3: 跨引擎切換（Marker → MinerU hybrid）後 CUDA context
                        # 尚未釋放時，等待 15s 讓驅動回收後自動重試一次。
                        if not getattr(task, "_cuda_retried", False):
                            task._cuda_retried = True  # type: ignore[attr-defined]
                            logger.warning(
                                "MinerU hybrid CUDA device unavailable "
                                "— waiting 15s then retrying once"
                            )
                            task.stage = "等待 GPU 資源... (自動重試中)"
                            time.sleep(15)
                            self._run_conversion(task)
                            return
                        # Fix 1: 重試仍失敗 → 釋放全域鎖前等待 8s，
                        # 防止後續任務立即看到 cudaErrorDevicesUnavailable。
                        logger.warning(
                            "MinerU hybrid vllm failure detected "
                            "\u2014 waiting 8s for CUDA context cleanup"
                        )
                        time.sleep(8)

        except Exception as exc:
            logger.error(
                "MinerU _run_conversion unexpected error for task %s: %s",
                task.task_id, exc, exc_info=True,
            )
            task.status = "failed"
            task.stage = "失敗"
            task.error = str(exc)
        finally:
            task.completed_at = datetime.now()
            self._processes.pop(task.task_id, None)
