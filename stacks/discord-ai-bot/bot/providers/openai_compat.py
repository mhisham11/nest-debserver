import base64
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from bot.config import ChatModelConfig, ImageModelConfig, ProviderConfig

logger = logging.getLogger(__name__)


class ProviderError(Exception):
    """Base exception for provider errors."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retry_after: float | None = None,
        is_moderation: bool = False,
        is_context_length: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.is_moderation = is_moderation
        self.is_context_length = is_context_length


@dataclass
class ChatCompletionResult:
    text: str
    provider_id: str
    model_name: str
    ratelimit_remaining: int | None = None
    ratelimit_reset_s: float | None = None


@dataclass
class ImageGenerationResult:
    image_bytes: bytes
    provider_id: str
    model_name: str


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    ra = headers.get("retry-after")
    if ra:
        try:
            return float(ra)
        except ValueError:
            pass
    reset_req = headers.get("x-ratelimit-reset-requests") or headers.get("x-ratelimit-reset")
    if reset_req:
        try:
            val = float(reset_req.rstrip("s"))
            if val < 86400:
                return val
        except ValueError:
            pass
    return None


def _is_moderation_error(status_code: int, body_text: str) -> bool:
    if status_code not in (400, 403, 422):
        return False
    lower = body_text.lower()
    markers = (
        "content_policy_violation",
        "safety system",
        "moderation",
        "violates our usage policies",
        "safety_violations",
        "nsfw",
    )
    return any(m in lower for m in markers)


def _is_context_length_error(status_code: int, body_text: str) -> bool:
    if status_code not in (400, 413, 422):
        return False
    lower = body_text.lower()
    markers = ("context_length_exceeded", "maximum context length", "too many tokens", "prompt is too long")
    return any(m in lower for m in markers)


class OpenAICompatClient:
    """
    Async HTTP client wrapper for a single OpenAI-compatible provider.
    Reuses a persistent httpx.AsyncClient for connection pooling (NFR-1).
    """

    def __init__(self, provider: ProviderConfig) -> None:
        self.provider = provider
        self._client = httpx.AsyncClient(
            base_url=provider.base_url.rstrip("/"),
            timeout=httpx.Timeout(provider.timeout_s),
            limits=httpx.Limits(max_keepalive_connections=10, max_connections=25),
        )

    async def close(self) -> None:
        await self._client.aclose()

    def _build_headers(self) -> dict[str, str]:
        api_key = self.provider.get_api_key()
        if not api_key:
            raise ProviderError(
                f"Missing API key environment variable '{self.provider.api_key_env}' for provider '{self.provider.id}'",
                status_code=401,
            )
        return {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    async def chat_completion(
        self,
        model: ChatModelConfig,
        messages: list[dict[str, Any]],
    ) -> ChatCompletionResult:
        headers = self._build_headers()
        payload: dict[str, Any] = {
            "model": model.name,
            "messages": messages,
            "temperature": model.temperature,
            "max_tokens": model.max_tokens,
        }
        if model.top_p is not None:
            payload["top_p"] = model.top_p
        if model.extra_body:
            payload.update(model.extra_body)

        timeout = model.timeout_s or self.provider.timeout_s

        try:
            resp = await self._client.post(
                "/chat/completions",
                headers=headers,
                json=payload,
                timeout=timeout,
            )
        except httpx.TimeoutException as exc:
            raise ProviderError(f"Timeout after {timeout}s", status_code=504) from exc
        except httpx.RequestError as exc:
            raise ProviderError(f"Network error: {type(exc).__name__}", status_code=503) from exc

        retry_after = _parse_retry_after(resp.headers)
        if resp.status_code != 200:
            body_preview = resp.text[:400]
            raise ProviderError(
                f"HTTP {resp.status_code}: {body_preview}",
                status_code=resp.status_code,
                retry_after=retry_after,
                is_moderation=_is_moderation_error(resp.status_code, body_preview),
                is_context_length=_is_context_length_error(resp.status_code, body_preview),
            )

        try:
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                raise ProviderError("Empty choices in response", status_code=502)
            content = (choices[0].get("message") or {}).get("content")
            if not content or not str(content).strip():
                raise ProviderError("Empty message content in response", status_code=502)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"Malformed JSON response: {exc}", status_code=502) from exc

        rem_header = resp.headers.get("x-ratelimit-remaining-requests")
        rem_val = int(rem_header) if (rem_header and rem_header.isdigit()) else None

        return ChatCompletionResult(
            text=str(content).strip(),
            provider_id=self.provider.id,
            model_name=model.name,
            ratelimit_remaining=rem_val,
            ratelimit_reset_s=retry_after,
        )

    async def generate_image(
        self,
        model: ImageModelConfig,
        prompt: str,
        reference_image: tuple[bytes, str] | None = None,
    ) -> ImageGenerationResult:
        api_key = self.provider.get_api_key()
        if not api_key:
            raise ProviderError(
                f"Missing API key env '{self.provider.api_key_env}'",
                status_code=401,
            )

        timeout = model.timeout_s or self.provider.timeout_s

        try:
            if reference_image and model.supports_edits:
                img_bytes, mime = reference_image
                files = {
                    "image": ("image.png", img_bytes, mime),
                }
                form_data: dict[str, Any] = {
                    "model": model.name,
                    "prompt": prompt,
                    "n": str(model.n),
                    "size": model.size,
                    "response_format": model.response_format,
                }
                resp = await self._client.post(
                    "/images/edits",
                    headers={"Authorization": f"Bearer {api_key}"},
                    data=form_data,
                    files=files,
                    timeout=timeout,
                )
            else:
                headers = self._build_headers()
                payload: dict[str, Any] = {
                    "model": model.name,
                    "prompt": prompt,
                    "n": model.n,
                    "size": model.size,
                    "response_format": model.response_format,
                }
                if model.extra_body:
                    payload.update(model.extra_body)
                resp = await self._client.post(
                    "/images/generations",
                    headers=headers,
                    json=payload,
                    timeout=timeout,
                )
        except httpx.TimeoutException as exc:
            raise ProviderError(f"Image timeout after {timeout}s", status_code=504) from exc
        except httpx.RequestError as exc:
            raise ProviderError(f"Image network error: {type(exc).__name__}", status_code=503) from exc

        retry_after = _parse_retry_after(resp.headers)
        if resp.status_code != 200:
            body_preview = resp.text[:400]
            raise ProviderError(
                f"HTTP {resp.status_code}: {body_preview}",
                status_code=resp.status_code,
                retry_after=retry_after,
                is_moderation=_is_moderation_error(resp.status_code, body_preview),
            )

        try:
            data = resp.json()
            items = data.get("data") or []
            if not items:
                raise ProviderError("No image data returned", status_code=502)
            first = items[0]
            if "b64_json" in first and first["b64_json"]:
                raw_bytes = base64.b64decode(first["b64_json"])
                return ImageGenerationResult(
                    image_bytes=raw_bytes,
                    provider_id=self.provider.id,
                    model_name=model.name,
                )
            if "url" in first and first["url"]:
                img_url = first["url"]
                dl_resp = await self._client.get(img_url, timeout=timeout, follow_redirects=True)
                if dl_resp.status_code != 200 or not dl_resp.content:
                    raise ProviderError(f"Failed downloading image URL: HTTP {dl_resp.status_code}", status_code=502)
                return ImageGenerationResult(
                    image_bytes=dl_resp.content,
                    provider_id=self.provider.id,
                    model_name=model.name,
                )
            raise ProviderError("Response contained neither b64_json nor url", status_code=502)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"Malformed image generation response: {exc}", status_code=502) from exc
