"""Data types shared by the page parser, the PDF parser and the renderer."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime


@dataclass(frozen=True)
class Document:
    title: str
    url: str


@dataclass(frozen=True)
class Presentation:
    """A row in the page's meeting table: a staff presentation or attachment for an agenda item."""

    title: str
    url: str
    # Agenda item numbers this presentation belongs to, parsed from its title.
    # Empty when the title names no item.
    item_numbers: tuple[int, ...] = ()

    @property
    def label(self) -> str:
        """Short link text: the title without its "(Item N)" prefix."""
        from agendabot.matching import strip_item_prefix

        label = " ".join(strip_item_prefix(self.title).replace("_", " – ").split())
        return label or self.title


@dataclass
class AgendaItem:
    number: int
    text: str
    presenters: list[str] = field(default_factory=list)
    briefing_only: bool = False  # "*" on the agenda
    same_date: bool = False  # "+" on the agenda
    estimate: str | None = None  # e.g. "5 minutes – presentation; 20 minutes – Q&A"
    presentations: list[Presentation] = field(default_factory=list)


@dataclass(frozen=True)
class Header:
    """A section heading in the agenda, e.g. "Consent Items" or "Administration"."""

    text: str
    note: str | None = None  # e.g. "6 – 19 will be discussed at the Board of Directors’ meeting only."


@dataclass
class ParsedAgenda:
    """What we can read out of an agenda PDF."""

    entries: list[Header | AgendaItem] = field(default_factory=list)
    room: str | None = None  # e.g. "DART Conference Room C – 1st Floor"
    address: str | None = None  # e.g. "1401 Pacific Ave., Dallas, Texas 75202"

    @property
    def location(self) -> str | None:
        return ", ".join(p for p in (self.room, self.address) if p) or None

    @property
    def items(self) -> list[AgendaItem]:
        return [e for e in self.entries if isinstance(e, AgendaItem)]


@dataclass
class Meeting:
    """One meeting, as listed in the table on DART's board meetings page."""

    title: str  # as DART lists it, e.g. "2026-12-08 Audit Committee Meeting"
    body: str  # title without the date prefix, e.g. "Audit Committee Meeting"
    meeting_date: date
    start: datetime | None  # timezone-aware, America/Chicago; None if the time can't be parsed
    time_text: str  # as DART lists it, e.g. "2:30 p.m."
    sort_order: int
    agenda: Document | None
    packet: Document | None
    presentations: list[Presentation] = field(default_factory=list)

    @property
    def is_quorum_notice(self) -> bool:
        return "possible quorum" in self.title.lower()

    @property
    def key(self) -> str:
        """Stable identity across polls: date plus body name."""
        from agendabot.matching import slugify

        return f"{self.meeting_date.isoformat()}:{slugify(self.body)}"

    def fingerprint(self) -> str:
        """Changes whenever the documents DART has posted for this meeting change."""
        parts = [
            self.title,
            self.time_text,
            self.agenda.url if self.agenda else "",
            self.packet.url if self.packet else "",
            *sorted(f"{p.title}\x1f{p.url}" for p in self.presentations),
        ]
        return hashlib.sha256("\x1e".join(parts).encode()).hexdigest()[:16]


@dataclass
class MeetingDay:
    """All meetings on one date. The bot makes one forum post per MeetingDay."""

    meeting_date: date
    meetings: list[Meeting] = field(default_factory=list)  # in start-time order

    @property
    def key(self) -> str:
        return self.meeting_date.isoformat()

    def fingerprint(self) -> str:
        """Changes when a meeting is added or removed, or any meeting's documents change."""
        parts = sorted(f"{m.key}\x1f{m.fingerprint()}" for m in self.meetings)
        return hashlib.sha256("\x1e".join(parts).encode()).hexdigest()[:16]
