"""Custom OllamaService for marker-pdf with $ref resolution and extended options.

Fixes:
  1. Pydantic JSON schema $ref not resolved — Ollama rejects unresolved $ref
  2. No timeout on requests.post — can hang indefinitely
  3. No GPU layer control — cannot avoid VRAM contention with surya models
  4. Multi-image requests (e.g. LLMTableMergeProcessor) exceed num_ctx budget —
     automatically use a smaller image cap and larger KV-cache context window
"""
import json
import os
from typing import Annotated, List

import PIL
import requests
from pydantic import BaseModel

from marker.schema.blocks import Block
from marker.services import BaseService

import logging

logger = logging.getLogger("marker")

# Maximum pixel dimension sent to Ollama. Larger images are downscaled while
# preserving aspect ratio.  This prevents the qwen2.5vl RoPE assertion failures
# caused by oversized table/image tiles generating too many visual tokens.
_MAX_IMAGE_PX = int(os.environ.get("OLLAMA_MAX_IMAGE_PX", "1280"))

# Minimum pixel dimension. Images smaller than this are upscaled before sending
# to prevent 500 errors from qwen2.5vl on degenerate-size images (e.g. 1x1 px).
_MIN_IMAGE_PX = int(os.environ.get("OLLAMA_MIN_IMAGE_PX", "16"))

# For multi-image requests (e.g. LLMTableMergeProcessor sends 2 images at once),
# use a conservative cap to reduce VRAM and inference time.
# 640px keeps visual token count manageable; 8192 ctx matches single-image budget.
_MAX_IMAGE_PX_MULTI = int(os.environ.get("OLLAMA_MAX_IMAGE_PX_MULTI", "640"))
# Smaller KV-cache (was 32768) cuts VRAM usage and per-call latency significantly.
_NUM_CTX_MULTI = int(os.environ.get("OLLAMA_NUM_CTX_MULTI", "8192"))


def _cap_image(img: PIL.Image.Image, max_px: int = _MAX_IMAGE_PX) -> PIL.Image.Image:
    """Scale *img* so its longest side is within [_MIN_IMAGE_PX, max_px]."""
    w, h = img.size
    # Upscale images that are too small (prevent 500 errors on degenerate sizes)
    if w < _MIN_IMAGE_PX or h < _MIN_IMAGE_PX:
        scale = _MIN_IMAGE_PX / min(w, h)
        w, h = max(_MIN_IMAGE_PX, int(w * scale)), max(_MIN_IMAGE_PX, int(h * scale))
        img = img.resize((w, h), PIL.Image.LANCZOS)
    # Downscale images that are too large
    if w > max_px or h > max_px:
        scale = max_px / max(w, h)
        w, h = max(1, int(w * scale)), max(1, int(h * scale))
        img = img.resize((w, h), PIL.Image.LANCZOS)
    return img


def _resolve_refs(node, defs):
    """Recursively inline $ref references from $defs into the schema."""
    if isinstance(node, dict):
        if "$ref" in node:
            ref_name = node["$ref"].split("/")[-1]
            if ref_name in defs:
                return _resolve_refs(defs[ref_name], defs)
            return node
        return {k: _resolve_refs(v, defs) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolve_refs(item, defs) for item in node]
    return node


class PdfmarkOllamaService(BaseService):
    """Drop-in replacement for marker's OllamaService with schema fix and options."""

    ollama_base_url: Annotated[
        str, "The base url to use for ollama.  No trailing slash."
    ] = "http://localhost:11434"
    ollama_model: Annotated[str, "The model name to use for ollama."] = (
        "qwen2.5vl:latest"
    )
    # max_output_tokens is required by BaseService.verify_config_keys;
    # Ollama controls output length differently so we set a non-None sentinel.
    max_output_tokens: Annotated[
        int, "Unused by Ollama but required to pass BaseService validation."
    ] = 1

    def process_images(self, images):
        image_bytes = [self.img_to_base64(_cap_image(img)) for img in images]
        return image_bytes

    def __call__(
        self,
        prompt: str,
        image: PIL.Image.Image | List[PIL.Image.Image] | None,
        block: Block | None,
        response_schema: type[BaseModel],
        max_retries: int | None = None,
        timeout: int | None = None,
    ):
        url = f"{self.ollama_base_url}/api/generate"
        headers = {"Content-Type": "application/json"}

        # Build format schema with $ref resolved
        schema = response_schema.model_json_schema()
        defs = schema.get("$defs", {})
        format_schema = _resolve_refs(
            {
                "type": "object",
                "properties": schema["properties"],
                "required": schema["required"],
            },
            defs,
        )

        # Detect multi-image requests and pre-cap with tighter limit.
        # _cap_image inside process_images is idempotent: if the image is already
        # ≤ _MAX_IMAGE_PX_MULTI it won't be scaled up by the later 1280px cap.
        image_list = image if isinstance(image, list) else ([image] if image else [])
        multi_image = len(image_list) > 1
        if multi_image:
            image = [_cap_image(img, _MAX_IMAGE_PX_MULTI) for img in image_list]

        image_bytes = self.format_image_for_llm(image)

        # keep_alive=0 讓 Ollama 在推理完成後立即卸載模型，
        # 釋放 VRAM 給 marker surya 模型使用，避免 CUDA 裝置忙碌衝突。
        keep_alive = int(os.environ.get("OLLAMA_KEEP_ALIVE", "0"))
        payload = {
            "model": self.ollama_model,
            "prompt": prompt,
            "stream": False,
            "format": format_schema,
            "images": image_bytes,
            "keep_alive": keep_alive,
        }

        # GPU layer control via environment variable
        # num_ctx 限制 KV 快取大小 — 縮小可釋放 VRAM 讓更多模型層存入 GPU
        # 多圖請求（multi_image）使用 _NUM_CTX_MULTI（預設 8192）避免 GGML 溢出
        num_gpu = int(os.environ.get("OLLAMA_NUM_GPU", "-1"))
        num_ctx = _NUM_CTX_MULTI if multi_image else int(os.environ.get("OLLAMA_NUM_CTX", "4096"))
        options: dict = {"num_ctx": num_ctx}
        if num_gpu >= 0:
            options["num_gpu"] = num_gpu
        payload["options"] = options

        try:
            # Timeout priority: env var > param > class default > 120
            env_timeout = int(os.environ.get("OLLAMA_TIMEOUT", "0") or 0)
            req_timeout = env_timeout or timeout or self.timeout or 120
            response = requests.post(
                url, json=payload, headers=headers, timeout=req_timeout
            )
            response.raise_for_status()
            response_data = response.json()

            total_tokens = (
                response_data["prompt_eval_count"] + response_data["eval_count"]
            )

            if block:
                block.update_metadata(
                    llm_request_count=1, llm_tokens_used=total_tokens
                )

            data = response_data["response"]
            return json.loads(data)
        except Exception as e:
            if isinstance(e, KeyError) and "prompt_eval_count" in str(e):
                logger.error(
                    "Ollama inference failed — returning empty result. "
                    "model=%s url=%s error=%s | "
                    "[提示] KV cache 耗盡（上下文溢出），建議在設定中降低 num_ctx 或 max_image_px",
                    self.ollama_model, url, e,
                )
            else:
                logger.error(
                    "Ollama inference failed — returning empty result. "
                    "model=%s url=%s error=%s",
                    self.ollama_model, url, e,
                )

        return {}
