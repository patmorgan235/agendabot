"""One poll: read dart.org, then create or update one forum post per upcoming meeting day."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime

from agendabot.agenda_pdf import parse_agenda_pdf
from agendabot.config import Config
from agendabot.models import MeetingDay, ParsedAgenda
from agendabot.publisher import MessageGone, PostGone, Publisher
from agendabot.render import added_notice, render_day
from agendabot.source import DART_TZ, group_by_day, parse_meetings, select_upcoming
from agendabot.store import DayState, StateStore

log = logging.getLogger(__name__)

# Bump when rendering changes, so existing posts get re-rendered once.
RENDER_VERSION = "1"
# Stored instead of a fingerprint when an agenda PDF failed, so the next poll tries again.
RETRY = "retry"
PDF_CACHE_SIZE = 64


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


class Syncer:
    def __init__(
        self,
        config: Config,
        store: StateStore,
        publisher: Publisher,
        fetch_page: Callable[[], Awaitable[str]],
        fetch_pdf: Callable[[str], Awaitable[bytes]],
        today: Callable[[], date] = lambda: datetime.now(DART_TZ).date(),
    ) -> None:
        self.config = config
        self.store = store
        self.publisher = publisher
        self._fetch_page = fetch_page
        self._fetch_pdf = fetch_pdf
        self._today = today
        self._lock = asyncio.Lock()
        self._pdf_cache: OrderedDict[str, ParsedAgenda] = OrderedDict()

    async def run(self) -> SyncResult:
        """Run one poll. Concurrent calls (poll loop + /agenda refresh) wait their turn."""
        async with self._lock:
            return await self._run()

    async def _run(self) -> SyncResult:
        result = SyncResult()
        try:
            html = await self._fetch_page()
            meetings = parse_meetings(html)
        except Exception as e:  # network error, Cloudflare challenge, page redesign
            log.exception("couldn't read the DART meetings page")
            result.errors.append(f"meetings page: {e}")
            return result

        upcoming = select_upcoming(meetings, self._today(), self.config.include_quorum_notices)
        for day in group_by_day(upcoming):
            try:
                outcome = await self._sync_day(day)
            except Exception as e:
                log.exception("failed to sync %s", day.key)
                result.errors.append(f"{day.key}: {e}")
                continue
            getattr(result, outcome).append(day.key)
        log.info("sync done: %s", result.summary())
        return result

    def _fingerprint(self, day: MeetingDay) -> str:
        return f"{RENDER_VERSION}:{self.config.mention_role_id or ''}:{day.fingerprint()}"

    async def _sync_day(self, day: MeetingDay) -> str:
        state = await self.store.get(day.key)
        fingerprint = self._fingerprint(day)
        if state and state.fingerprint == fingerprint:
            return "unchanged"

        agendas, complete = await self._load_agendas(day)
        post = render_day(day, agendas, self.config.mention_role_id)
        hashes = [_hash(m) for m in post.messages]
        stored_fp = fingerprint if complete else RETRY

        if state is not None:
            try:
                await self._update(state, day, post.title, post.messages, hashes)
                state.fingerprint = stored_fp
                await self.store.put(state)
                return "updated"
            except PostGone:
                log.warning("post for %s was deleted; creating a new one", day.key)

        thread_id, ids = await self.publisher.create_post(post.title, post.messages, self.config.mention_role_id)
        await self.store.put(
            DayState(
                day_key=day.key,
                thread_id=thread_id,
                title=post.title,
                message_ids=ids,
                message_hashes=hashes,
                meeting_keys=[m.key for m in day.meetings],
                fingerprint=stored_fp,
            )
        )
        log.info("created post for %s: %s", day.key, post.title)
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


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]
