"""Turn a MeetingDay into the forum post the bot sends: a title and a list of messages.

Message 1 is the day overview. Each meeting then gets its own message (more than one if it
doesn't fit in Discord's 2,000-character limit), in start-time order. The bot edits these
messages in place when DART changes anything, so rendering must be deterministic.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time
from urllib.parse import quote

from agendabot.matching import attach_presentations
from agendabot.models import AgendaItem, Header, Meeting, MeetingDay, ParsedAgenda
from agendabot.source import DART_TZ

MESSAGE_LIMIT = 2000
SAFE_LIMIT = 1900  # headroom for Discord counting characters differently from Python
TITLE_LIMIT = 100
LIVE_STREAM_URL = (
    "https://www.dart.org/about/public-access-information/board-meetings-information/"
    "dart-board-meeting-video"
)
PUBLIC_COMMENT_URL = (
    "https://www.dart.org/about/public-access-information/board-meetings-information/"
    "addressing-the-dart-board-online-registration"
)
SIGNUP_OPENS = time(8, 0)  # America/Chicago, on the meeting day; DART opens registration then
DART_HQ = "1401 Pacific"
EXTRA_LABEL_LIMIT = 60


@dataclass(frozen=True)
class RenderedPost:
    title: str
    messages: list[str]


def render_day(
    day: MeetingDay,
    agendas: Mapping[str, ParsedAgenda | None],
    mention_role_id: int | None = None,
) -> RenderedPost:
    """Render a whole day.

    `agendas` maps Meeting.key to its parsed agenda PDF. A meeting that is missing from it
    (no agenda posted, or the PDF couldn't be read) is rendered from the page data alone.
    """
    agendas = {k: copy.deepcopy(v) for k, v in agendas.items()}  # matching mutates items
    messages = [render_overview(day, agendas, mention_role_id)]
    for meeting in day.meetings:
        messages.extend(render_meeting(meeting, agendas.get(meeting.key)))
    return RenderedPost(title=render_title(day), messages=messages)


# --- title --------------------------------------------------------------------------------


def render_title(day: MeetingDay) -> str:
    date_text = f"{day.meeting_date:%a, %b} {day.meeting_date.day}, {day.meeting_date.year}"
    if len(day.meetings) == 1:
        name = day.meetings[0].body
    else:
        name = "DART Meetings"
    suffix = f" – {date_text}"
    room = TITLE_LIMIT - len(suffix)
    if len(name) > room:
        name = name[: room - 1].rstrip() + "…"
    return name + suffix


# --- overview -----------------------------------------------------------------------------


def render_overview(
    day: MeetingDay, agendas: Mapping[str, ParsedAgenda | None], mention_role_id: int | None
) -> str:
    lines: list[str] = []
    if mention_role_id:
        lines.append(f"<@&{mention_role_id}>")

    count = len(day.meetings)
    head = f"📅 **{day.meeting_date:%A, %B} {day.meeting_date.day}, {day.meeting_date.year}**"
    head += f" · {count} meeting{'s' if count != 1 else ''}"
    first_start = next((m.start for m in day.meetings if m.start), None)
    if first_start:
        head += f" · <t:{int(first_start.timestamp())}:R>"
    lines.append(head)

    # Meetings whose agenda couldn't be read have no address; don't let them split the day.
    addresses = {a for m in day.meetings if (a := (agendas.get(m.key) or ParsedAgenda()).address)}
    shared_address = next(iter(addresses)) if len(addresses) == 1 else None

    for m in day.meetings:
        parsed = agendas.get(m.key) or ParsedAgenda()
        place = parsed.room if shared_address else parsed.location
        line = f"• **{time_text(m)}** – {md(short_name(m.body))}"
        if m.is_quorum_notice:
            line += " *(notice of possible quorum)*"
        if place:
            line += f" · {md(place)}"
        lines.append(line)

    if shared_address:
        lines.append(f"📍 {md(shared_address)}")
    if any(_at_dart_hq(m, agendas) for m in day.meetings):
        lines.append(f"📺 {link('Watch live', LIVE_STREAM_URL)}")
    if takes_public_comment(day):
        # A Discord timestamp, so each reader sees it in their own timezone.
        opens = int(datetime.combine(day.meeting_date, SIGNUP_OPENS, DART_TZ).timestamp())
        lines.append(f"🗣️ {link('Sign up for public comment', PUBLIC_COMMENT_URL)} · opens <t:{opens}:f>")
    return _fit("\n".join(lines))


def takes_public_comment(day: MeetingDay) -> bool:
    """Quorum notices are other bodies' meetings; DART's public comment sign-up doesn't apply."""
    return any(not m.is_quorum_notice for m in day.meetings)


def public_comment_reminder(role_id: int | None) -> str:
    """Posted in the day's thread at 8 AM on the meeting day."""
    role = f" <@&{role_id}>" if role_id else ""
    return f"@here{role} Remember to sign up for public comments: {link('register here', PUBLIC_COMMENT_URL)}"


def _at_dart_hq(m: Meeting, agendas: Mapping[str, ParsedAgenda | None]) -> bool:
    parsed = agendas.get(m.key)
    if parsed and parsed.address:
        return DART_HQ in parsed.address
    return not m.is_quorum_notice


# --- one meeting --------------------------------------------------------------------------


def render_meeting(meeting: Meeting, parsed: ParsedAgenda | None) -> list[str]:
    """One or more messages for a meeting. `parsed` is None when there's no readable agenda."""
    heading = f"## {time_text(meeting)} · {md(short_name(meeting.body))}"

    info = []
    if parsed and parsed.location:
        info.append(f"📍 {md(parsed.room or parsed.location)}")
    if meeting.agenda:
        info.append(f"📄 {link('Agenda', meeting.agenda.url)}")
    if meeting.packet:
        info.append(f"📦 {link('Packet', meeting.packet.url)}")

    body: list[str] = []
    if info:
        body.append(" · ".join(info))

    presentations = list(meeting.presentations)
    if parsed is not None and parsed.items:
        unmatched = attach_presentations(parsed.items, presentations)
        body.extend(_agenda_lines(parsed))
        if unmatched:
            body.append("**Other presentations**")
            body.extend(f"• {link(p.label, p.url)}" for p in unmatched)
        if any(i.briefing_only or i.same_date for i in parsed.items):
            body.append(_legend(parsed.items))
    else:
        if not meeting.agenda:
            body.append("*Agenda not posted yet.*")
        elif meeting.is_quorum_notice:
            body.append("*Notice of possible quorum. See the notice for details.*")
        else:
            body.append("*Couldn't read the agenda items. See the agenda PDF.*")
        if presentations:
            body.append("**Presentations**")
            body.extend(f"• {link(p.label, p.url)}" for p in presentations)

    return _chunk(heading, body)


def _agenda_lines(parsed: ParsedAgenda) -> list[str]:
    lines = []
    for entry in parsed.entries:
        if isinstance(entry, Header):
            text = f"**{md(entry.text)}**"
            if entry.note:
                text += f" – {md(entry.note)}"
            lines.append(text)
        else:
            lines.append(_item_line(entry))
    return lines


def _item_line(item: AgendaItem) -> str:
    text = md(item.text)
    pres = item.presentations
    if pres:
        text = link(item.text, pres[0].url)
    flags = ("*" if item.briefing_only else "") + ("+" if item.same_date else "")
    line = f"{item.number}\\. {text}"
    if flags:
        line += f" `{flags}`"
    for p in pres[1:]:
        line += f" · 📎 {link(_short(p.label, EXTRA_LABEL_LIMIT), p.url)}"
    return line


def _legend(items: list[AgendaItem]) -> str:
    parts = []
    if any(i.briefing_only for i in items):
        parts.append("`*` briefing only")
    if any(i.same_date for i in items):
        parts.append("`+` same-date item, not previously presented to the Board")
    return "-# " + " · ".join(parts)


# --- helpers ------------------------------------------------------------------------------


def time_text(m: Meeting) -> str:
    if m.start:
        return f"{m.start:%-I:%M %p}"
    return m.time_text or "Time TBD"


_TRAILING_MEETING = re.compile(r"[’']?\s+Meeting$", re.IGNORECASE)


def short_name(body: str) -> str:
    """ "DART Board of Directors Meeting" -> "Board of Directors",
    "DART Board Special Committee on Safety and Security Meeting" -> "Special Committee on Safety and Security"."""
    name = _TRAILING_MEETING.sub("", body.strip())
    if name.startswith("DART Board of Directors"):
        return name[len("DART ") :]
    if name.startswith("DART Board ") and not name.startswith("DART Board Notice"):
        return name[len("DART Board ") :]
    return name


_MD_SPECIAL = re.compile(r"([\\*_`~|\[\]<>#])")


def md(text: str) -> str:
    """Escape Discord markdown in text that comes from DART."""
    return _MD_SPECIAL.sub(r"\\\1", text)


def link(text: str, url: str) -> str:
    """A masked link. Parentheses and spaces in the URL are encoded so they don't end it early."""
    safe_url = quote(url, safe=":/?#&=%+,;@!$'*~-._")
    safe_url = safe_url.replace("(", "%28").replace(")", "%29")
    return f"[{md(text)}]({safe_url})"


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _fit(text: str) -> str:
    if len(text) <= SAFE_LIMIT:
        return text
    return text[: SAFE_LIMIT - 1] + "…"


def _chunk(heading: str, lines: list[str]) -> list[str]:
    """Pack lines into messages under the limit. Continuation messages repeat the heading.

    Section headers ("**Consent Items**") stay with the line after them, so a message never
    ends on a header.
    """
    blocks: list[list[str]] = []
    pending: list[str] = []
    for line in (_fit(x) for x in lines):
        pending.append(line)
        if not _is_header_line(line):
            blocks.append(pending)
            pending = []
    if pending:
        blocks.append(pending)

    messages: list[str] = []
    current = [heading]
    for block in blocks:
        if len("\n".join(current + block)) <= SAFE_LIMIT or len(current) == 1:
            current += block
            continue
        messages.append("\n".join(current))
        current = [f"{heading} (continued)", *block]
    messages.append("\n".join(current))
    return [_fit(m) for m in messages]


def _is_header_line(line: str) -> bool:
    return line.startswith("**")


def added_notice(meetings: list[Meeting]) -> str:
    """Short message posted in an existing day's thread when meetings are added to it."""
    names = ", ".join(md(short_name(m.body)) for m in meetings)
    return f"🆕 Added: {names} agenda{'s' if len(meetings) > 1 else ''}"

