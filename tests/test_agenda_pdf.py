from agendabot.agenda_pdf import parse_agenda_text
from agendabot.models import AgendaItem, Header


def test_board_meeting(agenda):
    a = agenda("2026-12-08-dart-board-of-directors-meeting")
    assert a.location == "Board Room, 1401 Pacific Ave., Dallas, Texas 75202"
    assert [i.number for i in a.items] == list(range(1, 22))

    item5 = a.items[4]
    assert item5.text == (
        "Recognition of the 2026 Eno Center for Transportation's Multi-Agency Exchange "
        "(EnoMAX) Leadership Program Graduates"
    )

    item7 = a.items[6]
    assert item7.text == "Approval of Contract for Rail Operations Management Software (INIT) Maintenance"
    assert item7.presenters == ["Gary Slagel", "Jamie Adelman"]
    assert item7.same_date and not item7.briefing_only

    headers = [e.text for e in a.entries if isinstance(e, Header)]
    assert headers == [
        "General Items",
        "Consent Items",
        "Administration",
        "Development & Innovation",
        "Individual Items",
        "Audit",
        "Administration",
        "Development & Innovation",
        "Other Items",
    ]
    assert a.items[-1].text == "Adjournment"


def test_items_continue_across_page_break(agenda):
    a = agenda("2026-12-08-dart-board-of-directors-meeting")
    item13 = a.items[12]
    assert item13.number == 13
    assert item13.text.startswith("Declaration of Surplus and Sale of DART Property")
    assert item13.presenters == ["Patrick J. Kennedy", "Caitlin Holland"]


def test_committee_meeting_with_estimates(agenda):
    a = agenda("2026-12-08-audit-committee-meeting")
    assert a.location == "DART Conference Room C – 1st Floor, 1401 Pacific Ave., Dallas, Texas 75202"
    assert len(a.items) == 6
    item4 = a.items[3]
    assert item4.text == "Briefing on Proposed Changes to Audit Committee and Internal Audit Charters"
    assert item4.briefing_only
    assert item4.estimate == "5 minutes – presentation; 10 minutes – Q&A"
    # Footer ("* indicates a Briefing Item Only", closed session text) is not an item.
    assert a.items[-1].text == "Adjournment"


def test_header_note_skips_numbers(agenda):
    a = agenda("2026-10-27-committee-of-the-whole-meeting")
    assert [i.number for i in a.items] == [1, 2, 3, 4, 5, *range(22, 31)]
    consent = next(e for e in a.entries if isinstance(e, Header) and e.text == "Consent Items")
    assert consent.note == "6 – 19 will be discussed at the Board of Directors’ meeting only."


def test_hyphen_at_line_end_is_rejoined(agenda):
    a = agenda("2026-10-13-committee-of-the-whole-work-session-meeting")
    item16 = next(i for i in a.items if i.number == 16)
    assert "Pre-Construction" in item16.text
    assert "Pre- Construction" not in item16.text


def test_safety_committee(agenda):
    a = agenda("2026-10-13-dart-board-special-committee-on-safety-and-security-meeting")
    assert [i.text for i in a.items] == [
        "Briefing on Potential Light Rail System Security Initiatives – Part 2",
        "Briefing by Memo on Seattle and St. Louis Business Travel",
        "Adjournment",
    ]
    assert a.items[1].presenters == ["Richard M. Grady", "Randall B. Bryant", "Trenise Winters"]


def test_trinity_railway_express_format(agenda):
    a = agenda("2026-11-12-trinity-railway-express-advisory-committee-meeting")
    assert a.location == "Trinity Metro Board Room, 801 Grove Street, Fort Worth, TX 76102"
    assert len(a.items) == 14
    assert a.items[1].text == "Approval of the Meeting Minutes from August 21, 2026 (Action Item)"
    assert a.items[1].estimate == "5 Minutes"


def test_presenters_without_label(agenda):
    a = agenda("2026-12-18-special-called-dart-board-of-directors-meeting")
    assert a.location == "Board Room, 1401 Pacific Ave., Dallas, Texas 75202"
    item3 = a.items[2]
    assert item3.text == (
        "Approval of Amendments to DART’s Legislative Priorities for the 90th Session of "
        "the Texas Legislature"
    )
    assert item3.presenters == ["Randall B. Bryant", "Gary Slagel", "Kay Shelton"]


def test_quorum_notice_has_no_items(agenda):
    a = agenda("2026-12-08-notice-of-dart-board-possible-quorum-at-city-of-dallas-trni")
    assert a.items == []
    assert a.location == "Dallas City Hall, Council Chambers, 1500 Marilla Street, Dallas, Texas 75201"


def test_footer_numbers_are_not_items():
    text = "\n".join(
        [
            "1. Call to Order",
            "2. Adjournment",
            "The Board may go into Closed Session under Section",
            "551.071, Consultation with Attorney",
            "3. Not an item",
        ]
    )
    a = parse_agenda_text(text)
    assert [i.number for i in a.items] == [1, 2]


def test_out_of_order_number_is_continuation():
    text = "1. Approval of Contract for Section\n214. Widgets\n2. Adjournment"
    a = parse_agenda_text(text)
    assert a.items == [
        AgendaItem(number=1, text="Approval of Contract for Section 214. Widgets"),
        AgendaItem(number=2, text="Adjournment"),
    ]


def test_empty_text():
    a = parse_agenda_text("")
    assert a.items == [] and a.location is None
