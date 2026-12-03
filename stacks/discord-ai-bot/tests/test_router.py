from pathlib import Path
from unittest.mock import AsyncMock, patch
import pytest
import yaml

from bot.config import ConfigManager
from bot.providers.openai_compat import ChatCompletionResult, ProviderError
from bot.router import InferenceRouter


def _write_test_config(tmp_path: Path) -> ConfigManager:
    cfg_data = {
        "bot_name": "TestBot",
        "timezone": "UTC",
        "providers": [
            {
                "id": "prov1",
                "base_url": "https://api.prov1.example/v1",
                "api_key_env": "PROV1_KEY",
                "chat_models": [
                    {
                        "name": "m1-no-vision",
                        "vision": False,
                        "rate_limit": {"enabled": True, "requests": 1, "per_seconds": 60},
                    },
                    {
                        "name": "m2-vision",
                        "vision": True,
                        "rate_limit": {"enabled": False, "requests": 10, "per_seconds": 60},
                    },
                ],
            },
            {
                "id": "prov2",
                "base_url": "https://api.prov2.example/v1",
                "api_key_env": "PROV2_KEY",
                "chat_models": [
                    {
                        "name": "m3-fallback",
                        "vision": True,
                        "rate_limit": {"enabled": False, "requests": 10, "per_seconds": 60},
                    }
                ],
            },
        ],
    }
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(cfg_data), encoding="utf-8")
    return ConfigManager(cfg_file)


@pytest.mark.asyncio
async def test_router_fallback_on_provider_error(tmp_path: Path) -> None:
    cm = _write_test_config(tmp_path)
    router = InferenceRouter(cm)

    async def mock_chat_completion(model, messages):
        if model.name == "m1-no-vision":
            raise ProviderError("HTTP 503 Service Unavailable", status_code=503)
        return ChatCompletionResult(text="Hello from fallback!", provider_id="prov1", model_name=model.name)

    with patch("bot.providers.openai_compat.OpenAICompatClient.chat_completion", new=AsyncMock(side_effect=mock_chat_completion)):
        res = await router.route_chat(
            system_prompt="Sys",
            messages=[{"role": "user", "content": "Hi"}],
            require_vision=False,
        )
        assert res.model_name == "m2-vision"
        assert res.text == "Hello from fallback!"

    await router.close()


@pytest.mark.asyncio
async def test_router_skips_non_vision_when_images_present(tmp_path: Path) -> None:
    cm = _write_test_config(tmp_path)
    router = InferenceRouter(cm)

    called_models: list[str] = []

    async def mock_chat_completion(model, messages):
        called_models.append(model.name)
        return ChatCompletionResult(text="I see the image!", provider_id="prov1", model_name=model.name)

    with patch("bot.providers.openai_compat.OpenAICompatClient.chat_completion", new=AsyncMock(side_effect=mock_chat_completion)):
        res = await router.route_chat(
            system_prompt="Sys",
            messages=[{"role": "user", "content": "What is in this image?"}],
            require_vision=True,
            image_count=1,
        )
        assert called_models == ["m2-vision"]
        assert res.model_name == "m2-vision"

    await router.close()


@pytest.mark.asyncio
async def test_router_skips_rate_limited_model_to_next_fallback(tmp_path: Path) -> None:
    cm = _write_test_config(tmp_path)
    router = InferenceRouter(cm)

    async def mock_chat_completion(model, messages):
        return ChatCompletionResult(text=f"From {model.name}", provider_id="prov1", model_name=model.name)

    with patch("bot.providers.openai_compat.OpenAICompatClient.chat_completion", new=AsyncMock(side_effect=mock_chat_completion)):
        res1 = await router.route_chat(system_prompt="Sys", messages=[{"role": "user", "content": "1"}])
        assert res1.model_name == "m1-no-vision"

        res2 = await router.route_chat(system_prompt="Sys", messages=[{"role": "user", "content": "2"}])
        assert res2.model_name == "m2-vision"

    await router.close()
