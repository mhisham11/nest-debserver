import asyncio
import io
import logging
import random
import time
from typing import Literal

import discord
from discord import app_commands
import httpx

from bot.config import AppConfig, ConfigManager
from bot.context_builder import build_conversation_context, resolve_clean_content
from bot.functions.extras import build_help_text, format_memory_list
from bot.functions.image import execute_image_generation, format_refined_prompt_caption
from bot.functions.parser import ParsedFunctionCall, parse_keyword_functions
from bot.functions.save import execute_save
from bot.functions.search import execute_search, format_search_results_for_prompt
from bot.memory import ServerDataManager
from bot.personality import PersonalityManager
from bot.router import AllModelsFailedError, InferenceRouter
from bot.utils.chunker import split_discord_message

logger = logging.getLogger(__name__)

SAFE_ALLOWED_MENTIONS = discord.AllowedMentions(
    everyone=False,
    roles=False,
    users=False,
    replied_user=True,
)

CHIME_IN_SYSTEM_NOTE = (
    "You were not directly addressed. Only respond if you have something genuinely worth adding. "
    "If not, output exactly `[[SILENT]]`."
)


class DiscordAIBot(discord.Client):
    def __init__(
        self,
        config_manager: ConfigManager,
        data_manager: ServerDataManager,
        personality_manager: PersonalityManager,
        router: InferenceRouter,
    ) -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        intents.guild_messages = True
        intents.dm_messages = True
        intents.message_content = True

        super().__init__(intents=intents, allowed_mentions=SAFE_ALLOWED_MENTIONS)
        self.tree = app_commands.CommandTree(self)
        self.config_manager = config_manager
        self.data_manager = data_manager
        self.personality_manager = personality_manager
        self.router = router

        self.http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(12.0),
            limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
        )

        self._channel_last_bot_ts: dict[int, float] = {}
        self._channel_msgs_since_bot: dict[int, int] = {}
        self._active_tasks: set[asyncio.Task[None]] = set()

        self._register_slash_commands()

    def _register_slash_commands(self) -> None:
        @self.tree.command(name="mode", description="Set the bot's operating mode for this server.")
        @app_commands.describe(mode="Operating mode: off, mentions, or chat")
        @app_commands.choices(
            mode=[
                app_commands.Choice(name="off", value="off"),
                app_commands.Choice(name="mentions", value="mentions"),
                app_commands.Choice(name="chat", value="chat"),
            ]
        )
        async def mode_command(
            interaction: discord.Interaction,
            mode: app_commands.Choice[str],
        ) -> None:
            if interaction.guild is None or not isinstance(interaction.user, discord.Member):
                await interaction.response.send_message(
                    "The `/mode` command can only be used inside a server.",
                    ephemeral=True,
                )
                return

            cfg = self.config_manager.get()
            has_perm = (
                interaction.user.guild_permissions.manage_guild
                or interaction.user.guild_permissions.administrator
                or interaction.user.id in cfg.admin_whitelist_user_ids
            )
            if not has_perm:
                await interaction.response.send_message(
                    "You need the **Manage Server** (or Administrator) permission to change the bot mode.",
                    ephemeral=True,
                )
                return

            chosen: Literal["off", "mentions", "chat"] = mode.value  # type: ignore[assignment]
            await self.data_manager.set_mode(interaction.guild.id, chosen)
            logger.info(
                "Guild %s (%s) mode changed to '%s' by user %s",
                interaction.guild.id,
                interaction.guild.name,
                chosen,
                interaction.user.id,
            )
            await interaction.response.send_message(
                f"Operating mode for **{interaction.guild.name}** is now set to `{chosen}`.",
                ephemeral=True,
            )

    async def setup_hook(self) -> None:
        try:
            await self.tree.sync()
            logger.info("Synced /mode slash command with Discord.")
        except Exception as exc:
            logger.error("Failed syncing slash commands: %s", exc)

    async def on_ready(self) -> None:
        if self.user:
            logger.info("Connected to Discord as %s (ID: %s)", self.user.name, self.user.id)
        for guild in self.guilds:
            self.data_manager.ensure_server_initialized(guild.id)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        logger.info("Joined new guild: %s (ID: %s) — initializing data folder", guild.name, guild.id)
        self.data_manager.ensure_server_initialized(guild.id)

    async def close(self) -> None:
        logger.info("Shutting down Discord client and waiting for in-flight tasks...")
        if self._active_tasks:
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
        await self.http_client.aclose()
        await self.router.close()
        await super().close()

    def _is_addressed_to_bot(self, message: discord.Message, cfg: AppConfig) -> bool:
        if not self.user:
            return False
        if self.user in message.mentions:
            return True
        if cfg.reply_to_bot_counts_as_mention and message.reference:
            resolved = message.reference.resolved
            if isinstance(resolved, discord.Message) and resolved.author.id == self.user.id:
                return True
        return False

    async def on_message(self, message: discord.Message) -> None:
        if not self.user or message.author.bot or message.webhook_id is not None:
            return

        task = asyncio.create_task(self._handle_message_safe(message))
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)

    async def _handle_message_safe(self, message: discord.Message) -> None:
        try:
            await self._process_message(message)
        except Exception as exc:
            logger.exception("Unhandled error processing message %s: %s", message.id, exc)

    async def _process_message(self, message: discord.Message) -> None:
        cfg = self.config_manager.get()
        is_dm = message.guild is None

        if is_dm:
            if not cfg.dm_enabled:
                return
            addressed = True
            is_chime_in = False
        else:
            guild_id = message.guild.id  # type: ignore[union-attr]
            state = self.data_manager.get_state(guild_id)
            if state.mode == "off":
                return

            addressed = self._is_addressed_to_bot(message, cfg)
            is_chime_in = False

            if not addressed:
                ch_id = message.channel.id
                msgs_since = self._channel_msgs_since_bot.get(ch_id, 999) + 1
                self._channel_msgs_since_bot[ch_id] = msgs_since

                if state.mode != "chat":
                    return

                clean_text = resolve_clean_content(message)
                if len(clean_text) < cfg.chime_in.min_message_length:
                    return
                if msgs_since < cfg.chime_in.min_messages_since_bot:
                    return

                last_ts = self._channel_last_bot_ts.get(ch_id, 0.0)
                if (time.monotonic() - last_ts) < cfg.chime_in.cooldown_seconds:
                    return

                chance = state.chime_in_chance if state.chime_in_chance is not None else cfg.chime_in.chance
                if random.random() >= chance:
                    return

                is_chime_in = True

        logger.debug("Processing message %s (addressed=%s, chime_in=%s)", message.id, addressed, is_chime_in)

        replied_msg: discord.Message | None = None
        if message.reference:
            if isinstance(message.reference.resolved, discord.Message):
                replied_msg = message.reference.resolved
            elif message.reference.message_id:
                try:
                    replied_msg = await message.channel.fetch_message(message.reference.message_id)
                except Exception:
                    replied_msg = None

        enabled_kws = self._get_enabled_keywords(cfg)
        replied_text = resolve_clean_content(replied_msg) if replied_msg else ""
        func_calls: list[ParsedFunctionCall] = []
        if addressed and not is_chime_in:
            func_calls = parse_keyword_functions(
                message.content or "",
                enabled_keywords=enabled_kws,
                replied_text=replied_text,
            )

        async with message.channel.typing():
            if func_calls:
                await self._execute_functions_pipeline(message, func_calls, cfg)
            else:
                await self._execute_standard_chat(message, cfg, is_chime_in=is_chime_in)

    @staticmethod
    def _get_enabled_keywords(cfg: AppConfig) -> set[str]:
        enabled: set[str] = set()
        if cfg.functions.search.enabled:
            enabled.add("search")
        if cfg.functions.save.enabled:
            enabled.add("save")
        if cfg.functions.image.enabled:
            enabled.add("image")
        if cfg.functions.memory.enabled:
            enabled.add("memory")
        if cfg.functions.forget.enabled:
            enabled.add("forget")
        if cfg.functions.help.enabled:
            enabled.add("help")
        return enabled

    def _user_has_manage_guild(self, message: discord.Message, cfg: AppConfig) -> bool:
        if message.author.id in cfg.admin_whitelist_user_ids:
            return True
        if isinstance(message.author, discord.Member):
            return (
                message.author.guild_permissions.manage_guild
                or message.author.guild_permissions.administrator
            )
        return False

    async def _execute_functions_pipeline(
        self,
        message: discord.Message,
        func_calls: list[ParsedFunctionCall],
        cfg: AppConfig,
    ) -> None:
        assert self.user is not None
        guild_id = message.guild.id if message.guild else None
        author_name = getattr(message.author, "display_name", message.author.name)

        built_ctx = await build_conversation_context(
            trigger_message=message,
            bot_user=self.user,
            config=cfg,
            http_client=self.http_client,
        )

        llm_extra_blocks: list[str] = []
        needs_llm_turn = False
        direct_replies: list[str] = []
        attachments_to_send: list[discord.File] = []

        for call in func_calls:
            if call.keyword == "help":
                direct_replies.append(build_help_text(cfg))

            elif call.keyword == "memory":
                mem_text, mem_file = format_memory_list(guild_id, self.data_manager)
                direct_replies.append(mem_text)
                if mem_file:
                    attachments_to_send.append(mem_file)

            elif call.keyword == "forget":
                if guild_id is None:
                    direct_replies.append("`!forget` is only available inside servers.")
                elif not self._user_has_manage_guild(message, cfg):
                    direct_replies.append("You need the **Manage Server** permission to delete server memories.")
                else:
                    _, status_msg = await self.data_manager.delete_memory_entry(guild_id, call.argument)
                    direct_replies.append(status_msg)

            elif call.keyword == "save":
                save_res = await execute_save(
                    guild_id=guild_id,
                    author_name=author_name,
                    author_id=message.author.id,
                    text=call.argument,
                    config=cfg,
                    data_manager=self.data_manager,
                )
                if save_res.success:
                    try:
                        await message.add_reaction("✅")
                    except Exception:
                        pass

                if cfg.functions.save.llm_confirmation and save_res.success and len(func_calls) == 1:
                    needs_llm_turn = True
                    llm_extra_blocks.append(
                        f"## Function Result: !save\nThe user just saved the following note to server memory: "
                        f"`{call.argument}`. Acknowledge and confirm this briefly in character."
                    )
                elif len(func_calls) > 1:
                    needs_llm_turn = True
                    llm_extra_blocks.append(f"## Function Result: !save\n{save_res.message}")
                else:
                    direct_replies.append(f"✅ {save_res.message}" if save_res.success else save_res.message)

            elif call.keyword == "search":
                needs_llm_turn = True
                search_res = await execute_search(
                    raw_query=call.argument,
                    config=cfg,
                    http_client=self.http_client,
                )
                llm_extra_blocks.append(format_search_results_for_prompt(search_res))

            elif call.keyword == "image":
                img_res = await execute_image_generation(
                    user_id=message.author.id,
                    raw_prompt=call.argument,
                    reference_images=built_ctx.raw_images,
                    config=cfg,
                    router=self.router,
                    personality_manager=self.personality_manager,
                )
                if img_res.success and img_res.image_bytes:
                    file_obj = discord.File(fp=io.BytesIO(img_res.image_bytes), filename="generated.png")
                    attachments_to_send.append(file_obj)
                    caption = format_refined_prompt_caption(img_res.refined_prompt, cfg)
                    if len(func_calls) > 1:
                        needs_llm_turn = True
                        llm_extra_blocks.append(
                            f"## Function Result: !image\nGenerated and attached an image for prompt: `{img_res.refined_prompt}`."
                        )
                        if caption:
                            direct_replies.append(caption)
                    else:
                        direct_replies.append(caption or "Here is your generated image!")
                else:
                    direct_replies.append(img_res.error_message)

        if needs_llm_turn:
            allowed, retry_after = self.router.check_user_rate_limit(message.author.id, "chat")
            if not allowed:
                direct_replies.append(
                    f"You are sending chat requests too quickly. Please wait {int(retry_after) + 1}s."
                )
            else:
                server_name = message.guild.name if message.guild else "Direct Message"
                channel_name = getattr(message.channel, "name", "dm")
                sys_prompt = self.personality_manager.build_system_prompt(
                    guild_id=guild_id,
                    bot_name=cfg.bot_name,
                    server_name=server_name,
                    channel_name=channel_name,
                    tz_name=cfg.timezone,
                    memory_max_chars=cfg.memory_max_chars,
                    extra_system_notes=llm_extra_blocks,
                )
                try:
                    chat_res = await self.router.route_chat(
                        system_prompt=sys_prompt,
                        messages=built_ctx.messages,
                        require_vision=built_ctx.has_images,
                        image_count=built_ctx.image_count,
                    )
                    direct_replies.append(chat_res.text)
                except AllModelsFailedError as exc:
                    direct_replies.append(exc.user_message)

        final_text = "\n\n".join(r for r in direct_replies if r.strip())
        await self._send_reply(
            trigger_message=message,
            text=final_text,
            files=attachments_to_send,
            cfg=cfg,
        )

    async def _execute_standard_chat(
        self,
        message: discord.Message,
        cfg: AppConfig,
        is_chime_in: bool,
    ) -> None:
        assert self.user is not None
        if not is_chime_in:
            allowed, retry_after = self.router.check_user_rate_limit(message.author.id, "chat")
            if not allowed:
                await self._send_reply(
                    trigger_message=message,
                    text=f"Slow down a bit! You can send another request in {int(retry_after) + 1} seconds.",
                    files=[],
                    cfg=cfg,
                )
                return

        guild_id = message.guild.id if message.guild else None
        server_name = message.guild.name if message.guild else "Direct Message"
        channel_name = getattr(message.channel, "name", "dm")

        extra_notes = [CHIME_IN_SYSTEM_NOTE] if is_chime_in else None
        sys_prompt = self.personality_manager.build_system_prompt(
            guild_id=guild_id,
            bot_name=cfg.bot_name,
            server_name=server_name,
            channel_name=channel_name,
            tz_name=cfg.timezone,
            memory_max_chars=cfg.memory_max_chars,
            extra_system_notes=extra_notes,
        )

        built_ctx = await build_conversation_context(
            trigger_message=message,
            bot_user=self.user,
            config=cfg,
            http_client=self.http_client,
        )

        try:
            res = await self.router.route_chat(
                system_prompt=sys_prompt,
                messages=built_ctx.messages,
                require_vision=built_ctx.has_images,
                image_count=built_ctx.image_count,
            )
        except AllModelsFailedError as exc:
            if is_chime_in:
                return
            await self._send_reply(trigger_message=message, text=exc.user_message, files=[], cfg=cfg)
            return

        reply_text = res.text.strip()
        if is_chime_in and (not reply_text or "[[SILENT]]" in reply_text):
            logger.debug("Chime-in chose [[SILENT]] in channel %s", message.channel.id)
            return

        await self._send_reply(trigger_message=message, text=reply_text, files=[], cfg=cfg)

    async def _send_reply(
        self,
        trigger_message: discord.Message,
        text: str,
        files: list[discord.File],
        cfg: AppConfig,
    ) -> None:
        if not text and not files:
            return

        chunks = split_discord_message(text) if text else [""]
        ch_id = trigger_message.channel.id
        self._channel_last_bot_ts[ch_id] = time.monotonic()
        self._channel_msgs_since_bot[ch_id] = 0

        for idx, chunk in enumerate(chunks):
            attach_files = files if idx == 0 else []
            try:
                if idx == 0 and cfg.reply_to_trigger_message:
                    await trigger_message.reply(
                        content=chunk or None,
                        files=attach_files,
                        allowed_mentions=SAFE_ALLOWED_MENTIONS,
                    )
                else:
                    await trigger_message.channel.send(
                        content=chunk or None,
                        files=attach_files,
                        allowed_mentions=SAFE_ALLOWED_MENTIONS,
                    )
            except discord.HTTPException as exc:
                logger.warning("Discord HTTP error sending reply chunk %d: %s", idx, exc)
                if idx == 0 and cfg.reply_to_trigger_message:
                    try:
                        await trigger_message.channel.send(
                            content=chunk or None,
                            files=attach_files,
                            allowed_mentions=SAFE_ALLOWED_MENTIONS,
                        )
                    except Exception as inner_exc:
                        logger.error("Failed fallback channel.send: %s", inner_exc)
