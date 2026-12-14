import pytest

from agendabot.matching import attach_presentations, item_numbers_from_title, strip_item_prefix
from agendabot.models import AgendaItem, Presentation
from agendabot.source import parse_meetings


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("(Item 3) CAO Performance Goals_Audit Presentation", (3,)),
        ("(Item 7-11) McKinney Urban Transit & LGC Budget_Board Presentation", (7, 8, 9, 10, 11)),
        ("(Items 3 - 12) Trinity Railway Express Advisory Committee Presentations", tuple(range(3, 13))),
        ("(Item 6-10) McKinney Urban Transit & LGC Budget_COTW Presentation", (6, 7, 8, 9, 10)),
        ("1-b: Executive Policy Brief", (1,)),
        ("1-e: Strategic Transformation Plan", (1,)),
        ("Item 4 Something", (4,)),
        ("2026-12-08 Dallas TRNI Presentation", ()),
        ("Quarterly Update", ()),
        ("(Item 5-1) Backwards range", (5,)),
        ("(Item 1-999) Absurd range", (1,)),
    ],
)
def test_item_numbers_from_title(title, expected):
    assert item_numbers_from_title(title) == expected


def test_strip_item_prefix():
    assert strip_item_prefix("(Item 3) CAO Performance Goals_Audit Presentation") == (
        "CAO Performance Goals_Audit Presentation"
    )
    assert strip_item_prefix("1-b: Executive Policy Brief") == "Executive Policy Brief"
    assert strip_item_prefix("No prefix") == "No prefix"


def test_label():
    p = Presentation(title="(Item 5) LRV Static Inverter Assembly  _Board Presentation", url="u")
    assert p.label == "LRV Static Inverter Assembly – Board Presentation"


def _items(*numbers):
    return [AgendaItem(number=n, text=f"Item {n}") for n in numbers]


def test_attach_single_range_and_unmatched():
    items = _items(1, 2, 3, 4)
    p1 = Presentation("(Item 2) A", "u1", (2,))
    p2 = Presentation("(Item 3-4) B", "u2", (3, 4))
    p3 = Presentation("Other", "u3", ())
    p4 = Presentation("(Item 9) Not on agenda", "u4", (9,))
    unmatched = attach_presentations(items, [p1, p2, p3, p4])
    assert [i.presentations for i in items] == [[], [p1], [p2], [p2]]
    assert unmatched == [p3, p4]


def test_attach_several_to_one_item():
    items = _items(1, 2)
    a = Presentation("(Item 2) Presentation", "a", (2,))
    b = Presentation("(Item 2) Attachment", "b", (2,))
    assert attach_presentations(items, [a, b]) == []
    assert items[1].presentations == [a, b]


def test_every_archived_presentation_matches_its_agenda(archive_page_html, agenda):
    """Real data: each fixture agenda gets all of its presentations attached."""
    meetings = {m.key: m for m in parse_meetings(archive_page_html)}
    cases = {
        "2026-12-08:audit-committee-meeting": ("2026-12-08-audit-committee-meeting", {3: 1, 4: 1, 5: 1}),
        "2026-10-13:dart-board-special-committee-on-safety-and-security-meeting": (
            "2026-10-13-dart-board-special-committee-on-safety-and-security-meeting",
            {1: 5, 2: 1},  # item 1 has a presentation plus four "1-b".."1-e" attachments
        ),
        "2026-11-12:trinity-railway-express-advisory-committee-meeting": (
            "2026-11-12-trinity-railway-express-advisory-committee-meeting",
            {n: 1 for n in range(3, 13)},
        ),
    }
    for key, (pdf, expected) in cases.items():
        parsed = agenda(pdf)
        items = [AgendaItem(number=i.number, text=i.text) for i in parsed.items]  # fresh copies
        unmatched = attach_presentations(items, meetings[key].presentations)
        assert unmatched == [], key
        assert {i.number: len(i.presentations) for i in items if i.presentations} == expected, key


def test_quorum_notice_presentation_is_unmatched(archive_page_html, agenda):
    meetings = {m.key: m for m in parse_meetings(archive_page_html)}
    m = meetings["2026-12-08:notice-of-dart-board-possible-quorum-at-city-of-dallas-trni-meeting"]
    parsed = agenda("2026-12-08-notice-of-dart-board-possible-quorum-at-city-of-dallas-trni")
    unmatched = attach_presentations(parsed.items, m.presentations)
    assert [p.title for p in unmatched] == ["2026-12-08 Dallas TRNI Presentation"]
