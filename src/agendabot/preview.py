"""Print the forum posts the bot would make from dart.org, without touching Discord.

    uv run agendabot-preview               # upcoming meeting days, as Discord messages
    uv run agendabot-preview --archive     # recent past meetings from the archive page
    uv run agendabot-preview --quorum      # include "Notice of Possible Quorum" entries
    uv run agendabot-preview --raw         # show the parsed data instead of the messages
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime

from agendabot.agenda_pdf import parse_agenda_pdf
from agendabot.matching import attach_presentations
from agendabot.models import Header, Meeting, ParsedAgenda
from agendabot.render import render_day
from agendabot.source import (
    ARCHIVE_PAGE_URL,
    BOARD_PAGE_URL,
    DART_TZ,
    fetch_bytes,
    fetch_text,
    group_by_day,
    http_client,
    parse_meetings,
    select_upcoming,
)


async def run(archive: bool, include_quorum: bool, limit: int | None, raw: bool = False) -> None:
    async with http_client() as client:
        html = await fetch_text(client, ARCHIVE_PAGE_URL if archive else BOARD_PAGE_URL)
        meetings = parse_meetings(html)
        if archive:
            meetings = [m for m in meetings if include_quorum or not m.is_quorum_notice]
            if limit:  # the most recent N meetings
                meetings = meetings[-limit:]
        else:
            today = datetime.now(DART_TZ).date()
            meetings = select_upcoming(meetings, today, include_quorum)
        if limit and not archive:
            meetings = meetings[:limit]
        if not meetings:
            print("No meetings found.")
        for day in group_by_day(meetings):
            agendas: dict[str, ParsedAgenda] = {}
            for m in day.meetings:
                if m.agenda:
                    pdf = await fetch_bytes(client, m.agenda.url)
                    agendas[m.key] = await asyncio.to_thread(parse_agenda_pdf, pdf)
            print("#" * 80)
            if raw:
                print(f"FORUM POST {day.key}: {len(day.meetings)} meeting(s)  fingerprint={day.fingerprint()}")
                for m in day.meetings:
                    print_meeting(m, agendas.get(m.key, ParsedAgenda()))
                continue
            post = render_day(day, agendas)
            print(f"FORUM POST TITLE: {post.title}")
            for i, msg in enumerate(post.messages, 1):
                print(f"\n--- message {i} of {len(post.messages)} ({len(msg)} chars) ---")
                print(msg)


def print_meeting(m: Meeting, parsed: ParsedAgenda) -> None:
    unmatched = attach_presentations(parsed.items, m.presentations)
    when = m.start.strftime("%A, %B %-d, %Y · %-I:%M %p") if m.start else f"{m.meeting_date} {m.time_text}"
    print("=" * 80)
    print(m.body)
    print(f"  When:     {when}")
    print(f"  Where:    {parsed.location or '(not found in agenda)'}")
    print(f"  Agenda:   {m.agenda.url if m.agenda else '-'}")
    print(f"  Packet:   {m.packet.url if m.packet else '-'}")
    print(f"  Key:      {m.key}  fingerprint={m.fingerprint()}")
    for e in parsed.entries:
        if isinstance(e, Header):
            print(f"  ## {e.text}" + (f" ({e.note})" if e.note else ""))
            continue
        flags = ("*" if e.briefing_only else "") + ("+" if e.same_date else "")
        print(f"  {e.number:>3}. {flags}{e.text}")
        for p in e.presentations:
            print(f"         -> {p.label}: {p.url}")
    if unmatched:
        print("  Other presentations:")
        for p in unmatched:
            print(f"         -> {p.label}: {p.url}")
    if not parsed.items and m.agenda:
        print("  (no numbered items found in agenda PDF)")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--archive", action="store_true", help="read past meetings from the archive page")
    ap.add_argument("--quorum", action="store_true", help="include Notice of Possible Quorum entries")
    ap.add_argument("--limit", type=int, help="show at most N meetings")
    ap.add_argument("--raw", action="store_true", help="show parsed data instead of Discord messages")
    args = ap.parse_args()
    asyncio.run(run(args.archive, args.quorum, args.limit, args.raw))


if __name__ == "__main__":
    main()
