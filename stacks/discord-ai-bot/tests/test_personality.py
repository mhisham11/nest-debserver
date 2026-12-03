from pathlib import Path
from bot.memory import ServerDataManager
from bot.personality import PersonalityManager
from bot.utils.text import safe_format_placeholders


def test_placeholder_formatting_handles_unknown_and_stray_braces() -> None:
    template = (
        "Hello I am {bot_name} in {server_name} (#{channel_name}) at {current_datetime} {timezone}. "
        "Unknown: {custom_var} and stray JSON { \"key\": 123 } {unclosed"
    )
    values = {
        "bot_name": "Atlas",
        "server_name": "TestGuild",
        "channel_name": "general",
        "current_datetime": "2026-12-02 17:39",
        "timezone": "Asia/Dubai",
    }
    res = safe_format_placeholders(template, values)
    assert "Atlas" in res
    assert "TestGuild" in res
    assert "{custom_var}" in res
    assert '{ "key": 123 } {unclosed' in res


def test_system_prompt_assembly_and_hot_reload(tmp_path: Path) -> None:
    dm = ServerDataManager(data_dir=tmp_path / "data", default_data_dir=tmp_path / "default")
    pm = PersonalityManager(dm)

    guild_id = 987654321
    sdir = dm.ensure_server_initialized(guild_id)
    instr_file = sdir / "instructions.txt"
    instr_file.write_text("You are PirateBot in {server_name}!", encoding="utf-8")

    prompt1 = pm.build_system_prompt(
        guild_id=guild_id,
        bot_name="Atlas",
        server_name="BlackPearl",
        channel_name="deck",
        tz_name="Asia/Dubai",
        memory_max_chars=4000,
    )
    assert "You are PirateBot in BlackPearl!" in prompt1
    assert "Platform & Security Rules" in prompt1

    instr_file.write_text("You are WizardBot in {server_name}!", encoding="utf-8")
    prompt2 = pm.build_system_prompt(
        guild_id=guild_id,
        bot_name="Atlas",
        server_name="Hogwarts",
        channel_name="great-hall",
        tz_name="Asia/Dubai",
        memory_max_chars=4000,
    )
    assert "You are WizardBot in Hogwarts!" in prompt2
