from bot.functions.parser import parse_keyword_functions


def test_single_keyword_parsing() -> None:
    calls = parse_keyword_functions("<@12345> !search latest python 3.12 features")
    assert len(calls) == 1
    assert calls[0].keyword == "search"
    assert calls[0].argument == "latest python 3.12 features"


def test_multiple_keywords_in_order() -> None:
    text = "@Bot !save Our server Minecraft IP is play.example.com !search best minecraft shaders 2026"
    calls = parse_keyword_functions(text)
    assert len(calls) == 2
    assert calls[0].keyword == "save"
    assert calls[0].argument == "Our server Minecraft IP is play.example.com"
    assert calls[1].keyword == "search"
    assert calls[1].argument == "best minecraft shaders 2026"


def test_fallback_to_replied_message_when_argument_empty() -> None:
    calls = parse_keyword_functions("<@12345> !image", replied_text="A cyberpunk owl in neon rain")
    assert len(calls) == 1
    assert calls[0].keyword == "image"
    assert calls[0].argument == "A cyberpunk owl in neon rain"


def test_non_whole_token_ignored() -> None:
    calls = parse_keyword_functions("Look at this!search or !searching or foo!save")
    assert calls == []
