"""Where posts go: Discord, or stdout for a dry run.

The sync logic only talks to the Publisher protocol, so it can be tested without Discord.
"""

from __future__ import annotations

import itertools
import logging
from typing import Protocol

import discord

log = logging.getLogger(__name__)

ARCHIVE_MINUTES = 10080  # 7 days, Discord's maximum


class PostGone(Exception):
    """The forum post (thread) no longer exists, e.g. a moderator deleted it."""


class MessageGone(Exception):
    """One message in the post no longer exists."""


class Publisher(Protocol):
    async def create_post(self, title: str, messages: list[str], ping_role_id: int | None) -> tuple[int, list[int]]:
        """Create a forum post. Returns (thread id, message ids); the first message is the starter."""
        ...

    async def edit_message(self, thread_id: int, message_id: int, content: str) -> None: ...
    async def send_message(self, thread_id: int, content: str) -> int: ...
    async def delete_message(self, thread_id: int, message_id: int) -> None: ...
    async def rename_post(self, thread_id: int, title: str) -> None: ...
    def post_url(self, thread_id: int) -> str: ...


class DryRunPublisher:
    """Prints what would be posted. Ids are fake."""

    def __init__(self, out=print) -> None:
        self._ids = itertools.count(1000)
        self._out = out

    async def create_post(self, title, messages, ping_role_id):
        thread_id = next(self._ids)
        self._out(f"\n{'#' * 80}\nCREATE POST {thread_id}: {title}" + (f"  (pings role {ping_role_id})" if ping_role_id else ""))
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

    async def delete_message(self, thread_id, message_id):
        self._out(f"DELETE {thread_id}/{message_id}")

    async def rename_post(self, thread_id, title):
        self._out(f"RENAME {thread_id}: {title}")

    def post_url(self, thread_id):
        return f"dry-run://thread/{thread_id}"


class DiscordPublisher:
    def __init__(self, client: discord.Client, forum_channel_id: int, tag_name: str) -> None:
        self._client = client
        self._forum_id = forum_channel_id
        self._tag_name = tag_name
        self._forum: discord.ForumChannel | None = None
        self._tag: discord.ForumTag | None = None

    @property
    def forum(self) -> discord.ForumChannel:
        if self._forum is None:
            raise RuntimeError("DiscordPublisher.setup() has not run")
        return self._forum

    async def setup(self) -> None:
        channel = self._client.get_channel(self._forum_id) or await self._client.fetch_channel(self._forum_id)
        if not isinstance(channel, discord.ForumChannel):
            raise RuntimeError(f"channel {self._forum_id} is not a forum channel (it is {type(channel).__name__})")
        self._forum = channel
        self._tag = await self._ensure_tag()

    async def _ensure_tag(self) -> discord.ForumTag | None:
        for tag in self.forum.available_tags:
            if tag.name.casefold() == self._tag_name.casefold():
                return tag
        try:
            tag = await self.forum.create_tag(name=self._tag_name, reason="agendabot forum tag")
            log.info("created forum tag %r", self._tag_name)
            return tag
        except discord.Forbidden:
            log.warning(
                "forum tag %r doesn't exist and I can't create it (needs Manage Channels); "
                "posting without a tag. Create the tag by hand to fix this.",
                self._tag_name,
            )
            return None

    async def create_post(self, title, messages, ping_role_id):
        mentions = (
            discord.AllowedMentions(everyone=False, users=False, roles=[discord.Object(ping_role_id)])
            if ping_role_id
            else discord.AllowedMentions.none()
        )
        created = await self.forum.create_thread(
            name=title,
            content=messages[0],
            applied_tags=[self._tag] if self._tag else [],
            allowed_mentions=mentions,
            suppress_embeds=True,
            auto_archive_duration=ARCHIVE_MINUTES,
        )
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
            except discord.NotFound:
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

    async def delete_message(self, thread_id, message_id):
        thread = await self._thread(thread_id)
        try:
            await thread.get_partial_message(message_id).delete()
        except discord.NotFound:
            pass

    async def rename_post(self, thread_id, title):
        thread = await self._thread(thread_id)
        await thread.edit(name=title)

    def post_url(self, thread_id):
        return f"https://discord.com/channels/{self.forum.guild.id}/{thread_id}"
