"""The Discord client: polls dart.org on a timer and serves /agenda commands."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import aiohttp
import discord
from discord import app_commands

from agendabot.config import Config
from agendabot.publisher import DiscordPublisher
from agendabot.source import BOARD_PAGE_URL, DART_TZ, fetch_bytes, fetch_text, http_client
from agendabot.store import StateStore
from agendabot.sync import Syncer

log = logging.getLogger(__name__)

RETRY_MINUTES = 10


class AgendaBot(discord.Client):
    def __init__(self, config: Config, store: StateStore) -> None:
        intents = discord.Intents.none()
        intents.guilds = True  # to see the forum channel and its threads
        super().__init__(intents=intents)
        self.config = config
        self.store = store
        self.tree = app_commands.CommandTree(self)
        self.syncer: Syncer | None = None
        self.publisher: DiscordPublisher | None = None
        self._http: aiohttp.ClientSession | None = None
        self._poll_task: asyncio.Task | None = None

    async def setup_hook(self) -> None:
        assert self.config.forum_channel_id is not None
        self._http = http = http_client()  # aiohttp sessions must be made inside the event loop
        self.publisher = DiscordPublisher(self, self.config.forum_channel_id, self.config.forum_tag_name)
        await self.publisher.setup()
        self.syncer = Syncer(
            self.config,
            self.store,
            self.publisher,
            fetch_page=lambda: fetch_text(http, BOARD_PAGE_URL),
            fetch_pdf=lambda url: fetch_bytes(http, url),
        )

        self.tree.add_command(_agenda_commands(self))
        guild = self.publisher.forum.guild
        self.tree.copy_global_to(guild=guild)  # guild commands show up immediately
        await self.tree.sync(guild=guild)
        log.info("slash commands synced to guild %s", guild.id)

        self._poll_task = asyncio.create_task(self._poll_forever())

    async def _poll_forever(self) -> None:
        await self.wait_until_ready()
        assert self.syncer is not None
        while not self.is_closed():
            ok = False
            try:
                ok = not (await self.syncer.run()).errors
            except Exception:
                log.exception("poll failed")
            # After a failure (dart.org down, Azure permissions still propagating), retry sooner.
            minutes = self.config.poll_minutes if ok else min(self.config.poll_minutes, RETRY_MINUTES)
            await asyncio.sleep(minutes * 60)

    async def on_ready(self) -> None:
        log.info("logged in as %s; posting to forum %s", self.user, self.config.forum_channel_id)

    async def close(self) -> None:
        if self._poll_task:
            self._poll_task.cancel()
        if self._http:
            await self._http.close()
        await self.store.close()
        await super().close()


def _agenda_commands(bot: AgendaBot) -> app_commands.Group:
    group = app_commands.Group(name="agenda", description="DART board and committee meeting agendas")

    @group.command(name="latest", description="Link to the post for the next DART meeting day")
    async def latest(interaction: discord.Interaction) -> None:
        today = datetime.now(DART_TZ).date().isoformat()
        days = await bot.store.days_from(today)
        if not days and bot.syncer:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await bot.syncer.run()
            days = await bot.store.days_from(today)
            send = interaction.followup.send
        else:
            send = interaction.response.send_message
        if not days:
            await send("No upcoming DART meetings are posted on dart.org right now.", ephemeral=True)
            return
        day = days[0]
        assert bot.publisher is not None
        await send(f"**{day.title}**\n{bot.publisher.post_url(day.thread_id)}", ephemeral=True)

    @group.command(name="refresh", description="Check dart.org for agenda changes now")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def refresh(interaction: discord.Interaction) -> None:
        assert bot.syncer is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await bot.syncer.run()
        text = f"Checked dart.org: {result.summary()}."
        if result.errors:
            text += "\n" + "\n".join(f"• {e}" for e in result.errors[:5])
        await interaction.followup.send(text, ephemeral=True)

    return group
