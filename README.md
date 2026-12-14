# agendabot

A Discord bot that creates one forum post per meeting day for upcoming Dallas Area Rapid Transit (DART) board and
committee meetings. Each post covers every meeting that day; agenda items link to their staff presentations once
DART posts them.

Status: the bot is built and tested offline. Next: a live Discord test, then the first Azure deploy ([infra/README.md](infra/README.md)). See [PLAN.md](PLAN.md).

## Development

Requires [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pytest                          # tests run against saved pages and PDFs in tests/fixtures
uv run agendabot-preview               # print the posts the bot would make for upcoming meetings
uv run agendabot-preview --archive --limit 3
uv run agendabot --dry-run             # one full poll, printing what would be posted
```

## Running the bot

1. Set up the Discord application and invite it: see "Discord setup" in [PLAN.md](PLAN.md).
2. `cp .env.example .env` and fill in `DISCORD_TOKEN`, `FORUM_CHANNEL_ID` and, optionally, `MENTION_ROLE_ID`.
3. `uv run --env-file .env agendabot`

The bot checks dart.org every `POLL_MINUTES` (default 120) and keeps one forum post per meeting day up
to date. `/agenda latest` links to the next meeting day's post; `/agenda refresh` (Manage Server only)
checks dart.org immediately. Posted state lives in `agendabot.db`.

## Data source

Meetings come from the JSON embedded in
[DART's board meetings page](https://dart.org/about/public-access-information/board-meetings-information).
The full item list comes from each meeting's agenda PDF. See PLAN.md for the format details.
