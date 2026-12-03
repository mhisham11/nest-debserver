from bot.utils.chunker import split_discord_message


def test_short_message_unmodified() -> None:
    msg = "Hello Discord world!"
    assert split_discord_message(msg, max_len=2000) == [msg]


def test_paragraph_boundary_splitting() -> None:
    p1 = "A" * 900
    p2 = "B" * 900
    p3 = "C" * 900
    text = f"{p1}\n\n{p2}\n\n{p3}"
    chunks = split_discord_message(text, max_len=2000)
    assert len(chunks) == 2
    assert all(len(c) <= 2000 for c in chunks)
    assert chunks[0] == f"{p1}\n\n{p2}"
    assert chunks[1] == p3


def test_code_block_fence_preserved_across_chunks() -> None:
    code_lines = "\n".join(f"print('line {i}')" for i in range(150))
    text = f"Here is the code:\n```python\n{code_lines}\n```\nDone!"
    chunks = split_discord_message(text, max_len=600)

    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= 600
        fence_count = chunk.count("```")
        assert fence_count % 2 == 0

    assert chunks[0].rstrip().endswith("```")
    assert chunks[1].startswith("```python\n")
