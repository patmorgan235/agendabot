"""Link presentation rows from the page table to agenda items from the PDF.

The table names each presentation after its agenda item. Forms seen on dart.org:

    (Item 3) CAO Performance Goals_Audit Presentation     -> item 3
    (Item 7-11) McKinney Urban Transit & LGC Budget_...   -> items 7..11
    (Items 3 - 12) Trinity Railway Express ...            -> items 3..12
    1-b: Executive Policy Brief                           -> item 1 (sub-attachment)
    2026-12-08 Dallas TRNI Presentation                   -> no item

The table's own item-number field is not used: for "1-b"-style rows it holds the
row's sort order, and it has disagreed with the title before.
"""

from __future__ import annotations

import re

from agendabot.models import AgendaItem, Presentation

MAX_RANGE = 40

_ITEM_PREFIX = re.compile(
    r"^\(?\s*items?\s+(\d{1,3})(?:\s*[-–]\s*(\d{1,3}))?\s*\)?\s*", re.IGNORECASE
)
_SUB_PREFIX = re.compile(r"^(\d{1,3})\s*-\s*[a-z]\s*:\s*", re.IGNORECASE)


def item_numbers_from_title(title: str) -> tuple[int, ...]:
    t = title.strip()
    if m := _ITEM_PREFIX.match(t):
        first = int(m.group(1))
        last = int(m.group(2)) if m.group(2) else first
        if first <= last <= first + MAX_RANGE:
            return tuple(range(first, last + 1))
        return (first,)
    if m := _SUB_PREFIX.match(t):
        return (int(m.group(1)),)
    return ()


def strip_item_prefix(title: str) -> str:
    t = title.strip()
    for rx in (_ITEM_PREFIX, _SUB_PREFIX):
        if m := rx.match(t):
            return t[m.end() :]
    return t


def attach_presentations(
    items: list[AgendaItem], presentations: list[Presentation]
) -> list[Presentation]:
    """Add each presentation to the items it names. Returns those that matched no item."""
    by_number = {item.number: item for item in items}
    unmatched: list[Presentation] = []
    for pres in presentations:
        targets = [by_number[n] for n in pres.item_numbers if n in by_number]
        if not targets:
            unmatched.append(pres)
            continue
        for item in targets:
            if pres not in item.presentations:
                item.presentations.append(pres)
    return unmatched


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
