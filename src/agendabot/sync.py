"""One poll: read dart.org, then create or update one forum post per upcoming meeting day, per server."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from agendabot.agenda_pdf import parse_agenda_pdf
from agendabot.models import MeetingDay, ParsedAgenda
from agendabot.publisher import ForumUnavailable, MessageGone, PostGone, Publisher, Target
from agendabot.render import SIGNUP_OPENS, added_notice, public_comment_reminder, render_day, takes_public_comment
from agendabot.source import DART_TZ, group_by_day, parse_meetings, select_upcoming
from agendabot.store import DayState, StateStore

log = logging.getLogger(__name__)

# Bump when rendering changes, so existing posts get re-rendered once.
RENDER_VERSION = "3"
# Stored instead of a fingerprint when an agenda PDF failed, so the next poll tries again.
RETRY = "retry"
PDF_CACHE_SIZE = 64
REMINDER_TIME = SIGNUP_OPENS  # the reminder goes out when sign-up opens


@dataclass
class SyncResult:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"{len(self.created)} created", f"{len(self.updated)} updated", f"{len(self.unchanged)} unchanged"]
        if self.errors:
            parts.append(f"{len(self.errors)} error(s)")
        return ", ".join(parts)


@dataclass
class ReminderResult:
    sent: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class Syncer:
    def __init__(
        self,
        store: StateStore,
        publisher: Publisher,
        fetch_page: Callable[[], Awaitable[str]],
        fetch_pdf: Callable[[str], Awaitable[bytes]],
        today: Callable[[], date] = lambda: datetime.now(DART_TZ).date(),
        now: Callable[[], datetime] = lambda: datetime.now(DART_TZ),
    ) -> None:
        self.store = store
        self.publisher = publisher
        self._fetch_page = fetch_page
        self._fetch_pdf = fetch_pdf
        self._today = today
        self._now = now
        self._lock = asyncio.Lock()
        self._pdf_cache: OrderedDict[str, ParsedAgenda] = OrderedDict()

    async def run(self, guild_id: int | None = None) -> SyncResult:
        """Run one poll for every configured server, or just one.

        dart.org is read once per poll; each agenda PDF once per version. Concurrent calls
        (poll loop, /agenda refresh, /agenda setup) wait their turn.
        """
        async with self._lock:
            return await self._run(guild_id)

    async def _run(self, guild_id: int | None) -> SyncResult:
        result = SyncResult()
        if guild_id is None:
            guilds = await self.store.all_settings()
        else:
            one = await self.store.get_settings(guild_id)
            guilds = [one] if one else []
        if not guilds:
            log.info("no servers are set up; nothing to do")
            return result

        try:
            html = await self._fetch_page()
            meetings = parse_meetings(html)
        except Exception as e:  # network error, Cloudflare challenge, page redesign
            log.exception("couldn't read the DART meetings page")
            result.errors.append(f"meetings page: {e}")
            return result

        upcoming = select_upcoming(meetings, self._today(), include_quorum_notices=True)
        for settings in guilds:
            target = Target(
                guild_id=settings.guild_id,
                forum_channel_id=settings.forum_channel_id,
                tag_name=settings.tag_name,
                ping_role_id=settings.mention_role_id,
            )
            wanted = [m for m in upcoming if settings.include_quorum_notices or not m.is_quorum_notice]
            for day in group_by_day(wanted):
                label = f"{settings.guild_id}/{day.key}"
                try:
                    outcome = await self._sync_day(target, day)
                except ForumUnavailable as e:
                    log.error("server %s: %s", settings.guild_id, e)
                    result.errors.append(f"{label}: {e}")
                    break  # the rest of this server's days would fail the same way
                except Exception as e:
                    log.exception("failed to sync %s", label)
                    result.errors.append(f"{label}: {e}")
                    continue
                getattr(result, outcome).append(label)
        log.info("sync done: %s", result.summary())
        return result

    @staticmethod
    def _fingerprint(target: Target, day: MeetingDay) -> str:
        return f"{RENDER_VERSION}:{target.ping_role_id or ''}:{day.fingerprint()}"

    async def _sync_day(self, target: Target, day: MeetingDay) -> str:
        state = await self.store.get_day(target.guild_id, day.key)
        fingerprint = self._fingerprint(target, day)
        if state and state.fingerprint == fingerprint:
            return "unchanged"

        agendas, complete = await self._load_agendas(day)
        post = render_day(day, agendas, target.ping_role_id)
        hashes = [_hash(m) for m in post.messages]
        stored_fp = fingerprint if complete else RETRY

        if state is not None:
            try:
                await self._update(state, day, post.title, post.messages, hashes)
                state.fingerprint = stored_fp
                state.remind_until = remind_until(day)
                await self.store.put_day(target.guild_id, state)
                return "updated"
            except PostGone:
                log.warning("post for %s in server %s was deleted; creating a new one", day.key, target.guild_id)

        thread_id, ids = await self.publisher.create_post(target, post.title, post.messages)
        await self.store.put_day(
            target.guild_id,
            DayState(
                day_key=day.key,
                thread_id=thread_id,
                title=post.title,
                message_ids=ids,
                message_hashes=hashes,
                meeting_keys=[m.key for m in day.meetings],
                fingerprint=stored_fp,
                remind_until=remind_until(day),
                # A post recreated on the meeting day doesn't ping again.
                reminder_sent=state.reminder_sent if state else False,
            ),
        )
        log.info("created post for %s in server %s: %s", day.key, target.guild_id, post.title)
        return "created"

    async def _update(self, state: DayState, day: MeetingDay, title: str, messages: list[str], hashes: list[str]) -> None:
        """Make the existing post match: edit in place, append if it grew, delete if it shrank."""
        p = self.publisher
        if state.title != title:
            await p.rename_post(state.thread_id, title)
            state.title = title

        ids, old_hashes = list(state.message_ids), list(state.message_hashes)
        for i, (content, h) in enumerate(zip(messages, hashes)):
            if i < len(ids):
                if old_hashes[i] == h:
                    continue
                try:
                    await p.edit_message(state.thread_id, ids[i], content)
                except MessageGone:
                    log.warning("message %s in %s is gone; resending it at the end", ids[i], day.key)
                    ids[i] = await p.send_message(state.thread_id, content)
                old_hashes[i] = h
            else:
                ids.append(await p.send_message(state.thread_id, content))
                old_hashes.append(h)
        for extra in ids[len(messages):]:
            await p.delete_message(state.thread_id, extra)
        state.message_ids, state.message_hashes = ids[: len(messages)], old_hashes[: len(messages)]

        added = [m for m in day.meetings if m.key not in state.meeting_keys]
        if added:
            await p.send_message(state.thread_id, added_notice(added))
        state.meeting_keys = [m.key for m in day.meetings]
        log.info("updated post for %s", day.key)

    async def send_reminders(self) -> ReminderResult:
        """From 8 AM on a meeting day, post the public comment reminder in that day's thread, once
        per server. Skipped once the day's last meeting has started (say, after an outage)."""
        result = ReminderResult()
        now = self._now()
        if now.time() < REMINDER_TIME:
            return result
        today = now.date().isoformat()
        async with self._lock:  # sync rewrites day state too
            for settings in await self.store.all_settings():
                label = f"{settings.guild_id}/{today}"
                state = await self.store.get_day(settings.guild_id, today)
                if state is None or state.reminder_sent or state.remind_until is None:
                    continue
                if now >= datetime.fromisoformat(state.remind_until):
                    continue
                role = settings.public_comment_role_id
                try:
                    await self.publisher.send_ping(state.thread_id, public_comment_reminder(role), role)
                except PostGone:
                    # The next poll recreates the post; the reminder goes out after that.
                    log.warning("post for %s in server %s is gone; reminder waits", today, settings.guild_id)
                    continue
                except Exception as e:
                    log.exception("couldn't send the public comment reminder for %s", label)
                    result.errors.append(f"{label}: {e}")
                    continue
                state.reminder_sent = True
                await self.store.put_day(settings.guild_id, state)
                result.sent.append(label)
                log.info("sent public comment reminder for %s", label)
        return result

    async def _load_agendas(self, day: MeetingDay) -> tuple[dict[str, ParsedAgenda], bool]:
        """Parse each meeting's agenda PDF. Returns (agendas by meeting key, whether all succeeded)."""
        agendas: dict[str, ParsedAgenda] = {}
        complete = True
        for m in day.meetings:
            if not m.agenda:
                continue
            url = m.agenda.url  # includes DART's version parameter, so a re-upload is a new URL
            if url in self._pdf_cache:
                self._pdf_cache.move_to_end(url)
                agendas[m.key] = self._pdf_cache[url]
                continue
            try:
                pdf = await self._fetch_pdf(url)
                parsed = await asyncio.to_thread(parse_agenda_pdf, pdf)
            except Exception:
                log.exception("couldn't read agenda PDF for %s (%s)", m.key, url)
                complete = False
                continue
            self._pdf_cache[url] = parsed
            if len(self._pdf_cache) > PDF_CACHE_SIZE:
                self._pdf_cache.popitem(last=False)
            agendas[m.key] = parsed
        return agendas, complete


def remind_until(day: MeetingDay) -> str | None:
    """See DayState.remind_until. Without a start time for every meeting, the end of the day."""
    if not takes_public_comment(day):
        return None
    meetings = [m for m in day.meetings if not m.is_quorum_notice]
    starts = [m.start for m in meetings if m.start]
    if len(starts) < len(meetings):
        return datetime.combine(day.meeting_date + timedelta(days=1), time(0), DART_TZ).isoformat()
    return max(starts).isoformat()


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]
