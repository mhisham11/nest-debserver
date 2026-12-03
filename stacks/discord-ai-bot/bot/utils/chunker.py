import re

DISCORD_MAX_LEN = 2000


def split_discord_message(text: str, max_len: int = DISCORD_MAX_LEN) -> list[str]:
    """
    Splits a message into chunks <= max_len characters.
    Prefers paragraph, line, or sentence boundaries.
    Never leaves an open Markdown code fence across chunks: closes with ```
    at the end of the chunk and reopens with ```<lang> at the start of the next.
    """
    if not text:
        return []
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    remaining = text
    open_fence_header: str | None = None

    fence_re = re.compile(r"^(\s*`{3,}[a-zA-Z0-9_-]*)\s*$")

    while remaining:
        prefix = f"{open_fence_header}\n" if open_fence_header else ""
        reserve_close = 4 if open_fence_header else 4
        effective_limit = max_len - len(prefix) - reserve_close

        if len(prefix) + len(remaining) <= max_len:
            chunks.append(prefix + remaining)
            break

        candidate = remaining[:effective_limit]

        split_idx = -1
        for sep in ("\n\n", "\n", ". ", "! ", "? ", " "):
            idx = candidate.rfind(sep)
            if idx > effective_limit // 3:
                split_idx = idx + (len(sep) if sep in (". ", "! ", "? ") else 0)
                break

        if split_idx <= 0:
            split_idx = effective_limit

        segment = remaining[:split_idx]
        remaining = remaining[split_idx:].lstrip("\n") if remaining[split_idx:].startswith("\n") else remaining[split_idx:]

        full_segment = prefix + segment

        in_fence = False
        current_header: str | None = None
        for line in full_segment.splitlines():
            m = fence_re.match(line)
            if m:
                if not in_fence:
                    in_fence = True
                    current_header = m.group(1).strip()
                else:
                    in_fence = False
                    current_header = None

        if in_fence:
            full_segment = full_segment.rstrip() + "\n```"
            open_fence_header = current_header or "```"
        else:
            open_fence_header = None

        chunks.append(full_segment)

    return chunks
