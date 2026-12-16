"""The Discord client: polls dart.org on a timer and serves /agenda commands in every server."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

import aiohttp
import discord
from discord import app_commands

from agendabot.checks import check_setup
from agendabot.config import Config
from agendabot.publisher import DiscordPublisher
from agendabot.source import BOARD_PAGE_URL, DART_TZ, fetch_bytes, fetch_text, http_client
from agendabot.store import DEFAULT_TAG, GuildSettings, StateStore
from agendabot.sync import REMINDER_TIME, SyncResult, Syncer

log = logging.getLogger(__name__)

RETRY_MINUTES = 10
REMINDER_CHECK_MAX_SECONDS = 3600  # wake at least hourly, so a long sleep can't drift past 8 AM
NOT_SET_UP = "Not set up here yet. An admin can run `/agenda setup`."
NOT_ADMIN = "You need the Manage Server permission to do that."


def is_admin(interaction: discord.Interaction) -> bool:
    # Discord's own command permissions apply to the whole /agenda command, not to subcommands,
    # so admin-only subcommands check here.
    return interaction.permissions.manage_guild


def seconds_until_reminder(now: datetime) -> float:
    """Seconds from `now` (aware, America/Chicago) until the next 8 AM there."""
    target = datetime.combine(now.date(), REMINDER_TIME, DART_TZ)
    if target <= now:
        target = datetime.combine(now.date() + timedelta(days=1), REMINDER_TIME, DART_TZ)
    return target.timestamp() - now.timestamp()  # timestamps, so DST changes count right


class AgendaBot(discord.Client):
    def __init__(self, config: Config, store: StateStore) -> None:
        intents = discord.Intents.none()
        intents.guilds = True  # to see servers, forum channels and threads
        super().__init__(intents=intents)
        self.config = config
        self.store = store
        self.tree = app_commands.CommandTree(self)
        self.publisher = DiscordPublisher(self)
        self.syncer: Syncer | None = None
        self._http: aiohttp.ClientSession | None = None
        self._poll_task: asyncio.Task | None = None
        self._remind_task: asyncio.Task | None = None

    async def setup_hook(self) -> None:
        self._http = http = http_client()  # aiohttp sessions must be made inside the event loop
        self.syncer = Syncer(
            self.store,
            self.publisher,
            fetch_page=lambda: fetch_text(http, BOARD_PAGE_URL),
            fetch_pdf=lambda url: fetch_bytes(http, url),
        )
        self.tree.add_command(agenda_commands(self))
        await self.tree.sync()  # global commands, available in every server the bot is in
        self._poll_task = asyncio.create_task(self._poll_forever())
        self._remind_task = asyncio.create_task(self._remind_forever())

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

    async def _remind_forever(self) -> None:
        """Public comment reminders. Also checks at start-up, so a restart after 8 AM catches up."""
        await self.wait_until_ready()
        assert self.syncer is not None
        while not self.is_closed():
            ok = False
            try:
                ok = not (await self.syncer.send_reminders()).errors
            except Exception:
                log.exception("reminder check failed")
            if ok:
                wait = min(seconds_until_reminder(datetime.now(DART_TZ)) + 1, REMINDER_CHECK_MAX_SECONDS)
            else:
                wait = RETRY_MINUTES * 60
            await asyncio.sleep(wait)

    async def on_ready(self) -> None:
        log.info("logged in as %s; in %d server(s)", self.user, len(self.guilds))
        # Forget servers that removed the bot while it was offline.
        present = {g.id for g in self.guilds}
        for settings in await self.store.all_settings():
            if settings.guild_id not in present:
                log.info("no longer in server %s; deleting its settings", settings.guild_id)
                await self.store.delete_guild(settings.guild_id)

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        log.info("removed from server %s; deleting its settings", guild.id)
        await self.store.delete_guild(guild.id)

    async def close(self) -> None:
        for task in (self._poll_task, self._remind_task):
            if task:
                task.cancel()
        if self._http:
            await self._http.close()
        await self.store.close()
        await super().close()


def sync_summary(result: SyncResult) -> str:
    parts = []
    if result.created:
        parts.append(f"posted {len(result.created)} meeting day(s)")
    if result.updated:
        parts.append(f"updated {len(result.updated)}")
    if result.unchanged:
        parts.append(f"{len(result.unchanged)} already up to date")
    if parts:
        text = "Checked dart.org: " + ", ".join(parts) + "."
    elif not result.errors:
        text = "Checked dart.org: no upcoming meetings listed."
    else:
        text = "Checked dart.org."
    if result.errors:
        text += "\n⚠️ " + "\n⚠️ ".join(result.errors[:5])
    return text


def describe(settings: GuildSettings) -> str:
    role = f"<@&{settings.mention_role_id}>" if settings.mention_role_id else "nobody"
    comment = "@here" + (f" and <@&{settings.public_comment_role_id}>" if settings.public_comment_role_id else "")
    return (
        f"**Forum:** <#{settings.forum_channel_id}>\n"
        f"**Tag:** {settings.tag_name}\n"
        f"**Pings:** {role} when a new meeting day is posted\n"
        f"**Public comment reminder:** {comment} at 8 AM on meeting days\n"
        f"**Quorum notices:** {'posted' if settings.include_quorum_notices else 'skipped'}"
    )


def merge_settings(
    old: GuildSettings | None,
    guild_id: int,
    channel_id: int,
    role_id: int | None,
    remove_role: bool,
    quorum_notices: bool | None,
    tag: str | None,
    comment_role_id: int | None = None,
    remove_comment_role: bool = False,
) -> GuildSettings:
    """New settings from /agenda setup: options left out keep their current value."""
    return GuildSettings(
        guild_id=guild_id,
        forum_channel_id=channel_id,
        mention_role_id=_merge_role(old.mention_role_id if old else None, role_id, remove_role),
        public_comment_role_id=_merge_role(
            old.public_comment_role_id if old else None, comment_role_id, remove_comment_role
        ),
        include_quorum_notices=(
            quorum_notices if quorum_notices is not None else (old.include_quorum_notices if old else False)
        ),
        tag_name=tag or (old.tag_name if old else DEFAULT_TAG),
    )


def _merge_role(current: int | None, given: int | None, remove: bool) -> int | None:
    if remove:
        return None
    return given if given is not None else current


def agenda_commands(bot: AgendaBot) -> app_commands.Group:
    group = app_commands.Group(name="agenda", description="DART board and committee meeting agendas", guild_only=True)

    @group.command(name="setup", description="Choose where and how this server gets DART agenda posts")
    @app_commands.describe(
        channel="Forum channel to post meeting days in",
        role="Role to ping when a new meeting day is posted (keeps the current one if left out)",
        quorum_notices="Also post 'Notice of Possible Quorum' entries (default: no)",
        tag="Forum tag to put on posts (default: DART)",
        remove_role="Stop pinging a role",
        public_comment_role="Role to ping, with @here, in the 8 AM public comment reminder on meeting days",
        remove_public_comment_role="Stop pinging a role in the public comment reminder (@here stays)",
    )
    async def setup(
        interaction: discord.Interaction,
        channel: discord.ForumChannel,
        role: discord.Role | None = None,
        quorum_notices: bool | None = None,
        tag: app_commands.Range[str, 1, 20] | None = None,
        remove_role: bool = False,
        public_comment_role: discord.Role | None = None,
        remove_public_comment_role: bool = False,
    ) -> None:
        guild = interaction.guild
        assert guild is not None and bot.syncer is not None
        if not is_admin(interaction):
            await interaction.response.send_message(NOT_ADMIN, ephemeral=True)
            return
        if channel.is_media():
            await interaction.response.send_message("That's a media channel. Pick a forum channel.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)

        old = await bot.store.get_settings(guild.id)
        settings = merge_settings(
            old,
            guild.id,
            channel.id,
            role.id if role else None,
            remove_role,
            quorum_notices,
            tag,
            public_comment_role.id if public_comment_role else None,
            remove_public_comment_role,
        )
        check = check_setup(
            channel.permissions_for(guild.me),
            list(channel.available_tags),
            settings.tag_name,
            role,
            public_comment_role,
        )
        if not check.ok:
            await interaction.followup.send("Setup not saved.\n❌ " + "\n❌ ".join(check.problems), ephemeral=True)
            return

        await bot.store.put_settings(settings)
        moved = old is not None and old.forum_channel_id != channel.id
        if moved:
            await bot.store.clear_days(guild.id)  # upcoming days get fresh posts in the new forum
        log.info("server %s set up: %s", guild.id, settings)

        result = await bot.syncer.run(guild.id)
        saved = "✅ Saved." + (" Upcoming meeting days are posted again in the new forum." if moved else "")
        lines = [saved, describe(settings), *(f"⚠️ {w}" for w in check.warnings), sync_summary(result)]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @group.command(name="settings", description="Show this server's DART agenda settings")
    async def show_settings(interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        settings = await bot.store.get_settings(interaction.guild.id)
        await interaction.response.send_message(describe(settings) if settings else NOT_SET_UP, ephemeral=True)

    @group.command(name="disable", description="Stop posting DART agendas in this server")
    async def disable(interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        if not is_admin(interaction):
            await interaction.response.send_message(NOT_ADMIN, ephemeral=True)
            return
        await bot.store.delete_guild(interaction.guild.id)
        await interaction.response.send_message(
            "Stopped. Posts already made stay where they are. Run `/agenda setup` to start again.", ephemeral=True
        )

    @group.command(name="latest", description="Link to the post for the next DART meeting day")
    async def latest(interaction: discord.Interaction) -> None:
        guild = interaction.guild
        assert guild is not None
        if await bot.store.get_settings(guild.id) is None:
            await interaction.response.send_message(NOT_SET_UP, ephemeral=True)
            return
        today = datetime.now(DART_TZ).date().isoformat()
        days = await bot.store.days_from(guild.id, today)
        if not days:
            await interaction.response.send_message("No upcoming DART meetings are posted on dart.org right now.", ephemeral=True)
            return
        url = bot.publisher.post_url(guild.id, days[0].thread_id)
        await interaction.response.send_message(f"**{days[0].title}**\n{url}", ephemeral=True)

    @group.command(name="refresh", description="Check dart.org for agenda changes now")
    async def refresh(interaction: discord.Interaction) -> None:
        guild = interaction.guild
        assert guild is not None and bot.syncer is not None
        if not is_admin(interaction):
            await interaction.response.send_message(NOT_ADMIN, ephemeral=True)
            return
        if await bot.store.get_settings(guild.id) is None:
            await interaction.response.send_message(NOT_SET_UP, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(sync_summary(await bot.syncer.run(guild.id)), ephemeral=True)

    return group
