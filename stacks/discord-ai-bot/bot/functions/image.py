import base64
import logging
from dataclasses import dataclass
from typing import Any

from bot.config import AppConfig
from bot.personality import PersonalityManager
from bot.router import AllModelsFailedError, InferenceRouter

logger = logging.getLogger(__name__)


@dataclass
class ImageExecutionResult:
    success: bool
    image_bytes: bytes | None = None
    refined_prompt: str = ""
    error_message: str = ""
    provider_id: str = ""
    model_name: str = ""


async def refine_image_prompt(
    raw_prompt: str,
    reference_images: list[tuple[bytes, str]],
    router: InferenceRouter,
    personality_manager: PersonalityManager,
) -> str:
    refiner_system = personality_manager.get_image_refiner_prompt()
    user_text = f"Raw image request: {raw_prompt}" if raw_prompt else "Describe and expand the attached reference image into a rich image generation prompt."

    has_ref_img = len(reference_images) > 0
    if has_ref_img:
        img_bytes, mime = reference_images[0]
        b64 = base64.b64encode(img_bytes).decode("ascii")
        content: Any = [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]
    else:
        content = user_text

    try:
        res = await router.route_chat(
            system_prompt=refiner_system,
            messages=[{"role": "user", "content": content}],
            require_vision=has_ref_img,
            image_count=1 if has_ref_img else 0,
        )
        refined = res.text.strip().strip('"')
        return refined if refined else raw_prompt
    except Exception as exc:
        logger.warning("Prompt refinement failed, falling back to raw user prompt: %s", exc)
        return raw_prompt


async def execute_image_generation(
    user_id: int,
    raw_prompt: str,
    reference_images: list[tuple[bytes, str]],
    config: AppConfig,
    router: InferenceRouter,
    personality_manager: PersonalityManager,
) -> ImageExecutionResult:
    clean_prompt = raw_prompt.strip()
    if not clean_prompt and not reference_images:
        return ImageExecutionResult(
            success=False,
            error_message="Please provide a prompt (or attach an image) for `!image`.",
        )

    allowed, retry_after = router.check_user_rate_limit(user_id, "image")
    if not allowed:
        return ImageExecutionResult(
            success=False,
            error_message=f"You've reached the image generation limit. Please try again in {int(retry_after) + 1} seconds.",
        )

    refined_prompt = await refine_image_prompt(
        raw_prompt=clean_prompt,
        reference_images=reference_images,
        router=router,
        personality_manager=personality_manager,
    )

    ref_tuple = reference_images[0] if reference_images else None
    try:
        gen_result = await router.route_image(
            prompt=refined_prompt,
            reference_image=ref_tuple,
        )
        return ImageExecutionResult(
            success=True,
            image_bytes=gen_result.image_bytes,
            refined_prompt=refined_prompt,
            provider_id=gen_result.provider_id,
            model_name=gen_result.model_name,
        )
    except AllModelsFailedError as exc:
        return ImageExecutionResult(
            success=False,
            refined_prompt=refined_prompt,
            error_message=exc.user_message,
        )


def format_refined_prompt_caption(refined_prompt: str, config: AppConfig) -> str:
    if not config.functions.image.show_refined_prompt or not refined_prompt:
        return ""
    if config.functions.image.prompt_display_style == "quote":
        quoted = "\n".join(f"> {line}" for line in refined_prompt.splitlines())
        return f"**Refined Prompt:**\n{quoted}"
    return f"**Refined Prompt:** ||{refined_prompt}||"
