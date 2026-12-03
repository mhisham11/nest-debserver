import re


class SafeFormatDict(dict[str, str]):
    """Leaves unknown {placeholders} untouched."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def safe_format_placeholders(template: str, values: dict[str, str]) -> str:
    """
    Replaces known placeholders {bot_name}, {server_name}, {channel_name},
    {current_datetime}, {timezone} while leaving unknown placeholders and
    stray single/double braces intact without ever raising ValueError/KeyError.
    """
    def _replacer(match: re.Match[str]) -> str:
        key = match.group(1)
        return values.get(key, match.group(0))

    return _PLACEHOLDER_RE.sub(_replacer, template)
