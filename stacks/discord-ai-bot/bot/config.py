import logging
import os
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__)


class RateLimitConfig(BaseModel):
    enabled: bool = False
    requests: int = Field(default=30, ge=1)
    per_seconds: float = Field(default=60.0, gt=0)


class ChatModelConfig(BaseModel):
    name: str
    vision: bool = False
    context_window: int = Field(default=32000, ge=1024)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int = Field(default=1024, ge=1)
    top_p: float | None = Field(default=None, ge=0.0, le=1.0)
    timeout_s: float | None = Field(default=None, gt=0)
    extra_body: dict[str, Any] = Field(default_factory=dict)
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)


class ImageModelConfig(BaseModel):
    name: str
    size: str = "1024x1024"
    n: int = Field(default=1, ge=1, le=4)
    response_format: Literal["b64_json", "url"] = "b64_json"
    supports_edits: bool = False
    timeout_s: float | None = Field(default=None, gt=0)
    extra_body: dict[str, Any] = Field(default_factory=dict)
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)


class ProviderConfig(BaseModel):
    id: str
    base_url: str
    api_key_env: str
    timeout_s: float = Field(default=30.0, gt=0)
    chat_models: list[ChatModelConfig] = Field(default_factory=list)
    image_models: list[ImageModelConfig] = Field(default_factory=list)

    def get_api_key(self) -> str:
        return os.environ.get(self.api_key_env, "").strip()


class ChimeInConfig(BaseModel):
    chance: float = Field(default=0.05, ge=0.0, le=1.0)
    cooldown_seconds: float = Field(default=120.0, ge=0.0)
    min_messages_since_bot: int = Field(default=5, ge=0)
    min_message_length: int = Field(default=15, ge=1)


class SearchFuncConfig(BaseModel):
    enabled: bool = True
    results: int = Field(default=5, ge=1, le=15)
    fetch_pages: int = Field(default=2, ge=0, le=5)
    fetch_timeout_s: float = Field(default=6.0, gt=0)
    max_page_chars: int = Field(default=4000, ge=500)


class SaveFuncConfig(BaseModel):
    enabled: bool = True
    max_length: int = Field(default=500, ge=10, le=4000)
    llm_confirmation: bool = False


class ImageFuncConfig(BaseModel):
    enabled: bool = True
    show_refined_prompt: bool = True
    prompt_display_style: Literal["spoiler", "quote"] = "spoiler"
    fallback_on_moderation: bool = False
    enable_edits: bool = True


class ToggleFuncConfig(BaseModel):
    enabled: bool = True


class FunctionsConfig(BaseModel):
    search: SearchFuncConfig = Field(default_factory=SearchFuncConfig)
    save: SaveFuncConfig = Field(default_factory=SaveFuncConfig)
    image: ImageFuncConfig = Field(default_factory=ImageFuncConfig)
    memory: ToggleFuncConfig = Field(default_factory=ToggleFuncConfig)
    forget: ToggleFuncConfig = Field(default_factory=ToggleFuncConfig)
    help: ToggleFuncConfig = Field(default_factory=ToggleFuncConfig)


class UserRateLimitsConfig(BaseModel):
    chat: RateLimitConfig = Field(
        default_factory=lambda: RateLimitConfig(enabled=False, requests=20, per_seconds=60)
    )
    image: RateLimitConfig = Field(
        default_factory=lambda: RateLimitConfig(enabled=True, requests=5, per_seconds=3600)
    )


class AppConfig(BaseModel):
    bot_name: str = "Bot"
    timezone: str = "Asia/Dubai"
    reply_to_bot_counts_as_mention: bool = True
    reply_to_trigger_message: bool = True
    dm_enabled: bool = True
    context_messages: int = Field(default=50, ge=1, le=200)
    max_images_per_message: int = Field(default=4, ge=0, le=10)
    max_image_size_mb: float = Field(default=8.0, gt=0)
    max_text_attachment_kb: int = Field(default=64, ge=1)
    max_text_attachment_chars: int = Field(default=8000, ge=200)
    memory_max_chars: int = Field(default=6000, ge=500)
    admin_whitelist_user_ids: list[int] = Field(default_factory=list)
    circuit_breaker_failures: int = Field(default=3, ge=1)
    circuit_breaker_cooldown_s: float = Field(default=120.0, gt=0)
    searxng_url: str = "http://searxng:8080"

    chime_in: ChimeInConfig = Field(default_factory=ChimeInConfig)
    functions: FunctionsConfig = Field(default_factory=FunctionsConfig)
    user_rate_limits: UserRateLimitsConfig = Field(default_factory=UserRateLimitsConfig)
    providers: list[ProviderConfig] = Field(default_factory=list)

    @field_validator("timezone")
    @classmethod
    def validate_tz(cls, v: str) -> str:
        alias_map = {
            "Dubai Time": "Asia/Dubai",
            "GST": "Asia/Dubai",
        }
        resolved = alias_map.get(v, v)
        try:
            ZoneInfo(resolved)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Invalid IANA timezone: {v}") from exc
        return resolved


class ConfigManager:
    """Loads, validates, and hot-reloads config.yaml via mtime checks."""

    def __init__(self, config_path: str | Path = "config.yaml") -> None:
        self.path = Path(config_path)
        self._mtime: float = 0.0
        self._config: AppConfig = self._load_initial()

    def _load_initial(self) -> AppConfig:
        if not self.path.exists():
            raise FileNotFoundError(f"Configuration file not found: {self.path}")
        raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        cfg = AppConfig.model_validate(raw)
        self._mtime = self.path.stat().st_mtime
        logger.info("Configuration loaded successfully from %s", self.path)
        return cfg

    def get(self) -> AppConfig:
        try:
            if self.path.exists():
                current_mtime = self.path.stat().st_mtime
                if current_mtime > self._mtime:
                    raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
                    new_cfg = AppConfig.model_validate(raw)
                    self._config = new_cfg
                    self._mtime = current_mtime
                    logger.info("Hot-reloaded configuration from %s", self.path)
        except Exception as exc:
            logger.error("Failed to hot-reload config.yaml (keeping previous valid config): %s", exc)
        return self._config
