"""Where posts go: Discord, or stdout for a dry run.

The sync logic only talks to the Publisher protocol, so it can be tested without Discord.
"""

from __future__ import annotations

import itertools
import logging
from dataclasses import dataclass
from typing import Protocol

import discord

log = logging.getLogger(__name__)

ARCHIVE_MINUTES = 10080  # 7 days, Discord's maximum


class PostGone(Exception):
    """The forum post (thread) no longer exists, e.g. a moderator deleted it."""


class MessageGone(Exception):
    """One message in the post no longer exists."""


class ForumUnavailable(Exception):
    """The configured forum channel is gone or the bot can't post in it."""


@dataclass(frozen=True)
class Target:
    """Where a server's posts go."""

    guild_id: int
    forum_channel_id: int
    tag_name: str
    ping_role_id: int | None


class Publisher(Protocol):
    async def create_post(self, target: Target, title: str, messages: list[str]) -> tuple[int, list[int]]:
        """Create a forum post. Returns (thread id, message ids); the first message is the starter."""
        ...

    async def edit_message(self, thread_id: int, message_id: int, content: str) -> None: ...
    async def send_message(self, thread_id: int, content: str) -> int: ...
    async def send_ping(self, thread_id: int, content: str, role_id: int | None) -> int:
        """Send a message that pings @here and, if given, the role."""
        ...

    async def delete_message(self, thread_id: int, message_id: int) -> None: ...
    async def rename_post(self, thread_id: int, title: str) -> None: ...
    def post_url(self, guild_id: int, thread_id: int) -> str: ...


class DryRunPublisher:
    """Prints what would be posted. Ids are fake."""

    def __init__(self, out=print) -> None:
        self._ids = itertools.count(1000)
        self._out = out

    async def create_post(self, target, title, messages):
        thread_id = next(self._ids)
        ping = f"  (pings role {target.ping_role_id})" if target.ping_role_id else ""
        self._out(f"\n{'#' * 80}\nCREATE POST {thread_id} in forum {target.forum_channel_id} [{target.tag_name}]: {title}{ping}")
        ids = [thread_id]
        self._out(f"--- message 1 ({len(messages[0])} chars) ---\n{messages[0]}")
        for i, m in enumerate(messages[1:], 2):
            ids.append(next(self._ids))
            self._out(f"--- message {i} ({len(m)} chars) ---\n{m}")
        return thread_id, ids

    async def edit_message(self, thread_id, message_id, content):
        self._out(f"EDIT {thread_id}/{message_id} ({len(content)} chars)\n{content}")

    async def send_message(self, thread_id, content):
        mid = next(self._ids)
        self._out(f"SEND {thread_id}/{mid} ({len(content)} chars)\n{content}")
        return mid

    async def send_ping(self, thread_id, content, role_id):
        mid = next(self._ids)
        self._out(f"PING {thread_id}/{mid} (@here, role {role_id})\n{content}")
        return mid

    async def delete_message(self, thread_id, message_id):
        self._out(f"DELETE {thread_id}/{message_id}")

    async def rename_post(self, thread_id, title):
        self._out(f"RENAME {thread_id}: {title}")

    def post_url(self, guild_id, thread_id):
        return f"dry-run://{guild_id}/{thread_id}"


class DiscordPublisher:
    def __init__(self, client: discord.Client) -> None:
        self._client = client

    async def forum(self, channel_id: int) -> discord.ForumChannel:
        channel = self._client.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self._client.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden):
                raise ForumUnavailable(f"forum channel {channel_id} not found or not visible to the bot") from None
        if not isinstance(channel, discord.ForumChannel):
            raise ForumUnavailable(f"channel {channel_id} is not a forum channel")
        return channel

    async def ensure_tag(self, forum: discord.ForumChannel, name: str) -> discord.ForumTag | None:
        """The forum's tag with this name, created if missing and allowed. None if it can't be had."""
        for tag in forum.available_tags:
            if tag.name.casefold() == name.casefold():
                return tag
        try:
            tag = await forum.create_tag(name=name, reason="agendabot forum tag")
            log.info("created forum tag %r in %s", name, forum.id)
            return tag
        except discord.Forbidden:
            log.warning("forum %s has no %r tag and I can't create it (needs Manage Channels)", forum.id, name)
            return None

    async def create_post(self, target, title, messages):
        forum = await self.forum(target.forum_channel_id)
        tag = await self.ensure_tag(forum, target.tag_name)
        mentions = (
            discord.AllowedMentions(everyone=False, users=False, roles=[discord.Object(target.ping_role_id)])
            if target.ping_role_id
            else discord.AllowedMentions.none()
        )
        try:
            created = await forum.create_thread(
                name=title,
                content=messages[0],
                applied_tags=[tag] if tag else [],
                allowed_mentions=mentions,
                suppress_embeds=True,
                auto_archive_duration=ARCHIVE_MINUTES,
            )
        except discord.Forbidden as e:
            raise ForumUnavailable(f"can't post in forum {forum.id}: {e.text}") from None
        thread = created.thread
        ids = [created.message.id]
        for content in messages[1:]:
            msg = await thread.send(content, allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True)
            ids.append(msg.id)
        return thread.id, ids

    async def _thread(self, thread_id: int) -> discord.Thread:
        thread = self._client.get_channel(thread_id)
        if thread is None:
            try:
                thread = await self._client.fetch_channel(thread_id)
            except (discord.NotFound, discord.Forbidden):
                raise PostGone(thread_id) from None
        if not isinstance(thread, discord.Thread):
            raise PostGone(thread_id)
        if thread.archived:
            # Archived threads can't be edited; unarchive so updates land.
            thread = await thread.edit(archived=False)
        return thread

    async def edit_message(self, thread_id, message_id, content):
        thread = await self._thread(thread_id)
        try:
            await thread.get_partial_message(message_id).edit(
                content=content, allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.NotFound:
            if message_id == thread_id:  # the starter message is gone, so is the post
                raise PostGone(thread_id) from None
            raise MessageGone(message_id) from None

    async def send_message(self, thread_id, content):
        thread = await self._thread(thread_id)
        msg = await thread.send(content, allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True)
        return msg.id

    async def send_ping(self, thread_id, content, role_id):
        thread = await self._thread(thread_id)
        # everyone=True allows the @here in the content; there is no @everyone in it.
        mentions = discord.AllowedMentions(
            everyone=True, users=False, roles=[discord.Object(role_id)] if role_id else False
        )
        msg = await thread.send(content, allowed_mentions=mentions, suppress_embeds=True)
        return msg.id

    async def delete_message(self, thread_id, message_id):
        thread = await self._thread(thread_id)
        try:
            await thread.get_partial_message(message_id).delete()
        except discord.NotFound:
            pass

    async def rename_post(self, thread_id, title):
        thread = await self._thread(thread_id)
        await thread.edit(name=title)

    def post_url(self, guild_id, thread_id):
        return f"https://discord.com/channels/{guild_id}/{thread_id}"
