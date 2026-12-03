import io
import discord
from bot.config import AppConfig
from bot.memory import ServerDataManager


def build_help_text(config: AppConfig) -> str:
    fn = config.functions
    lines = ["**Available Keyword Functions** (mention or reply to me with these keywords):"]
    if fn.search.enabled:
        lines.append("- `!search <query>` (or `!search news: <topic>`) — Search the web via SearXNG and answer with citations.")
    if fn.save.enabled:
        lines.append("- `!save <fact or note>` — Save a persistent memory note for this server.")
    if fn.image.enabled:
        lines.append("- `!image <prompt>` — Refine your prompt and generate an image.")
    if fn.memory.enabled:
        lines.append("- `!memory` — View all saved server memory entries.")
    if fn.forget.enabled:
        lines.append("- `!forget <number|keyword>` — Delete a memory entry (Manage Server permission required).")
    if fn.help.enabled:
        lines.append("- `!help` — Show this list of available keyword functions.")
    lines.append("- `/mode <off|mentions|chat>` — (Slash Command) Set the bot's operating mode for this server.")
    return "\n".join(lines)


def format_memory_list(guild_id: int | None, data_manager: ServerDataManager) -> tuple[str, discord.File | None]:
    if guild_id is None:
        return "Direct Messages do not have a persistent memory file.", None

    entries = data_manager.get_memory_entries(guild_id)
    if not entries:
        return "No memories have been saved for this server yet. Use `!save <note>` to add one!", None

    numbered = [f"{i}. {entry}" for i, entry in enumerate(entries, start=1)]
    full_text = "**Saved Server Memories:**\n" + "\n".join(numbered)

    if len(full_text) <= 1900:
        return full_text, None

    buf = io.BytesIO("\n".join(numbered).encode("utf-8"))
    file_att = discord.File(fp=buf, filename=f"server_{guild_id}_memory.md")
    return f"This server has **{len(entries)}** saved memories (attached as a file):", file_att
