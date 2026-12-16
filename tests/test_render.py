from datetime import date, datetime

import pytest

from agendabot.models import AgendaItem, Document, Header, Meeting, MeetingDay, ParsedAgenda, Presentation
from agendabot.render import (
    MESSAGE_LIMIT,
    PUBLIC_COMMENT_URL,
    added_notice,
    link,
    md,
    public_comment_reminder,
    render_day,
    render_meeting,
    render_title,
    short_name,
)
from agendabot.source import DART_TZ, group_by_day, parse_meetings, select_upcoming

HQ = "1401 Pacific Ave., Dallas, Texas 75202"


def _meeting(body="Audit Committee Meeting", hour=14, minute=30, presentations=(), agenda=True, d=date(2026, 12, 8)):
    return Meeting(
        title=f"{d.isoformat()} {body}",
        body=body,
        meeting_date=d,
        start=datetime(d.year, d.month, d.day, hour, minute, tzinfo=DART_TZ),
        time_text="",
        sort_order=1,
        agenda=Document("Agenda", "https://example.org/agenda.pdf") if agenda else None,
        packet=None,
        presentations=list(presentations),
    )


def _agenda(*entries, room="Board Room", address=HQ):
    return ParsedAgenda(entries=list(entries), room=room, address=address)


@pytest.fixture
def dec8(archive_page_html, agenda):
    """The real Dec 8, 2026 day, with the two agendas we have fixtures for."""
    meetings = select_upcoming(parse_meetings(archive_page_html), date(2026, 12, 8))
    day = group_by_day(meetings)[0]
    agendas = {
        "2026-12-08:audit-committee-meeting": agenda("2026-12-08-audit-committee-meeting"),
        "2026-12-08:dart-board-of-directors-meeting": agenda("2026-12-08-dart-board-of-directors-meeting"),
    }
    return day, agendas


# --- titles and names ---------------------------------------------------------------------


def test_title_multiple_meetings(dec8):
    day, _ = dec8
    assert render_title(day) == "DART Meetings – Tue, Dec 8, 2026"


def test_title_single_meeting(board_page_html):
    day = group_by_day(parse_meetings(board_page_html))[0]
    assert render_title(day) == "Special Called DART Board of Directors' Meeting – Fri, Dec 18, 2026"


def test_title_is_capped():
    day = MeetingDay(date(2026, 12, 8), [_meeting(body="X" * 200)])
    title = render_title(day)
    assert len(title) == 100
    assert title.endswith("… – Tue, Dec 8, 2026")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("DART Board of Directors Meeting", "Board of Directors"),
        ("DART Board Special Committee on Safety and Security Meeting", "Special Committee on Safety and Security"),
        ("Audit Committee Meeting", "Audit Committee"),
        ("Committee-of-the-Whole (Work Session)", "Committee-of-the-Whole (Work Session)"),
        ("Special Called DART Board of Directors' Meeting", "Special Called DART Board of Directors"),
        ("DART Board Notice of Possible Quorum -Fare Gate Delegation Tour", "DART Board Notice of Possible Quorum -Fare Gate Delegation Tour"),
    ],
)
def test_short_name(body, expected):
    assert short_name(body) == expected


# --- markdown safety ----------------------------------------------------------------------


def test_link_encodes_parentheses():
    url = "https://dartorgcmsblob.dart.org/prod/docs/(item-7)-init-maintenance_board-presentation.pdf?sfvrsn=97646b7_1"
    assert link("INIT", url) == (
        "[INIT](https://dartorgcmsblob.dart.org/prod/docs/%28item-7%29-init-maintenance_board-presentation.pdf?sfvrsn=97646b7_1)"
    )


def test_link_encodes_spaces_but_not_existing_escapes():
    assert link("a", "https://x.org/a b%20c.pdf") == "[a](https://x.org/a%20b%20c.pdf)"


def test_md_escapes_markdown():
    assert md("Item *one* [draft] _x_ `y` <z> #1") == r"Item \*one\* \[draft\] \_x\_ \`y\` \<z\> \#1"


# --- one meeting --------------------------------------------------------------------------


def test_items_link_to_presentations_and_show_flags():
    pres = Presentation("(Item 2) Budget_Audit Presentation", "https://x.org/(item-2).pdf", (2,))
    attach = Presentation("(Item 2) Budget memo_Audit Attachment", "https://x.org/memo.pdf", (2,))
    m = _meeting(presentations=[pres, attach])
    parsed = _agenda(
        Header("General Items"),
        AgendaItem(1, "Approval of Minutes"),
        AgendaItem(2, "Approval of FY2027 Budget", same_date=True),
        AgendaItem(3, "Briefing on Audit", briefing_only=True),
    )
    (msg,) = render_meeting(m, parsed)
    lines = msg.splitlines()
    assert lines[0] == "## 2:30 PM · Audit Committee"
    assert lines[1] == "📍 Board Room · 📄 [Agenda](https://example.org/agenda.pdf)"
    assert lines[2] == "**General Items**"
    assert lines[3] == r"1\. Approval of Minutes"
    assert lines[4] == (
        r"2\. [Approval of FY2027 Budget](https://x.org/%28item-2%29.pdf) `+`"
        " · 📎 [Budget memo – Audit Attachment](https://x.org/memo.pdf)"
    )
    assert lines[5] == r"3\. Briefing on Audit `*`"
    assert lines[6] == "-# `*` briefing only · `+` same-date item, not previously presented to the Board"


def test_unmatched_presentations_listed():
    other = Presentation("2026-12-08 Dallas TRNI Presentation", "https://x.org/trni.pdf", ())
    m = _meeting(presentations=[other])
    (msg,) = render_meeting(m, _agenda(AgendaItem(1, "Call to Order")))
    assert "**Other presentations**\n• [2026-12-08 Dallas TRNI Presentation](https://x.org/trni.pdf)" in msg


def test_unreadable_agenda_falls_back_to_presentations():
    pres = Presentation("(Item 4) Thing_Board Presentation", "https://x.org/4.pdf", (4,))
    (msg,) = render_meeting(_meeting(presentations=[pres]), None)
    assert "*Couldn't read the agenda items. See the agenda PDF.*" in msg
    assert "**Presentations**\n• [Thing – Board Presentation](https://x.org/4.pdf)" in msg


def test_no_agenda_yet():
    (msg,) = render_meeting(_meeting(agenda=False), None)
    assert msg == "## 2:30 PM · Audit Committee\n*Agenda not posted yet.*"


def test_long_meeting_is_split_with_continuation_headings():
    items = [AgendaItem(n, f"Approval of a fairly long contract description number {n} " * 3) for n in range(1, 40)]
    entries = [Header("Consent Items"), *items[:20], Header("Individual Items"), *items[20:]]
    msgs = render_meeting(_meeting(body="DART Board of Directors Meeting"), _agenda(*entries))
    assert len(msgs) > 1
    assert msgs[0].startswith("## 2:30 PM · Board of Directors\n")
    assert all(m.startswith("## 2:30 PM · Board of Directors (continued)\n") for m in msgs[1:])
    assert all(len(m) < MESSAGE_LIMIT for m in msgs)
    assert not any(m.splitlines()[-1].startswith("**") for m in msgs)  # no orphaned header
    joined = "\n".join(msgs)
    assert all(f"{n}\\. " in joined for n in range(1, 40))


# --- whole day ----------------------------------------------------------------------------


def test_day_overview(dec8):
    day, agendas = dec8
    post = render_day(day, agendas, mention_role_id=42)
    overview = post.messages[0].splitlines()
    assert overview[0] == "<@&42>"
    assert overview[1].startswith("📅 **Tuesday, December 8, 2026** · 4 meetings · <t:")
    assert overview[2] == "• **2:00 PM** – Special Committee on Safety and Security"
    assert overview[3] == "• **2:30 PM** – Audit Committee · DART Conference Room C – 1st Floor"
    assert overview[5] == "• **6:15 PM** – Board of Directors · Board Room"
    assert overview[-2].startswith("📺 [Watch live](")
    # 8 AM Central on Dec 8, 2026, as a Discord timestamp shown in each reader's timezone
    assert overview[-1] == f"🗣️ [Sign up for public comment]({PUBLIC_COMMENT_URL}) · opens <t:1796738400:f>"


def test_quorum_notice_only_day_has_no_public_comment_link():
    notice = _meeting("Notice of DART Board Possible Quorum at City of Dallas TRNI Meeting")
    overview = render_day(MeetingDay(date(2026, 12, 8), [notice]), {}).messages[0]
    assert PUBLIC_COMMENT_URL not in overview


def test_public_comment_reminder():
    assert public_comment_reminder(None) == (
        f"@here Remember to sign up for public comments: [register here]({PUBLIC_COMMENT_URL})"
    )
    assert public_comment_reminder(7).startswith("@here <@&7> Remember")


def test_day_overview_shared_address_shown_once():
    a, b = _meeting("Audit Committee Meeting"), _meeting("DART Board of Directors Meeting", hour=18)
    day = MeetingDay(date(2026, 12, 8), [a, b])
    agendas = {a.key: _agenda(room="Room C"), b.key: _agenda(room="Board Room")}
    overview = render_day(day, agendas).messages[0]
    assert f"📍 {HQ}" in overview
    assert "• **2:30 PM** – Audit Committee · Room C" in overview


def test_day_overview_different_addresses_inline():
    a, b = _meeting("Audit Committee Meeting"), _meeting("TRE Advisory Committee Meeting", hour=18)
    day = MeetingDay(date(2026, 12, 8), [a, b])
    agendas = {a.key: _agenda(room="Room C"), b.key: _agenda(room="Trinity Metro Board Room", address="801 Grove Street, Fort Worth, TX 76102")}
    overview = render_day(day, agendas).messages[0]
    assert "📍" not in overview
    assert "TRE Advisory Committee · Trinity Metro Board Room, 801 Grove Street, Fort Worth, TX 76102" in overview


def test_day_messages_in_time_order_and_within_limit(dec8):
    day, agendas = dec8
    post = render_day(day, agendas)
    headings = [m.splitlines()[0] for m in post.messages[1:] if "(continued)" not in m.splitlines()[0]]
    assert headings == [
        "## 2:00 PM · Special Committee on Safety and Security",
        "## 2:30 PM · Audit Committee",
        "## 3:30 PM · Committee-of-the-Whole (Work Session)",
        "## 6:15 PM · Board of Directors",
    ]
    assert all(len(m) < MESSAGE_LIMIT for m in post.messages)


def test_render_is_deterministic_and_does_not_mutate_input(dec8):
    day, agendas = dec8
    first = render_day(day, agendas)
    second = render_day(day, agendas)
    assert first == second
    assert all(not i.presentations for a in agendas.values() for i in a.items)


def test_added_notice():
    assert added_notice([_meeting()]) == "🆕 Added: Audit Committee agenda"
    assert added_notice([_meeting(), _meeting("DART Board of Directors Meeting")]) == (
        "🆕 Added: Audit Committee, Board of Directors agendas"
    )
