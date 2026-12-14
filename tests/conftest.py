from __future__ import annotations

import functools
from pathlib import Path

import pytest

from agendabot.agenda_pdf import parse_agenda_pdf
from agendabot.models import ParsedAgenda

FIXTURES = Path(__file__).parent / "fixtures"


@functools.cache
def _agenda(name: str) -> ParsedAgenda:
    return parse_agenda_pdf((FIXTURES / f"{name}.pdf").read_bytes())


@pytest.fixture
def agenda():
    """Parse a fixture agenda PDF by file stem. Cached: treat the result as read-only."""
    return _agenda


@pytest.fixture
def board_page_html() -> str:
    return (FIXTURES / "board_page.html").read_text(encoding="utf-8")


@pytest.fixture
def archive_page_html() -> str:
    return (FIXTURES / "archive_page.html").read_text(encoding="utf-8")
