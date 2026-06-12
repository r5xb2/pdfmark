import os
import sys
import pytest

# Ensure project root is importable
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config_manager import ConfigManager
from converter import MarkerConverter


@pytest.fixture
def config_manager(tmp_path):
    """ConfigManager using a temp directory for settings.json."""
    settings_path = str(tmp_path / "settings.json")
    cm = ConfigManager(settings_path)
    cm.load()
    return cm


@pytest.fixture
def converter(config_manager):
    """MarkerConverter with a temp ConfigManager."""
    return MarkerConverter(config_manager)


@pytest.fixture
def sample_pdf(tmp_path):
    """Create a minimal PDF file for testing."""
    pdf_path = tmp_path / "test_sample.pdf"
    # Minimal valid PDF
    pdf_path.write_bytes(
        b"%PDF-1.0\n1 0 obj<</Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Kids[]>>endobj\ntrailer<</Root 1 0 R>>"
    )
    return str(pdf_path)


@pytest.fixture
def sample_files(tmp_path):
    """Create multiple test files."""
    files = []
    for name in ["a.pdf", "b.pdf", "c.pdf"]:
        p = tmp_path / name
        p.write_bytes(
            b"%PDF-1.0\n1 0 obj<</Pages 2 0 R>>endobj\n"
            b"2 0 obj<</Kids[]>>endobj\ntrailer<</Root 1 0 R>>"
        )
        files.append(str(p))
    return files


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    """Flask test client with isolated config and upload dirs."""
    settings_path = str(tmp_path / "settings.json")
    upload_dir = str(tmp_path / "uploads")
    os.makedirs(upload_dir, exist_ok=True)

    # Patch module-level variables before importing app
    import config_manager as cm_module
    import converter as cv_module

    cm = ConfigManager(settings_path)
    cm.load()
    conv = MarkerConverter(cm)

    import app as app_module
    monkeypatch.setattr(app_module, "config_manager", cm)
    monkeypatch.setattr(app_module, "converter", conv)
    monkeypatch.setattr(app_module, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(app_module, "SETTINGS_PATH", settings_path)

    app_module.app.config["TESTING"] = True
    client = app_module.app.test_client()
    yield client, cm, conv, tmp_path


