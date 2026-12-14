# agendabot

A Discord bot that creates one forum post per meeting day for upcoming Dallas Area Rapid Transit (DART) board and
committee meetings. Each post covers every meeting that day; agenda items link to their staff presentations once
DART posts them.

Status: the parser and post builder are done; the Discord bot is next. See [PLAN.md](PLAN.md).

## Development

Requires [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pytest                          # tests run against saved pages and PDFs in tests/fixtures
uv run agendabot-preview               # print the posts the bot would make for upcoming meetings
uv run agendabot-preview --archive --limit 3
```

## Data source

Meetings come from the JSON embedded in
[DART's board meetings page](https://dart.org/about/public-access-information/board-meetings-information).
The full item list comes from each meeting's agenda PDF. See PLAN.md for the format details.
