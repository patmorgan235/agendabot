"""Entry point.

    uv run --env-file .env agendabot            # run the bot
    uv run agendabot --dry-run [--quorum]       # one poll, print the posts, no Discord needed
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from agendabot.config import Config, ConfigError
from agendabot.publisher import DryRunPublisher
from agendabot.source import BOARD_PAGE_URL, fetch_bytes, fetch_text, http_client
from agendabot.store import GuildSettings, MemoryStore, SqliteStore, StateStore
from agendabot.sync import Syncer


def make_store(config: Config) -> StateStore:
    if config.state_backend == "table":
        from agendabot.azure_tables import TableStore

        return TableStore.from_config(config)
    return SqliteStore(config.sqlite_path)


async def dry_run(include_quorum_notices: bool) -> int:
    store = MemoryStore()
    # A stand-in server, so the poll has somewhere to "post".
    await store.put_settings(GuildSettings(guild_id=1, forum_channel_id=2, include_quorum_notices=include_quorum_notices))
    async with http_client() as client:
        syncer = Syncer(
            store,
            DryRunPublisher(),
            fetch_page=lambda: fetch_text(client, BOARD_PAGE_URL),
            fetch_pdf=lambda url: fetch_bytes(client, url),
        )
        result = await syncer.run()
    print(f"\nDry run: {result.summary()}")
    for e in result.errors:
        print(f"  error: {e}")
    return 1 if result.errors else 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="agendabot", description="DART agenda Discord bot")
    ap.add_argument("--dry-run", action="store_true", help="run one poll and print posts instead of sending them")
    ap.add_argument("--quorum", action="store_true", help="with --dry-run: include Notice of Possible Quorum entries")
    args = ap.parse_args()

    try:
        config = Config.from_env()
    except ConfigError as e:
        sys.exit(f"config error: {e}")

    logging.basicConfig(
        level=config.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    # The Azure SDK logs every request and response, headers included, at INFO.
    logging.getLogger("azure").setLevel(logging.WARNING)

    if args.dry_run or config.dry_run:
        sys.exit(asyncio.run(dry_run(args.quorum)))

    try:
        config.require_discord()
    except ConfigError as e:
        sys.exit(f"config error: {e}")

    from agendabot.bot import AgendaBot

    try:
        store = make_store(config)
    except ConfigError as e:
        sys.exit(f"config error: {e}")
    bot = AgendaBot(config, store)
    assert config.discord_token is not None
    bot.run(config.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
