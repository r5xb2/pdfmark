"""Tests for app.py Flask API — T-API-01 ~ T-API-16"""
import io
import json
import os
import time
from unittest.mock import patch, MagicMock

from converter import ConversionTask
import app as app_module


class TestSafeUnicodeFilename:
    """T-API-00: safe_unicode_filename() unit tests."""

    def test_ascii_filename_unchanged(self):
        assert app_module.safe_unicode_filename("report.pdf") == "report.pdf"

    def test_chinese_filename_preserved(self):
        result = app_module.safe_unicode_filename("古典针灸入门.pdf")
        assert result == "古典针灸入门.pdf"

    def test_japanese_filename_preserved(self):
        result = app_module.safe_unicode_filename("解説書.pdf")
        assert result == "解説書.pdf"

    def test_path_traversal_blocked(self):
        # Path traversal requires path separators; safe_unicode_filename replaces
        # both / and \ with _, making the result safe as a plain filename.
        result = app_module.safe_unicode_filename("../../etc/passwd")
        assert "/" not in result
        assert "\\" not in result
        # The result should be usable as a single filename component, not a path.
        assert os.path.basename(result) == result

    def test_windows_reserved_chars_replaced(self):
        result = app_module.safe_unicode_filename('file:name<bad>.pdf')
        assert ":" not in result
        assert "<" not in result
        assert ">" not in result

    def test_null_byte_removed(self):
        result = app_module.safe_unicode_filename("evil\x00file.pdf")
        assert "\x00" not in result

    def test_empty_string_returns_upload(self):
        assert app_module.safe_unicode_filename("") == "upload"

    def test_dots_only_stripped(self):
        result = app_module.safe_unicode_filename("...")
        assert result == "upload"

    def test_long_filename_truncated(self):
        long_name = "a" * 250 + ".pdf"
        result = app_module.safe_unicode_filename(long_name)
        assert len(result) <= 200
        assert result.endswith(".pdf")


    """T-API-01: Homepage loads."""

    def test_index_returns_200(self, app_client):
        client, *_ = app_client
        resp = client.get("/")
        assert resp.status_code == 200
        assert "Marker-PDF Web Converter" in resp.data.decode()


class TestGetConfig:
    """T-API-02: Get config."""

    def test_get_config(self, app_client):
        client, *_ = app_client
        resp = client.get("/api/config")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "general" in data
        assert "performance" in data
        assert "llm" in data
        assert "server" in data

    def test_api_key_masked(self, app_client):
        client, cm, *_ = app_client
        cm.save({"llm": {"google_gemini": {"api_key": "AIza1234567890"}}})
        resp = client.get("/api/config")
        data = resp.get_json()
        key = data["llm"]["google_gemini"]["api_key"]
        assert "***" in key


class TestUpdateConfig:
    """T-API-03: Update config."""

    def test_update_config(self, app_client):
        client, *_ = app_client
        resp = client.post("/api/config",
                           data=json.dumps({"general": {"output_format": "json"}}),
                           content_type="application/json")
        assert resp.status_code == 200

        resp2 = client.get("/api/config")
        assert resp2.get_json()["general"]["output_format"] == "json"


class TestBrowseFilesLocal:
    """T-API-04: Browse local directory."""

    def test_browse_local(self, app_client, monkeypatch):
        client, _, _, tmp_path = app_client
        import app as app_module
        monkeypatch.setattr(app_module, "is_local_request", lambda: True)
        monkeypatch.setattr(app_module, "SAFE_BROWSE_ROOTS", [str(tmp_path)])

        # Create a test PDF in tmp_path
        (tmp_path / "test.pdf").write_bytes(b"%PDF-1.0")

        resp = client.post("/api/files/browse",
                           data=json.dumps({"path": str(tmp_path)}),
                           content_type="application/json")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "items" in data
        names = [i["name"] for i in data["items"]]
        assert "test.pdf" in names


class TestBrowseFilesRemote:
    """T-API-05: Remote browse rejected."""

    def test_browse_remote_rejected(self, app_client, monkeypatch):
        client, *_ = app_client
        import app as app_module
        monkeypatch.setattr(app_module, "is_local_request", lambda: False)

        resp = client.post("/api/files/browse",
                           data=json.dumps({"path": "/tmp"}),
                           content_type="application/json")
        assert resp.status_code == 403
        assert "僅限本機" in resp.get_json()["error"]


class TestUploadFile:
    """T-API-06: File upload."""

    def test_upload_pdf(self, app_client):
        client, _, _, tmp_path = app_client
        data = {"file": (io.BytesIO(b"%PDF-1.0 test"), "test_upload.pdf")}
        resp = client.post("/api/files/upload",
                           data=data,
                           content_type="multipart/form-data")
        assert resp.status_code == 200
        result = resp.get_json()
        assert result["status"] == "ok"
        assert os.path.exists(result["path"])

    def test_upload_chinese_filename_preserved(self, app_client):
        """T-API-06b: Chinese filename must be preserved, not replaced with UUID."""
        client, _, _, tmp_path = app_client
        data = {"file": (io.BytesIO(b"%PDF-1.0 test"), "古典针灸入门.pdf")}
        resp = client.post("/api/files/upload",
                           data=data,
                           content_type="multipart/form-data")
        assert resp.status_code == 200
        result = resp.get_json()
        assert result["status"] == "ok"
        # The saved name should still contain the Chinese characters, not a UUID hex.
        saved_name = result["name"]
        assert "古典针灸入门" in saved_name, (
            f"Chinese characters were stripped; got '{saved_name}'"
        )
        assert os.path.exists(result["path"])

    def test_upload_mixed_unicode_filename(self, app_client):
        """T-API-06c: Mixed CJK+ASCII filename preserves Unicode portion."""
        client, _, _, tmp_path = app_client
        data = {"file": (io.BytesIO(b"%PDF-1.0 test"), "经络解密1.pdf")}
        resp = client.post("/api/files/upload",
                           data=data,
                           content_type="multipart/form-data")
        assert resp.status_code == 200
        result = resp.get_json()
        saved_name = result["name"]
        assert "经络解密" in saved_name, (
            f"Chinese characters were stripped; got '{saved_name}'"
        )


class TestUploadIllegalFormat:
    """T-API-07: Upload illegal format rejected."""

    def test_upload_exe_rejected(self, app_client):
        client, *_ = app_client
        data = {"file": (io.BytesIO(b"MZ fake"), "malware.exe")}
        resp = client.post("/api/files/upload",
                           data=data,
                           content_type="multipart/form-data")
        assert resp.status_code == 400
        assert "不支援" in resp.get_json()["error"]


class TestStartConvert:
    """T-API-08: Start conversion."""

    @patch("converter.subprocess.Popen")
    def test_start_convert(self, mock_popen, app_client):
        client, _, conv, tmp_path = app_client
        mock_proc = MagicMock()
        mock_proc.stderr = iter([])
        mock_proc.communicate.return_value = ("", "")
        mock_proc.returncode = 0
        # Use side_effect to also create the output directory so the worker
        # thread can complete successfully while the patch is still active.
        def _side_effect(cmd, **kwargs):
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
            return mock_proc
        mock_popen.side_effect = _side_effect

        pdf = tmp_path / "convert_test.pdf"
        pdf.write_bytes(b"%PDF-1.0 test content")

        resp = client.post("/api/convert",
                           data=json.dumps({"files": [str(pdf)]}),
                           content_type="application/json")
        assert resp.status_code == 200
        tasks = resp.get_json()["tasks"]
        assert len(tasks) == 1
        assert "task_id" in tasks[0]
        # Wait for the worker thread to finish while @patch is still active,
        # so the mock Popen is used (not the real marker_single binary).
        conv._queue.join()


class TestTaskStatus:
    """T-API-09: Query task status."""

    def test_task_status(self, app_client):
        client, _, conv, tmp_path = app_client

        task = ConversionTask(
            task_id="status-test-01",
            file_path="/fake.pdf",
            file_name="fake.pdf",
            status="pending",
        )
        conv.tasks["status-test-01"] = task

        resp = client.get("/api/convert/status-test-01/status")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "pending"
        assert data["task_id"] == "status-test-01"


class TestSseProgress:
    """T-API-10: SSE progress stream."""

    def test_sse_stream(self, app_client):
        client, _, conv, _ = app_client

        task = ConversionTask(
            task_id="sse-test-01",
            file_path="/fake.pdf",
            file_name="fake.pdf",
            status="completed",
            progress=1.0,
        )
        conv.tasks["sse-test-01"] = task

        resp = client.get("/api/convert/sse-test-01/progress")
        assert resp.status_code == 200
        assert "text/event-stream" in resp.content_type
        # Read the SSE data
        data = resp.data.decode()
        assert "data:" in data


class TestDownloadResult:
    """T-API-11: Download conversion result."""

    def test_download_zip(self, app_client):
        client, _, conv, tmp_path = app_client

        output_dir = tmp_path / "dl_output"
        output_dir.mkdir()
        (output_dir / "result.md").write_text("# test")

        task = ConversionTask(
            task_id="dl-test-01",
            file_path="/fake.pdf",
            file_name="fake.pdf",
            status="completed",
            output_path=str(output_dir),
        )
        conv.tasks["dl-test-01"] = task

        resp = client.get("/api/convert/dl-test-01/download")
        assert resp.status_code == 200
        assert len(resp.data) > 0
        assert resp.headers["Content-Disposition"].endswith('.zip')
        assert "zip" in resp.content_type


class TestDownloadNotFound:
    """T-API-12: Download nonexistent task."""

    def test_download_404(self, app_client):
        client, *_ = app_client
        resp = client.get("/api/convert/nonexistent-id/download")
        assert resp.status_code == 404


class TestHistory:
    """T-API-13: Conversion history."""

    def test_history_list(self, app_client):
        client, _, conv, _ = app_client

        from datetime import datetime
        for i in range(2):
            task = ConversionTask(
                task_id=f"hist-{i}",
                file_path=f"/file{i}.pdf",
                file_name=f"file{i}.pdf",
                status="completed",
                started_at=datetime.now(),
                completed_at=datetime.now(),
            )
            conv.tasks[f"hist-{i}"] = task

        resp = client.get("/api/history")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) == 2


class TestDeleteHistory:
    """T-API-14: Delete history record."""

    def test_delete_history(self, app_client):
        client, _, conv, _ = app_client

        task = ConversionTask(
            task_id="del-test-01",
            file_path="/f.pdf",
            file_name="f.pdf",
            status="completed",
        )
        conv.tasks["del-test-01"] = task

        resp = client.delete("/api/history/del-test-01")
        assert resp.status_code == 200

        resp2 = client.get("/api/history")
        ids = [t["task_id"] for t in resp2.get_json()]
        assert "del-test-01" not in ids


class TestPathTraversal:
    """T-API-15: Path traversal protection."""

    def test_etc_passwd_blocked(self, app_client, monkeypatch):
        client, *_ = app_client
        import app as app_module
        monkeypatch.setattr(app_module, "is_local_request", lambda: True)

        resp = client.post("/api/files/browse",
                           data=json.dumps({"path": "/etc/passwd"}),
                           content_type="application/json")
        assert resp.status_code in (403, 404)

    def test_relative_traversal_blocked(self, app_client, monkeypatch):
        client, *_ = app_client
        import app as app_module
        monkeypatch.setattr(app_module, "is_local_request", lambda: True)

        resp = client.post("/api/files/browse",
                           data=json.dumps({"path": "../../etc/shadow"}),
                           content_type="application/json")
        assert resp.status_code in (403, 404)


class TestMultiFileBatch:
    """T-API-16: Multi-file batch queue (local)."""

    @patch("converter.subprocess.Popen")
    def test_multi_file_returns_multiple_tasks(self, mock_popen, app_client, monkeypatch):
        client, _, conv, tmp_path = app_client
        import app as app_module
        monkeypatch.setattr(app_module, "is_local_request", lambda: True)

        mock_proc = MagicMock()
        mock_proc.stderr = iter([])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        files = []
        for name in ["a.pdf", "b.pdf", "c.pdf"]:
            p = tmp_path / name
            p.write_bytes(b"%PDF-1.0")
            files.append(str(p))

        resp = client.post("/api/convert",
                           data=json.dumps({"files": files}),
                           content_type="application/json")
        assert resp.status_code == 200
        tasks = resp.get_json()["tasks"]
        assert len(tasks) == 3
        # Each has a task_id
        for t in tasks:
            assert "task_id" in t
        # Wait for worker to finish while @patch is still active
        conv._queue.join()


class TestRemoteMultiFileQueue:
    """T-API-17: Remote mode accepts multiple files as separate queue entries."""

    @patch("converter.subprocess.Popen")
    def test_remote_multi_enqueue_allowed(self, mock_popen, app_client, monkeypatch):
        """Remote user can submit multiple files one-at-a-time; each returns a task_id."""
        client, _, conv, tmp_path = app_client
        import app as app_module
        monkeypatch.setattr(app_module, "is_local_request", lambda: False)

        mock_proc = MagicMock()
        mock_proc.stderr = iter([])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        upload_dir = tmp_path / "uploads"
        upload_dir.mkdir(exist_ok=True)
        monkeypatch.setattr(app_module, "UPLOAD_DIR", str(upload_dir))

        for name in ["r1.pdf", "r2.pdf"]:
            (upload_dir / name).write_bytes(b"%PDF-1.0")

        task_ids = []
        # Submit each file separately (simulating auto-enqueue after each upload)
        for name in ["r1.pdf", "r2.pdf"]:
            resp = client.post("/api/convert",
                               data=json.dumps({"files": [str(upload_dir / name)]}),
                               content_type="application/json")
            assert resp.status_code == 200
            tasks = resp.get_json()["tasks"]
            assert len(tasks) == 1
            assert "task_id" in tasks[0]
            # Must NOT be a rejection error (accepted task has task_id and no error message)
            assert not tasks[0].get("error"), f"Task rejected: {tasks[0].get('error')}"
            task_ids.append(tasks[0]["task_id"])

        # Both are distinct task IDs, both registered
        assert len(set(task_ids)) == 2
        assert all(tid in conv.tasks for tid in task_ids)
        # Wait for worker to finish while @patch is still active
        conv._queue.join()

    @patch("converter.subprocess.Popen")
    def test_remote_response_includes_queue_position(self, mock_popen, app_client, monkeypatch):
        """Response for pending tasks includes queue_position."""
        mock_proc = MagicMock()
        mock_proc.stderr = iter([])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        client, _, conv, tmp_path = app_client
        import app as app_module
        monkeypatch.setattr(app_module, "is_local_request", lambda: False)

        upload_dir = tmp_path / "uploads"
        upload_dir.mkdir(exist_ok=True)
        monkeypatch.setattr(app_module, "UPLOAD_DIR", str(upload_dir))

        for name in ["q1.pdf", "q2.pdf"]:
            (upload_dir / name).write_bytes(b"%PDF-1.0")

        task_ids = []
        for name in ["q1.pdf", "q2.pdf"]:
            resp = client.post("/api/convert",
                               data=json.dumps({"files": [str(upload_dir / name)]}),
                               content_type="application/json")
            tasks = resp.get_json()["tasks"]
            task_ids.append(tasks[0]["task_id"])

        # First enqueued should be position 1
        resp1 = client.get(f"/api/convert/{task_ids[0]}/status")
        resp2 = client.get(f"/api/convert/{task_ids[1]}/status")
        d1 = resp1.get_json()
        d2 = resp2.get_json()
        # queue_position present; positions should be 1 and 2 (or running/None if worker took over)
        assert "queue_position" in d1 or d1["status"] in ("running", "completed")
        assert "queue_position" in d2 or d2["status"] in ("running", "completed")
        # Wait for worker to finish while @patch is still active
        conv._queue.join()

    @patch("converter.subprocess.Popen")
    def test_queue_full_returns_error(self, mock_popen, app_client, monkeypatch):
        """T-API-17b: When queue is full (>= max_queue_size), new tasks are rejected."""
        mock_proc = MagicMock()
        mock_proc.stderr = iter([])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        client, _, conv, tmp_path = app_client
        import app as app_module
        monkeypatch.setattr(app_module, "is_local_request", lambda: False)

        upload_dir = tmp_path / "uploads"
        upload_dir.mkdir(exist_ok=True)
        monkeypatch.setattr(app_module, "UPLOAD_DIR", str(upload_dir))

        # Override max_queue_size to 2 for this test
        original_get_config = app_module.config_manager.get_config

        def patched_get_config():
            cfg = original_get_config()
            cfg.setdefault("server", {})["max_queue_size"] = 2
            return cfg

        monkeypatch.setattr(app_module.config_manager, "get_config", patched_get_config)

        # Create 3 files
        for name in ["a.pdf", "b.pdf", "c.pdf"]:
            (upload_dir / name).write_bytes(b"%PDF-1.0")

        # First two should succeed
        for name in ["a.pdf", "b.pdf"]:
            resp = client.post("/api/convert",
                               data=json.dumps({"files": [str(upload_dir / name)]}),
                               content_type="application/json")
            tasks = resp.get_json()["tasks"]
            assert not tasks[0].get("error"), f"Unexpected rejection: {tasks[0].get('error')}"

        # Third should be rejected (queue full)
        resp = client.post("/api/convert",
                           data=json.dumps({"files": [str(upload_dir / "c.pdf")]}),
                           content_type="application/json")
        assert resp.status_code == 200
        tasks = resp.get_json()["tasks"]
        assert len(tasks) == 1
        assert "error" in tasks[0]
        assert "佇列已滿" in tasks[0]["error"]
        # Wait for worker to finish while @patch is still active
        conv._queue.join()


class TestRemoteUploadDirSecurity:
    """T-API-18: Remote mode rejects files outside UPLOAD_DIR."""

    def test_remote_rejects_outside_upload_dir(self, app_client, monkeypatch, tmp_path):
        client, _, conv, _ = app_client
        import app as app_module
        monkeypatch.setattr(app_module, "is_local_request", lambda: False)

        upload_dir = tmp_path / "uploads"
        upload_dir.mkdir(exist_ok=True)
        monkeypatch.setattr(app_module, "UPLOAD_DIR", str(upload_dir))

        # Create a file OUTSIDE upload_dir
        outside = tmp_path / "secret.pdf"
        outside.write_bytes(b"%PDF-1.0")

        resp = client.post("/api/convert",
                           data=json.dumps({"files": [str(outside)]}),
                           content_type="application/json")
        assert resp.status_code == 200
        tasks = resp.get_json()["tasks"]
        assert len(tasks) == 1
        assert "error" in tasks[0]
        assert "僅允許" in tasks[0]["error"]
        # No task added to converter
        assert len(conv.tasks) == 0

    @patch("converter.subprocess.Popen")
    def test_local_can_convert_outside_upload_dir(self, mock_popen, app_client, monkeypatch):
        """Local mode is NOT restricted to UPLOAD_DIR."""
        mock_proc = MagicMock()
        mock_proc.stderr = iter([])
        mock_proc.wait.return_value = None
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        client, _, conv, tmp_path = app_client
        import app as app_module
        monkeypatch.setattr(app_module, "is_local_request", lambda: True)

        upload_dir = tmp_path / "uploads"
        upload_dir.mkdir(exist_ok=True)
        monkeypatch.setattr(app_module, "UPLOAD_DIR", str(upload_dir))

        outside = tmp_path / "local_doc.pdf"
        outside.write_bytes(b"%PDF-1.0")

        resp = client.post("/api/convert",
                           data=json.dumps({"files": [str(outside)]}),
                           content_type="application/json")
        assert resp.status_code == 200
        tasks = resp.get_json()["tasks"]
        assert len(tasks) == 1
        assert "task_id" in tasks[0]
        # Wait for worker to finish while @patch is still active
        conv._queue.join()


class TestActiveTasksQueuePosition:
    """T-API-19: /api/tasks/active returns queue_position for pending tasks."""

    def test_active_tasks_have_queue_position(self, app_client):
        client, _, conv, _ = app_client
        from converter import ConversionTask
        import uuid

        # Manually insert two pending tasks into queue
        for i in range(2):
            tid = f"active-pos-{i:02d}"
            task = ConversionTask(
                task_id=tid,
                file_path=f"/f{i}.pdf",
                file_name=f"f{i}.pdf",
                status="pending",
            )
            conv.tasks[tid] = task
            conv._queue.put(tid)

        resp = client.get("/api/tasks/active")
        assert resp.status_code == 200
        items = resp.get_json()
        pending = [t for t in items if t["status"] == "pending"]
        assert len(pending) == 2
        positions = sorted(t["queue_position"] for t in pending if t.get("queue_position"))
        assert positions == [1, 2]


class TestHealthEndpoint:
    """T-HL-01: /api/health returns worker status and queue info."""

    def test_health_returns_200(self, app_client):
        client, *_ = app_client
        resp = client.get("/api/health")
        assert resp.status_code == 200

    def test_health_fields_present(self, app_client):
        client, *_ = app_client
        resp = client.get("/api/health")
        data = resp.get_json()
        assert "status" in data
        assert data["status"] == "ok"
        assert "worker_alive" in data
        assert "queue_depth" in data
        assert "running_tasks" in data
        assert "pending_tasks" in data

    def test_health_queue_depth_reflects_pending(self, app_client):
        client, _, conv, _ = app_client
        # Insert two pending tasks into queue without starting worker
        for i in range(2):
            tid = f"health-q-{i:02d}"
            from converter import ConversionTask
            task = ConversionTask(
                task_id=tid,
                file_path=f"/f{i}.pdf",
                file_name=f"f{i}.pdf",
                status="pending",
            )
            conv.tasks[tid] = task
            conv._queue.put(tid)

        resp = client.get("/api/health")
        data = resp.get_json()
        assert data["queue_depth"] >= 2

    def test_health_worker_alive_is_bool(self, app_client):
        client, *_ = app_client
        resp = client.get("/api/health")
        data = resp.get_json()
        assert isinstance(data["worker_alive"], bool)


class TestHelpPage:
    """T-HP: /help page renders correctly."""

    def test_help_returns_200(self, app_client):
        client, *_ = app_client
        resp = client.get("/help")
        assert resp.status_code == 200

    def test_help_contains_key_content(self, app_client):
        client, *_ = app_client
        resp = client.get("/help")
        html = resp.data.decode("utf-8")
        assert "使用說明" in html
        assert "max_image_px" in html
        assert "num_ctx" in html
        assert "768" in html


class TestResetConfig:
    """T-APP-RESET-01 ~ T-APP-RESET-02: POST /api/config/reset."""

    def test_reset_config_returns_defaults(self, app_client):
        """T-APP-RESET-01: POST /api/config/reset returns 200 with startup snapshot."""
        from config_manager import DEFAULT_SETTINGS
        client, *_ = app_client
        # First, save a non-default value
        client.post("/api/config", json={"general": {"debug": True}},
                    content_type="application/json")
        resp = client.post("/api/config/reset")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "ok"
        # Fixture starts fresh (no settings.json), so initial snapshot == DEFAULT_SETTINGS
        assert data["config"]["general"]["debug"] == DEFAULT_SETTINGS["general"]["debug"]
        assert data["config"]["performance"]["torch_device"] == DEFAULT_SETTINGS["performance"]["torch_device"]

    def test_reset_config_persists(self, app_client):
        """T-APP-RESET-02: After reset, GET /api/config returns startup snapshot values."""
        from config_manager import DEFAULT_SETTINGS
        client, *_ = app_client
        client.post("/api/config/reset")
        resp = client.get("/api/config")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["general"]["debug"] == DEFAULT_SETTINGS["general"]["debug"]
        assert data["performance"]["torch_device"] == DEFAULT_SETTINGS["performance"]["torch_device"]
