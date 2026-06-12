"""Tests for ollama_service.py and Ollama config integration — T-OL-01 ~ T-OL-10"""
import base64
import importlib
import json
import os
from io import BytesIO

import PIL.Image
import pytest
from pydantic import BaseModel
from typing import Literal
from unittest.mock import patch, MagicMock

from ollama_service import (
    _resolve_refs,
    _MAX_IMAGE_PX,
    _MAX_IMAGE_PX_MULTI,
    _MIN_IMAGE_PX,
    _NUM_CTX_MULTI,
    PdfmarkOllamaService,
)


# Minimal schema used in multi-image call tests
class _DummyMergeSchema(BaseModel):
    merge: Literal["true", "false"]
    direction: Literal["bottom", "right"]


def _make_mock_response(merge: str = "false", direction: str = "bottom") -> MagicMock:
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "response": json.dumps({"merge": merge, "direction": direction}),
        "prompt_eval_count": 100,
        "eval_count": 20,
    }
    mock_resp.raise_for_status.return_value = None
    return mock_resp


def _decode_b64_image(b64_str: str) -> PIL.Image.Image:
    return PIL.Image.open(BytesIO(base64.b64decode(b64_str)))


class TestResolveRefs:
    """T-OL-01: _resolve_refs correctly inlines $ref references."""

    def test_simple_ref(self):
        defs = {"Foo": {"type": "object", "properties": {"x": {"type": "integer"}}}}
        node = {"$ref": "#/$defs/Foo"}
        result = _resolve_refs(node, defs)
        assert result == {"type": "object", "properties": {"x": {"type": "integer"}}}

    def test_nested_ref(self):
        defs = {
            "Inner": {"type": "string"},
            "Outer": {
                "type": "object",
                "properties": {"val": {"$ref": "#/$defs/Inner"}},
            },
        }
        node = {"$ref": "#/$defs/Outer"}
        result = _resolve_refs(node, defs)
        assert result == {
            "type": "object",
            "properties": {"val": {"type": "string"}},
        }

    def test_ref_in_array(self):
        defs = {"Item": {"type": "number"}}
        node = {"items": [{"$ref": "#/$defs/Item"}, {"type": "string"}]}
        result = _resolve_refs(node, defs)
        assert result == {"items": [{"type": "number"}, {"type": "string"}]}

    def test_no_refs(self):
        node = {"type": "object", "properties": {"a": {"type": "string"}}}
        result = _resolve_refs(node, {})
        assert result == node

    def test_missing_ref_preserved(self):
        node = {"$ref": "#/$defs/NotExist"}
        result = _resolve_refs(node, {})
        assert result == {"$ref": "#/$defs/NotExist"}

    def test_complex_schema_like_marker(self):
        """Simulate the actual schema pattern from marker's SectionHeaderSchema."""
        defs = {
            "BlockSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "block_type": {"type": "string"},
                },
                "required": ["id", "block_type"],
            }
        }
        schema = {
            "type": "object",
            "properties": {
                "heading": {"type": "string"},
                "children": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/BlockSchema"},
                },
            },
            "required": ["heading", "children"],
        }
        result = _resolve_refs(schema, defs)
        expected_children = {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "block_type": {"type": "string"},
                },
                "required": ["id", "block_type"],
            },
        }
        assert result["properties"]["children"] == expected_children


class TestOllamaConfigDefaults:
    """T-OL-02: Config defaults for Ollama are correct after update."""

    def test_ollama_default_model(self, config_manager):
        cfg = config_manager.get_config()
        assert cfg["llm"]["ollama"]["model"] == "qwen2.5vl:latest"

    def test_ollama_default_timeout(self, config_manager):
        cfg = config_manager.get_config()
        assert cfg["llm"]["ollama"]["timeout"] == 120

    def test_ollama_default_num_gpu(self, config_manager):
        cfg = config_manager.get_config()
        assert cfg["llm"]["ollama"]["num_gpu"] == -1

    def test_ollama_default_num_ctx(self, config_manager):
        cfg = config_manager.get_config()
        assert cfg["llm"]["ollama"]["num_ctx"] == 4096

    def test_ollama_default_base_url(self, config_manager):
        cfg = config_manager.get_config()
        assert cfg["llm"]["ollama"]["base_url"] == "http://localhost:11434"


class TestOllamaServicePath:
    """T-OL-03: Ollama service path points to custom service."""

    def test_ollama_service_path_is_custom(self, config_manager):
        config_manager.save({"llm": {"enabled": True, "provider": "ollama"}})
        path = config_manager.get_llm_service_path()
        assert path == "ollama_service.PdfmarkOllamaService"


class TestOllamaCliArgs:
    """T-OL-04: Ollama CLI 參數使用 bare 選項，num_gpu/timeout 透過 env var 傳遞。"""

    def test_ollama_num_gpu_not_in_cli_args(self, config_manager):
        """num_gpu 不應出現在 CLI args 中（由 OLLAMA_NUM_GPU env var 傳遞）"""
        config_manager.save({
            "llm": {
                "enabled": True,
                "provider": "ollama",
                "ollama": {"num_gpu": 32},
            }
        })
        args = config_manager.get_llm_cli_args()
        # Must NOT be present as CLI arg
        assert "OllamaService_ollama_num_gpu" not in args
        assert "ollama_num_gpu" not in args

    def test_ollama_num_ctx_not_in_cli_args(self, config_manager):
        """num_ctx 不應出現在 CLI args 中（由 OLLAMA_NUM_CTX env var 傳遞）"""
        config_manager.save({
            "llm": {
                "enabled": True,
                "provider": "ollama",
                "ollama": {"num_ctx": 2048},
            }
        })
        args = config_manager.get_llm_cli_args()
        assert "num_ctx" not in args
        assert "OllamaService_num_ctx" not in args
        assert "ollama_num_ctx" not in args

    def test_ollama_timeout_not_in_cli_args(self, config_manager):
        """timeout 不應出現在 CLI args 中（由 OLLAMA_TIMEOUT env var 傳遞）"""
        config_manager.save({
            "llm": {
                "enabled": True,
                "provider": "ollama",
                "ollama": {"timeout": 180},
            }
        })
        args = config_manager.get_llm_cli_args()
        assert "OllamaService_timeout" not in args
        assert "timeout" not in args

    def test_ollama_model_in_bare_args(self, config_manager):
        """model 應以 bare 選項 ollama_model 出現（非 OllamaService_ 前綴）"""
        config_manager.save({
            "llm": {
                "enabled": True,
                "provider": "ollama",
                "ollama": {"model": "gemma4:e4b"},
            }
        })
        args = config_manager.get_llm_cli_args()
        assert args.get("ollama_model") == "gemma4:e4b"
        assert "OllamaService_ollama_model" not in args

    def test_ollama_base_url_in_bare_args(self, config_manager):
        """base_url 應以 bare 選項 ollama_base_url 出現"""
        config_manager.save({
            "llm": {
                "enabled": True,
                "provider": "ollama",
                "ollama": {"base_url": "http://localhost:11434"},
            }
        })
        args = config_manager.get_llm_cli_args()
        assert args.get("ollama_base_url") == "http://localhost:11434"
        assert "OllamaService_ollama_base_url" not in args

    def test_ollama_args_include_use_llm(self, config_manager):
        config_manager.save({"llm": {"enabled": True, "provider": "ollama"}})
        args = config_manager.get_llm_cli_args()
        assert args["use_llm"] is True
        assert args["llm_service"] == "ollama_service.PdfmarkOllamaService"
        assert args["max_concurrency"] == 1


class TestOllamaConfigUpdate:
    """T-OL-05: Ollama config can be partially updated."""

    def test_update_model(self, config_manager):
        config_manager.save({"llm": {"ollama": {"model": "gemma4:e4b"}}})
        cfg = config_manager.load()
        assert cfg["llm"]["ollama"]["model"] == "gemma4:e4b"
        # Other defaults preserved
        assert cfg["llm"]["ollama"]["timeout"] == 120
        assert cfg["llm"]["ollama"]["num_gpu"] == -1

    def test_update_num_gpu(self, config_manager):
        config_manager.save({"llm": {"ollama": {"num_gpu": 0}}})
        cfg = config_manager.load()
        assert cfg["llm"]["ollama"]["num_gpu"] == 0
        assert cfg["llm"]["ollama"]["model"] == "qwen2.5vl:latest"

    def test_update_num_ctx(self, config_manager):
        config_manager.save({"llm": {"ollama": {"num_ctx": 2048}}})
        cfg = config_manager.load()
        assert cfg["llm"]["ollama"]["num_ctx"] == 2048
        # Other defaults preserved
        assert cfg["llm"]["ollama"]["num_gpu"] == -1
        assert cfg["llm"]["ollama"]["timeout"] == 120


class TestPdfmarkOllamaServiceInit:
    """T-OL-06: PdfmarkOllamaService has correct defaults."""

    def test_default_model(self):
        svc = PdfmarkOllamaService()
        assert svc.ollama_model == "qwen2.5vl:latest"

    def test_default_base_url(self):
        svc = PdfmarkOllamaService()
        assert svc.ollama_base_url == "http://localhost:11434"


class TestMultiImageCap:
    """T-OL-07: Multi-image (2 images) auto-applies _MAX_IMAGE_PX_MULTI cap (Fix A)."""

    def test_two_images_capped_to_multi_limit(self):
        """送入兩張 2000x1500 大圖時，payload 中的圖片尺寸不超過 _MAX_IMAGE_PX_MULTI。"""
        svc = PdfmarkOllamaService()
        img1 = PIL.Image.new("RGB", (2000, 1500), color="red")
        img2 = PIL.Image.new("RGB", (2000, 1500), color="blue")

        with patch("requests.post", return_value=_make_mock_response()) as mock_post:
            svc("test prompt", [img1, img2], None, _DummyMergeSchema)

        payload = mock_post.call_args.kwargs["json"]
        images = payload["images"]
        assert len(images) == 2
        for b64 in images:
            img = _decode_b64_image(b64)
            assert max(img.size) <= _MAX_IMAGE_PX_MULTI, (
                f"Expected longest side ≤ {_MAX_IMAGE_PX_MULTI}px, got {img.size}"
            )

    def test_two_images_already_small_not_enlarged(self):
        """送入兩張已小於 _MAX_IMAGE_PX_MULTI 的圖片，尺寸不被放大。"""
        svc = PdfmarkOllamaService()
        img1 = PIL.Image.new("RGB", (200, 150), color="green")
        img2 = PIL.Image.new("RGB", (200, 150), color="yellow")

        with patch("requests.post", return_value=_make_mock_response()) as mock_post:
            svc("test prompt", [img1, img2], None, _DummyMergeSchema)

        payload = mock_post.call_args.kwargs["json"]
        for b64 in payload["images"]:
            img = _decode_b64_image(b64)
            # Must not be larger than original
            assert max(img.size) <= 200


class TestMultiImageNumCtx:
    """T-OL-08: Multi-image request uses _NUM_CTX_MULTI in payload options (Fix B)."""

    def test_multi_image_uses_larger_num_ctx(self):
        """送入兩張圖時，payload options.num_ctx 應為 _NUM_CTX_MULTI（預設 8192）。"""
        svc = PdfmarkOllamaService()
        img1 = PIL.Image.new("RGB", (100, 100))
        img2 = PIL.Image.new("RGB", (100, 100))

        with patch("requests.post", return_value=_make_mock_response()) as mock_post:
            svc("test prompt", [img1, img2], None, _DummyMergeSchema)

        payload = mock_post.call_args.kwargs["json"]
        assert payload["options"]["num_ctx"] == _NUM_CTX_MULTI

    def test_multi_image_num_ctx_env_override(self):
        """patch _NUM_CTX_MULTI 直接驗證任意值都被正確放入 payload。"""
        svc = PdfmarkOllamaService()
        img1 = PIL.Image.new("RGB", (100, 100))
        img2 = PIL.Image.new("RGB", (100, 100))

        with patch("ollama_service._NUM_CTX_MULTI", 16384), \
             patch("requests.post", return_value=_make_mock_response()) as mock_post:
            svc("test prompt", [img1, img2], None, _DummyMergeSchema)

        payload = mock_post.call_args.kwargs["json"]
        assert payload["options"]["num_ctx"] == 16384


class TestSingleImageUnchanged:
    """T-OL-09: Single-image requests keep _MAX_IMAGE_PX cap and OLLAMA_NUM_CTX (Fix A+B no side-effect)."""

    def test_single_image_still_uses_large_cap(self):
        """單圖請求：2000x1500 圖被縮至 _MAX_IMAGE_PX（1280px），而非 _MAX_IMAGE_PX_MULTI（448px）。"""
        svc = PdfmarkOllamaService()
        img = PIL.Image.new("RGB", (2000, 1500), color="white")

        with patch("requests.post", return_value=_make_mock_response()) as mock_post:
            svc("test prompt", img, None, _DummyMergeSchema)

        payload = mock_post.call_args.kwargs["json"]
        assert len(payload["images"]) == 1
        decoded = _decode_b64_image(payload["images"][0])
        # Should be capped to _MAX_IMAGE_PX (1280), NOT _MAX_IMAGE_PX_MULTI (448)
        assert max(decoded.size) <= _MAX_IMAGE_PX
        assert max(decoded.size) > _MAX_IMAGE_PX_MULTI, (
            "Single-image should NOT use the smaller multi-image cap"
        )

    def test_single_image_uses_standard_num_ctx(self):
        """單圖請求：payload options.num_ctx 應為 OLLAMA_NUM_CTX（預設 4096），非 _NUM_CTX_MULTI。"""
        svc = PdfmarkOllamaService()
        img = PIL.Image.new("RGB", (100, 100))

        with patch("requests.post", return_value=_make_mock_response()) as mock_post:
            svc("test prompt", img, None, _DummyMergeSchema)

        payload = mock_post.call_args.kwargs["json"]
        assert payload["options"]["num_ctx"] == int(
            os.environ.get("OLLAMA_NUM_CTX", "4096")
        )
        assert payload["options"]["num_ctx"] != _NUM_CTX_MULTI


class TestMinImageSize:
    """T-OL-10: Images smaller than _MIN_IMAGE_PX are upscaled before sending."""

    def test_tiny_image_upscaled_to_min_px(self):
        """1x1 像素圖片應被放大至 _MIN_IMAGE_PX 後再送出，避免 qwen2.5vl 500 錯誤。"""
        svc = PdfmarkOllamaService()
        tiny = PIL.Image.new("RGB", (1, 1), color="red")

        with patch("requests.post", return_value=_make_mock_response()) as mock_post:
            svc("describe", tiny, None, _DummyMergeSchema)

        payload = mock_post.call_args.kwargs["json"]
        assert len(payload["images"]) == 1
        img = _decode_b64_image(payload["images"][0])
        assert img.width >= _MIN_IMAGE_PX and img.height >= _MIN_IMAGE_PX, (
            f"Expected both dims >= {_MIN_IMAGE_PX}px, got {img.size}"
        )

    def test_normal_image_not_upscaled(self):
        """正常尺寸圖片（大於 _MIN_IMAGE_PX）不應被放大。"""
        svc = PdfmarkOllamaService()
        normal = PIL.Image.new("RGB", (100, 80), color="blue")

        with patch("requests.post", return_value=_make_mock_response()) as mock_post:
            svc("describe", normal, None, _DummyMergeSchema)

        payload = mock_post.call_args.kwargs["json"]
        img = _decode_b64_image(payload["images"][0])
        # Should not be enlarged beyond original size
        assert img.width <= 100 and img.height <= 80

    def test_square_tiny_image_upscaled_uniformly(self):
        """4x4 像素圖片（小於 _MIN_IMAGE_PX）被放大後，兩邊都應 >= _MIN_IMAGE_PX。"""
        svc = PdfmarkOllamaService()
        img_in = PIL.Image.new("RGB", (4, 4), color=(128, 128, 128))

        with patch("requests.post", return_value=_make_mock_response()) as mock_post:
            svc("describe", img_in, None, _DummyMergeSchema)

        payload = mock_post.call_args.kwargs["json"]
        img_out = _decode_b64_image(payload["images"][0])
        assert img_out.width >= _MIN_IMAGE_PX
        assert img_out.height >= _MIN_IMAGE_PX
