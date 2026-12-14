"""Read the meeting list from DART's board meetings page.

The page builds its meeting table from a JSON array written straight into the HTML
(`var data = [...]`, fed to a Kendo grid). We pull that array out instead of calling
DART's CMS API, which needs a reCAPTCHA token.

The array is flattened: one row per presentation, with the meeting's own fields
repeated on each row. A meeting with no presentations has one row whose item
fields are null.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import aiohttp

from agendabot.matching import item_numbers_from_title
from agendabot.models import Document, Meeting, MeetingDay, Presentation

BOARD_PAGE_URL = "https://dart.org/about/public-access-information/board-meetings-information"
ARCHIVE_PAGE_URL = (
    "https://dart.org/about/public-access-information/board-meetings-information/"
    "board-meetings-agenda-and-minutes-archive"
)
DART_TZ = ZoneInfo("America/Chicago")
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36 agendabot"
)


class SourceFormatError(Exception):
    """The page no longer looks the way the parser expects."""


def http_client() -> aiohttp.ClientSession:
    """An HTTP session for dart.org. Create it inside a running event loop."""
    return aiohttp.ClientSession(
        headers={"User-Agent": USER_AGENT},
        timeout=aiohttp.ClientTimeout(total=30),
        raise_for_status=True,
    )


async def fetch_text(session: aiohttp.ClientSession, url: str = BOARD_PAGE_URL) -> str:
    async with session.get(url) as resp:
        return await resp.text()


async def fetch_bytes(session: aiohttp.ClientSession, url: str) -> bytes:
    async with session.get(url) as resp:
        return await resp.read()


_VAR_DATA = re.compile(r"var\s+data\s*=\s*(?=\[)")
_MEETINGS_GRID = re.compile(r"#grid\w*Meetings[\"']\)\.kendoGrid")


def extract_meeting_rows(html: str) -> list[dict]:
    """Return the raw rows of the meeting table embedded in the page."""
    decoder = json.JSONDecoder()
    for m in _VAR_DATA.finditer(html):
        try:
            value, _ = decoder.raw_decode(html, m.end())
        except json.JSONDecodeError:
            continue
        if isinstance(value, list) and value and isinstance(value[0], dict) and "meetingDate" in value[0]:
            return value
        if isinstance(value, list) and not value:
            # An empty array right before the meetings grid means "no meetings listed".
            if _MEETINGS_GRID.search(html, m.end(), m.end() + 400):
                return []
    raise SourceFormatError("no meeting data array found in page")


def parse_meetings(html: str) -> list[Meeting]:
    return group_rows(extract_meeting_rows(html))


def group_rows(rows: Iterable[dict]) -> list[Meeting]:
    meetings: dict[tuple, Meeting] = {}
    for row in rows:
        key = (row.get("meetingDate"), row.get("sortOrder"), row.get("title"))
        meeting = meetings.get(key)
        if meeting is None:
            meeting = _meeting_from_row(row)
            meetings[key] = meeting
        pres = _presentation_from_row(row)
        if pres and pres not in meeting.presentations:
            meeting.presentations.append(pres)
    result = list(meetings.values())
    result.sort(key=lambda m: (m.meeting_date, m.sort_order, m.title))
    return result


def _meeting_from_row(row: dict) -> Meeting:
    title = (row.get("title") or "").strip()
    meeting_date = _parse_date(row.get("meetingDate"))
    time_text = (row.get("meetingTime") or "").strip()
    start_time = parse_time(time_text)
    start = datetime.combine(meeting_date, start_time, DART_TZ) if start_time else None
    supp = _document(row.get("supplementalInformationDocument"))
    packet = _document(row.get("agendaPacket")) or supp
    return Meeting(
        title=title,
        body=body_name(title),
        meeting_date=meeting_date,
        start=start,
        time_text=time_text,
        sort_order=int(row.get("sortOrder") or 0),
        agenda=_document(row.get("agendaDocument")),
        packet=packet,
    )


def _presentation_from_row(row: dict) -> Presentation | None:
    doc = row.get("meetingItemDocument")
    if not doc or not doc.get("url"):
        return None
    title = (row.get("meetingItemTitle") or doc.get("title") or "").strip()
    return Presentation(
        title=title,
        url=_absolute(doc["url"]),
        item_numbers=item_numbers_from_title(title),
    )


def _document(doc: dict | None) -> Document | None:
    if not doc or not doc.get("url"):
        return None
    return Document(title=(doc.get("title") or "").strip(), url=_absolute(doc["url"]))


def _absolute(url: str) -> str:
    if url.startswith("/"):
        return "https://www.dart.org" + url
    return url


def _parse_date(value: str | None) -> date:
    if not value:
        raise SourceFormatError("meeting row has no meetingDate")
    # The date part is the local (Central) meeting date; ignore the offset.
    return date.fromisoformat(value[:10])


_TIME = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s*m\.?", re.IGNORECASE)


def parse_time(text: str) -> time | None:
    if not text:
        return None
    if text.strip().lower() == "noon":
        return time(12, 0)
    m = _TIME.search(text)
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if not (1 <= hour <= 12 and 0 <= minute < 60):
        return None
    pm = m.group(3).lower() == "p"
    hour = hour % 12 + (12 if pm else 0)
    return time(hour, minute)


_DATE_PREFIX = re.compile(r"^\d{4}-\d{1,2}-\d{1,2}(?:\s+to\s+\d{1,2}-\d{1,2})?\s+")


def body_name(title: str) -> str:
    return _DATE_PREFIX.sub("", title).strip() or title


def group_by_day(meetings: Iterable[Meeting]) -> list[MeetingDay]:
    """One MeetingDay per date, each with its meetings in start-time order."""
    days: dict[date, MeetingDay] = {}
    for m in meetings:
        days.setdefault(m.meeting_date, MeetingDay(m.meeting_date)).meetings.append(m)
    for day in days.values():
        day.meetings.sort(key=lambda m: (m.start is None, m.start or datetime.min, m.sort_order, m.title))
    return [days[d] for d in sorted(days)]


def select_upcoming(
    meetings: Iterable[Meeting], today: date, include_quorum_notices: bool = False
) -> list[Meeting]:
    return [
        m
        for m in meetings
        if m.meeting_date >= today and (include_quorum_notices or not m.is_quorum_notice)
    ]
