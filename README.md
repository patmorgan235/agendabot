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
2. `cp .env.example .env` and fill in `DISCORD_TOKEN`.
3. `uv run --env-file .env agendabot`
4. In each server, an admin runs `/agenda setup channel:#forum`, optionally adding `role:@role` to ping,
   `public_comment_role:@role` to ping in the meeting-day reminder, `quorum_notices:True`, or `tag:<name>`.

The bot checks dart.org every `POLL_MINUTES` (default 120) and keeps one forum post per meeting day up
to date in every server that's set up. Each post links to DART's public comment sign-up, and at 8 AM
(Central) on the meeting day the bot posts "@here remember to sign up for public comments" in the
day's thread, also pinging the public comment role if one is set.
- `/agenda latest`: links to the next meeting day's post.
- `/agenda settings`: shows the server's settings.
- `/agenda refresh` (Manage Server only): checks dart.org immediately.
- `/agenda disable` (Manage Server only): stops posting in that server.

Settings and posted state live in `agendabot.db`.

## Data source

Meetings come from the JSON embedded in
[DART's board meetings page](https://dart.org/about/public-access-information/board-meetings-information).
The full item list comes from each meeting's agenda PDF. See PLAN.md for the format details.
