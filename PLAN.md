# agendabot: project plan

A Discord bot that creates a forum post for each upcoming Dallas Area Rapid Transit (DART)
Board of Directors and committee meeting, with the agenda's items listed and linked to staff
presentations when DART posts them.

## Requirements (decided)

| Topic | Decision |
|---|---|
| Meetings | Board of Directors plus **all** committees (Audit, Committee-of-the-Whole, Safety & Security, and so on) |
| Quorum notices | "Notice of Possible Quorum" entries: **configurable**, off by default |
| Triggers | Scheduled polling **and** a `/agenda` slash command |
| Scope | **Upcoming meetings only**, no backfill |
| Post content | Summary (body, date, time, location, agenda PDF, packet) + numbered item list; items link to their staff presentation when one is posted |
| Forum tag | Every post is tagged **`DART`** |
| Mentions | Role to mention is **configurable** (optional; blank means no mention) |
| Stack | Python 3.12, `discord.py`, `httpx`, `pdfplumber` (or `pypdf`) |
| Hosting | **Azure Container Apps** (min replicas = 1), state in **Azure Table Storage** |

## Data source (verified 2026-12-14)

Page: `https://dart.org/about/public-access-information/board-meetings-information`

- No API key or captcha is needed: the page's HTML embeds the meeting data as a JSON array
  (`var data = [...]`, the dataset behind the `#gridBoardMeetings` Kendo grid). The
  `dartorgcmsapi.dart.org` API is reCAPTCHA-gated, so we **don't** use it.
- The array is **flattened**: one row per presentation item, grouped by `(meetingDate, sortOrder)`.
  Meeting-level fields repeat on every row:
  - `title`, for example "2026-12-08 Audit Committee Meeting"
  - `meetingDate` (ISO with -06:00 offset), `meetingTime` (for example "2:30 p.m.")
  - `agendaDocument.url`: agenda PDF on `dartorgcmsblob.dart.org`
  - `supplementalInformationDocument.url` / `supplementalInformationText`: usually the agenda packet
  - `agendaPacket` (seen null so far)
- Item-level fields: `meetingItemNumber`, `meetingItemSortOrder`, `meetingItemTitle`,
  `meetingItemDocument.url`, which is the **staff presentation PDF**.
- **Only items with presentations appear in the JSON.** The full item list comes from the
  **agenda PDF**. Its text extracts cleanly: numbered items (`1.`, `13.`) with wrapped continuation
  lines, section headers ("Consent Items:", "Administration:"), `*` = briefing only, `+` = same-date
  item, and presenter names in parentheses.
- **Matching presentations to items.** The agenda items come from the PDF. Staff presentations
  come from the page table, where each row is named for its agenda item, for example
  "(Item 3) CAO Performance Goals_Audit Presentation", and carries the hyperlink. Rules, checked
  against 72 archived presentation rows:
  1. Take the item number from the title prefix `(Item N)`. The title is the primary key: in one
     row it disagreed with the `meetingItemNumber` field (field 6, title "Item 2").
  2. Ranges such as `(Item 7-11)` and `(Items 3 - 12)` link every item in the range.
  3. An item can have several presentations (seen once). Render them as `[Presentation 1](…) · [Presentation 2](…)`.
  4. If there is no `(Item N)` prefix (for example "1-b: Executive Policy Brief", or "A. 26-3891A"),
     fall back to the `meetingItemNumber` field when it is a plain number that exists in the PDF.
  5. Anything still unmatched goes in a **"Other presentations"** list at the end of the post,
     so no link is dropped.
  - The item text in the post is the **PDF** wording (the table names are abbreviated); the link
    target is the presentation URL.
- The archive page (`.../board-meetings-agenda-and-minutes-archive`) has the same structure, for history.
- Location: the agenda PDF header (room, address); falls back to "DART HQ, 1401 Pacific Ave."

**Risk:** dart.org sits behind Cloudflare. Requests from Azure IPs may be challenged. Mitigations:
a normal browser User-Agent, polling no more often than every 1–2 hours, and an alert (log plus an
optional admin-channel message) when the HTML no longer contains the data array.

## Architecture

```
agendabot/
  agendabot/
    config.py        # pydantic-settings, reads env vars
    source.py        # fetch page HTML, extract JSON, group rows into Meeting objects
    agenda_pdf.py    # download PDF, parse item list, sections, location
    models.py        # Meeting, AgendaItem dataclasses
    render.py        # Meeting -> forum post title + message chunks (2,000-char limit)
    store.py         # StateStore protocol: TableStorageStore, plus SqliteStore for local dev
    bot.py           # discord.py client, poll loop (tasks.loop), /agenda commands
    __main__.py
  tests/             # parser tests against saved HTML/PDF fixtures
  Dockerfile
  infra/             # Bicep: Container Apps env + app, Storage account, Key Vault, Log Analytics
  .env.example
```

### Meeting identity and change detection
- Key: `{meetingDate}:{sortOrder}:{slug(title)}`.
- Content hash over: agenda PDF URL plus `sfvrsn`, packet URL, and the set of presentation URLs.
- State row: key → `thread_id`, `starter_message_id`, `extra_message_ids`, `hash`, `posted_at`.

### Poll loop (every `POLL_MINUTES`, default 120)
1. Fetch the page and parse meetings. Keep those with `meetingDate >= today` (America/Chicago).
2. Drop quorum notices unless `INCLUDE_QUORUM_NOTICES=true` (match on title "Possible Quorum").
3. New meeting → parse the agenda PDF, create the forum post with the `DART` tag, mention the role if configured, save state.
4. Known meeting whose hash changed → re-render and **edit** the existing messages. This matters
   because presentations are often uploaded after the agenda, so their links fill in later.
5. Unchanged → skip.

### Post format
- **Title:** `Audit Committee – Tue, Dec 8, 2026` (body name with the date prefix removed; 100-char cap)
- **Starter message:**
  ```
  @Role (if configured)
  📅 Tuesday, December 8, 2026 · 2:30 PM
  📍 DART Conference Room C – 1st Floor, 1401 Pacific Ave., Dallas
  📄 Agenda PDF · 📦 Agenda Packet · 📺 Watch live

  **Agenda**
  1. Approval of Minutes: November 10, 2026
  2. Public Comments – Agenda Item Specific
  3. [Approval of FY2027 Goals and Performance Measures for Chief Audit Officer](presentation-url) +
  4. [Briefing on Proposed Changes to Audit Committee and Internal Audit Charters](url) *
  ...
  ```
- Section headers from the PDF (Consent Items, Individual Items, and so on) shown in bold.
- Overflow goes into follow-up messages in the same thread, which are edited in place on updates.
- If PDF parsing fails: post the summary plus the presentation items from the JSON, with a note to see the PDF.

### Slash commands
- `/agenda latest [body]`: links to (or creates) the post for the next upcoming meeting.
- `/agenda refresh` (manage-server permission only): forces a poll now.

## Configuration (env vars)

| Var | Purpose |
|---|---|
| `DISCORD_TOKEN` | Bot token (Key Vault secret) |
| `FORUM_CHANNEL_ID` | Target forum channel |
| `FORUM_TAG_NAME` | Default `DART`; created on the forum if missing |
| `MENTION_ROLE_ID` | Optional role to ping on new posts |
| `INCLUDE_QUORUM_NOTICES` | Default `false` |
| `POLL_MINUTES` | Default `120` |
| `STATE_BACKEND` | `table` (Azure) or `sqlite` (local) |
| `AZURE_STORAGE_CONNECTION_STRING` / managed identity | Table Storage access |
| `DRY_RUN` | Print posts to stdout instead of sending them |

## Discord setup (you)
1. Create an application at https://discord.com/developers/applications and add a bot user. No privileged intents are needed.
2. Invite it with the scopes `bot` and `applications.commands`, and the permissions: View Channel, Send Messages,
   Send Messages in Threads, Create Public Threads, Embed Links, Mention Everyone (only needed if the role isn't mentionable),
   Manage Threads (only needed to create the `DART` tag; you can create the tag by hand instead).
3. Copy the forum channel ID (Developer Mode → right-click → Copy ID).

## Azure deployment
- Container Registry (or GHCR) → Container Apps environment → app with `minReplicas=1`, `maxReplicas=1`
  (a single instance avoids duplicate posts), 0.25 vCPU / 0.5 GiB.
- Storage account with a `postedmeetings` table; the app's managed identity gets *Storage Table Data Contributor*.
- Key Vault holds `DISCORD_TOKEN`, referenced as a Container Apps secret.
- Log Analytics for logs. Optional alert on "source parse failed" logs.
- Bicep in `infra/`; a GitHub Actions workflow builds, pushes and runs `az containerapp update`.

## Milestones
1. **Parser:** `source.py` + `agenda_pdf.py` + the presentation matcher, with tests against saved fixtures (board, committee and special-called agendas, plus the edge-case rows above).
2. **Renderer:** formatting, chunking, link joins; `DRY_RUN` output reviewed by you.
3. **Bot:** forum post creation, tagging, mention, SQLite state, `/agenda` commands; tested on a private test server.
4. **Azure:** Table Storage backend, Dockerfile, Bicep, CI deploy.
5. **Go live:** point at the real forum channel; watch the first committee day (Jan 12, 2027) and the board day (Jan 26, 2027).

## Open items
- The Dec 18, 2026 special-called board meeting is upcoming now and is a good first live test.
- Confirm the bot posts once per meeting (one post per committee), not one post per meeting *day*.
