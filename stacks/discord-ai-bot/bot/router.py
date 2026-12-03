import logging
from typing import Any

from bot.config import AppConfig, ChatModelConfig, ConfigManager, ProviderConfig
from bot.context_builder import strip_images_for_text_only_fallback
from bot.providers.openai_compat import (
    ChatCompletionResult,
    ImageGenerationResult,
    OpenAICompatClient,
    ProviderError,
)
from bot.ratelimit import CooldownTracker, SlidingWindowLimiter

logger = logging.getLogger(__name__)


class AllModelsFailedError(Exception):
    """Raised when all providers and models in the fallback chain fail."""

    def __init__(
        self,
        user_message: str,
        attempts: list[str],
        is_moderation: bool = False,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.attempts = attempts
        self.is_moderation = is_moderation
        self.retry_after_s = retry_after_s


def trim_messages_to_context_window(
    system_prompt: str,
    messages: list[dict[str, Any]],
    context_window_tokens: int,
    max_output_tokens: int,
) -> list[dict[str, Any]]:
    available_tokens = max(512, context_window_tokens - max_output_tokens - 256)
    max_chars = available_tokens * 4

    sys_chars = len(system_prompt)
    budget = max(1000, max_chars - sys_chars)

    def _msg_char_len(msg: dict[str, Any]) -> int:
        c = msg.get("content", "")
        if isinstance(c, str):
            return len(c)
        if isinstance(c, list):
            total = 0
            for part in c:
                if part.get("type") == "text":
                    total += len(part.get("text", ""))
                elif part.get("type") == "image_url":
                    total += 4000
            return total
        return 0

    kept: list[dict[str, Any]] = []
    used = 0
    for msg in reversed(messages):
        cost = _msg_char_len(msg)
        if used + cost > budget and kept:
            break
        kept.append(msg)
        used += cost

    kept.reverse()
    return [{"role": "system", "content": system_prompt}, *kept]


class InferenceRouter:
    """
    Manages provider HTTP clients, local sliding-window rate limiters,
    429 Retry-After cooldowns, circuit breakers, and vision-aware fallback routing.
    """

    def __init__(self, config_manager: ConfigManager) -> None:
        self.config_manager = config_manager
        self.model_limiter = SlidingWindowLimiter()
        self.user_limiter = SlidingWindowLimiter()
        self.cooldowns = CooldownTracker()
        self._clients: dict[tuple[str, str], OpenAICompatClient] = {}

    def _get_client(self, provider: ProviderConfig) -> OpenAICompatClient:
        key = (provider.id, provider.base_url)
        if key not in self._clients:
            self._clients[key] = OpenAICompatClient(provider)
        return self._clients[key]

    async def close(self) -> None:
        for client in self._clients.values():
            await client.close()
        self._clients.clear()

    def check_user_rate_limit(self, user_id: int, kind: str) -> tuple[bool, float]:
        cfg = self.config_manager.get()
        rl = cfg.user_rate_limits.chat if kind == "chat" else cfg.user_rate_limits.image
        return self.user_limiter.try_acquire(
            key=f"user:{kind}:{user_id}",
            enabled=rl.enabled,
            max_requests=rl.requests,
            per_seconds=rl.per_seconds,
        )

    async def route_chat(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        require_vision: bool = False,
        image_count: int = 0,
    ) -> ChatCompletionResult:
        cfg = self.config_manager.get()

        candidates: list[tuple[ProviderConfig, ChatModelConfig]] = []
        for prov in cfg.providers:
            for m in prov.chat_models:
                if require_vision and not m.vision:
                    continue
                candidates.append((prov, m))

        active_messages = messages
        if require_vision and not candidates:
            logger.warning("No vision-capable models configured; falling back to text-only with note.")
            active_messages = strip_images_for_text_only_fallback(messages, image_count)
            for prov in cfg.providers:
                for m in prov.chat_models:
                    candidates.append((prov, m))

        attempts: list[str] = []

        for prov, model in candidates:
            model_key = f"chat:{prov.id}/{model.name}"

            if not self.cooldowns.is_available(model_key):
                rem = self.cooldowns.get_remaining_cooldown(model_key)
                attempts.append(f"{model_key} skipped (on cooldown for {rem:.1f}s)")
                continue

            allowed, retry_in = self.model_limiter.try_acquire(
                key=model_key,
                enabled=model.rate_limit.enabled,
                max_requests=model.rate_limit.requests,
                per_seconds=model.rate_limit.per_seconds,
            )
            if not allowed:
                attempts.append(f"{model_key} skipped (local rate limit exhausted, retry in {retry_in:.1f}s)")
                continue

            client = self._get_client(prov)
            trimmed = trim_messages_to_context_window(
                system_prompt=system_prompt,
                messages=active_messages,
                context_window_tokens=model.context_window,
                max_output_tokens=model.max_tokens,
            )

            try:
                result = await client.chat_completion(model, trimmed)
                self.cooldowns.record_success(model_key)
                if result.ratelimit_remaining == 0 and result.ratelimit_reset_s:
                    self.cooldowns.set_retry_after(model_key, result.ratelimit_reset_s)
                logger.info("Chat request served by provider=%s model=%s", prov.id, model.name)
                return result
            except ProviderError as exc:
                if exc.status_code == 429 and exc.retry_after:
                    self.cooldowns.set_retry_after(model_key, exc.retry_after)
                else:
                    tripped = self.cooldowns.record_failure(
                        model_key,
                        threshold=cfg.circuit_breaker_failures,
                        cooldown_s=cfg.circuit_breaker_cooldown_s,
                    )
                    if tripped:
                        logger.warning("Circuit breaker tripped for %s (%ss)", model_key, cfg.circuit_breaker_cooldown_s)

                attempts.append(f"{model_key} failed ({exc})")
                logger.warning("Chat model %s failed: %s — trying next fallback", model_key, exc)

        logger.error("All chat models failed. Attempts: %s", "; ".join(attempts))
        raise AllModelsFailedError(
            "I'm having trouble reaching my language providers right now. Give me a moment and try again!",
            attempts=attempts,
        )

    async def route_image(
        self,
        prompt: str,
        reference_image: tuple[bytes, str] | None = None,
    ) -> ImageGenerationResult:
        cfg = self.config_manager.get()
        attempts: list[str] = []
        min_retry_wait: float | None = None

        for prov in cfg.providers:
            for model in prov.image_models:
                model_key = f"image:{prov.id}/{model.name}"

                if not self.cooldowns.is_available(model_key):
                    rem = self.cooldowns.get_remaining_cooldown(model_key)
                    min_retry_wait = rem if min_retry_wait is None else min(min_retry_wait, rem)
                    attempts.append(f"{model_key} skipped (cooldown {rem:.1f}s)")
                    continue

                allowed, retry_in = self.model_limiter.try_acquire(
                    key=model_key,
                    enabled=model.rate_limit.enabled,
                    max_requests=model.rate_limit.requests,
                    per_seconds=model.rate_limit.per_seconds,
                )
                if not allowed:
                    min_retry_wait = retry_in if min_retry_wait is None else min(min_retry_wait, retry_in)
                    attempts.append(f"{model_key} skipped (local rate limit, retry in {retry_in:.1f}s)")
                    continue

                client = self._get_client(prov)
                try:
                    result = await client.generate_image(
                        model=model,
                        prompt=prompt,
                        reference_image=reference_image if cfg.functions.image.enable_edits else None,
                    )
                    self.cooldowns.record_success(model_key)
                    logger.info("Image request served by provider=%s model=%s", prov.id, model.name)
                    return result
                except ProviderError as exc:
                    if exc.is_moderation and not cfg.functions.image.fallback_on_moderation:
                        logger.info("Image request refused by safety filter on %s", model_key)
                        raise AllModelsFailedError(
                            "I couldn't generate that image because the prompt triggered the provider's content safety filter.",
                            attempts=[f"{model_key} moderation refusal"],
                            is_moderation=True,
                        ) from exc

                    if exc.status_code == 429 and exc.retry_after:
                        self.cooldowns.set_retry_after(model_key, exc.retry_after)
                        min_retry_wait = (
                            exc.retry_after if min_retry_wait is None else min(min_retry_wait, exc.retry_after)
                        )
                    else:
                        self.cooldowns.record_failure(
                            model_key,
                            threshold=cfg.circuit_breaker_failures,
                            cooldown_s=cfg.circuit_breaker_cooldown_s,
                        )

                    attempts.append(f"{model_key} failed ({exc})")
                    logger.warning("Image model %s failed: %s — trying next fallback", model_key, exc)

        logger.error("All image models failed. Attempts: %s", "; ".join(attempts))
        if min_retry_wait is not None:
            msg = f"All image models are currently busy or rate-limited. Please try again in about {int(min_retry_wait) + 1} seconds."
        else:
            msg = "I couldn't generate the image right now because all image providers are unavailable."
        raise AllModelsFailedError(msg, attempts=attempts, retry_after_s=min_retry_wait)
