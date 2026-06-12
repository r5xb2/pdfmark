import json
import os
import copy

DEFAULT_SETTINGS = {
    "general": {
        "output_format": "markdown",
        "output_dir": "./converted",
        "page_range": "",
        "force_ocr": False,
        "strip_existing_ocr": False,
        "disable_image_extraction": False,
        "disable_multiprocessing": True,
        "paginate_output": False,
        "html_tables_in_markdown": False,
        "debug": False
    },
    "performance": {
        "torch_device": "cuda",
        # RTX 3070 8GB 優化預設值 (原: layout=2, detection=2, recognition=2, table=1)
        "layout_batch_size": 4,
        "detection_batch_size": 4,
        "recognition_batch_size": 8,
        "table_recognition_batch_size": 2,
        "highres_image_dpi": 150,          # 192 過高，150 在效率與品質間取平衡
        "lowres_image_dpi": 96,
        "pdftext_workers": 4,
    },
    "llm": {
        "enabled": False,
        "provider": "google_gemini",
        "max_concurrency": 5,              # 並行 LLM API 呼叫數，預設 5 加速 5x
        "google_gemini": {
            "api_key": "",
            "model_name": "gemini-2.0-flash",
            "timeout": 60,
            "max_retries": 2,
            "max_output_tokens": None,
            "thinking_budget": None
        },
        "openai": {
            "api_key": "",
            "model": "gpt-4o-mini",
            "base_url": "https://api.openai.com/v1",
            "timeout": 30
        },
        "claude": {
            "api_key": "",
            "model_name": "claude-3-7-sonnet-20250219",
            "max_tokens": 8192,
            "timeout": 30
        },
        "ollama": {
            "base_url": "http://localhost:11434",
            "model": "qwen2.5vl:latest",
            "timeout": 120,
            "num_gpu": -1,
            "num_ctx": 4096,
            "max_image_px": 1280,
            "retry_wait_time": 5
        },
        "processors": {
            "llm_image_description": False,
            "llm_table_merge": False,
            "llm_page_correction": False,
            # 文件類型 preset："general" | "datasheet" | "academic" | "custom"
            # general/datasheet/academic 使用 PROMPT_PRESETS 硬編碼文字，
            # custom 則使用下方 page_correction_prompt 欄位的值。
            "prompt_preset": "general",
            # 傳遞給 LLMPageCorrectionProcessor 的自訂指令（preset=custom 時生效）。
            # 非空時會透過 config_json 以 block_correction_prompt 傳入 marker，
            # 同時真正啟用逐頁校正處理。留空則 marker 預設行為（不校正）。
            "page_correction_prompt": (
                "Your goal is to reformat the blocks to be as correct as possible, "
                "without changing the underlying meaning of the text within the blocks. "
                "Mostly focus on reformatting the content. "
                "Ignore minor formatting issues like extra <i> tags.\n"
                "IMPORTANT: If the page is primarily images, diagrams, photographs, or "
                "illustrations with minimal readable text, output \"no_corrections\" "
                "immediately. Do NOT generate placeholder headings (# Title, ## Subtitle), "
                "bullet lists (- Item 1, - Item 2, - Item A), bold placeholders "
                "(**Bold Text**, *Italic Text*), or any template content "
                "that is not clearly visible in the page image. "
                "Only reproduce text that is actually present in the image."
            ),
            "table_max_rows_per_batch": 15,
            "table_max_rows": 120
        }
    },
    "server": {
        "host": "0.0.0.0",
        "port": 5000,
        "max_upload_size_mb": 200,
        "allowed_extensions": [
            "pdf", "png", "jpg", "jpeg", "gif", "bmp",
            "tiff", "webp", "pptx", "docx", "xlsx",
            "html", "epub"
        ]
    },
    "conversion": {
        # 整體轉換最長時間（秒）。超過此時間強制中止任務。
        # 300 頁 PDF + 全部 LLM processors 約需 25-40 分鐘，1800s 留有充裕。
        "max_seconds": 1800,
        # subprocess 停止輸出 stderr 的允許時間（秒）。
        # gemma4:e4b 處理複雜表格最長約 3 分鐘（180s），1000s 留有充裕餘裕。
        "idle_output_seconds": 1000,
        # 是否將完整 stderr 儲存為 logs/<task_id>.conv.log 供事後診斷。
        "save_conv_log": True,
    },
    "mineru": {
        # 是否啟用 MinerU 引擎（關閉後前端引擎選擇器只顯示 Marker）
        "enabled": True,
        # 預設引擎："marker" 或 "mineru"
        "default_engine": "marker",
        # MinerU 預設後端：pipeline（快速）或 hybrid-auto-engine（高精度 VLM）
        "default_backend": "pipeline",
        # MinerU virtualenv 路徑（相對於 project root 或絕對路徑）
        "venv_path": ".venv-mineru",
        # 是否啟用公式辨識（-f flag）
        "formula_enable": True,
        # 是否啟用表格辨識（-t flag）
        "table_enable": True,
        # 輸出目錄（與 Marker 共用 converted/）
        "output_dir": "./converted",
        # 整體最長轉換時間（秒），hybrid 模式含 VLM init 約需 120s
        "max_seconds": 1000,
        # subprocess 靜默逾時（秒），hybrid 首次 init 約 60s，120s 提供 2× 緩衝
        "watchdog_timeout": 120,
    },
}

# 硬編碼 Prompt 預設文字（對應 llm.processors.prompt_preset）
# 注意：所有預設文字均不能指定 JSON 格式（marker schema 已固定）。
PROMPT_PRESETS = {
    "general": (
        "Your goal is to reformat the blocks to be as correct as possible, "
        "without changing the underlying meaning of the text within the blocks. "
        "Mostly focus on reformatting the content. "
        "Ignore minor formatting issues like extra <i> tags.\n"
        "IMPORTANT: If the page is primarily images, diagrams, photographs, or "
        "illustrations with minimal readable text, output \"no_corrections\" "
        "immediately. Do NOT generate placeholder headings (# Title, ## Subtitle), "
        "bullet lists (- Item 1, - Item 2, - Item A), bold placeholders "
        "(**Bold Text**, *Italic Text*), or any template content "
        "that is not clearly visible in the page image. "
        "Only reproduce text that is actually present in the image."
    ),
    "datasheet": (
        "Reformat and correct the extracted blocks from this hardware datasheet page.\n"
        "Focus on:\n"
        "- Preserve all register names, hex values, bit fields exactly as shown "
        "(e.g. 0x1A, STATUS_REG, bit[7:0]).\n"
        "- Keep all numeric specifications (voltages, currents, frequencies, timing) unchanged.\n"
        "- Correct table cell alignment errors but do not change cell content.\n"
        "- If the page is primarily a diagram or photograph with minimal text, "
        "set correction_type to \"no_corrections\".\n"
        "Do NOT add, invent, or summarize any content. Only correct formatting errors."
    ),
    "academic": (
        "Reformat and correct the extracted blocks from this academic paper or technical standard.\n"
        "Focus on:\n"
        "- Correct equation formatting if LaTeX is malformed.\n"
        "- Fix section header levels (h1/h2/h3) based on document structure.\n"
        "- Preserve all citations, reference numbers, and footnotes exactly as written.\n"
        "- Do not alter technical terminology or abbreviations.\n"
        "- If the page is primarily figures or diagrams, set correction_type to \"no_corrections\".\n"
        "Do NOT paraphrase, summarize, or add content not present in the original."
    ),
}

LLM_SERVICE_MAP = {
    "google_gemini": "marker.services.gemini.GoogleGeminiService",
    "openai": "marker.services.openai.OpenAIService",
    "claude": "marker.services.claude.ClaudeService",
    "ollama": "ollama_service.PdfmarkOllamaService",
}

LLM_PARAM_PREFIX_MAP = {
    "google_gemini": "GoogleGeminiService",
    "openai": "OpenAIService",
    "claude": "ClaudeService",
    "ollama": None,  # bare options: --ollama_base_url, --ollama_model
}

LLM_KEY_TO_PARAM = {
    "google_gemini": {
        "api_key": "gemini_api_key",
        "model_name": "gemini_model_name",
        "timeout": "timeout",
        "max_retries": "max_retries",
        "max_output_tokens": "max_output_tokens",
        "thinking_budget": "thinking_budget",
    },
    "openai": {
        "api_key": "openai_api_key",
        "model": "openai_model",
        "base_url": "openai_base_url",
        "timeout": "timeout",
    },
    "claude": {
        "api_key": "claude_api_key",
        "model_name": "claude_model_name",
        "max_tokens": "max_claude_tokens",
        "timeout": "timeout",
    },
    "ollama": {
        # Use bare CLI options so assign_config applies them to PdfmarkOllamaService
        # --ollama_base_url / --ollama_model are recognised by marker natively
        # num_gpu and timeout are passed via environment variables only
        "base_url": "ollama_base_url",
        "model": "ollama_model",
    },
}


def _deep_merge(base, override):
    result = copy.deepcopy(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class ConfigManager:
    def __init__(self, settings_path: str):
        self.settings_path = settings_path
        self._config = None
        # Snapshot taken at first load(); reset_to_defaults() restores to this.
        self._initial_config: dict | None = None

    def load(self) -> dict:
        if os.path.exists(self.settings_path):
            with open(self.settings_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self._config = _deep_merge(DEFAULT_SETTINGS, saved)
        else:
            self._config = copy.deepcopy(DEFAULT_SETTINGS)
        # Capture initial state only on first call (server startup)
        if self._initial_config is None:
            self._initial_config = copy.deepcopy(self._config)
        return self._config

    def save(self, config: dict) -> None:
        current = self.load()
        merged = _deep_merge(current, config)
        self._config = merged
        os.makedirs(os.path.dirname(self.settings_path) or ".", exist_ok=True)
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(self._config, f, indent=2, ensure_ascii=False)

    def reset_to_defaults(self) -> dict:
        """Overwrite settings.json with the startup snapshot and return the new config.

        The snapshot is taken at first load() (server startup), so this restores
        whatever was in settings.json when the server started — not the hardcoded
        DEFAULT_SETTINGS. Falls back to DEFAULT_SETTINGS if load() was never called.
        """
        base = self._initial_config if self._initial_config is not None else DEFAULT_SETTINGS
        self._config = copy.deepcopy(base)
        os.makedirs(os.path.dirname(self.settings_path) or ".", exist_ok=True)
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(self._config, f, indent=2, ensure_ascii=False)
        return copy.deepcopy(self._config)

    def get_config(self) -> dict:
        if self._config is None:
            self.load()
        return self._config

    def get_marker_args(self) -> dict:
        cfg = self.get_config()
        gen = cfg["general"]
        perf = cfg["performance"]
        args = {}

        if gen.get("output_format"):
            args["output_format"] = gen["output_format"]
        if gen.get("output_dir"):
            args["output_dir"] = gen["output_dir"]
        if gen.get("page_range"):
            args["page_range"] = gen["page_range"]
        if gen.get("force_ocr"):
            args["force_ocr"] = True
        if gen.get("strip_existing_ocr"):
            args["strip_existing_ocr"] = True
        if gen.get("disable_image_extraction"):
            args["disable_image_extraction"] = True
        if gen.get("disable_multiprocessing"):
            args["disable_multiprocessing"] = True
        if gen.get("paginate_output"):
            args["paginate_output"] = True
        if gen.get("html_tables_in_markdown"):
            args["html_tables_in_markdown"] = True
        if gen.get("debug"):
            args["debug"] = True

        if perf.get("layout_batch_size"):
            args["layout_batch_size"] = perf["layout_batch_size"]
        if perf.get("detection_batch_size"):
            args["detection_batch_size"] = perf["detection_batch_size"]
        if perf.get("recognition_batch_size"):
            args["recognition_batch_size"] = perf["recognition_batch_size"]
        if perf.get("table_recognition_batch_size"):
            args["table_rec_batch_size"] = perf["table_recognition_batch_size"]
        if perf.get("highres_image_dpi"):
            args["highres_image_dpi"] = perf["highres_image_dpi"]
        if perf.get("lowres_image_dpi"):
            args["lowres_image_dpi"] = perf["lowres_image_dpi"]
        if perf.get("pdftext_workers"):
            args["pdftext_workers"] = perf["pdftext_workers"]

        return args

    def get_llm_service_path(self) -> str | None:
        cfg = self.get_config()
        llm = cfg.get("llm", {})
        if not llm.get("enabled"):
            return None
        provider = llm.get("provider", "google_gemini")
        return LLM_SERVICE_MAP.get(provider)

    def get_llm_cli_args(self) -> dict:
        cfg = self.get_config()
        llm = cfg.get("llm", {})
        if not llm.get("enabled"):
            return {}

        provider = llm.get("provider", "google_gemini")
        prefix = LLM_PARAM_PREFIX_MAP.get(provider)
        key_map = LLM_KEY_TO_PARAM.get(provider, {})
        provider_cfg = llm.get(provider, {})

        args = {"use_llm": True}
        service_path = self.get_llm_service_path()
        if service_path:
            args["llm_service"] = service_path

        for cfg_key, param_name in key_map.items():
            value = provider_cfg.get(cfg_key)
            if value is not None and value != "":
                if prefix:
                    args[f"{prefix}_{param_name}"] = value
                else:
                    # Bare option (e.g. Ollama): --ollama_base_url, --ollama_model
                    args[param_name] = value

        # 並行 LLM 呼叫數 (--max_concurrency) — 大幅提升 LLM 模式速度
        # Ollama 本機推理強制設為 1，避免 GPU 記憶體衝突
        max_concurrency = llm.get("max_concurrency")
        if provider == "ollama":
            args["max_concurrency"] = 1
        elif max_concurrency:
            args["max_concurrency"] = max_concurrency

        # Ollama: retry_wait_time（給 runner 崩潰後重啟更多時間，預設 5s）
        if provider == "ollama":
            retry_wait = provider_cfg.get("retry_wait_time", 5)
            if retry_wait:
                args["retry_wait_time"] = retry_wait

        # 進階 LLM Processor 開關
        processors = llm.get("processors", {})
        if processors.get("llm_image_description"):
            args["LLMImageDescriptionProcessor_use_llm"] = True
            args["LLMImageDescriptionProcessor_extract_images"] = False
        
        if processors.get("llm_table_merge"):
            args["LLMTableMergeProcessor_use_llm"] = True
        if processors.get("llm_page_correction"):
            args["LLMPageCorrectionProcessor_use_llm"] = True
            preset = processors.get("prompt_preset", "general")
            if preset == "custom":
                prompt = processors.get("page_correction_prompt", "")
                if prompt and prompt.strip():
                    args["LLMPageCorrectionProcessor_block_correction_prompt"] = prompt.strip()
            elif preset in PROMPT_PRESETS:
                args["LLMPageCorrectionProcessor_block_correction_prompt"] = PROMPT_PRESETS[preset]
        rows_per_batch = processors.get("table_max_rows_per_batch")
        if rows_per_batch:
            args["LLMTableProcessor_max_rows_per_batch"] = rows_per_batch
        max_rows = processors.get("table_max_rows")
        if max_rows:
            args["LLMTableProcessor_max_table_rows"] = max_rows

        return args

    def validate_api_key(self, provider: str) -> bool:
        cfg = self.get_config()
        llm = cfg.get("llm", {})
        provider_cfg = llm.get(provider, {})
        key = provider_cfg.get("api_key", "")
        return bool(key and key.strip())

    def get_masked_config(self) -> dict:
        cfg = copy.deepcopy(self.get_config())
        for provider in ("google_gemini", "openai", "claude"):
            llm_provider = cfg.get("llm", {}).get(provider, {})
            if "api_key" in llm_provider and llm_provider["api_key"]:
                key = llm_provider["api_key"]
                if len(key) > 8:
                    llm_provider["api_key"] = key[:4] + "***" + key[-4:]
                else:
                    llm_provider["api_key"] = "***"
        return cfg

    def get_mineru_config(self) -> dict:
        """回傳 mineru 設定區塊（含預設值）。"""
        return self.get_config().get("mineru", {})

    def get_mineru_venv_bin(self) -> str:
        """回傳 mineru CLI 執行檔的絕對路徑。"""
        mineru_cfg = self.get_mineru_config()
        venv_path = mineru_cfg.get("venv_path", ".venv-mineru")
        if not os.path.isabs(venv_path):
            base_dir = os.path.dirname(os.path.abspath(self.settings_path))
            venv_path = os.path.join(base_dir, venv_path)
        return os.path.join(venv_path, "bin", "mineru")

    @classmethod
    def from_config_dict(cls, config: dict) -> 'ConfigManager':
        """建立以記憶體 dict 為後端的 ConfigManager，不讀寫 settings.json。

        供 Worker Thread 以「凍結設定」執行轉換，避免與主執行緒的 /api/config
        寫入操作產生競爭。回傳的實例僅支援 get_* 系列查詢，不可呼叫 save()。
        """
        obj = cls.__new__(cls)
        obj.settings_path = ""
        obj._config = config
        obj._initial_config = None  # read-only snapshot; reset not applicable
        return obj
