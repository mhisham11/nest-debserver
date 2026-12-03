import asyncio
import logging
import os
import signal
import sys

from bot.config import ConfigManager
from bot.discord_client import DiscordAIBot
from bot.memory import ServerDataManager
from bot.personality import PersonalityManager
from bot.router import InferenceRouter


def setup_logging() -> None:
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)

    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("discord.http").setLevel(logging.WARNING)


async def async_main() -> None:
    setup_logging()
    logger = logging.getLogger("bot.main")

    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        logger.critical("DISCORD_TOKEN environment variable is missing or empty. Exiting.")
        sys.exit(1)

    try:
        config_manager = ConfigManager("config.yaml")
    except Exception as exc:
        logger.critical("Configuration validation failed on startup: %s", exc)
        sys.exit(1)

    data_manager = ServerDataManager(data_dir="data", default_data_dir="default_data")
    personality_manager = PersonalityManager(data_manager)
    router = InferenceRouter(config_manager)

    bot = DiscordAIBot(
        config_manager=config_manager,
        data_manager=data_manager,
        personality_manager=personality_manager,
        router=router,
    )

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def _handle_signal() -> None:
        logger.info("Received termination signal, initiating graceful shutdown...")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_signal)
        except NotImplementedError:
            pass

    bot_task = asyncio.create_task(bot.start(token))
    stop_task = asyncio.create_task(stop_event.wait())

    done, _ = await asyncio.wait([bot_task, stop_task], return_when=asyncio.FIRST_COMPLETED)
    if stop_task in done and not bot_task.done():
        await bot.close()
        await bot_task
    elif bot_task in done:
        stop_task.cancel()
        exc = bot_task.exception()
        if exc:
            logger.critical("Bot exited with error: %s", exc)
            sys.exit(1)


if __name__ == "__main__":
    asyncio.run(async_main())
