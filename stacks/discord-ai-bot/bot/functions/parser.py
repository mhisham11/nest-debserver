import re
from dataclasses import dataclass

SUPPORTED_KEYWORDS = frozenset({"search", "save", "image", "memory", "forget", "help"})

_KEYWORD_TOKEN_RE = re.compile(
    r"(?:(?<=^)|(?<=\s))!(search|save|image|memory|forget|help)(?=\s|$)",
    re.IGNORECASE,
)


@dataclass
class ParsedFunctionCall:
    keyword: str
    argument: str


def parse_keyword_functions(
    text: str,
    enabled_keywords: set[str] | None = None,
    replied_text: str = "",
) -> list[ParsedFunctionCall]:
    if not text:
        return []

    active_set = {k.lower() for k in (enabled_keywords if enabled_keywords is not None else SUPPORTED_KEYWORDS)}
    matches = [m for m in _KEYWORD_TOKEN_RE.finditer(text) if m.group(1).lower() in active_set]

    if not matches:
        return []

    calls: list[ParsedFunctionCall] = []
    for idx, match in enumerate(matches):
        kw = match.group(1).lower()
        arg_start = match.end()
        arg_end = matches[idx + 1].start() if (idx + 1) < len(matches) else len(text)
        raw_arg = text[arg_start:arg_end].strip()

        raw_arg = re.sub(r"^<@!?\d+>\s*", "", raw_arg).strip()
        if not raw_arg and replied_text:
            raw_arg = replied_text.strip()

        calls.append(ParsedFunctionCall(keyword=kw, argument=raw_arg))

    return calls
