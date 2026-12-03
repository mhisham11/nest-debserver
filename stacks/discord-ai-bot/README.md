# Self-Hosted Multi-Server Discord AI Bot

A multi-server Discord AI bot with per-server personalities, persistent markdown memory, OpenAI-compatible multi-provider fallback routing, image generation, and local SearXNG web search.

## Discord Intents (Required)
In the [Discord Developer Portal](https://discord.com/developers/applications) under **Bot -> Privileged Gateway Intents**, you **MUST** enable **Message Content Intent**. The bot also requires standard `Guilds`, `Guild Messages`, and `Direct Messages` intents (enabled in code). Invite the bot with `bot` and `applications.commands` scopes and permissions to Read/Send Messages, Attach Files, Add Reactions, and Read Message History.

## Quick Setup
1. Copy `.env.example` to `.env` and fill in `DISCORD_TOKEN`, `SEARXNG_SECRET`, and your provider API keys.
2. Edit `config.yaml` to configure your providers, model lists, and rate limits.
3. Start the services:
   ```bash
   docker compose up -d --build
   ```
4. Edit `data/servers/<guild_id>/instructions.txt` or `memory.md` on the fly—changes apply immediately without restarts.

## File Layout
- `config.yaml`: Non-secret settings & model definitions (hot-reloaded on modification).
- `.env`: API keys and secrets (never logged or stored in `./data`).
- `searxng/settings.yml`: Internal SearXNG configuration (JSON enabled, limiter off).
- `data/default_instructions.txt`: Global fallback personality prompt.
- `data/image_refiner_prompt.txt`: System prompt for `!image` prompt expansion.
- `data/servers/<guild_id>/`: Auto-created per server (`instructions.txt`, `memory.md`, `state.json`).

