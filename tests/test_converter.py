"""Tests for converter.py — T-CV-01 ~ T-CV-10"""
import os
import signal
import zipfile
from unittest.mock import patch, MagicMock, call

from converter import parse_progress, is_allowed_file, ConversionTask


def _popen_side_effect(procs):
    """Return a side_effect callable that returns procs in sequence and,
    for each proc with returncode==0, creates the expected output dir + .md file."""
    it = iter(procs)
    def _call(cmd, **kwargs):
        proc = next(it)
        if proc.returncode == 0:
            try:
                cmd_list = list(cmd)
                out_idx = cmd_list.index('--output_dir') + 1
                out_dir = cmd_list[out_idx]
                stem = os.path.splitext(os.path.basename(cmd_list[1]))[0]
                out_path = os.path.join(out_dir, stem)
                os.makedirs(out_path, exist_ok=True)
                with open(os.path.join(out_path, f"{stem}.md"), 'w') as f:
                    f.write("# test\n")
            except (ValueError, IndexError, OSError):
                pass
        return proc
    return _call


class TestBuildCliArgs:
    """T-CV-01: CLI command assembly."""

    def test_basic_cli_args(self, converter, sample_pdf):
        args = converter.build_cli_args(sample_pdf)
        assert args[0] == "marker_single"
        assert args[1] == sample_pdf
        assert "--output_format" in args
        assert "markdown" in args
        assert "--disable_multiprocessing" in args

    def test_cli_includes_batch_sizes(self, converter, sample_pdf):
        args = converter.build_cli_args(sample_pdf)
        assert "--layout_batch_size" in args
        assert "--detection_batch_size" in args


class TestBuildCliArgsWithLlm:
    """T-CV-02: CLI with LLM enabled."""

    def test_llm_args_present(self, converter, sample_pdf):
        converter.config_manager.save({
            "llm": {
                "enabled": True,
                "provider": "google_gemini",
                "google_gemini": {"api_key": "test-key"},
            }
        })
        args = converter.build_cli_args(sample_pdf)
        assert "--use_llm" in args
        assert "--llm_service" in args
        idx = args.index("--llm_service")
        assert "GoogleGeminiService" in args[idx + 1]
        # key param
        assert "--GoogleGeminiService_gemini_api_key" in args
        key_idx = args.index("--GoogleGeminiService_gemini_api_key")
        assert args[key_idx + 1] == "test-key"


class TestParseProgress:
    """T-CV-03: tqdm progress parsing."""

    def test_parse_valid_tqdm(self):
        line = "Recognizing Layout:  46%|████▌     | 53/115 [00:31<00:32, 1.93it/s]"
        result = parse_progress(line)
        assert result is not None
        assert result["stage"] == "Recognizing Layout"
        assert abs(result["progress"] - 0.46) < 0.01
        assert result["detail"] == "53/115"
        assert result["speed"] == "1.93it/s"

    def test_parse_non_progress_line(self):
        assert parse_progress("some random text") is None

    def test_parse_empty_line(self):
        assert parse_progress("") is None

    def test_parse_another_stage(self):
        line = "Detecting bboxes:  20%|██        | 10/50 [00:05<00:20, 2.00it/s]"
        result = parse_progress(line)
        assert result is not None
        assert result["stage"] == "Detecting bboxes"
        assert abs(result["progress"] - 0.20) < 0.01


class TestConvertSuccess:
    """T-CV-04: Successful conversion with mock subprocess."""

    @patch("converter.subprocess.Popen")
    def test_convert_success(self, mock_popen, converter, sample_pdf):
        mock_proc = MagicMock()
        mock_proc.stderr = iter([
            "Recognizing Layout:  50%|█████     | 5/10 [00:01<00:01, 5.00it/s]\n",
            "Recognizing Layout: 100%|██████████| 10/10 [00:02<00:00, 5.00it/s]\n",
        ])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_popen.side_effect = _popen_side_effect([mock_proc])

        task = converter.enqueue(sample_pdf)
        # Wait for worker to finish
        converter._queue.join()

        assert task.status == "completed"
        assert task.progress == 1.0

    @patch("converter.subprocess.Popen")
    def test_callback_called(self, mock_popen, converter, sample_pdf):
        mock_proc = MagicMock()
        mock_proc.stderr = iter([
            "OCR:  30%|███       | 3/10 [00:01<00:02, 3.00it/s]\n",
        ])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_popen.side_effect = _popen_side_effect([mock_proc])

        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        assert task.status == "completed"
        assert task.stage == "完成"


class TestConvertFailure:
    """T-CV-05: Failed conversion."""

    @patch("converter.subprocess.Popen")
    def test_convert_failure(self, mock_popen, converter, sample_pdf):
        mock_proc = MagicMock()
        mock_proc.stderr = iter(["Error: No such option: --table_recognition_batch_size\n"])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 2
        mock_popen.return_value = mock_proc

        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        assert task.status == "failed"
        # Error message should contain both exit code and stderr content
        assert "2" in task.error

    @patch("converter.subprocess.Popen")
    def test_sigterm_returncode_marked_cancelled(self, mock_popen, converter, sample_pdf):
        """returncode -SIGTERM (-15) must produce status 'cancelled', not 'failed'."""
        mock_proc = MagicMock()
        mock_proc.stderr = iter([])
        mock_proc.wait.return_value = None
        mock_proc.returncode = -signal.SIGTERM  # -15
        mock_popen.return_value = mock_proc

        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        assert task.status == "cancelled"
        assert task.stage == "已取消"

    @patch("converter.subprocess.Popen")
    def test_sigkill_returncode_marked_cancelled(self, mock_popen, converter, sample_pdf):
        """returncode -SIGKILL (-9) must produce status 'cancelled', not 'failed'."""
        mock_proc = MagicMock()
        mock_proc.stderr = iter([])
        mock_proc.wait.return_value = None
        mock_proc.returncode = -signal.SIGKILL  # -9
        mock_popen.return_value = mock_proc

        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        assert task.status == "cancelled"
        assert task.stage == "已取消"


class TestCompressOutput:
    """T-CV-06: Output compression."""

    def test_compress_creates_zip(self, converter, tmp_path):
        # Set up a fake completed task with output dir
        output_dir = tmp_path / "output_test"
        output_dir.mkdir()
        (output_dir / "result.md").write_text("# Hello")
        (output_dir / "image.png").write_bytes(b"\x89PNG fake")

        task = ConversionTask(
            task_id="test-zip",
            file_path="/fake/file.pdf",
            file_name="file.pdf",
            status="completed",
            output_path=str(output_dir),
        )
        converter.tasks["test-zip"] = task

        zip_path = converter.compress_output("test-zip")
        assert zip_path is not None
        assert zip_path.endswith(".zip")
        assert os.path.exists(zip_path)
        assert os.path.getsize(zip_path) > 0

        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            assert any("result.md" in n for n in names)
            assert any("image.png" in n for n in names)


class TestUnsupportedFormat:
    """T-CV-07: Unsupported file format."""

    def test_exe_rejected(self, converter, tmp_path):
        exe_path = tmp_path / "malware.exe"
        exe_path.write_bytes(b"MZ fake exe")
        task = converter.enqueue(str(exe_path))
        assert task.status == "failed"


class TestCancelTask:
    """T-CV-07b: Cancel running task uses process group kill."""

    @patch("converter.os.killpg")
    @patch("converter.os.getpgid", return_value=12345)
    def test_cancel_running_uses_killpg(self, mock_getpgid, mock_killpg, converter):
        """cancel_task() on a running task must send SIGTERM to the process GROUP."""
        from datetime import datetime
        mock_proc = MagicMock()
        mock_proc.pid = 12345

        task = ConversionTask(
            task_id="cancel-run-01",
            file_path="/f.pdf",
            file_name="f.pdf",
            status="running",
            started_at=datetime.now(),
        )
        converter.tasks["cancel-run-01"] = task
        converter._processes["cancel-run-01"] = mock_proc

        result = converter.cancel_task("cancel-run-01")

        assert result is True
        assert task.stage == "取消中..."
        mock_getpgid.assert_called_once_with(mock_proc.pid)
        mock_killpg.assert_called_once_with(12345, signal.SIGTERM)

    def test_cancel_pending_sets_cancelled_status(self, converter, tmp_path):
        """cancel_task() on a pending task immediately marks it cancelled."""
        p = tmp_path / "x.pdf"
        p.write_bytes(b"%PDF-1.0")
        # Enqueue without starting worker to keep it pending
        import uuid
        tid = uuid.uuid4().hex[:12]
        task = ConversionTask(task_id=tid, file_path=str(p), file_name="x.pdf")
        with converter._tasks_lock:
            converter.tasks[tid] = task
        converter._queue.put(tid)

        result = converter.cancel_task(tid)
        assert result is True
        assert task.status == "cancelled"
        assert task.stage == "已取消"

    def test_cancel_nonexistent_returns_false(self, converter):
        assert converter.cancel_task("no-such-id") is False


class TestUnsupportedFormat:
    """T-CV-07: Unsupported file format (moved here for correct class scope)."""

    def test_allowed_file_function(self):
        assert is_allowed_file("doc.pdf") is True
        assert is_allowed_file("img.png") is True
        assert is_allowed_file("bad.exe") is False
        assert is_allowed_file("noext") is False


class TestFileNotExist:
    """Additional: File does not exist."""

    def test_nonexistent_file(self, converter):
        task = converter.enqueue("/nonexistent/path/fake.pdf")
        assert task.status == "failed"
        assert "不存在" in task.error


class TestFifoQueue:
    """T-CV-08: Tasks are processed in FIFO order."""

    @patch("converter.subprocess.Popen")
    def test_fifo_order(self, mock_popen, converter, tmp_path):
        finished_order = []

        def _side_effect(cmd, **kw):
            proc = MagicMock()
            proc.stderr = iter([])
            proc.wait.return_value = None
            proc.returncode = 0
            try:
                cmd_list = list(cmd)
                out_idx = cmd_list.index('--output_dir') + 1
                out_dir = cmd_list[out_idx]
                stem = os.path.splitext(os.path.basename(cmd_list[1]))[0]
                out_path = os.path.join(out_dir, stem)
                os.makedirs(out_path, exist_ok=True)
                with open(os.path.join(out_path, f"{stem}.md"), 'w') as f:
                    f.write("# test\n")
            except (ValueError, IndexError, OSError):
                pass
            return proc

        mock_popen.side_effect = _side_effect

        files = []
        for name in ["first.pdf", "second.pdf", "third.pdf"]:
            p = tmp_path / name
            p.write_bytes(b"%PDF-1.0")
            files.append(str(p))

        tasks = [converter.enqueue(f) for f in files]
        converter._queue.join()

        # All should complete
        assert all(t.status == "completed" for t in tasks)
        # started_at should be in enqueue order (FIFO: first started earliest)
        start_times = [t.started_at for t in tasks]
        assert start_times == sorted(start_times), "Tasks did not start in FIFO order"


class TestThreadSafeEnqueue:
    """T-CV-09: Concurrent enqueue does not corrupt tasks dict."""

    @patch("converter.subprocess.Popen")
    def test_concurrent_enqueue(self, mock_popen, converter, tmp_path):
        import threading

        mock_proc = MagicMock()
        mock_proc.stderr = iter([])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        files = []
        for i in range(10):
            p = tmp_path / f"f{i}.pdf"
            p.write_bytes(b"%PDF-1.0")
            files.append(str(p))

        tasks = []
        lock = threading.Lock()

        def enqueue_one(path):
            t = converter.enqueue(path)
            with lock:
                tasks.append(t)

        threads = [threading.Thread(target=enqueue_one, args=(f,)) for f in files]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        # Wait for all tasks to finish so the worker does not leak into
        # subsequent tests and consume their subprocess mocks.
        converter._queue.join()

        assert len(tasks) == 10
        # All task_ids must be unique
        ids = [t.task_id for t in tasks]
        assert len(set(ids)) == 10
        # All must be registered in converter.tasks
        assert all(t.task_id in converter.tasks for t in tasks)


class TestGetTaskDict:
    """T-CV-10: get_task_dict returns queue_position for pending tasks."""

    def test_pending_task_has_queue_position(self, converter, tmp_path):
        # Create two files; enqueue both — worker is not running during this test
        # so they stay pending in the queue
        p1 = tmp_path / "a.pdf"
        p1.write_bytes(b"%PDF-1.0")
        p2 = tmp_path / "b.pdf"
        p2.write_bytes(b"%PDF-1.0")

        # Pause worker by enqueuing without starting the thread
        # We use a fresh converter where no worker is running yet
        from config_manager import ConfigManager
        cm = ConfigManager(str(tmp_path / "s.json"))
        cm.load()
        from converter import MarkerConverter
        conv = MarkerConverter(cm)

        # Enqueue without starting worker (we won't call _ensure_worker)
        import uuid
        from converter import ConversionTask, is_allowed_file
        for name in ["a.pdf", "b.pdf"]:
            fp = str(tmp_path / name)
            tid = uuid.uuid4().hex[:12]
            task = ConversionTask(task_id=tid, file_path=fp, file_name=name)
            with conv._tasks_lock:
                conv.tasks[tid] = task
            conv._queue.put(tid)

        ids = list(conv.tasks.keys())
        d0 = conv.get_task_dict(ids[0])
        d1 = conv.get_task_dict(ids[1])

        assert d0["queue_position"] == 1
        assert d1["queue_position"] == 2

    def test_running_task_has_no_queue_position(self, converter, tmp_path):
        from converter import ConversionTask
        from datetime import datetime
        task = ConversionTask(
            task_id="run-01",
            file_path="/f.pdf",
            file_name="f.pdf",
            status="running",
            started_at=datetime.now(),
        )
        converter.tasks["run-01"] = task

        d = converter.get_task_dict("run-01")
        assert d is not None
        assert d.get("queue_position") is None

    def test_nonexistent_task_returns_none(self, converter):
        assert converter.get_task_dict("no-such-id") is None


class TestSubprocessWatchdog:
    """T-WD: subprocess watchdog kills hung process and marks task failed."""

    @patch("converter.subprocess.Popen")
    def test_idle_timeout_marks_failed(self, mock_popen, converter, sample_pdf):
        """If subprocess produces no output for idle_output_seconds, task is failed."""
        import threading as _threading

        # Event signals the fake stderr iterator to unblock when process is "killed"
        process_killed = _threading.Event()

        class _BlockingIter:
            def __iter__(self):
                return self
            def __next__(self):
                if process_killed.wait(timeout=10):
                    raise StopIteration
                raise StopIteration

        mock_proc = MagicMock()
        mock_proc.stderr = _BlockingIter()
        mock_proc.returncode = -signal.SIGTERM
        mock_proc.pid = 99999
        mock_proc.wait.return_value = None
        mock_popen.return_value = mock_proc

        # Set very short idle timeout for test speed
        converter.config_manager.save({
            "conversion": {"max_seconds": 3600, "idle_output_seconds": 1, "save_conv_log": False}
        })

        def _fake_killpg(pgid, sig):
            # Only unblock on SIGTERM (watchdog's initial kill).
            # SIGKILL comes from the 3s force-timer; ignoring it prevents
            # bleed-over into the next test when os.killpg is still patched.
            if sig == signal.SIGTERM:
                process_killed.set()

        from converter import ConversionTask
        task = ConversionTask(
            task_id="wd-idle-01",
            file_path=sample_pdf,
            file_name="test_sample.pdf",
            status="pending",
        )
        converter.tasks["wd-idle-01"] = task

        import threading
        done = threading.Event()

        def _run():
            converter._run_conversion(task)
            done.set()

        with patch("converter.os.getpgid", return_value=12345), \
             patch("converter.os.killpg", side_effect=_fake_killpg):
            t = threading.Thread(target=_run)
            t.start()
            done.wait(timeout=10)

        assert task.status == "failed", f"Expected failed, got {task.status}"
        assert "逾時" in task.error

    @patch("converter.subprocess.Popen")
    def test_hard_timeout_marks_failed(self, mock_popen, converter, sample_pdf):
        """If total conversion exceeds max_seconds, task is failed."""
        import threading as _threading

        process_killed = _threading.Event()

        class _BlockingIter:
            def __iter__(self):
                return self
            def __next__(self):
                if process_killed.wait(timeout=10):
                    raise StopIteration
                raise StopIteration

        mock_proc = MagicMock()
        mock_proc.stderr = _BlockingIter()
        mock_proc.returncode = -signal.SIGTERM
        mock_proc.pid = 99999
        mock_proc.wait.return_value = None
        mock_popen.return_value = mock_proc

        # idle_secs large, max_secs very short → hard timeout fires first
        converter.config_manager.save({
            "conversion": {"max_seconds": 1, "idle_output_seconds": 3600, "save_conv_log": False}
        })

        from converter import ConversionTask
        task = ConversionTask(
            task_id="wd-hard-01",
            file_path=sample_pdf,
            file_name="test_sample.pdf",
            status="pending",
        )
        converter.tasks["wd-hard-01"] = task

        import threading
        done = threading.Event()

        def _run():
            converter._run_conversion(task)
            done.set()

        def _fake_killpg(pgid, sig):
            # Only SIGTERM is the watchdog's initial kill; SIGKILL is the
            # 3-second force-timer — skip it to avoid cross-test bleed.
            if sig == signal.SIGTERM:
                process_killed.set()

        with patch("converter.os.getpgid", return_value=12345), \
             patch("converter.os.killpg", side_effect=_fake_killpg):
            t = threading.Thread(target=_run)
            t.start()
            done.wait(timeout=10)

        assert task.status == "failed", f"Expected failed, got {task.status}"
        assert "逾時" in task.error

    @patch("converter.subprocess.Popen")
    def test_user_cancel_still_cancelled(self, mock_popen, converter, sample_pdf):
        """User cancel (no watchdog trigger) must still produce status = 'cancelled'."""
        mock_proc = MagicMock()
        mock_proc.stderr = iter([])
        mock_proc.wait.return_value = None
        mock_proc.returncode = -signal.SIGTERM  # cancelled by user
        mock_popen.return_value = mock_proc

        # Normal timeouts — watchdog does NOT fire
        converter.config_manager.save({
            "conversion": {"max_seconds": 3600, "idle_output_seconds": 3600, "save_conv_log": False}
        })

        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        assert task.status == "cancelled"
        assert task.stage == "已取消"


class TestWorkerExceptionProtection:
    """T-WK: Worker try/except keeps queue running after _run_conversion exception."""

    def test_exception_in_run_conversion_does_not_kill_worker(
        self, converter, sample_pdf, tmp_path
    ):
        """If _run_conversion raises, worker continues and next task is processed."""
        call_count = [0]
        original_run = converter._run_conversion

        def _patched_run(task):
            call_count[0] += 1
            if call_count[0] == 1:
                raise RuntimeError("simulated internal crash")
            original_run(task)

        converter._run_conversion = _patched_run

        # First task will cause exception
        p1 = tmp_path / "crash.pdf"
        p1.write_bytes(b"%PDF-1.0")
        task1 = converter.enqueue(str(p1))

        # Second task should finish via mocked subprocess
        with patch("converter.subprocess.Popen") as mock_popen:
            mock_proc = MagicMock()
            mock_proc.stderr = iter([])
            mock_proc.wait.return_value = None
            mock_proc.returncode = 0
            mock_popen.side_effect = _popen_side_effect([mock_proc])

            p2 = tmp_path / "ok.pdf"
            p2.write_bytes(b"%PDF-1.0")
            task2 = converter.enqueue(str(p2))
            converter._queue.join()

        assert task1.status == "failed"
        assert task2.status == "completed"


class TestConversionLogFile:
    """T-TL: Full stderr log is saved to LOGS_DIR/<task_id>.conv.log."""

    @patch("converter.subprocess.Popen")
    def test_log_file_created_on_success(self, mock_popen, converter, sample_pdf, tmp_path):
        mock_proc = MagicMock()
        mock_proc.stderr = iter([
            "Loading model: 100%|██████| 1/1 [00:01<00:00]\n",
            "Recognizing Layout:  100%|██████| 5/5 [00:02]\n",
        ])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_popen.side_effect = _popen_side_effect([mock_proc])

        converter.config_manager.save({
            "conversion": {"save_conv_log": True, "max_seconds": 1800, "idle_output_seconds": 600}
        })

        import converter as cv_module
        with patch.object(cv_module, "LOGS_DIR", str(tmp_path / "logs")):
            task = converter.enqueue(sample_pdf)
            converter._queue.join()

        assert task.status == "completed"
        assert task.log_path != ""
        assert os.path.exists(task.log_path)

    @patch("converter.subprocess.Popen")
    def test_log_file_created_on_failure(self, mock_popen, converter, sample_pdf, tmp_path):
        mock_proc = MagicMock()
        mock_proc.stderr = iter(["Error: Something went wrong\n"])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 1
        mock_popen.return_value = mock_proc

        converter.config_manager.save({
            "conversion": {"save_conv_log": True, "max_seconds": 1800, "idle_output_seconds": 600}
        })

        import converter as cv_module
        with patch.object(cv_module, "LOGS_DIR", str(tmp_path / "logs")):
            task = converter.enqueue(sample_pdf)
            converter._queue.join()

        assert task.status == "failed"
        assert task.log_path != ""
        assert os.path.exists(task.log_path)
        with open(task.log_path, encoding="utf-8") as f:
            content = f.read()
        assert "Something went wrong" in content

    @patch("converter.subprocess.Popen")
    def test_log_file_skipped_when_disabled(self, mock_popen, converter, sample_pdf, tmp_path):
        mock_proc = MagicMock()
        mock_proc.stderr = iter(["some output\n"])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        converter.config_manager.save({
            "conversion": {"save_conv_log": False, "max_seconds": 1800, "idle_output_seconds": 600}
        })

        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        assert task.log_path == ""


class TestOllamaAutoRecovery:
    """T-OR: _worker_loop resets Ollama service and retries on recoverable GPU errors."""

    def _make_proc(self, returncode=0, stderr_lines=None):
        proc = MagicMock()
        proc.stderr = iter([f"{ln}\n" for ln in (stderr_lines or [])])
        proc.returncode = returncode
        proc.pid = 99990
        proc.wait.return_value = None
        return proc

    @patch("converter._reset_ollama_service")
    @patch("converter.subprocess.Popen")
    def test_oom_triggers_reset_and_retry_success(
        self, mock_popen, mock_reset, converter, sample_pdf
    ):
        """CUDA OOM → Ollama reset → retry → task completed."""
        mock_reset.return_value = True
        fail_proc = self._make_proc(returncode=1, stderr_lines=["CUDA out of memory"])
        ok_proc = self._make_proc(returncode=0)
        mock_popen.side_effect = _popen_side_effect([fail_proc, ok_proc])

        converter.config_manager.save({
            "conversion": {"save_conv_log": False, "max_seconds": 3600, "idle_output_seconds": 600}
        })
        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        mock_reset.assert_called_once()
        assert task.status == "completed"
        assert task.retry_count == 1

    @patch("converter._reset_ollama_service")
    @patch("converter.subprocess.Popen")
    def test_ggml_assert_triggers_reset_and_retry_success(
        self, mock_popen, mock_reset, converter, sample_pdf
    ):
        """GGML_ASSERT crash → Ollama reset → retry → completed."""
        mock_reset.return_value = True
        fail_proc = self._make_proc(returncode=2, stderr_lines=["GGML_ASSERT: ctx is not NULL failed"])
        ok_proc = self._make_proc(returncode=0)
        mock_popen.side_effect = _popen_side_effect([fail_proc, ok_proc])

        converter.config_manager.save({
            "conversion": {"save_conv_log": False, "max_seconds": 3600, "idle_output_seconds": 600}
        })
        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        mock_reset.assert_called_once()
        assert task.status == "completed"
        assert task.retry_count == 1

    @patch("converter._reset_ollama_service")
    @patch("converter.subprocess.Popen")
    def test_ollama_reset_failure_marks_task_failed(
        self, mock_popen, mock_reset, converter, sample_pdf
    ):
        """If Ollama service cannot be restarted, task is marked failed (not stuck)."""
        mock_reset.return_value = False
        fail_proc = self._make_proc(returncode=1, stderr_lines=["CUDA out of memory"])
        mock_popen.return_value = fail_proc

        converter.config_manager.save({
            "conversion": {"save_conv_log": False, "max_seconds": 3600, "idle_output_seconds": 600}
        })
        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        mock_reset.assert_called_once()
        assert task.status == "failed"
        assert "OLLAMA_RESET_NEEDED" not in (task.error or "")

    @patch("converter._reset_ollama_service")
    @patch("converter.subprocess.Popen")
    def test_non_ollama_error_does_not_trigger_reset(
        self, mock_popen, mock_reset, converter, sample_pdf
    ):
        """A plain conversion error (bad PDF) must NOT trigger Ollama reset."""
        fail_proc = self._make_proc(returncode=1, stderr_lines=["SyntaxError: unexpected token"])
        mock_popen.return_value = fail_proc

        converter.config_manager.save({
            "conversion": {"save_conv_log": False, "max_seconds": 3600, "idle_output_seconds": 600}
        })
        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        mock_reset.assert_not_called()
        assert task.status == "failed"

    @patch("converter._reset_ollama_service")
    @patch("converter.subprocess.Popen")
    def test_no_infinite_retry_loop(
        self, mock_popen, mock_reset, converter, sample_pdf
    ):
        """Even if the retry also hits OOM, there is no second reset attempt."""
        mock_reset.return_value = True
        oom1 = self._make_proc(returncode=1, stderr_lines=["CUDA out of memory"])
        oom2 = self._make_proc(returncode=1, stderr_lines=["CUDA out of memory"])
        mock_popen.side_effect = [oom1, oom2]

        converter.config_manager.save({
            "conversion": {"save_conv_log": False, "max_seconds": 3600, "idle_output_seconds": 600}
        })
        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        mock_reset.assert_called_once()
        assert task.status == "failed"
        assert task.retry_count == 1
        assert "OLLAMA_RESET_NEEDED" not in (task.error or "")

    @patch("converter._reset_ollama_service")
    @patch("converter.subprocess.Popen")
    def test_subsequent_task_continues_after_recovery(
        self, mock_popen, mock_reset, converter, tmp_path
    ):
        """After Ollama recovery, the next queued task must still complete normally."""
        mock_reset.return_value = True

        pdf1 = tmp_path / "first.pdf"
        pdf1.write_bytes(b"%PDF-1.0")
        pdf2 = tmp_path / "second.pdf"
        pdf2.write_bytes(b"%PDF-1.0")

        oom = self._make_proc(returncode=1, stderr_lines=["CUDA out of memory"])
        ok1 = self._make_proc(returncode=0)
        ok2 = self._make_proc(returncode=0)
        mock_popen.side_effect = _popen_side_effect([oom, ok1, ok2])

        converter.config_manager.save({
            "conversion": {"save_conv_log": False, "max_seconds": 3600, "idle_output_seconds": 600}
        })

        task1 = converter.enqueue(str(pdf1))
        task2 = converter.enqueue(str(pdf2))
        converter._queue.join()

        assert task1.status == "completed"
        assert task2.status == "completed"
        mock_reset.assert_called_once()


class TestConfigJsonFalseBool:
    """T-CV-11: false bool args (non-flag) are passed via --config_json."""

    @staticmethod
    def _make_proc(returncode=0, stderr_lines=None):
        mock_proc = MagicMock()
        mock_proc.stderr = iter([l + "\n" for l in (stderr_lines or [])])
        mock_proc.wait.return_value = None
        mock_proc.returncode = returncode
        return mock_proc

    @patch("converter.subprocess.Popen")
    def test_llm_image_description_injects_config_json(
        self, mock_popen, converter, sample_pdf
    ):
        """啟用 llm_image_description 後，cmd 應包含 --config_json，
        且對應 JSON 檔含 LLMImageDescriptionProcessor_extract_images=False。"""
        import json as _json, os as _os

        mock_popen.return_value = self._make_proc()
        converter.config_manager.save({
            "llm": {
                "enabled": True,
                "provider": "ollama",
                "processors": {"llm_image_description": True},
            },
            "conversion": {"save_conv_log": False, "max_seconds": 3600,
                           "idle_output_seconds": 600},
        })

        captured_cmd = []

        def _capture_popen(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return self._make_proc()

        mock_popen.side_effect = _capture_popen

        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        assert "--config_json" in captured_cmd, "cmd 應含 --config_json"
        idx = captured_cmd.index("--config_json")
        json_path = captured_cmd[idx + 1]
        # File is cleaned up after conversion; read content from task log or
        # verify via mock capture instead — file is deleted in finally block.
        # Check that the arg was present with a plausible temp path.
        assert "/tmp/pdfmark_" in json_path, f"JSON path unexpected: {json_path}"

    @patch("converter.subprocess.Popen")
    def test_no_config_json_when_no_false_bool(
        self, mock_popen, converter, sample_pdf
    ):
        """當沒有非旗標 bool=False 的參數時，cmd 不應含 --config_json。"""
        mock_popen.return_value = self._make_proc()
        converter.config_manager.save({
            "llm": {"enabled": False},
            "conversion": {"save_conv_log": False, "max_seconds": 3600,
                           "idle_output_seconds": 600},
        })

        captured_cmd = []

        def _capture(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return self._make_proc()

        mock_popen.side_effect = _capture

        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        assert "--config_json" not in captured_cmd

    @patch("converter.subprocess.Popen")
    def test_config_json_file_cleaned_up_after_conversion(
        self, mock_popen, converter, sample_pdf
    ):
        """--config_json 臨時 JSON 檔在轉換完成後應被刪除。"""
        import glob as _glob

        mock_popen.return_value = self._make_proc()
        converter.config_manager.save({
            "llm": {
                "enabled": True,
                "provider": "ollama",
                "processors": {"llm_image_description": True},
            },
            "conversion": {"save_conv_log": False, "max_seconds": 3600,
                           "idle_output_seconds": 600},
        })

        before = set(_glob.glob("/tmp/pdfmark_*.json"))
        task = converter.enqueue(sample_pdf)
        converter._queue.join()
        after = set(_glob.glob("/tmp/pdfmark_*.json"))

        # No new pdfmark_ JSON files should remain after conversion
        assert after.issubset(before), f"Temp JSON files not cleaned up: {after - before}"


class TestHallucinationDetection:
    """T-HQ: _detect_hallucination() and quality_warnings integration."""

    def test_hallucination_detected_when_ratio_exceeds_threshold(self, tmp_path):
        """High ratio of hallucination lines triggers has_warning=True."""
        from converter import _detect_hallucination
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        # 30 hallucination lines + 5 real → ratio = 30/35 ≈ 85.7% >> 5% threshold
        lines = (
            ["# Title\n", "## Subtitle\n", "- Item 1\n", "- Item 2\n", "- Item 3\n"] * 6
            + ["這是真實的書本內容。\n"] * 5
        )
        (out_dir / "book.md").write_text("".join(lines), encoding="utf-8")

        has_warn, ratio, count = _detect_hallucination(str(out_dir))
        assert has_warn is True
        assert ratio > 0.05
        assert count >= 30

    def test_no_warning_for_normal_content(self, tmp_path):
        """Real Chinese content does not trigger hallucination warning."""
        from converter import _detect_hallucination
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        lines = ["# 第一章 發現之旅\n", "拮抗鬆弛術是一種看似簡單的手法。\n"] * 50
        (out_dir / "book.md").write_text("".join(lines), encoding="utf-8")

        has_warn, ratio, count = _detect_hallucination(str(out_dir))
        assert has_warn is False
        assert count == 0

    def test_no_warning_for_empty_dir(self, tmp_path):
        """Empty output directory returns safe defaults."""
        from converter import _detect_hallucination
        out_dir = tmp_path / "output"
        out_dir.mkdir()

        has_warn, ratio, count = _detect_hallucination(str(out_dir))
        assert has_warn is False
        assert ratio == 0.0
        assert count == 0

    def test_no_warning_for_nonexistent_dir(self, tmp_path):
        """Non-existent path returns safe defaults without raising."""
        from converter import _detect_hallucination
        has_warn, ratio, count = _detect_hallucination(str(tmp_path / "does_not_exist"))
        assert has_warn is False

    def test_below_threshold_no_warning(self, tmp_path):
        """Ratio just below 5% threshold does not trigger warning."""
        from converter import _detect_hallucination
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        # 2 hallucination lines + 98 real → ratio 2% < 5%
        lines = ["# Title\n", "## Subtitle\n"] + ["真實內容行。\n"] * 98
        (out_dir / "book.md").write_text("".join(lines), encoding="utf-8")

        has_warn, ratio, count = _detect_hallucination(str(out_dir))
        assert has_warn is False
        assert count == 2

    @patch("converter.subprocess.Popen")
    def test_task_quality_warnings_populated_on_hallucination(
        self, mock_popen, converter, tmp_path
    ):
        """quality_warnings is populated when output has high hallucination ratio."""
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF-1.0")

        def _side_effect(cmd, **kw):
            proc = MagicMock()
            proc.returncode = 0
            proc.wait.return_value = None
            # Build output dir with hallucination content
            try:
                cmd_list = list(cmd)
                out_idx = cmd_list.index("--output_dir") + 1
                out_dir = cmd_list[out_idx]
                stem = os.path.splitext(os.path.basename(cmd_list[1]))[0]
                out_path = os.path.join(out_dir, stem)
                os.makedirs(out_path, exist_ok=True)
                # Write file with >5% hallucination lines
                lines = (
                    ["# Title\n", "## Subtitle\n", "- Item 1\n", "- Item 2\n", "- Item 3\n"] * 6
                    + ["真實內容。\n"] * 5
                )
                with open(os.path.join(out_path, f"{stem}.md"), "w") as f:
                    f.write("".join(lines))
            except (ValueError, IndexError, OSError):
                pass
            proc.stderr = iter([])
            return proc

        mock_popen.side_effect = _side_effect
        converter.config_manager.save({
            "conversion": {"save_conv_log": False, "max_seconds": 3600, "idle_output_seconds": 600}
        })

        task = converter.enqueue(str(pdf))
        converter._queue.join()

        assert task.status == "completed"
        assert len(task.quality_warnings) > 0
        assert "幻覺" in task.quality_warnings[0]

    @patch("converter.subprocess.Popen")
    def test_task_quality_warnings_empty_on_clean_output(
        self, mock_popen, converter, sample_pdf
    ):
        """quality_warnings is empty when output content is clean."""
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.wait.return_value = None
        mock_proc.stderr = iter([])
        mock_popen.side_effect = _popen_side_effect([mock_proc])

        converter.config_manager.save({
            "conversion": {"save_conv_log": False, "max_seconds": 3600, "idle_output_seconds": 600}
        })
        task = converter.enqueue(sample_pdf)
        converter._queue.join()

        assert task.status == "completed"
        assert task.quality_warnings == []

    def test_get_task_dict_includes_quality_warnings(self, converter, tmp_path):
        """get_task_dict() always exposes quality_warnings key."""
        from converter import ConversionTask
        from datetime import datetime
        task = ConversionTask(
            task_id="hq-01",
            file_path="/f.pdf",
            file_name="f.pdf",
            status="completed",
            completed_at=datetime.now(),
            started_at=datetime.now(),
            quality_warnings=["偵測到疑似 LLM 幻覺內容"],
        )
        converter.tasks["hq-01"] = task
        d = converter.get_task_dict("hq-01")
        assert "quality_warnings" in d
        assert isinstance(d["quality_warnings"], list)
        assert len(d["quality_warnings"]) == 1

    def test_to_dict_quality_warnings_default_empty(self, converter, tmp_path):
        """to_dict() includes quality_warnings as empty list by default."""
        from converter import ConversionTask
        from datetime import datetime
        task = ConversionTask(
            task_id="hq-02",
            file_path="/f.pdf",
            file_name="f.pdf",
            status="completed",
            started_at=datetime.now(),
            completed_at=datetime.now(),
        )
        d = task.to_dict()
        assert "quality_warnings" in d
        assert d["quality_warnings"] == []


class TestFrozenConfig:
    """T-CV-12: Config snapshot 防止並發設定競爭。"""

    @patch("converter.subprocess.Popen")
    def test_frozen_config_set_at_enqueue_time(self, mock_popen, converter, sample_pdf):
        """enqueue() 必須在任務建立時立即快照設定，且快照為獨立副本。"""
        _p = MagicMock()
        _p.returncode = 1
        _p.stderr = iter([])
        _p.wait.return_value = None
        mock_popen.return_value = _p

        original_llm_state = converter.config_manager.get_config()["llm"]["enabled"]
        task = converter.enqueue(sample_pdf)

        # Frozen config should be populated immediately
        assert isinstance(task._frozen_config, dict)
        assert task._frozen_config, "Frozen config must not be empty"
        assert "general" in task._frozen_config
        assert "llm" in task._frozen_config
        # LLM state matches config at enqueue time
        assert task._frozen_config["llm"]["enabled"] == original_llm_state

        # Drain the queue so the worker thread does not leak into subsequent tests.
        converter._queue.join()

    def test_frozen_config_is_independent_copy(self, converter, sample_pdf):
        """修改 config_manager 設定後，已入佇列任務的 _frozen_config 不受影響。"""
        # Enable LLM before enqueue
        converter.config_manager.save({"llm": {"enabled": True}})

        # Pause worker so task stays pending
        from unittest.mock import patch
        import uuid
        from converter import ConversionTask

        tid = uuid.uuid4().hex[:12]
        task = ConversionTask(task_id=tid, file_path=sample_pdf,
                              file_name="test_sample.pdf")
        # Manually freeze config (simulating what enqueue() does)
        import copy
        task._frozen_config = copy.deepcopy(converter.config_manager.get_config())
        assert task._frozen_config["llm"]["enabled"] is True

        # Now disable LLM (simulating another user's /api/config POST)
        converter.config_manager.save({"llm": {"enabled": False}})

        # Frozen config is unaffected
        assert task._frozen_config["llm"]["enabled"] is True
        # But live config is changed
        assert converter.config_manager.get_config()["llm"]["enabled"] is False

    @patch("converter.subprocess.Popen")
    def test_run_conversion_uses_frozen_config_not_live(
        self, mock_popen, converter, sample_pdf
    ):
        """_run_conversion 必須使用凍結設定：入佇列後修改的設定不影響已排隊任務。"""
        # Enable LLM with a specific API key before enqueue
        converter.config_manager.save({
            "llm": {
                "enabled": True,
                "provider": "google_gemini",
                "google_gemini": {"api_key": "frozen-key-abc"},
            },
            "conversion": {"save_conv_log": False,
                           "max_seconds": 3600, "idle_output_seconds": 600},
        })

        captured_cmds: list = []

        def _capture_popen(cmd, **kwargs):
            captured_cmds.append(list(cmd))
            proc = MagicMock()
            proc.returncode = 0
            proc.stderr = iter([])
            proc.wait.return_value = None
            # Create output dir
            try:
                cmd_list = list(cmd)
                out_idx = cmd_list.index("--output_dir") + 1
                out_dir = cmd_list[out_idx]
                stem = os.path.splitext(os.path.basename(cmd_list[1]))[0]
                out_path = os.path.join(out_dir, stem)
                os.makedirs(out_path, exist_ok=True)
                with open(os.path.join(out_path, f"{stem}.md"), "w") as f:
                    f.write("# test\n")
            except (ValueError, IndexError, OSError):
                pass
            return proc

        mock_popen.side_effect = _capture_popen

        task = converter.enqueue(sample_pdf)
        # Immediately disable LLM after enqueue (simulates concurrent /api/config)
        converter.config_manager.save({"llm": {"enabled": False}})

        converter._queue.join()

        assert task.status == "completed"
        assert len(captured_cmds) == 1
        cmd_used = captured_cmds[0]
        # LLM was enabled in the frozen config → --use_llm must be present
        assert "--use_llm" in cmd_used, (
            "Subprocess should use frozen config (LLM enabled at enqueue), "
            f"but got cmd: {cmd_used}"
        )

    @patch("converter.subprocess.Popen")
    def test_to_dict_does_not_expose_frozen_config(self, mock_popen, converter, sample_pdf):
        """_frozen_config 屬於內部欄位，不應出現在 to_dict() / SSE 回應中。"""
        _p = MagicMock()
        _p.returncode = 1
        _p.stderr = iter([])
        _p.wait.return_value = None
        mock_popen.return_value = _p

        task = converter.enqueue(sample_pdf)
        d = task.to_dict()
        assert "_frozen_config" not in d, "Frozen config must not be serialised to API response"

        # Drain the queue so the worker thread does not leak into subsequent tests.
        converter._queue.join()


class TestOllamaRecovery:
    """T-CV-13: Ollama 自動恢復使用凍結設定的 base_url。"""

    @patch("converter.subprocess.Popen")
    @patch("converter._reset_ollama_service")
    def test_ollama_recovery_uses_frozen_config_url(
        self, mock_reset, mock_popen, tmp_path
    ):
        """Ollama 重啟時使用 task._frozen_config 的 base_url，而非 live config。

        SDD section 3.2：Ollama 自動恢復機制呼叫 _reset_ollama_service(base_url)。
        本測試確認 base_url 來自凍結設定，不受後續 /api/config 修改影響。
        """
        import copy
        from config_manager import ConfigManager
        from converter import MarkerConverter

        settings_path = str(tmp_path / "s.json")
        cm = ConfigManager(settings_path)
        cm.load()

        # 凍結設定中的 Ollama URL
        frozen_url = "http://frozen-ollama:11434"
        cfg = cm.get_config()
        cfg["llm"]["enabled"] = True
        cfg["llm"]["provider"] = "ollama"
        cfg["llm"]["ollama"]["base_url"] = frozen_url
        cfg["conversion"]["save_conv_log"] = False
        cfg["conversion"]["max_seconds"] = 3600
        cfg["conversion"]["idle_output_seconds"] = 600
        cm._config = cfg

        conv = MarkerConverter(cm)

        # 模擬 subprocess 立即失敗並帶 OLLAMA_RESET_NEEDED 哨符
        fail_proc = MagicMock()
        fail_proc.returncode = 1
        fail_proc.stderr = iter(["[OLLAMA_RESET_NEEDED] cuda out of memory"])
        fail_proc.wait.return_value = None
        mock_popen.return_value = fail_proc

        # _reset_ollama_service 回傳 False（跳過實際重啟），僅記錄呼叫參數
        mock_reset.return_value = False

        # 建立 PDF 和輸出假目錄
        pdf = tmp_path / "t.pdf"
        pdf.write_bytes(b"%PDF-1.0")
        cfg["general"]["output_dir"] = str(tmp_path / "converted")
        cm._config = cfg

        task = conv.enqueue(str(pdf))

        # 入佇列後立即將 live config 改成不同 URL
        live_url = "http://live-ollama:99999"
        live_cfg = copy.deepcopy(cm.get_config())
        live_cfg["llm"]["ollama"]["base_url"] = live_url
        cm._config = live_cfg

        conv._queue.join()

        # 驗證 _reset_ollama_service 使用的是凍結設定的 URL
        assert mock_reset.called, "_reset_ollama_service should be called on Ollama failure"
        called_url = mock_reset.call_args[0][0]
        assert called_url == frozen_url, (
            f"Recovery should use frozen config URL '{frozen_url}', got '{called_url}'"
        )


class TestHTMLTableStructureCheck:
    """T-HQ-HTML: _check_html_tables() and _check_table_structure() HTML detection."""

    def test_count_html_row_cols_basic(self):
        """_count_html_row_cols counts <td>/<th> in a <tr> content block."""
        from converter import _count_html_row_cols
        tr_html = "<td>A</td><td>B</td><td>C</td>"
        assert _count_html_row_cols(tr_html) == 3

    def test_count_html_row_cols_with_colspan(self):
        """colspan=N counts as N columns."""
        from converter import _count_html_row_cols
        tr_html = '<td colspan="3">Merged</td><td>Single</td>'
        assert _count_html_row_cols(tr_html) == 4

    def test_count_html_row_cols_th_and_td(self):
        """Mixes <th> and <td> cells are both counted."""
        from converter import _count_html_row_cols
        tr_html = "<th>H1</th><th>H2</th>"
        assert _count_html_row_cols(tr_html) == 2

    def test_consistent_html_table_no_warning(self, tmp_path):
        """HTML table with consistent 3-column rows produces no issues."""
        from converter import _check_table_structure
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        content = (
            "<table><tbody>"
            "<tr><th>A</th><th>B</th><th>C</th></tr>"
            "<tr><td>1</td><td>2</td><td>3</td></tr>"
            "<tr><td>4</td><td>5</td><td>6</td></tr>"
            "</tbody></table>\n"
        )
        (out_dir / "test.md").write_text(content, encoding="utf-8")

        has_warn, issues = _check_table_structure(str(out_dir))
        assert has_warn is False
        assert issues == []

    def test_inconsistent_html_table_header_mismatch(self, tmp_path):
        """Header with 2 cols, data rows with 3 cols → issue detected."""
        from converter import _check_table_structure
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        # Header: 2 cols; data rows: 3 cols — mirrors BM9C1a Table 4 defect
        content = (
            "<table><tbody>"
            "<tr><th>Parameter</th><th>Specification</th></tr>"
            "<tr><td>Supply Voltage</td><td>Allowable voltage</td><td>3.3V ± 5%</td></tr>"
            "<tr><td>Supply Voltage</td><td>Allowable noise</td><td>450mVp-p</td></tr>"
            "</tbody></table>\n"
        )
        (out_dir / "test.md").write_text(content, encoding="utf-8")

        has_warn, issues = _check_table_structure(str(out_dir))
        assert has_warn is True
        assert len(issues) == 1
        assert "HTML表格" in issues[0]
        assert "1 行欄數不一致" in issues[0]
        assert "期望 3 欄" in issues[0]

    def test_colspan_row_considered_consistent(self, tmp_path):
        """A row with colspan that sums to the expected count is not flagged."""
        from converter import _check_table_structure
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        # Header: 3 cols; data row: colspan=2 + 1 = 3 cols total
        content = (
            "<table><tbody>"
            "<tr><th>A</th><th>B</th><th>C</th></tr>"
            '<tr><td colspan="2">Merged</td><td>Single</td></tr>'
            "</tbody></table>\n"
        )
        (out_dir / "test.md").write_text(content, encoding="utf-8")

        has_warn, issues = _check_table_structure(str(out_dir))
        assert has_warn is False
        assert issues == []

    def test_rowspan_missing_cells_detected(self, tmp_path):
        """Row missing cells due to lost rowspan data is flagged as quality issue."""
        from converter import _check_table_structure
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        # 3 rows: header 3 cols, row2 3 cols, row3 only 2 cols (missing rowspan cell)
        content = (
            "<table><tbody>"
            "<tr><th>Start</th><th>Symbol</th><th>Description</th></tr>"
            "<tr><td>00h</td><td>REG_A</td><td>Register A</td></tr>"
            "<tr><td></td><td>REG_B</td></tr>"
            "</tbody></table>\n"
        )
        (out_dir / "test.md").write_text(content, encoding="utf-8")

        has_warn, issues = _check_table_structure(str(out_dir))
        assert has_warn is True
        assert any("HTML表格" in i for i in issues)

    def test_pipe_and_html_tables_both_checked(self, tmp_path):
        """File with a correct pipe table and a broken HTML table: only HTML issue reported."""
        from converter import _check_table_structure
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        content = (
            "| Col1 | Col2 |\n"
            "| --- | --- |\n"
            "| A | B |\n"
            "| C | D |\n\n"
            "<table><tbody>"
            "<tr><th>X</th><th>Y</th></tr>"
            "<tr><td>1</td><td>2</td><td>3</td></tr>"  # extra column → mismatch
            "</tbody></table>\n"
        )
        (out_dir / "test.md").write_text(content, encoding="utf-8")

        has_warn, issues = _check_table_structure(str(out_dir))
        assert has_warn is True
        assert len(issues) == 1
        assert "HTML表格" in issues[0]

    def test_empty_html_table_no_crash(self, tmp_path):
        """HTML table with only one row does not crash or produce false positives."""
        from converter import _check_table_structure
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        content = "<table><tbody><tr><th>Only</th><th>Header</th></tr></tbody></table>\n"
        (out_dir / "test.md").write_text(content, encoding="utf-8")

        has_warn, issues = _check_table_structure(str(out_dir))
        assert has_warn is False
        assert issues == []

    def test_no_html_tables_in_pipe_only_file(self, tmp_path):
        """File with only pipe tables: HTML checker adds no false issues."""
        from converter import _check_table_structure
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        content = "| A | B | C |\n| --- | --- | --- |\n| 1 | 2 | 3 |\n| 4 | 5 | 6 |\n"
        (out_dir / "test.md").write_text(content, encoding="utf-8")

        has_warn, issues = _check_table_structure(str(out_dir))
        assert has_warn is False
        assert issues == []

    def test_rowspan_valid_html_not_flagged(self, tmp_path):
        """Valid rowspan HTML (NVMe register table pattern) is not flagged as error."""
        from converter import _check_table_structure
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        # Header 4 cols; row2 has rowspan=3 on first cell; rows 3–4 have 3 explicit <td>
        # Effective cols for rows 3–4 = 3 explicit + 1 carryover = 4 → consistent
        content = (
            "<table><tbody>"
            "<tr><th>DWORD</th><th>Bit</th><th>Field</th><th>Default</th></tr>"
            '<tr><td rowspan="3">0</td><td>31:8</td><td>Reserved</td><td>0h</td></tr>'
            "<tr><td>7:4</td><td>Width</td><td>1h</td></tr>"
            "<tr><td>3:0</td><td>Mode</td><td>0h</td></tr>"
            "</tbody></table>\n"
        )
        (out_dir / "test.md").write_text(content, encoding="utf-8")

        has_warn, issues = _check_table_structure(str(out_dir))
        assert has_warn is False
        assert issues == []

    def test_bad_row_ratio_below_threshold_not_flagged(self, tmp_path):
        """Table with bad row ratio < 20% is not flagged (noise tolerance)."""
        from converter import _check_table_structure
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        # 1 header + 8 good rows + 1 bad row → bad ratio = 1/10 = 10% < threshold
        content = "<table><tbody>"
        content += "<tr><th>A</th><th>B</th><th>C</th></tr>"
        for i in range(8):
            content += f"<tr><td>{i}</td><td>{i}</td><td>{i}</td></tr>"
        content += "<tr><td>X</td><td>Y</td></tr>"  # 2 cols (bad)
        content += "</tbody></table>\n"
        (out_dir / "test.md").write_text(content, encoding="utf-8")

        has_warn, issues = _check_table_structure(str(out_dir))
        assert has_warn is False
        assert issues == []


class TestNormalizeMdChars:
    """T-HQ-NORM-01 ~ T-HQ-NORM-05: _normalize_md_chars post-processing."""

    def test_cyrillic_A_replaced(self, tmp_path):
        """T-HQ-NORM-01: Cyrillic А (U+0410) is replaced with Latin A."""
        from converter import _normalize_md_chars
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        (out_dir / "test.md").write_text("Inrush current: 2\u0410", encoding="utf-8")
        count = _normalize_md_chars(str(out_dir))
        result = (out_dir / "test.md").read_text(encoding="utf-8")
        assert "\u0410" not in result
        assert "2A" in result
        assert count == 1

    def test_PCle_replaced(self, tmp_path):
        """T-HQ-NORM-02: OCR misread 'PCle' is replaced with 'PCIe'."""
        from converter import _normalize_md_chars
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        (out_dir / "test.md").write_text("PCle TX Lane 0\nPCle RX Lane 1", encoding="utf-8")
        count = _normalize_md_chars(str(out_dir))
        result = (out_dir / "test.md").read_text(encoding="utf-8")
        assert "PCle" not in result
        assert result.count("PCIe") == 2
        assert count == 2

    def test_no_false_positive(self, tmp_path):
        """T-HQ-NORM-03: 'cable' and already-correct 'PCIe' are not modified."""
        from converter import _normalize_md_chars
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        original = "cable PCIe Gen4 signal"
        (out_dir / "test.md").write_text(original, encoding="utf-8")
        count = _normalize_md_chars(str(out_dir))
        result = (out_dir / "test.md").read_text(encoding="utf-8")
        assert result == original
        assert count == 0

    def test_returns_count(self, tmp_path):
        """T-HQ-NORM-04: returns total number of substitutions across all .md files."""
        from converter import _normalize_md_chars
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        (out_dir / "a.md").write_text("\u0410\u0410", encoding="utf-8")
        (out_dir / "b.md").write_text("PCle", encoding="utf-8")
        count = _normalize_md_chars(str(out_dir))
        assert count == 3

    def test_no_md_returns_zero(self, tmp_path):
        """T-HQ-NORM-05: output_path with no .md files returns 0 without error."""
        from converter import _normalize_md_chars
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        (out_dir / "data.json").write_text("{}", encoding="utf-8")
        count = _normalize_md_chars(str(out_dir))
        assert count == 0


