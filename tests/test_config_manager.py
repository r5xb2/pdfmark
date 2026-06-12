"""Tests for config_manager.py — T-CM-01 ~ T-CM-06"""
import json
import os


class TestConfigManagerLoad:
    """T-CM-01: Load default settings when no file exists."""

    def test_loads_defaults_when_no_file(self, config_manager):
        cfg = config_manager.get_config()
        assert cfg["general"]["output_format"] == "markdown"
        assert cfg["performance"]["torch_device"] == "cuda"
        assert cfg["llm"]["enabled"] is False

    def test_all_sections_present(self, config_manager):
        cfg = config_manager.get_config()
        for section in ("general", "performance", "llm", "server"):
            assert section in cfg


class TestConfigManagerSaveReload:
    """T-CM-02: Save and reload settings."""

    def test_save_and_reload(self, config_manager):
        config_manager.save({"general": {"output_format": "json"}})
        cfg = config_manager.load()
        assert cfg["general"]["output_format"] == "json"
        # Other settings remain
        assert cfg["performance"]["torch_device"] == "cuda"

    def test_settings_file_created(self, config_manager):
        config_manager.save({"general": {"output_format": "html"}})
        assert os.path.exists(config_manager.settings_path)
        with open(config_manager.settings_path, "r") as f:
            data = json.load(f)
        assert data["general"]["output_format"] == "html"


class TestConfigManagerMarkerArgs:
    """T-CM-03: Generate marker-pdf CLI args."""

    def test_marker_args_basics(self, config_manager):
        config_manager.save({
            "performance": {"layout_batch_size": 4, "highres_image_dpi": 150,
                             "table_recognition_batch_size": 2},
            "general": {"force_ocr": True},
        })
        args = config_manager.get_marker_args()
        assert args["layout_batch_size"] == 4
        assert args["highres_image_dpi"] == 150
        assert args["force_ocr"] is True
        # Correct CLI param name is table_rec_batch_size
        assert args["table_rec_batch_size"] == 2
        assert "table_recognition_batch_size" not in args

    def test_marker_args_include_output_format(self, config_manager):
        args = config_manager.get_marker_args()
        assert args["output_format"] == "markdown"

    def test_marker_args_skip_false_booleans(self, config_manager):
        args = config_manager.get_marker_args()
        # force_ocr defaults False → should NOT be in args
        assert "force_ocr" not in args


class TestConfigManagerLlmServicePath:
    """T-CM-04: LLM service path."""

    def test_gemini_service_path(self, config_manager):
        config_manager.save({"llm": {"enabled": True, "provider": "google_gemini"}})
        assert config_manager.get_llm_service_path() == "marker.services.gemini.GoogleGeminiService"

    def test_openai_service_path(self, config_manager):
        config_manager.save({"llm": {"enabled": True, "provider": "openai"}})
        assert config_manager.get_llm_service_path() == "marker.services.openai.OpenAIService"

    def test_claude_service_path(self, config_manager):
        config_manager.save({"llm": {"enabled": True, "provider": "claude"}})
        assert config_manager.get_llm_service_path() == "marker.services.claude.ClaudeService"

    def test_ollama_service_path(self, config_manager):
        config_manager.save({"llm": {"enabled": True, "provider": "ollama"}})
        assert config_manager.get_llm_service_path() == "ollama_service.PdfmarkOllamaService"

    def test_disabled_returns_none(self, config_manager):
        config_manager.save({"llm": {"enabled": False}})
        assert config_manager.get_llm_service_path() is None


class TestConfigManagerValidateApiKey:
    """T-CM-05: API key validation."""

    def test_valid_key(self, config_manager):
        config_manager.save({"llm": {"google_gemini": {"api_key": "AIza-test-key-123"}}})
        assert config_manager.validate_api_key("google_gemini") is True

    def test_empty_key(self, config_manager):
        assert config_manager.validate_api_key("google_gemini") is False

    def test_whitespace_key(self, config_manager):
        config_manager.save({"llm": {"openai": {"api_key": "   "}}})
        assert config_manager.validate_api_key("openai") is False


class TestConfigManagerPartialUpdate:
    """T-CM-06: Partial update with deep merge."""

    def test_partial_update_preserves_other(self, config_manager):
        config_manager.save({"llm": {"enabled": True}})
        cfg = config_manager.load()
        assert cfg["llm"]["enabled"] is True
        # All other defaults remain
        assert cfg["general"]["output_format"] == "markdown"
        assert cfg["performance"]["layout_batch_size"] == 4
        assert cfg["llm"]["provider"] == "google_gemini"

    def test_nested_partial_update(self, config_manager):
        config_manager.save({"llm": {"google_gemini": {"api_key": "test123"}}})
        cfg = config_manager.load()
        assert cfg["llm"]["google_gemini"]["api_key"] == "test123"
        # Other gemini settings preserved
        assert cfg["llm"]["google_gemini"]["model_name"] == "gemini-2.0-flash"


class TestConfigManagerMaskedConfig:
    """Additional: masked config for API key security."""

    def test_key_is_masked(self, config_manager):
        config_manager.save({"llm": {"google_gemini": {"api_key": "AIza1234567890"}}})
        masked = config_manager.get_masked_config()
        key = masked["llm"]["google_gemini"]["api_key"]
        assert "***" in key
        assert "AIza" in key  # first 4 chars visible

    def test_empty_key_not_masked(self, config_manager):
        masked = config_manager.get_masked_config()
        assert masked["llm"]["google_gemini"]["api_key"] == ""
