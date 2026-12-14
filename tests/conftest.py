from __future__ import annotations

import asyncio
import functools
import inspect
from pathlib import Path

import pytest

from agendabot.agenda_pdf import parse_agenda_pdf
from agendabot.models import ParsedAgenda

FIXTURES = Path(__file__).parent / "fixtures"


def pytest_pyfunc_call(pyfuncitem):
    """Run `async def` tests in a fresh event loop (instead of depending on pytest-asyncio)."""
    if inspect.iscoroutinefunction(pyfuncitem.obj):
        args = {name: pyfuncitem.funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}
        asyncio.run(pyfuncitem.obj(**args))
        return True
    return None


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
