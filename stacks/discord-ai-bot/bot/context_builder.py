import base64
import io
import logging
import re
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

import discord
import httpx
from PIL import Image

from bot.config import AppConfig
from bot.utils.security import validate_url_safe

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
TEXT_EXTENSIONS = (
    ".txt", ".md", ".json", ".py", ".log", ".yaml", ".yml",
    ".csv", ".js", ".ts", ".html", ".css", ".sh", ".toml", ".xml", ".sql", ".rs", ".go", ".c", ".cpp"
)
IMAGE_URL_RE = re.compile(
    r"https?://[^\s<>\"']+\.(?:png|jpg|jpeg|webp|gif)(?:\?[^\s<>\"']*)?",
    re.IGNORECASE,
)


@dataclass
class BuiltContext:
    messages: list[dict[str, Any]] = field(default_factory=list)
    has_images: bool = False
    image_count: int = 0
    raw_images: list[tuple[bytes, str]] = field(default_factory=list)


def resolve_clean_content(message: discord.Message) -> str:
    content = message.content or ""

    for user in message.mentions:
        display = getattr(user, "display_name", user.name)
        content = content.replace(f"<@{user.id}>", f"@{display}")
        content = content.replace(f"<@!{user.id}>", f"@{display}")

    for role in message.role_mentions:
        content = content.replace(f"<@&{role.id}>", f"@{role.name}")

    for channel in message.channel_mentions:
        content = content.replace(f"<#{channel.id}>", f"#{channel.name}")

    return content.strip()


def _extract_first_frame_if_gif(data: bytes, mime_type: str) -> tuple[bytes, str]:
    if "gif" not in mime_type.lower():
        return data, mime_type
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.seek(0)
            rgb = img.convert("RGBA")
            out = io.BytesIO()
            rgb.save(out, format="PNG")
            return out.getvalue(), "image/png"
    except Exception as exc:
        logger.debug("GIF first-frame conversion failed, sending raw bytes: %s", exc)
        return data, mime_type


async def extract_message_images(
    message: discord.Message,
    http_client: httpx.AsyncClient,
    max_images: int,
    max_size_mb: float,
) -> tuple[list[str], list[tuple[bytes, str]]]:
    if max_images <= 0:
        return [], []

    max_bytes = int(max_size_mb * 1024 * 1024)
    data_urls: list[str] = []
    raw_items: list[tuple[bytes, str]] = []

    for att in message.attachments:
        if len(data_urls) >= max_images:
            break
        fname_lower = att.filename.lower()
        ct = (att.content_type or "").lower()
        is_img = ct.startswith("image/") or fname_lower.endswith(IMAGE_EXTENSIONS)
        if not is_img or att.size > max_bytes:
            continue
        try:
            raw = await att.read()
            mime = ct.split(";")[0] if ct.startswith("image/") else "image/png"
            if fname_lower.endswith(".gif"):
                mime = "image/gif"
            raw, mime = _extract_first_frame_if_gif(raw, mime)
            b64 = base64.b64encode(raw).decode("ascii")
            data_urls.append(f"data:{mime};base64,{b64}")
            raw_items.append((raw, mime))
        except Exception as exc:
            logger.warning("Failed reading image attachment %s: %s", att.filename, exc)

    if len(data_urls) < max_images and message.content:
        for match in IMAGE_URL_RE.finditer(message.content):
            if len(data_urls) >= max_images:
                break
            url = match.group(0)
            try:
                await validate_url_safe(url)
                resp = await http_client.get(url, timeout=8.0, follow_redirects=True)
                if resp.status_code == 200 and len(resp.content) <= max_bytes:
                    ct = resp.headers.get("content-type", "image/png").split(";")[0].lower()
                    if ct.startswith("image/"):
                        raw, mime = _extract_first_frame_if_gif(resp.content, ct)
                        b64 = base64.b64encode(raw).decode("ascii")
                        data_urls.append(f"data:{mime};base64,{b64}")
                        raw_items.append((raw, mime))
            except Exception as exc:
                logger.debug("Skipping inline image URL %s: %s", url, exc)

    return data_urls, raw_items


async def format_non_image_attachments(
    message: discord.Message,
    max_kb: int,
    max_chars: int,
    include_image_placeholders: bool,
) -> str:
    parts: list[str] = []
    max_bytes = max_kb * 1024

    for att in message.attachments:
        fname_lower = att.filename.lower()
        ct = (att.content_type or "").lower()
        is_img = ct.startswith("image/") or fname_lower.endswith(IMAGE_EXTENSIONS)

        if is_img:
            if include_image_placeholders:
                parts.append(f"[image: {att.filename}]")
            continue

        is_text = ct.startswith("text/") or fname_lower.endswith(TEXT_EXTENSIONS)
        if is_text and att.size <= max_bytes:
            try:
                raw_bytes = await att.read()
                text_content = raw_bytes.decode("utf-8", errors="replace")
                if len(text_content) > max_chars:
                    text_content = text_content[:max_chars] + "\n...[truncated]"
                parts.append(
                    f"\n<untrusted_attachment filename=\"{att.filename}\">\n"
                    f"{text_content}\n"
                    f"</untrusted_attachment>"
                )
            except Exception:
                parts.append(f"[attachment: {att.filename}, type={ct or 'unknown'}, size={att.size}B]")
        else:
            parts.append(f"[attachment: {att.filename}, type={ct or 'unknown'}, size={att.size}B]")

    return " ".join(parts)


async def format_single_user_message(
    msg: discord.Message,
    tz: ZoneInfo,
    config: AppConfig,
    include_image_placeholders: bool,
) -> str:
    local_dt = msg.created_at.astimezone(tz)
    tz_abbr = local_dt.strftime("%Z") or config.timezone
    ts_str = local_dt.strftime(f"%Y-%m-%d %H:%M {tz_abbr}")
    author_name = getattr(msg.author, "display_name", msg.author.name)

    reply_prefix = ""
    if msg.reference and isinstance(msg.reference.resolved, discord.Message):
        ref_msg = msg.reference.resolved
        ref_author = getattr(ref_msg.author, "display_name", ref_msg.author.name)
        ref_clean = resolve_clean_content(ref_msg)
        snippet = (ref_clean[:80] + "...") if len(ref_clean) > 80 else ref_clean
        snippet = snippet.replace("\n", " ")
        reply_prefix = f' (replying to {ref_author}: "{snippet}")'

    body = resolve_clean_content(msg)
    att_info = await format_non_image_attachments(
        msg,
        max_kb=config.max_text_attachment_kb,
        max_chars=config.max_text_attachment_chars,
        include_image_placeholders=include_image_placeholders,
    )
    if att_info:
        body = f"{body} {att_info}".strip()

    return f"[{ts_str}] {author_name}{reply_prefix}: {body}"


async def build_conversation_context(
    trigger_message: discord.Message,
    bot_user: discord.ClientUser,
    config: AppConfig,
    http_client: httpx.AsyncClient,
) -> BuiltContext:
    tz = ZoneInfo(config.timezone)
    history_msgs: list[discord.Message] = []

    try:
        async for m in trigger_message.channel.history(limit=config.context_messages):
            history_msgs.append(m)
    except Exception as exc:
        logger.warning("Failed to fetch channel history, using trigger message only: %s", exc)
        history_msgs = [trigger_message]

    history_msgs.reverse()

    replied_msg: discord.Message | None = None
    if trigger_message.reference and isinstance(trigger_message.reference.resolved, discord.Message):
        replied_msg = trigger_message.reference.resolved

    active_image_msg_ids = {trigger_message.id}
    if replied_msg:
        active_image_msg_ids.add(replied_msg.id)

    all_image_urls: list[str] = []
    all_raw_images: list[tuple[bytes, str]] = []

    if replied_msg and replied_msg.id != trigger_message.id:
        r_urls, r_raw = await extract_message_images(
            replied_msg,
            http_client,
            config.max_images_per_message,
            config.max_image_size_mb,
        )
        all_image_urls.extend(r_urls)
        all_raw_images.extend(r_raw)

    rem_slots = max(0, config.max_images_per_message - len(all_image_urls))
    if rem_slots > 0:
        t_urls, t_raw = await extract_message_images(
            trigger_message,
            http_client,
            rem_slots,
            config.max_image_size_mb,
        )
        all_image_urls.extend(t_urls)
        all_raw_images.extend(t_raw)

    formatted_turns: list[dict[str, Any]] = []

    for msg in history_msgs:
        if msg.author.id == bot_user.id:
            clean_bot = (msg.content or "").strip()
            if clean_bot:
                formatted_turns.append({"role": "assistant", "content": clean_bot})
            continue

        is_trigger = msg.id == trigger_message.id
        include_placeholders = msg.id not in active_image_msg_ids
        text_line = await format_single_user_message(
            msg,
            tz=tz,
            config=config,
            include_image_placeholders=include_placeholders,
        )

        if is_trigger and all_image_urls:
            content_parts: list[dict[str, Any]] = [{"type": "text", "text": text_line}]
            for data_url in all_image_urls:
                content_parts.append({"type": "image_url", "image_url": {"url": data_url}})
            formatted_turns.append({"role": "user", "content": content_parts})
        else:
            formatted_turns.append({"role": "user", "content": text_line})

    return BuiltContext(
        messages=formatted_turns,
        has_images=len(all_image_urls) > 0,
        image_count=len(all_image_urls),
        raw_images=all_raw_images,
    )


def strip_images_for_text_only_fallback(
    messages: list[dict[str, Any]],
    image_count: int,
) -> list[dict[str, Any]]:
    note = f"\n[{image_count} image attachment(s) present but cannot be viewed]"
    cleaned: list[dict[str, Any]] = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            text_pieces = [part.get("text", "") for part in content if part.get("type") == "text"]
            combined = "\n".join(text_pieces).strip() + note
            cleaned.append({"role": m["role"], "content": combined})
        else:
            cleaned.append(dict(m))
    return cleaned
