import json
import os
import re
import signal
import subprocess
import threading
import time
import shutil
import unicodedata
import uuid

import requests as http_requests
from flask import (
    Flask, render_template, request, jsonify, Response, send_file, abort
)

from config_manager import ConfigManager
from converter import MarkerConverter, is_allowed_file
from mineru_converter import MinerUConverter

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.path.join(BASE_DIR, "settings.json")
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")

# Filesystem-unsafe characters on Linux/Windows and URL-unsafe characters.
# We deliberately keep Unicode (CJK, etc.) so that Chinese filenames are
# preserved as-is in the uploads/ directory and therefore in converted/ output.
_UNSAFE_FILENAME_RE = re.compile(r'[/\\:*?"<>|\x00-\x1f]')


def safe_unicode_filename(name: str, max_len: int = 200) -> str:
    """Return a filesystem-safe filename that preserves Unicode characters.

    Unlike werkzeug's ``secure_filename``, this function does **not** strip
    non-ASCII characters, so Chinese / Japanese / Korean filenames are kept
    intact.  Only characters that are genuinely dangerous on common filesystems
    (path separators, Windows reserved chars, C0 control codes) are replaced
    with underscores.  Leading/trailing dots and spaces are stripped to avoid
    hidden-file tricks.
    """
    # Normalise to NFC so composed and decomposed forms are treated equally.
    name = unicodedata.normalize("NFC", name)
    # Replace dangerous characters.
    name = _UNSAFE_FILENAME_RE.sub("_", name)
    # Strip leading/trailing dots and whitespace.
    name = name.strip(". ")
    # Truncate while preserving the extension.
    if len(name) > max_len:
        base, ext = os.path.splitext(name)
        name = base[: max_len - len(ext)] + ext
    return name or "upload"


def _kill_orphan_marker_processes() -> None:
    """Kill any marker_single subprocesses left over from a previous server run.

    These orphan processes can hold GPU VRAM indefinitely, causing CUDA OOM
    when new conversions attempt to load surya models.
    """
    try:
        result = subprocess.run(
            ["pgrep", "-f", "marker_single"],
            capture_output=True, text=True
        )
        pids = [int(p) for p in result.stdout.split() if p.strip()]
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        if pids:
            time.sleep(2)  # give processes time to exit
            # Force-kill any that didn't exit
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    except Exception:
        pass  # best-effort; never block startup


_kill_orphan_marker_processes()


def _kill_orphan_mineru_processes() -> None:
    """Kill any mineru subprocesses left over from a previous server run."""
    try:
        result = subprocess.run(
            ["pgrep", "-f", "mineru"],
            capture_output=True, text=True
        )
        pids = [int(p) for p in result.stdout.split() if p.strip()]
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        if pids:
            time.sleep(2)
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    except Exception:
        pass  # best-effort; never block startup


_kill_orphan_mineru_processes()

config_manager = ConfigManager(SETTINGS_PATH)
config_manager.load()

# 全域单一轉換鎖：不分引擎、本機或遠端，整個伺服器同時只有 1 個轉換任務在執行。
_CONVERSION_LOCK = threading.Lock()

converter = MarkerConverter(config_manager, conversion_lock=_CONVERSION_LOCK)
mineru_converter: MinerUConverter | None = (
    MinerUConverter(config_manager, conversion_lock=_CONVERSION_LOCK)
    if config_manager.get_mineru_config().get("enabled", True)
    else None
)

app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["MAX_CONTENT_LENGTH"] = (
    config_manager.get_config()["server"]["max_upload_size_mb"] * 1024 * 1024
)

os.makedirs(UPLOAD_DIR, exist_ok=True)


def is_local_request() -> bool:
    remote = request.remote_addr
    return remote in ("127.0.0.1", "::1", "localhost")


SAFE_BROWSE_ROOTS = [
    os.path.expanduser("~"),
]


def is_safe_path(path: str) -> bool:
    real = os.path.realpath(path)
    return any(real.startswith(os.path.realpath(root)) for root in SAFE_BROWSE_ROOTS)


@app.route("/help")
def help_page():
    return render_template("help.html", is_local=is_local_request())


# ── Pages ──

@app.route("/")
def index():
    return render_template(
        "index.html",
        is_local=is_local_request(),
        home_dir=os.path.expanduser("~"),
        mineru_enabled=mineru_converter is not None,
    )


# ── Config API ──

@app.route("/api/config", methods=["GET"])
def get_config():
    return jsonify(config_manager.get_masked_config())


@app.route("/api/config", methods=["POST"])
def update_config():
    data = request.get_json(force=True)
    config_manager.save(data)
    return jsonify({"status": "ok"})


@app.route("/api/config/reset", methods=["POST"])
def reset_config():
    cfg = config_manager.reset_to_defaults()
    return jsonify({"status": "ok", "config": cfg})


# ── File Browsing (local only) ──

@app.route("/api/files/browse", methods=["POST"])
def browse_files():
    if not is_local_request():
        return jsonify({"error": "僅限本機存取"}), 403

    data = request.get_json(force=True)
    path = data.get("path", "")

    if not path:
        return jsonify({"error": "請提供路徑"}), 400

    real_path = os.path.realpath(path)
    if not is_safe_path(real_path):
        return jsonify({"error": "路徑不在允許範圍內"}), 403

    if not os.path.isdir(real_path):
        return jsonify({"error": "路徑不存在或不是目錄"}), 404

    allowed_ext = set(config_manager.get_config()["server"]["allowed_extensions"])
    items = []

    try:
        for entry in sorted(os.scandir(real_path), key=lambda e: (not e.is_dir(), e.name.lower())):
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                items.append({
                    "name": entry.name,
                    "path": entry.path,
                    "type": "directory",
                })
            elif entry.is_file():
                ext = entry.name.rsplit(".", 1)[-1].lower() if "." in entry.name else ""
                if ext in allowed_ext:
                    stat = entry.stat()
                    items.append({
                        "name": entry.name,
                        "path": entry.path,
                        "type": "file",
                        "size": stat.st_size,
                        "modified": time.strftime(
                            "%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)
                        ),
                    })
    except PermissionError:
        return jsonify({"error": "權限不足"}), 403

    return jsonify({
        "current_path": real_path,
        "parent_path": os.path.dirname(real_path),
        "items": items,
    })


# ── File Upload (remote) ──

@app.route("/api/files/upload", methods=["POST"])
def upload_file():
    if "file" not in request.files:
        return jsonify({"error": "未提供檔案"}), 400

    f = request.files["file"]
    if not f.filename:
        return jsonify({"error": "檔案名稱為空"}), 400

    if not is_allowed_file(f.filename):
        return jsonify({"error": f"不支援的檔案格式: {f.filename}"}), 400

    # safe_unicode_filename preserves CJK and other Unicode characters while
    # still preventing path-traversal and filesystem-unsafe characters.
    # Fall back to a UUID-based name only if the result is truly empty.
    orig_ext = os.path.splitext(f.filename)[1].lower() or ".pdf"
    filename = safe_unicode_filename(f.filename)
    if not os.path.splitext(filename)[1]:
        filename = uuid.uuid4().hex[:12] + orig_ext

    save_path = os.path.join(UPLOAD_DIR, filename)
    counter = 1
    base, ext = os.path.splitext(filename)
    while os.path.exists(save_path):
        save_path = os.path.join(UPLOAD_DIR, f"{base}_{counter}{ext}")
        counter += 1

    f.save(save_path)
    return jsonify({
        "status": "ok",
        "path": save_path,
        "name": os.path.basename(save_path),
        "size": os.path.getsize(save_path),
    })


# ── Conversion API ──

@app.route("/api/convert", methods=["POST"])
def start_convert():
    data = request.get_json(force=True)
    files = data.get("files", [])
    engine = data.get("engine", config_manager.get_mineru_config().get("default_engine", "marker"))
    backend = data.get("backend", config_manager.get_mineru_config().get("default_backend", "pipeline"))

    if not files:
        return jsonify({"error": "未選擇檔案"}), 400

    upload_real = os.path.realpath(UPLOAD_DIR)
    max_queue = int(config_manager.get_config().get("server", {}).get("max_queue_size", 10))
    tasks = []
    for fpath in files:
        real = os.path.realpath(fpath)
        if not os.path.isfile(real):
            tasks.append({"file": fpath, "error": "檔案不存在"})
            continue
        # Security: remote requests may only convert files already in UPLOAD_DIR
        if not is_local_request():
            if not (real.startswith(upload_real + os.sep) or real == upload_real):
                tasks.append({"file": fpath, "error": "遠端模式僅允許轉換已上傳的檔案"})
                continue
        # Queue capacity check (counts all active tasks across both engines)
        active_count = sum(1 for t in converter.tasks.values() if t.status in ("pending", "running"))
        if mineru_converter is not None:
            active_count += sum(
                1 for t in mineru_converter.tasks.values() if t.status in ("pending", "running")
            )
        if active_count >= max_queue:
            tasks.append({"file": fpath, "error": f"佇列已滿（最多 {max_queue} 個任務等待中）", "status": "failed"})
            continue
        if engine == "mineru" and mineru_converter is not None:
            mineru_cfg = config_manager.get_mineru_config()
            task = mineru_converter.enqueue(
                real,
                backend=backend,
                formula=mineru_cfg.get("formula_enable", True),
                table=mineru_cfg.get("table_enable", True),
            )
            tasks.append(mineru_converter.get_task_dict(task.task_id) or task.to_dict())
        else:
            task = converter.enqueue(real)
            tasks.append(converter.get_task_dict(task.task_id) or task.to_dict())

    return jsonify({"tasks": tasks})


@app.route("/api/convert/<task_id>/status")
def task_status(task_id):
    d = converter.get_task_dict(task_id)
    if d is None and mineru_converter is not None:
        d = mineru_converter.get_task_dict(task_id)
    if not d:
        return jsonify({"error": "任務不存在"}), 404
    return jsonify(d)


@app.route("/api/convert/<task_id>/progress")
def task_progress(task_id):
    task = converter.get_task(task_id)
    active_conv = converter
    if task is None and mineru_converter is not None:
        task = mineru_converter.get_task(task_id)
        active_conv = mineru_converter
    if not task:
        abort(404)

    def generate():
        while task.status in ("pending", "running"):
            d = active_conv.get_task_dict(task_id) or task.to_dict()
            yield f"data: {json.dumps(d)}\n\n"
            time.sleep(0.5)
        d = active_conv.get_task_dict(task_id) or task.to_dict()
        yield f"data: {json.dumps(d)}\n\n"

    resp = Response(generate(), mimetype="text/event-stream")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"   # 停用 nginx/proxy 緩衝
    resp.headers["Connection"] = "keep-alive"
    return resp


@app.route("/api/convert/<task_id>/download")
def download_result(task_id):
    task = converter.get_task(task_id)
    active_conv = converter
    if task is None and mineru_converter is not None:
        task = mineru_converter.get_task(task_id)
        active_conv = mineru_converter
    if not task:
        return jsonify({"error": "任務不存在"}), 404

    if task.status != "completed":
        return jsonify({"error": "任務尚未完成"}), 400

    if not task.output_path or not os.path.isdir(task.output_path):
        return jsonify({"error": "輸出目錄不存在"}), 404

    zip_path = active_conv.compress_output(task_id)
    if not zip_path:
        return jsonify({"error": "壓縮失敗"}), 500

    return send_file(
        zip_path,
        as_attachment=True,
        download_name=os.path.basename(zip_path),
    )


# ── Cancel Conversion ──

@app.route("/api/convert/<task_id>", methods=["DELETE"])
def cancel_task(task_id):
    if converter.cancel_task(task_id):
        return jsonify({"status": "ok"})
    if mineru_converter is not None and mineru_converter.cancel_task(task_id):
        return jsonify({"status": "ok"})
    return jsonify({"error": "無法取消（任務不存在或已完成）"}), 400


# ── History API ──

@app.route("/api/history")
def history():
    items = converter.get_history()
    if mineru_converter is not None:
        items = items + mineru_converter.get_history()
    # Sort by started_at descending (most recent first)
    items.sort(key=lambda t: t.get("started_at") or "", reverse=True)
    return jsonify(items)


@app.route("/api/tasks/active")
def active_tasks():
    """Return pending/running tasks so the frontend can restore tracking after a page reload."""
    items = converter.get_active_tasks()
    if mineru_converter is not None:
        items = items + mineru_converter.get_active_tasks()
    return jsonify(items)


@app.route("/api/history/<task_id>", methods=["DELETE"])
def delete_history(task_id):
    if converter.delete_task(task_id):
        return jsonify({"status": "ok"})
    if mineru_converter is not None and mineru_converter.delete_task(task_id):
        return jsonify({"status": "ok"})
    return jsonify({"error": "記錄不存在或無法刪除"}), 404


# ── Ollama API ──

@app.route("/api/health", methods=["GET"])
def health():
    """System health check: worker status, queue depth, task counts."""
    worker_alive = (
        converter._worker_thread is not None
        and converter._worker_thread.is_alive()
    )
    with converter._queue.mutex:
        queue_depth = len(converter._queue.queue)
    running = sum(1 for t in converter.tasks.values() if t.status == "running")
    pending = sum(1 for t in converter.tasks.values() if t.status == "pending")
    result: dict = {
        "status": "ok",
        "worker_alive": worker_alive,
        "queue_depth": queue_depth,
        "running_tasks": running,
        "pending_tasks": pending,
    }
    if mineru_converter is not None:
        mu_worker_alive = (
            mineru_converter._worker_thread is not None
            and mineru_converter._worker_thread.is_alive()
        )
        with mineru_converter._queue.mutex:
            mu_queue_depth = len(mineru_converter._queue.queue)
        result["mineru_worker_alive"] = mu_worker_alive
        result["mineru_queue_depth"] = mu_queue_depth
        result["mineru_running"] = sum(
            1 for t in mineru_converter.tasks.values() if t.status == "running"
        )
        result["mineru_pending"] = sum(
            1 for t in mineru_converter.tasks.values() if t.status == "pending"
        )
    return jsonify(result)


@app.route("/api/mineru/status", methods=["GET"])
def mineru_status():
    """回傳 MinerU 引擎狀態與設定。"""
    mineru_cfg = config_manager.get_mineru_config()
    venv_bin = config_manager.get_mineru_venv_bin()
    return jsonify({
        "enabled": mineru_cfg.get("enabled", True),
        "default_engine": mineru_cfg.get("default_engine", "marker"),
        "default_backend": mineru_cfg.get("default_backend", "pipeline"),
        "venv_bin_exists": os.path.isfile(venv_bin),
        "venv_bin": venv_bin,
    })


@app.route("/api/ollama/models", methods=["GET"])
def ollama_models():
    """List available Ollama models."""
    cfg = config_manager.get_config()
    base_url = cfg["llm"]["ollama"].get("base_url", "http://localhost:11434")
    try:
        resp = http_requests.get(f"{base_url}/api/tags", timeout=5)
        resp.raise_for_status()
        models = resp.json().get("models", [])
        result = []
        for m in models:
            result.append({
                "name": m["name"],
                "size": m.get("size", 0),
                "family": m.get("details", {}).get("family", ""),
                "parameter_size": m.get("details", {}).get("parameter_size", ""),
            })
        return jsonify({"models": result})
    except http_requests.ConnectionError:
        return jsonify({"error": "無法連線到 Ollama 服務", "models": []}), 502
    except Exception as e:
        return jsonify({"error": str(e), "models": []}), 500


@app.route("/api/ollama/test", methods=["POST"])
def ollama_test():
    """Test Ollama connectivity and model availability."""
    cfg = config_manager.get_config()
    base_url = cfg["llm"]["ollama"].get("base_url", "http://localhost:11434")
    req_data = request.get_json(silent=True) or {}
    model = req_data.get("model") or cfg["llm"]["ollama"].get("model", "qwen2.5vl:latest")
    try:
        resp = http_requests.get(f"{base_url}/api/tags", timeout=5)
        resp.raise_for_status()
        models = [m["name"] for m in resp.json().get("models", [])]
        model_found = model in models
        return jsonify({
            "status": "ok",
            "connected": True,
            "model_found": model_found,
            "current_model": model,
            "available_models": models,
        })
    except http_requests.ConnectionError:
        return jsonify({
            "status": "error",
            "connected": False,
            "error": "無法連線到 Ollama 服務，請確認 Ollama 已啟動",
        }), 502
    except Exception as e:
        return jsonify({
            "status": "error",
            "connected": False,
            "error": str(e),
        }), 500


# ── Error Handlers ──

@app.errorhandler(413)
def too_large(e):
    return jsonify({"error": "檔案超過大小限制"}), 413


@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "資源不存在"}), 404


if __name__ == "__main__":
    cfg = config_manager.get_config()
    server = cfg["server"]
    print(f"Marker-PDF Web Converter starting on {server['host']}:{server['port']}")
    app.run(
        host=server["host"],
        port=server["port"],
        debug=False,
        threaded=True,
    )
