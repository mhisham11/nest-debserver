import asyncio
import json
import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel

logger = logging.getLogger(__name__)

ServerMode = Literal["off", "mentions", "chat"]


class ServerState(BaseModel):
    mode: ServerMode = "mentions"
    chime_in_chance: float | None = None


class ServerDataManager:
    """Manages per-server state.json, memory.md, and directory initialization with atomic writes."""

    def __init__(self, data_dir: str | Path = "data", default_data_dir: str | Path = "default_data") -> None:
        self.data_dir = Path(data_dir)
        self.default_data_dir = Path(default_data_dir)
        self.servers_dir = self.data_dir / "servers"
        self._locks: dict[int, asyncio.Lock] = {}
        self._memory_cache: dict[int, tuple[float, list[str]]] = {}
        self._state_cache: dict[int, tuple[float, ServerState]] = {}
        self._ensure_base_files()

    def _ensure_base_files(self) -> None:
        self.servers_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("default_instructions.txt", "image_refiner_prompt.txt"):
            target = self.data_dir / fname
            fallback_src = self.default_data_dir / fname
            if not target.exists() and fallback_src.exists():
                target.write_text(fallback_src.read_text(encoding="utf-8"), encoding="utf-8")

    def get_lock(self, guild_id: int) -> asyncio.Lock:
        if guild_id not in self._locks:
            self._locks[guild_id] = asyncio.Lock()
        return self._locks[guild_id]

    def get_server_dir(self, guild_id: int) -> Path:
        return self.servers_dir / str(guild_id)

    def ensure_server_initialized(self, guild_id: int) -> Path:
        sdir = self.get_server_dir(guild_id)
        sdir.mkdir(parents=True, exist_ok=True)

        instr_path = sdir / "instructions.txt"
        if not instr_path.exists():
            default_instr = self.data_dir / "default_instructions.txt"
            if default_instr.exists():
                content = default_instr.read_text(encoding="utf-8")
            else:
                content = "You are {bot_name}, a helpful and friendly AI assistant in {server_name}."
            self._atomic_write(instr_path, content)

        mem_path = sdir / "memory.md"
        if not mem_path.exists():
            self._atomic_write(mem_path, "")

        state_path = sdir / "state.json"
        if not state_path.exists():
            default_state = ServerState(mode="mentions", chime_in_chance=None)
            self._atomic_write(state_path, json.dumps(default_state.model_dump(), indent=2) + "\n")

        return sdir

    @staticmethod
    def _atomic_write(target: Path, content: str) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, target)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    def get_state(self, guild_id: int) -> ServerState:
        sdir = self.ensure_server_initialized(guild_id)
        state_path = sdir / "state.json"
        try:
            mtime = state_path.stat().st_mtime
            cached = self._state_cache.get(guild_id)
            if cached and cached[0] >= mtime:
                return cached[1]
            raw = json.loads(state_path.read_text(encoding="utf-8"))
            state = ServerState.model_validate(raw)
            self._state_cache[guild_id] = (mtime, state)
            return state
        except Exception as exc:
            logger.warning("Corrupt state.json for guild %s, falling back to mentions mode: %s", guild_id, exc)
            return ServerState(mode="mentions", chime_in_chance=None)

    async def set_mode(self, guild_id: int, mode: ServerMode) -> ServerState:
        async with self.get_lock(guild_id):
            state = self.get_state(guild_id)
            state.mode = mode
            sdir = self.ensure_server_initialized(guild_id)
            state_path = sdir / "state.json"
            self._atomic_write(state_path, json.dumps(state.model_dump(), indent=2) + "\n")
            self._state_cache[guild_id] = (state_path.stat().st_mtime, state)
            return state

    def get_memory_entries(self, guild_id: int) -> list[str]:
        sdir = self.ensure_server_initialized(guild_id)
        mem_path = sdir / "memory.md"
        try:
            mtime = mem_path.stat().st_mtime
            cached = self._memory_cache.get(guild_id)
            if cached and cached[0] >= mtime:
                return cached[1]
            lines = [
                line.strip()
                for line in mem_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self._memory_cache[guild_id] = (mtime, lines)
            return lines
        except Exception as exc:
            logger.error("Failed reading memory.md for guild %s: %s", guild_id, exc)
            return []

    def get_memory_block_for_prompt(self, guild_id: int, max_chars: int) -> str:
        entries = self.get_memory_entries(guild_id)
        if not entries:
            return ""

        total_len = sum(len(e) + 1 for e in entries)
        if total_len > max_chars:
            logger.warning(
                "Guild %s memory.md (%d chars) exceeds budget (%d chars); selecting newest entries that fit.",
                guild_id,
                total_len,
                max_chars,
            )

        selected: list[str] = []
        used = 0
        for entry in reversed(entries):
            line_cost = len(entry) + 1
            if used + line_cost > max_chars and selected:
                break
            selected.append(entry)
            used += line_cost

        selected.reverse()
        return "\n".join(selected)

    async def add_memory_entry(
        self,
        guild_id: int,
        author_name: str,
        author_id: int,
        text: str,
        tz_name: str,
    ) -> str:
        clean_text = " ".join(text.splitlines()).strip()
        now_str = datetime.now(ZoneInfo(tz_name)).strftime("%Y-%m-%d %H:%M")
        entry_line = f"- [{now_str}] ({author_name}#{author_id}) {clean_text}"

        async with self.get_lock(guild_id):
            sdir = self.ensure_server_initialized(guild_id)
            mem_path = sdir / "memory.md"
            existing = mem_path.read_text(encoding="utf-8") if mem_path.exists() else ""
            if existing and not existing.endswith("\n"):
                existing += "\n"
            new_content = existing + entry_line + "\n"
            self._atomic_write(mem_path, new_content)
            self._memory_cache.pop(guild_id, None)

        return entry_line

    async def delete_memory_entry(self, guild_id: int, query: str) -> tuple[bool, str]:
        query = query.strip()
        if not query:
            return False, "Please provide an entry number or keyword to forget."

        async with self.get_lock(guild_id):
            entries = list(self.get_memory_entries(guild_id))
            if not entries:
                return False, "Server memory is currently empty."

            removed: str | None = None
            if query.isdigit():
                idx = int(query) - 1
                if 0 <= idx < len(entries):
                    removed = entries.pop(idx)
                else:
                    return False, f"Entry #{query} is out of range (1..{len(entries)})."
            else:
                q_lower = query.lower()
                for i, entry in enumerate(entries):
                    if q_lower in entry.lower():
                        removed = entries.pop(i)
                        break
                if removed is None:
                    return False, f"No memory entry matching `{query}` was found."

            sdir = self.ensure_server_initialized(guild_id)
            mem_path = sdir / "memory.md"
            new_text = ("\n".join(entries) + "\n") if entries else ""
            self._atomic_write(mem_path, new_text)
            self._memory_cache.pop(guild_id, None)
            return True, f"Removed memory entry: `{removed}`"
