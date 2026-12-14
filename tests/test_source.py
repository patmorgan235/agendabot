from datetime import date, datetime, time

import pytest

from agendabot.source import (
    DART_TZ,
    SourceFormatError,
    body_name,
    extract_meeting_rows,
    parse_meetings,
    parse_time,
    select_upcoming,
)


def test_board_page_lists_upcoming_special_called_meeting(board_page_html):
    meetings = parse_meetings(board_page_html)
    assert len(meetings) == 1
    m = meetings[0]
    assert m.title == "2026-12-18 Special Called DART Board of Directors' Meeting"
    assert m.body == "Special Called DART Board of Directors' Meeting"
    assert m.meeting_date == date(2026, 12, 18)
    assert m.start == datetime(2026, 12, 18, 10, 0, tzinfo=DART_TZ)
    assert m.agenda is not None
    assert m.agenda.url.startswith("https://dartorgcmsblob.dart.org/")
    assert m.agenda.url.endswith(".pdf?sfvrsn=5c192e6e_1")
    assert m.packet is None
    assert m.presentations == []
    assert not m.is_quorum_notice


def test_archive_rows_are_grouped_into_meetings(archive_page_html):
    rows = extract_meeting_rows(archive_page_html)
    meetings = parse_meetings(archive_page_html)
    assert len(rows) == 75
    assert len(meetings) == 19
    # Every presentation row ends up on exactly one meeting.
    assert sum(len(m.presentations) for m in meetings) == 72


def test_archive_meeting_fields(archive_page_html):
    meetings = {m.key: m for m in parse_meetings(archive_page_html)}
    audit = meetings["2026-12-08:audit-committee-meeting"]
    assert audit.start == datetime(2026, 12, 8, 14, 30, tzinfo=DART_TZ)
    assert audit.packet is not None
    assert "agenda-packet" in audit.packet.url
    assert [p.item_numbers for p in audit.presentations] == [(3,), (4,), (5,)]

    board = meetings["2026-12-08:dart-board-of-directors-meeting"]
    assert board.start == datetime(2026, 12, 8, 18, 15, tzinfo=DART_TZ)
    assert len(board.presentations) == 9


def test_quorum_notices_detected(archive_page_html):
    notices = [m.body for m in parse_meetings(archive_page_html) if m.is_quorum_notice]
    assert notices == [
        "CoD TRNI Mtg (DART Possible Quorum)",
        "Service City-DART Breakfast & Operation Access Tour Notice of Possible Quorum",
        "Notice of DART Board Possible Quorum at City of Dallas TRNI Meeting",
        "DART Board Notice of Possible Quorum -Fare Gate Delegation Tour",
    ]


def test_select_upcoming(archive_page_html):
    meetings = parse_meetings(archive_page_html)
    upcoming = select_upcoming(meetings, today=date(2026, 12, 8))
    assert {m.meeting_date for m in upcoming} == {date(2026, 12, 8)}
    assert not any(m.is_quorum_notice for m in upcoming)
    assert len(upcoming) == 4

    with_notices = select_upcoming(meetings, today=date(2026, 12, 8), include_quorum_notices=True)
    assert len(with_notices) == 6  # + TRNI notice on 12-08, fare gate tour on 12-13


def test_fingerprint_changes_when_presentation_added(archive_page_html):
    meetings = {m.key: m for m in parse_meetings(archive_page_html)}
    m = meetings["2026-12-08:audit-committee-meeting"]
    before = m.fingerprint()
    m.presentations.pop()
    assert m.fingerprint() != before


def test_missing_data_array_raises():
    with pytest.raises(SourceFormatError):
        parse_meetings("<html><body>Maintenance</body></html>")


def test_empty_meetings_grid_is_not_an_error():
    html = 'var data = [];\n $("#gridBoardMeetings").kendoGrid({});'
    assert parse_meetings(html) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("10:00 a.m.", time(10, 0)),
        ("6:15 p.m.", time(18, 15)),
        ("12:00 p.m.", time(12, 0)),
        ("12:30 a.m.", time(0, 30)),
        ("3 PM", time(15, 0)),
        ("Noon", time(12, 0)),
        ("TBD", None),
        ("", None),
    ],
)
def test_parse_time(text, expected):
    assert parse_time(text) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("2026-12-08 Audit Committee Meeting", "Audit Committee Meeting"),
        (
            "2026-12-13 to 12-17 DART Board Notice of Possible Quorum -Fare Gate Delegation Tour",
            "DART Board Notice of Possible Quorum -Fare Gate Delegation Tour",
        ),
        ("Board Meeting", "Board Meeting"),
    ],
)
def test_body_name(title, expected):
    assert body_name(title) == expected


def test_group_by_day(archive_page_html):
    from agendabot.source import group_by_day

    days = {d.key: d for d in group_by_day(parse_meetings(archive_page_html))}
    dec8 = days["2026-12-08"]
    # Ordered by start time, not by DART's sort order or title.
    assert [(m.start.strftime("%H:%M"), m.body) for m in dec8.meetings] == [
        ("13:00", "Notice of DART Board Possible Quorum at City of Dallas TRNI Meeting"),
        ("14:00", "DART Board Special Committee on Safety and Security Meeting"),
        ("14:30", "Audit Committee Meeting"),
        ("15:30", "Committee-of-the-Whole (Work Session)"),
        ("18:15", "DART Board of Directors Meeting"),
    ]
    assert list(days) == sorted(days)


def test_day_grouping_after_quorum_filter(archive_page_html):
    from agendabot.source import group_by_day

    upcoming = select_upcoming(parse_meetings(archive_page_html), today=date(2026, 12, 8))
    days = group_by_day(upcoming)
    assert [d.key for d in days] == ["2026-12-08"]
    assert len(days[0].meetings) == 4


def test_day_fingerprint_changes_when_meeting_added(archive_page_html):
    from agendabot.source import group_by_day

    meetings = [m for m in parse_meetings(archive_page_html) if m.meeting_date == date(2026, 12, 8)]
    before = group_by_day(meetings[:-1])[0].fingerprint()
    after = group_by_day(meetings)[0].fingerprint()
    assert before != after
    # Order of input doesn't matter.
    assert group_by_day(reversed(meetings))[0].fingerprint() == after
