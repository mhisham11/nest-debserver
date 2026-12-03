from dataclasses import dataclass

from bot.config import AppConfig
from bot.memory import ServerDataManager


@dataclass
class SaveExecutionResult:
    success: bool
    message: str
    saved_entry: str | None = None


async def execute_save(
    guild_id: int | None,
    author_name: str,
    author_id: int,
    text: str,
    config: AppConfig,
    data_manager: ServerDataManager,
) -> SaveExecutionResult:
    if guild_id is None:
        return SaveExecutionResult(
            success=False,
            message="Memory saving (`!save`) is only available in servers, not in Direct Messages.",
        )

    clean = text.strip()
    if not clean:
        return SaveExecutionResult(
            success=False,
            message="Cannot save an empty memory entry. Usage: `@Bot !save <fact or note>`.",
        )

    max_len = config.functions.save.max_length
    if len(clean) > max_len:
        return SaveExecutionResult(
            success=False,
            message=f"Memory entry is too long ({len(clean)} characters; maximum is {max_len}).",
        )

    entry = await data_manager.add_memory_entry(
        guild_id=guild_id,
        author_name=author_name,
        author_id=author_id,
        text=clean,
        tz_name=config.timezone,
    )
    return SaveExecutionResult(
        success=True,
        message=f"Saved to server memory: `{clean}`",
        saved_entry=entry,
    )
