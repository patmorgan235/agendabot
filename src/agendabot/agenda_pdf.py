"""Read the numbered item list and location out of a DART agenda PDF.

Agenda text (via pypdf) looks like:

    Quorum = 10
    Agenda
    Dallas Area Rapid Transit
    6:15 P.M. BOARD OF DIRECTORS’ MEETING
    Tuesday, December 8, 2026 – Board Room
    1401 Pacific Ave., Dallas, Texas 75202
    The Dallas Area Rapid Transit Board of Directors’ Meeting, with ...
    General Items:
    1. Pledge of Allegiance
    ...
    Consent Items:
    Administration:
    7. +Approval of Contract for Rail Operations Management Software (INIT)
    Maintenance (Presenters: Gary Slagel/Jamie Adelman)
    [5 minutes – presentation; 20 minutes – Q&A]
    ...
    + indicates a Same-Date Item that has not previously been presented to the Board
    The Dallas Area Rapid Transit Board of Directors meeting may go into Closed Session ...

Items are numbered 1, 2, 3, ... in order. Only the next expected number starts a new
item, which keeps footer lines such as "551.071, Consultation with Attorney" from
being read as items.
"""

from __future__ import annotations

import io
import re

import pypdf

from agendabot.models import AgendaItem, Header, ParsedAgenda

_PAGE_HEADER = re.compile(r"^(Quorum\s*=\s*\d+|Agenda)$", re.IGNORECASE)
_ITEM = re.compile(r"^(\d{1,3})\.\s+(.*)$")
_HEADER = re.compile(r"^([A-Z][A-Za-z&/’'\- ]{1,60}):\s*(.*)$")
_HEADER_NOTE = re.compile(r"^(\d+)\s*[–-]\s*(\d+)\b.*will be discussed", re.IGNORECASE)
_FOOTER = re.compile(
    r"^(\*|\+)(\s|$)"  # "* indicates a Briefing Item Only", lone "*", "+ indicates ..."
    r"|^\*?\s*This is a Briefing Item"
    r"|may go into Closed Session"
    r"|^Next meeting date"
    r"|^This facility is wheelchair"
    r"|^Chair\s*[–-]",
    re.IGNORECASE,
)
_ESTIMATE = re.compile(r"\s*\[([^\[\]]*)\]\s*$")
_PRESENTERS = re.compile(r"\s*\(Presenters?:\s*([^()]*)\)")
_BARE_PRESENTERS = re.compile(r"\s*\(([^()\d]*/[^()\d]*)\)\s*$")
_ADDRESS = re.compile(
    r"^\d{2,6}\s+\S.*\b(Ave|Avenue|St|Street|Blvd|Boulevard|Rd|Road|Pkwy|Parkway|Dr|Drive)\b\.?",
    re.IGNORECASE,
)
_ZIP = re.compile(r"\b\d{5}(-\d{4})?\b")
_WEEKDAY = re.compile(r"^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b")
_TIME_IN_LINE = re.compile(r",?\s*\d{1,2}:\d{2}\s*[AP]\.?\s*M\.?", re.IGNORECASE)
_YEAR = re.compile(r"\b(19|20)\d{2}\b")


def extract_text(pdf_bytes: bytes) -> str:
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def parse_agenda_pdf(pdf_bytes: bytes) -> ParsedAgenda:
    return parse_agenda_text(extract_text(pdf_bytes))


def parse_agenda_text(text: str) -> ParsedAgenda:
    lines = [_clean(line) for line in text.splitlines()]
    lines = [line for line in lines if line and not _PAGE_HEADER.match(line)]

    room, address = _find_location(lines)
    agenda = ParsedAgenda(room=room, address=address)

    start = next(
        (i for i, line in enumerate(lines) if (m := _ITEM.match(line)) and m.group(1) == "1"),
        None,
    )
    if start is None:
        return agenda

    # Section headers just above item 1 ("General Items:") belong to the list too.
    head = start
    while head > 0 and _as_header(lines[head - 1]):
        head -= 1

    expected = 1
    raw: list[Header | list] = []  # list = [number, [text lines]]
    for line in lines[head:]:
        if _FOOTER.search(line):
            break
        m = _ITEM.match(line)
        if m and int(m.group(1)) == expected:
            raw.append([expected, [m.group(2)]])
            expected += 1
            continue
        header = _as_header(line)
        if header:
            raw.append(header)
            # "Consent Items: 6 – 19 will be discussed at the Board ... only." skips 6..19.
            if header.note and (r := _HEADER_NOTE.match(header.note)):
                expected = max(expected, int(r.group(2)) + 1)
            continue
        if raw and isinstance(raw[-1], list):
            raw[-1][1].append(line)

    for entry in raw:
        if isinstance(entry, Header):
            agenda.entries.append(entry)
        else:
            agenda.entries.append(_build_item(entry[0], _join_lines(entry[1])))
    return agenda


def _join_lines(parts: list[str]) -> str:
    """Join wrapped lines; a line ending in "Pre-" continues the word on the next line."""
    out = ""
    for part in parts:
        if out.endswith("-") and part[:1].isalpha() and out[-2:-1].isalpha():
            out += part
        elif out:
            out += " " + part
        else:
            out = part
    return out


def _clean(line: str) -> str:
    return re.sub(r"\s+", " ", line).strip()


def _as_header(line: str) -> Header | None:
    m = _HEADER.match(line)
    if not m:
        return None
    name, rest = m.group(1).strip(), m.group(2).strip()
    if not _title_case(name):  # "The public may attend in person or view the meeting at:"
        return None
    if rest and not _HEADER_NOTE.match(rest):
        return None
    return Header(text=name, note=rest or None)


def _build_item(number: int, text: str) -> AgendaItem:
    text = _clean(text)

    estimates = []
    while m := _ESTIMATE.search(text):
        estimates.insert(0, m.group(1).strip())
        text = text[: m.start()]

    presenters: list[str] = []
    if m := _PRESENTERS.search(text):
        presenters = _split_names(m.group(1))
        text = (text[: m.start()] + text[m.end() :]).strip()
    elif m := _BARE_PRESENTERS.search(text):
        presenters = _split_names(m.group(1))
        text = text[: m.start()]

    briefing = same_date = False
    while text[:1] in ("*", "+"):
        briefing |= text[0] == "*"
        same_date |= text[0] == "+"
        text = text[1:].lstrip()

    return AgendaItem(
        number=number,
        text=_clean(text),
        presenters=presenters,
        briefing_only=briefing,
        same_date=same_date,
        estimate="; ".join(estimates) or None,
    )


def _split_names(text: str) -> list[str]:
    return [n for n in (_clean(p) for p in text.split("/")) if n]


def _title_case(name: str) -> bool:
    """Section headers are Title Case: "Development & Innovation", "Consent Items"."""
    small = {"and", "of", "the", "for", "on", "in", "to", "a", "an"}
    words = re.findall(r"[A-Za-z][\w’'-]*", name)
    return bool(words) and all(w[0].isupper() or w in small for w in words)


def _find_location(lines: list[str]) -> tuple[str | None, str | None]:
    """Room and street address from the agenda's heading block.

    The search starts at the meeting's date line, so a letterhead address above it
    (the Trinity Railway Express agendas have one) isn't mistaken for the venue.
    """
    head = lines[:25]
    start = next((i for i, line in enumerate(head) if _WEEKDAY.match(line)), 0)
    for i, line in enumerate(head[start:], start):
        if _ITEM.match(line):
            break
        if not _ADDRESS.match(line):
            continue
        address = line
        if not _ZIP.search(address) and i + 1 < len(lines) and _ZIP.search(lines[i + 1]):
            address = f"{address}, {lines[i + 1]}"
        return _room_before(lines, i), address
    return None, None


def _room_before(lines: list[str], address_index: int) -> str | None:
    if address_index == 0:
        return None
    prev = lines[address_index - 1]
    if _WEEKDAY.match(prev):
        # "Tuesday, December 8, 2026 – Board Room" / "Friday, December 18, 2026, Board Room"
        m = _YEAR.search(prev)
        rest = prev[m.end() :] if m else ""
        rest = _TIME_IN_LINE.sub("", rest)
        rest = rest.strip(" ,–-")
        return rest or None
    if _TIME_IN_LINE.fullmatch(prev) or re.fullmatch(r"\d{1,2}:\d{2}\s*[AP]\.?M\.?", prev, re.I):
        return None
    return prev
