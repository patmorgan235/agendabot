import itertools
import json
from datetime import date, datetime
from pathlib import Path

import pytest

from agendabot.publisher import ForumUnavailable, MessageGone, PostGone
from agendabot.source import DART_TZ, extract_meeting_rows
from agendabot.store import GuildSettings, MemoryStore
from agendabot.sync import RETRY, Syncer

FIXTURES = Path(__file__).parent / "fixtures"
DEC8 = date(2026, 12, 8)
AUDIT = "2026-12-08 Audit Committee Meeting"
BOARD = "2026-12-08 DART Board of Directors Meeting"
TRNI = "2026-12-08 Notice of DART Board Possible Quorum at City of Dallas TRNI Meeting"
GUILD = 10


class FakeDiscord:
    """Records forum posts the way Discord would show them."""

    def __init__(self):
        self._ids = itertools.count(1)
        self.threads: dict[int, dict] = {}  # id -> {"title", "messages": {id: content}, "pinged", "forum", ...}
        self.calls: list[tuple] = []
        self.missing_forums: set[int] = set()
        self.pings: list[tuple] = []

    async def create_post(self, target, title, messages):
        if target.forum_channel_id in self.missing_forums:
            raise ForumUnavailable(f"forum channel {target.forum_channel_id} not found")
        tid = next(self._ids)
        self.threads[tid] = {
            "title": title,
            "messages": {tid: messages[0]},
            "pinged": target.ping_role_id,
            "forum": target.forum_channel_id,
            "guild": target.guild_id,
            "tag": target.tag_name,
        }
        ids = [tid]
        for m in messages[1:]:
            mid = next(self._ids)
            self.threads[tid]["messages"][mid] = m
            ids.append(mid)
        self.calls.append(("create", tid))
        return tid, ids

    def _thread(self, tid):
        if tid not in self.threads:
            raise PostGone(tid)
        return self.threads[tid]

    async def edit_message(self, tid, mid, content):
        t = self._thread(tid)
        if mid not in t["messages"]:
            raise MessageGone(mid)
        t["messages"][mid] = content
        self.calls.append(("edit", mid))

    async def send_message(self, tid, content):
        mid = next(self._ids)
        self._thread(tid)["messages"][mid] = content
        self.calls.append(("send", mid))
        return mid

    async def send_ping(self, tid, content, role_id):
        mid = await self.send_message(tid, content)
        self.pings.append((tid, content, role_id))
        return mid

    async def delete_message(self, tid, mid):
        self._thread(tid)["messages"].pop(mid, None)
        self.calls.append(("delete", mid))

    async def rename_post(self, tid, title):
        self._thread(tid)["title"] = title
        self.calls.append(("rename", tid))

    def post_url(self, guild_id, tid):
        return f"fake://{guild_id}/{tid}"

    def shown(self, tid):
        """Messages in display order."""
        return [c for _, c in sorted(self.threads[tid]["messages"].items())]


class FakeSource:
    """Serves a meetings page built from chosen archive rows, and fixture PDFs by URL."""

    def __init__(self):
        rows = extract_meeting_rows((FIXTURES / "archive_page.html").read_text(encoding="utf-8"))
        self.all_rows = [r for r in rows if r["meetingDate"].startswith("2026-12-08")]
        self.rows = []
        self.fail_pdfs = False
        self.fail_page = False
        self.pdf_fetches = 0

    def use(self, *titles, drop_presentations=0):
        self.rows = [r for r in self.all_rows if r["title"] in titles]
        for _ in range(drop_presentations):
            self.rows.pop()

    async def page(self):
        if self.fail_page:
            raise RuntimeError("Cloudflare says no")
        return f"<script>var data = {json.dumps(self.rows)};</script>"

    async def pdf(self, url):
        self.pdf_fetches += 1
        if self.fail_pdfs:
            raise RuntimeError("timeout")
        for fragment, fixture in PDFS.items():
            if fragment in url:
                return (FIXTURES / fixture).read_bytes()
        raise RuntimeError(f"no fixture for {url}")


PDFS = {
    "2026-12-08-audit-committee-agenda": "2026-12-08-audit-committee-meeting.pdf",
    "2026-12-08-dart-board-of-directors-meeting-agenda": "2026-12-08-dart-board-of-directors-meeting.pdf",
    "trni": "2026-12-08-notice-of-dart-board-possible-quorum-at-city-of-dallas-trni.pdf",
}


@pytest.fixture
def env():
    source, discord, store = FakeSource(), FakeDiscord(), MemoryStore()

    def make(now=None, **settings):
        """A Syncer with one server set up (forum 20, pinging role 42) unless overridden."""
        s = {"guild_id": GUILD, "forum_channel_id": 20, "mention_role_id": 42, **settings}
        store._settings[s["guild_id"]] = GuildSettings(**s).to_json()
        clock = {"now": now or datetime(2026, 12, 8, 7, 0, tzinfo=DART_TZ)}
        syncer = Syncer(store, discord, source.page, source.pdf, today=lambda: DEC8, now=lambda: clock["now"])
        syncer.clock = clock  # tests move the time with syncer.clock["now"] = ...
        return syncer

    return source, discord, store, make


def _only_thread(discord):
    (tid,) = discord.threads
    return tid


async def test_first_poll_creates_one_post_per_day(env):
    source, discord, store, make = env
    source.use(AUDIT, BOARD)
    result = await make().run()

    assert result.created == ["10/2026-12-08"] and not result.errors
    tid = _only_thread(discord)
    thread = discord.threads[tid]
    assert thread["title"] == "DART Meetings – Tue, Dec 8, 2026"
    assert thread["pinged"] == 42
    assert (thread["forum"], thread["guild"], thread["tag"]) == (20, GUILD, "DART")
    shown = discord.shown(tid)
    assert shown[0].startswith("<@&42>\n📅 **Tuesday, December 8, 2026** · 2 meetings")
    assert shown[1].startswith("## 2:30 PM · Audit Committee")
    assert any(m.startswith("## 6:15 PM · Board of Directors") for m in shown)
    state = (await store.get_day(GUILD, "2026-12-08"))
    assert state.message_ids == sorted(thread["messages"])
    assert state.meeting_keys == ["2026-12-08:audit-committee-meeting", "2026-12-08:dart-board-of-directors-meeting"]


async def test_second_poll_changes_nothing(env):
    source, discord, store, make = env
    source.use(AUDIT, BOARD)
    syncer = make()
    await syncer.run()
    discord.calls.clear()
    fetches = source.pdf_fetches

    result = await syncer.run()
    assert result.unchanged == ["10/2026-12-08"]
    assert discord.calls == []
    assert source.pdf_fetches == fetches


async def test_new_presentation_edits_only_that_message(env):
    source, discord, store, make = env
    source.use(AUDIT, drop_presentations=1)  # item 5's presentation not posted yet
    syncer = make()
    await syncer.run()
    tid = _only_thread(discord)
    assert "item-5" not in "".join(discord.shown(tid))
    discord.calls.clear()

    source.use(AUDIT)
    result = await syncer.run()
    assert result.updated == ["10/2026-12-08"]
    assert [c[0] for c in discord.calls] == ["edit"]  # one message edited, no notice, no ping
    assert "%28item-5%29" in "".join(discord.shown(tid))


async def test_meeting_added_to_day(env):
    source, discord, store, make = env
    source.use(AUDIT)
    syncer = make()
    await syncer.run()
    tid = _only_thread(discord)
    assert discord.threads[tid]["title"] == "Audit Committee Meeting – Tue, Dec 8, 2026"

    source.use(AUDIT, BOARD)
    result = await syncer.run()
    assert result.updated == ["10/2026-12-08"]
    assert discord.threads[tid]["title"] == "DART Meetings – Tue, Dec 8, 2026"
    assert len(discord.threads) == 1  # same post, not a new one

    state = (await store.get_day(GUILD, "2026-12-08"))
    tracked = [discord.threads[tid]["messages"][i] for i in state.message_ids]
    assert tracked[1].startswith("## 2:30 PM · Audit Committee")
    assert tracked[2].startswith("## 6:15 PM · Board of Directors")
    notices = [m for m in discord.shown(tid) if m.startswith("🆕")]
    assert notices == ["🆕 Added: Board of Directors agenda"]


async def test_meeting_removed_from_day(env):
    source, discord, store, make = env
    source.use(AUDIT, BOARD)
    syncer = make()
    await syncer.run()
    tid = _only_thread(discord)

    source.use(AUDIT)
    await syncer.run()
    shown = discord.shown(tid)
    assert not any("Board of Directors" in m for m in shown[1:])
    assert (await store.get_day(GUILD, "2026-12-08")).message_ids == sorted(discord.threads[tid]["messages"])
    assert discord.threads[tid]["title"] == "Audit Committee Meeting – Tue, Dec 8, 2026"


async def test_deleted_post_is_recreated(env):
    source, discord, store, make = env
    source.use(AUDIT, drop_presentations=1)
    syncer = make()
    await syncer.run()
    old = _only_thread(discord)
    del discord.threads[old]

    source.use(AUDIT)
    result = await syncer.run()
    assert result.created == ["10/2026-12-08"]
    new = _only_thread(discord)
    assert new != old
    assert (await store.get_day(GUILD, "2026-12-08")).thread_id == new


async def test_deleted_message_is_resent(env):
    source, discord, store, make = env
    source.use(AUDIT, drop_presentations=1)
    syncer = make()
    await syncer.run()
    tid = _only_thread(discord)
    audit_msg = (await store.get_day(GUILD, "2026-12-08")).message_ids[1]
    del discord.threads[tid]["messages"][audit_msg]

    source.use(AUDIT)
    await syncer.run()
    state = (await store.get_day(GUILD, "2026-12-08"))
    assert state.message_ids[1] != audit_msg
    assert discord.threads[tid]["messages"][state.message_ids[1]].startswith("## 2:30 PM · Audit Committee")


async def test_pdf_failure_retries_next_poll(env):
    source, discord, store, make = env
    source.use(AUDIT)
    source.fail_pdfs = True
    syncer = make()
    await syncer.run()
    tid = _only_thread(discord)
    assert "Couldn't read the agenda items" in discord.shown(tid)[1]
    assert (await store.get_day(GUILD, "2026-12-08")).fingerprint == RETRY

    source.fail_pdfs = False
    result = await syncer.run()
    assert result.updated == ["10/2026-12-08"]
    assert "1\\. Approval of Minutes" in discord.shown(tid)[1]
    assert (await store.get_day(GUILD, "2026-12-08")).fingerprint != RETRY


async def test_page_failure_publishes_nothing(env):
    source, discord, store, make = env
    source.fail_page = True
    result = await make().run()
    assert result.errors == ["meetings page: Cloudflare says no"]
    assert discord.calls == []


async def test_quorum_notices_follow_config(env):
    source, discord, store, make = env
    source.use(AUDIT, TRNI)
    await make().run()
    tid = _only_thread(discord)
    assert discord.threads[tid]["title"] == "Audit Committee Meeting – Tue, Dec 8, 2026"

    await make(include_quorum_notices=True).run()
    assert discord.threads[tid]["title"] == "DART Meetings – Tue, Dec 8, 2026"
    assert "notice of possible quorum" in discord.shown(tid)[0]


async def test_past_days_are_ignored(env):
    source, discord, store, make = env
    source.use(AUDIT, BOARD)
    syncer = make()
    syncer._today = lambda: date(2026, 12, 9)
    result = await syncer.run()
    assert result.created == [] and discord.calls == []


# --- several servers ----------------------------------------------------------------------


async def test_each_server_gets_its_own_post(env):
    source, discord, store, make = env
    source.use(AUDIT, TRNI)
    make()  # server 10: forum 20, pings 42, no quorum notices
    syncer = make(guild_id=11, forum_channel_id=21, mention_role_id=None, include_quorum_notices=True, tag_name="Transit")
    fetches_before = source.pdf_fetches

    result = await syncer.run()
    assert sorted(result.created) == ["10/2026-12-08", "11/2026-12-08"]
    by_guild = {t["guild"]: t for t in discord.threads.values()}
    assert by_guild[10]["forum"] == 20 and by_guild[10]["pinged"] == 42 and by_guild[10]["tag"] == "DART"
    assert by_guild[11]["forum"] == 21 and by_guild[11]["pinged"] is None and by_guild[11]["tag"] == "Transit"
    assert by_guild[10]["title"] == "Audit Committee Meeting – Tue, Dec 8, 2026"
    assert by_guild[11]["title"] == "DART Meetings – Tue, Dec 8, 2026"  # includes the quorum notice
    # Each PDF is downloaded once, however many servers use it.
    assert source.pdf_fetches - fetches_before == 2


async def test_run_for_one_server_only(env):
    source, discord, store, make = env
    source.use(AUDIT)
    make()
    syncer = make(guild_id=11, forum_channel_id=21)
    result = await syncer.run(guild_id=11)
    assert result.created == ["11/2026-12-08"]
    assert [t["guild"] for t in discord.threads.values()] == [11]


async def test_missing_forum_affects_only_that_server(env):
    source, discord, store, make = env
    source.use(AUDIT)
    make()
    syncer = make(guild_id=11, forum_channel_id=21)
    discord.missing_forums.add(21)
    result = await syncer.run()
    assert result.created == ["10/2026-12-08"]
    assert result.errors == ["11/2026-12-08: forum channel 21 not found"]


async def test_channel_move_reposts_in_new_forum(env):
    source, discord, store, make = env
    source.use(AUDIT)
    await make().run()
    (old,) = discord.threads

    # What /agenda setup does when the channel changes:
    syncer = make(forum_channel_id=99)
    await store.clear_days(GUILD)
    result = await syncer.run(GUILD)
    assert result.created == ["10/2026-12-08"]
    new = next(t for t in discord.threads if t != old)
    assert discord.threads[new]["forum"] == 99
    assert (await store.get_day(GUILD, "2026-12-08")).thread_id == new


async def test_no_servers_set_up_does_nothing(env):
    source, discord, store, make = env
    source.use(AUDIT)
    syncer = Syncer(store, discord, source.page, source.pdf, today=lambda: DEC8)
    result = await syncer.run()
    assert result.summary() == "0 created, 0 updated, 0 unchanged"
    assert discord.calls == []


# --- public comment reminder --------------------------------------------------------------


def _at(hour, minute=0, day=8):
    return datetime(2026, 12, day, hour, minute, tzinfo=DART_TZ)


async def test_reminder_at_8am_once(env):
    source, discord, store, make = env
    source.use(AUDIT, BOARD)
    syncer = make(public_comment_role_id=77)
    await syncer.run()
    tid = _only_thread(discord)
    assert (await store.get_day(GUILD, "2026-12-08")).remind_until == "2026-12-08T18:15:00-06:00"

    assert (await syncer.send_reminders()).sent == []  # 7 AM: too early
    syncer.clock["now"] = _at(8)
    assert (await syncer.send_reminders()).sent == ["10/2026-12-08"]
    assert discord.pings == [(tid, discord.shown(tid)[-1], 77)]
    assert discord.shown(tid)[-1].startswith("@here <@&77> Remember to sign up for public comments")

    syncer.clock["now"] = _at(9)
    assert (await syncer.send_reminders()).sent == []  # already sent
    await syncer.run()  # a later sync keeps the sent flag
    assert (await syncer.send_reminders()).sent == [] and len(discord.pings) == 1


async def test_reminder_without_role_pings_only_here(env):
    source, discord, store, make = env
    source.use(AUDIT)
    syncer = make(now=_at(8))
    await syncer.run()
    await syncer.send_reminders()
    assert discord.pings[0][1].startswith("@here Remember") and discord.pings[0][2] is None


async def test_reminder_catches_up_after_restart_until_last_meeting_starts(env):
    source, discord, store, make = env
    source.use(AUDIT, BOARD)
    syncer = make(now=_at(18, 14))
    await syncer.run()
    assert (await syncer.send_reminders()).sent == ["10/2026-12-08"]

    other = make(guild_id=11, forum_channel_id=21, now=_at(18, 15))
    await other.run()
    assert (await other.send_reminders()).sent == []  # board meeting has started


async def test_no_reminder_on_other_days_or_quorum_only_days(env):
    source, discord, store, make = env
    source.use(TRNI)
    syncer = make(now=_at(8), include_quorum_notices=True)
    await syncer.run()
    assert (await store.get_day(GUILD, "2026-12-08")).remind_until is None
    assert (await syncer.send_reminders()).sent == []

    source.use(AUDIT)
    await syncer.run()
    syncer.clock["now"] = _at(8, day=7)  # the day before
    assert (await syncer.send_reminders()).sent == []


async def test_reminder_waits_when_post_is_gone(env):
    source, discord, store, make = env
    source.use(AUDIT)
    syncer = make(now=_at(8))
    await syncer.run()
    del discord.threads[_only_thread(discord)]
    result = await syncer.send_reminders()
    assert result.sent == [] and result.errors == []
    assert not (await store.get_day(GUILD, "2026-12-08")).reminder_sent
