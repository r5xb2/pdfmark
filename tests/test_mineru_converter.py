"""MinerU converter unit tests (T-MU-01 ~ T-MU-11).

這些測試不依賴實際的 mineru CLI 或 GPU。
所有 subprocess.Popen 呼叫均以 monkeypatch 替換，測試邏輯完全在記憶體中執行。
"""

import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config_manager import ConfigManager
from mineru_converter import MinerUConverter, _MINERU_STAGE_NAMES


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def mu_config(tmp_path):
    settings_path = str(tmp_path / "settings.json")
    cm = ConfigManager(settings_path)
    cm.load()
    # Point output_dir to tmp so tests don't pollute project directories
    cfg = cm.get_config()
    cfg["mineru"]["output_dir"] = str(tmp_path / "converted")
    cfg["mineru"]["max_seconds"] = 30
    cfg["mineru"]["watchdog_timeout"] = 10
    return cm


@pytest.fixture
def mu_converter(mu_config):
    return MinerUConverter(mu_config)


@pytest.fixture
def sample_pdf(tmp_path):
    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(
        b"%PDF-1.0\n1 0 obj<</Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Kids[]>>endobj\ntrailer<</Root 1 0 R>>"
    )
    return str(pdf_path)


# ── Helper: fake process ──────────────────────────────────────────────────────

class _FakeStderr:
    """A fake stderr that yields pre-defined lines then closes."""
    def __init__(self, lines):
        self._lines = iter(lines)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._lines)


class _FakeProcess:
    def __init__(self, lines=None, returncode=0):
        self.returncode = returncode
        self.pid = 99999
        self.stderr = _FakeStderr(lines or [])

    def wait(self):
        pass

    def kill(self):
        pass


# ── T-MU-01: enqueue returns ConversionTask with correct initial state ────────

def test_T_MU_01_enqueue_returns_task(mu_converter, sample_pdf):
    task = mu_converter.enqueue(sample_pdf, backend="pipeline")
    assert task.task_id
    assert task.file_name == "sample.pdf"
    assert task.status in ("pending", "running", "completed")
    assert getattr(task, "_mineru_backend") == "pipeline"


# ── T-MU-02: enqueue non-existent file → status=failed immediately ────────────

def test_T_MU_02_enqueue_missing_file(mu_converter):
    task = mu_converter.enqueue("/no/such/file.pdf")
    assert task.status == "failed"
    assert "不存在" in task.error


# ── T-MU-03: enqueue unsupported extension → status=failed immediately ────────

def test_T_MU_03_enqueue_bad_extension(mu_converter, tmp_path):
    bad = tmp_path / "doc.xyz"
    bad.write_text("not a pdf")
    task = mu_converter.enqueue(str(bad))
    assert task.status == "failed"
    assert "格式" in task.error


# ── T-MU-04: get_task_dict includes engine and backend fields ─────────────────

def test_T_MU_04_get_task_dict_fields(mu_converter, sample_pdf):
    task = mu_converter.enqueue(sample_pdf, backend="hybrid-auto-engine")
    d = mu_converter.get_task_dict(task.task_id)
    assert d is not None
    assert d["engine"] == "mineru"
    assert d["backend"] == "hybrid-auto-engine"
    assert "task_id" in d
    assert "status" in d


# ── T-MU-05: get_task_dict returns None for unknown task_id ───────────────────

def test_T_MU_05_get_task_dict_unknown(mu_converter):
    assert mu_converter.get_task_dict("deadbeef0000") is None


# ── T-MU-06: get_task_dict queue_position for multiple pending tasks ──────────

def test_T_MU_06_queue_position(mu_converter, tmp_path, monkeypatch):
    """Two queued tasks should get consecutive queue positions (1, 2)."""
    import subprocess

    # Patch Popen to never actually run
    def _fake_popen(*args, **kwargs):
        return _FakeProcess(lines=[], returncode=0)

    # Make enqueue not start the worker by patching _ensure_worker to no-op
    original_ensure = mu_converter._ensure_worker
    monkeypatch.setattr(mu_converter, "_ensure_worker", lambda: None)

    pdfs = []
    for i in range(2):
        p = tmp_path / f"q{i}.pdf"
        p.write_bytes(b"%PDF-1.0\ntrailer<</Root 1 0 R>>")
        pdfs.append(str(p))

    task_a = mu_converter.enqueue(pdfs[0], backend="pipeline")
    task_b = mu_converter.enqueue(pdfs[1], backend="pipeline")

    d_a = mu_converter.get_task_dict(task_a.task_id)
    d_b = mu_converter.get_task_dict(task_b.task_id)
    assert d_a["queue_position"] == 1
    assert d_b["queue_position"] == 2


# ── T-MU-07: cancel_task cancels a pending task ──────────────────────────────

def test_T_MU_07_cancel_pending_task(mu_converter, sample_pdf, monkeypatch):
    monkeypatch.setattr(mu_converter, "_ensure_worker", lambda: None)
    task = mu_converter.enqueue(sample_pdf, backend="pipeline")
    assert task.status == "pending"
    result = mu_converter.cancel_task(task.task_id)
    assert result is True
    assert task.status == "cancelled"


# ── T-MU-08: stage names are mapped to Chinese ───────────────────────────────

def test_T_MU_08_stage_names():
    assert _MINERU_STAGE_NAMES.get("Two Step Extraction") == "VLM 頁面分析"
    assert _MINERU_STAGE_NAMES.get("Layout Predict") == "版面偵測"
    assert _MINERU_STAGE_NAMES.get("OCR-det") == "文字偵測"
    assert _MINERU_STAGE_NAMES.get("OCR-rec Predict") == "文字辨識"
    assert _MINERU_STAGE_NAMES.get("MFR Predict") == "數式辨識"
    assert _MINERU_STAGE_NAMES.get("Processing pages") == "後處理"


# ── T-MU-09: _build_cli_args produces correct mineru command ─────────────────

def test_T_MU_09_build_cli_args(mu_converter):
    cmd = mu_converter._build_cli_args(
        file_path="/tmp/doc.pdf",
        output_dir="/tmp/out",
        backend="pipeline",
        formula=True,
        table=False,
    )
    assert cmd[0].endswith("mineru")          # executable path ends with 'mineru'
    assert "-p" in cmd
    assert "/tmp/doc.pdf" in cmd
    assert "-o" in cmd
    assert "/tmp/out" in cmd
    assert "-b" in cmd
    assert "pipeline" in cmd
    assert "-f" in cmd
    assert "true" in cmd
    assert "-t" in cmd
    assert "false" in cmd


# ── T-MU-10: _find_output_dir finds nested .md file ─────────────────────────

def test_T_MU_10_find_output_dir(mu_converter, tmp_path):
    # Simulate MinerU output structure: <base>/<stem>/<backend_dir>/<stem>.md
    stem = "my_document"
    backend_dir = tmp_path / stem / "pipeline"
    backend_dir.mkdir(parents=True)
    md_file = backend_dir / f"{stem}.md"
    md_file.write_text("# Content", encoding="utf-8")

    result = mu_converter._find_output_dir(str(tmp_path), stem)
    assert result == str(backend_dir)


# ── T-MU-11: successful subprocess → task.status == completed ────────────────

def test_T_MU_11_successful_conversion(mu_converter, sample_pdf, tmp_path, monkeypatch):
    """End-to-end: mock subprocess returns 0 and creates output .md file."""
    import subprocess
    import mineru_converter as mu_mod

    # P3 fix: redirect LOGS_DIR to tmp_path to avoid polluting project logs/
    monkeypatch.setattr(mu_mod, "LOGS_DIR", str(tmp_path / "logs"))

    stem = "sample"
    output_dir = mu_converter.config_manager.get_config()["mineru"]["output_dir"]
    out_backend_dir = os.path.join(output_dir, stem, "pipeline")
    os.makedirs(out_backend_dir, exist_ok=True)
    (os.path.join(out_backend_dir, f"{stem}.md") and
     open(os.path.join(out_backend_dir, f"{stem}.md"), "w").write("# OK"))

    tqdm_line = "Layout Predict: 100%|████████| 10/10 [00:05<00:00, 1.00it/s]\n"

    def _fake_popen(*args, **kwargs):
        return _FakeProcess(lines=[tqdm_line], returncode=0)

    monkeypatch.setattr("mineru_converter.subprocess.Popen", _fake_popen)

    task = mu_converter.enqueue(sample_pdf, backend="pipeline")
    # Wait for worker to finish
    for _ in range(60):
        if task.status not in ("pending", "running"):
            break
        time.sleep(0.1)

    assert task.status == "completed", f"Unexpected status: {task.status} — {task.error}"
    assert task.output_path
    assert task.progress == 1.0


# ── T-MU-12: hybrid CUDA unavailable → auto-retry once then succeed ──────────

def test_T_MU_12_hybrid_cuda_retry_succeeds(mu_converter, sample_pdf, tmp_path, monkeypatch):
    """Fix 3: first hybrid attempt gets cudaErrorDevicesUnavailable;
    converter waits 15s and retries → second attempt succeeds."""
    import mineru_converter as mu_mod

    monkeypatch.setattr(mu_mod, "LOGS_DIR", str(tmp_path / "logs"))

    stem = "sample"
    output_dir = mu_converter.config_manager.get_config()["mineru"]["output_dir"]
    out_dir = os.path.join(output_dir, stem, "hybrid_auto")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, f"{stem}.md"), "w") as fh:
        fh.write("# OK")

    cuda_err_line = (
        "torch.AcceleratorError: CUDA error: "
        "CUDA-capable device(s) is/are busy or unavailable\n"
    )
    ok_line = "Processing pages: 100%|████| 5/5 [00:02<00:00]\n"

    call_count = {"n": 0}

    def _fake_popen(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            # First call: simulate cudaErrorDevicesUnavailable
            return _FakeProcess(lines=[cuda_err_line], returncode=1)
        # Second call (retry): simulate success
        return _FakeProcess(lines=[ok_line], returncode=0)

    monkeypatch.setattr("mineru_converter.subprocess.Popen", _fake_popen)
    # Speed up the 15s wait so the test doesn't take 15 real seconds.
    # Capture real sleep BEFORE patching (monkeypatch replaces it on the time module).
    _real_sleep = time.sleep
    monkeypatch.setattr("mineru_converter.time.sleep", lambda _: None)

    task = mu_converter.enqueue(sample_pdf, backend="hybrid-auto-engine")
    for _ in range(100):
        if task.status not in ("pending", "running"):
            break
        _real_sleep(0.1)  # use captured reference, not the patched time.sleep

    assert call_count["n"] == 2, "Expected exactly 2 Popen calls (first fail + retry)"
    assert task.status == "completed", f"Expected completed, got {task.status}: {task.error}"
    assert getattr(task, "_cuda_retried", False) is True


# ── T-MU-13: hybrid CUDA unavailable → retry also fails → status failed ───────

def test_T_MU_13_hybrid_cuda_retry_both_fail(mu_converter, sample_pdf, tmp_path, monkeypatch):
    """Fix 3: both first and retry attempts fail → task is marked failed."""
    import mineru_converter as mu_mod

    monkeypatch.setattr(mu_mod, "LOGS_DIR", str(tmp_path / "logs"))

    cuda_err_line = (
        "RuntimeError: Engine core initialization failed. "
        "See root cause above. Failed core proc(s): {}\n"
    )

    def _fake_popen(*args, **kwargs):
        return _FakeProcess(lines=[cuda_err_line], returncode=1)

    monkeypatch.setattr("mineru_converter.subprocess.Popen", _fake_popen)
    _real_sleep = time.sleep
    monkeypatch.setattr("mineru_converter.time.sleep", lambda _: None)

    task = mu_converter.enqueue(sample_pdf, backend="hybrid-auto-engine")
    for _ in range(100):
        if task.status not in ("pending", "running"):
            break
        _real_sleep(0.1)

    assert task.status == "failed"
    assert getattr(task, "_cuda_retried", False) is True
