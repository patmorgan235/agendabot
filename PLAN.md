# agendabot: project plan

A Discord bot that creates one forum post per meeting day for upcoming Dallas Area Rapid Transit
(DART) Board of Directors and committee meetings. Each post lists every meeting that day with its
agenda items, linked to staff presentations when DART posts them.

## Requirements (decided)

| Topic | Decision |
|---|---|
| Meetings | Board of Directors plus **all** committees (Audit, Committee-of-the-Whole, Safety & Security, and so on) |
| Servers | **Any number of Discord servers.** Each server's admin picks its forum channel with `/agenda setup`; the bot is invite-only (*Public Bot* off) |
| Quorum notices | "Notice of Possible Quorum" entries: **configurable per server**, off by default |
| Triggers | Scheduled polling **and** a `/agenda` slash command |
| Scope | **Upcoming meetings only**, no backfill |
| Post grouping | **One forum post per meeting day**; all of that day's meetings go in the same post |
| Post content | Per meeting: summary (body, date, time, location, agenda PDF, packet) + numbered item list; items link to their staff presentation when one is posted |
| Forum tag | Every post is tagged **`DART`** (the tag name is configurable per server) |
| Mentions | Role to mention is **configurable per server** (optional; none means no mention) |
| Stack | Python 3.12, `discord.py` (its `aiohttp` also fetches dart.org), `pypdf`, `tzdata`; on Azure `azure-data-tables` + `azure-identity` |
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
  4. `N-x:` titles such as "1-b: Executive Policy Brief" are sub-attachments of item N.
  5. The `meetingItemNumber` field is **not** used: for the "1-b" rows it holds the row's sort
     order (2, 3, 4, 5), which would link them to the wrong items.
  6. Anything still unmatched (for example "2026-12-08 Dallas TRNI Presentation" on a quorum
     notice) goes in a **"Other presentations"** list at the end of the post, so no link is dropped.
  - Presentation URLs contain parentheses (`.../(item-7)-init-maintenance...pdf`). The renderer
    must percent-encode `(` and `)` or Discord's `[text](url)` links break.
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
  src/agendabot/
    config.py        # ✅ deployment settings from env vars (token, poll interval, state backend)
    store.py         # ✅ per-server settings + posted days: SqliteStore (local), MemoryStore (tests/dry run)
    azure_tables.py  # ✅ TableStore: Azure Table Storage via azure-data-tables, Entra ID sign-in
    publisher.py     # ✅ DiscordPublisher, DryRunPublisher
    sync.py          # ✅ one poll: read dart.org once, create/update one post per day in each server
    checks.py        # ✅ permission/tag/role checks run by /agenda setup
    bot.py           # ✅ discord.py client, poll loop, /agenda commands
    __main__.py      # ✅ `agendabot` and `agendabot --dry-run`
    source.py        # ✅ fetch page HTML, extract JSON, group rows into Meeting objects
    agenda_pdf.py    # ✅ parse item list, section headers, location from the agenda PDF
    matching.py      # ✅ link presentation rows to agenda items
    models.py        # ✅ Meeting, AgendaItem, Presentation, Header dataclasses
    preview.py       # ✅ `uv run agendabot-preview`: print parsed live data, no Discord
    render.py        # ✅ MeetingDay -> forum post title + messages (2,000-char limit)
  tests/             # parser tests against saved HTML/PDF fixtures
  Dockerfile
  infra/             # Bicep: Container Apps env + app, Storage account, Key Vault, Log Analytics
  .env.example
```

### Identity and change detection
- A forum post is a `MeetingDay`: every meeting on one date, in start-time order.
- Post key: the date, `2026-12-08`. Meeting key inside it: `{date}:{slug(body)}`.
- Day fingerprint: a hash over each meeting's key and fingerprint (title, time, agenda URL with
  `sfvrsn`, packet URL, presentation URLs). It changes when a meeting is added to or removed from the
  day, or any meeting's documents change.
- State is kept per server. Table Storage layout: PartitionKey = server (guild) ID; RowKey
  `settings` holds the `/agenda setup` choices, and RowKey `day:2026-12-08` holds that day's
  `thread_id`, ordered `message_ids`, per-message hashes, `meeting_keys` and `fingerprint`.

### Poll loop (every `POLL_MINUTES`, default 120)
1. Fetch the page and parse meetings **once** for all servers. Keep those with `meetingDate >= today`
   (America/Chicago). Each agenda PDF is downloaded once and cached, however many servers use it.
2. For each configured server: drop quorum notices unless that server turned them on (match on
   title "Possible Quorum").
3. Group the remaining meetings by date. Steps 4–6 run per server, with that server's forum, tag
   and role. A server whose forum is gone or unusable is logged and skipped; the others carry on.
4. New day → parse each meeting's agenda PDF, create the forum post with the `DART` tag, mention
   the role if configured, save state.
5. Known day whose fingerprint changed → re-render the whole day and update the post in place:
   edit message 1..n, send extra messages if the day grew, delete leftovers if it shrank. The post
   always reads in time order. This matters because DART publishes agendas for the same day at
   different times, and uploads presentations after the agenda, so links fill in later.
   - If a **meeting was added** to an existing day, also post a short "🆕 Added: Audit Committee
     agenda" message in the thread (no role ping), so followers see activity; edits alone don't notify.
6. Unchanged → skip.

### Post format (one post per day)
- **Title:** with one meeting, its name: `Special Called DART Board of Directors' Meeting – Fri, Dec 18, 2026`.
  With several: `DART Meetings – Tue, Dec 8, 2026`. Discord caps titles at 100 chars; the title is updated if the day grows.
- **Message 1, the day overview:**
  ```
  @Role (if configured)
  📅 Tuesday, December 8, 2026 · 4 meetings · 📺 Watch live
  • 2:00 PM – Special Committee on Safety and Security · Conference Room C
  • 2:30 PM – Audit Committee · Conference Room C
  • 3:30 PM – Committee-of-the-Whole (Work Session) · Board Room
  • 6:15 PM – Board of Directors · Board Room
  📍 1401 Pacific Ave., Dallas, TX 75202
  🗣️ Sign up for public comment · opens December 8, 2026 8:00 AM
  ```
  When every meeting is at the same address, it's shown once; otherwise each line has its own.
  The public comment link (DART's "Addressing the DART Board" online registration) is left out of
  days that only have quorum notices. Registration opens at 8 AM Central on the meeting day; that
  time is a Discord timestamp (`<t:…:f>`), so each reader sees it in their own timezone.
- **Then one message per meeting**, in time order:
  ```
  ## 2:30 PM · Audit Committee
  📍 DART Conference Room C – 1st Floor · 📄 Agenda · 📦 Packet
  1. Approval of Minutes: November 10, 2026
  2. Public Comments – Agenda Item Specific
  3. [Approval of FY2027 Goals and Performance Measures for Chief Audit Officer](presentation-url) +
  4. [Briefing on Proposed Changes to Audit Committee and Internal Audit Charters](url) *
  ...
  ```
- Section headers from the PDF (Consent Items, Individual Items, and so on) shown in bold.
- A meeting longer than one Discord message (2,000 chars) continues in the next message; the board
  agenda is the one most likely to.
- If PDF parsing fails for a meeting: its summary plus the presentation links from the page table, with a note to see the PDF.

### Public comment reminder
At 8 AM (America/Chicago) on a meeting day, the bot posts in that day's thread:
"@here @PublicCommentRole Remember to sign up for public comments: register here" (the role only if
`public_comment_role` is set). Once per server per day; `reminder_sent` in the day's state records it.
A separate loop wakes at 8 AM (and at least hourly, and at start-up, so a restart after 8 AM catches
up). It is skipped once the day's last meeting has started (`remind_until`), and on days with only
quorum notices. `@here` needs the **Mention Everyone** permission in the forum; setup warns without it.

### Slash commands
Global commands, usable in any server the bot is in. Admin-only commands check for **Manage Server**
when they run (Discord's command permissions can't target subcommands).
- `/agenda setup channel:<forum> [role:<role>] [quorum_notices:<bool>] [tag:<name>] [remove_role:<bool>]
  [public_comment_role:<role>] [remove_public_comment_role:<bool>]`
  (admin): checks the bot's permissions in that forum, whether the tag exists or can be created,
  and whether the roles can be pinged. Problems block saving; warnings don't. Options left out keep
  their current value. On save it posts the upcoming meeting days right away. Choosing a different
  forum reposts the upcoming days there; the old posts stay but are no longer updated.
- `/agenda settings`: shows this server's settings.
- `/agenda disable` (admin): stops posting here and deletes the server's settings.
- `/agenda latest`: links to the post for the next upcoming meeting day.
- `/agenda refresh` (admin): checks dart.org now for this server.
- When the bot is removed from a server (noticed live, or at the next start-up), that server's
  settings and state are deleted.

## Configuration (env vars)

| Var | Purpose |
|---|---|
Only deployment settings are env vars; per-server choices are made with `/agenda setup`.

| Var | Purpose |
|---|---|
| `DISCORD_TOKEN` | Bot token (Key Vault secret) |
| `POLL_MINUTES` | Default `120` |
| `STATE_BACKEND` | `table` (Azure) or `sqlite` (local) |
| `AZURE_TABLES_ENDPOINT` | Table Storage endpoint when `STATE_BACKEND=table` |
| `AZURE_CLIENT_ID` | Client ID of the user-assigned managed identity (set by the Bicep template) |
| `DRY_RUN` | Print posts to stdout instead of sending them |

## Discord setup (you)
1. At https://discord.com/developers/applications, click **New Application** (name it, for example, "DART Agendas").
2. **Bot** tab: click **Reset Token** and copy the token into `.env` as `DISCORD_TOKEN`. Leave all
   *Privileged Gateway Intents* off; the bot doesn't need them. Turn **Public Bot** off, so only you
   can add it to servers. (The invite link below still works for you while it's off.)
3. **General Information** tab: copy the **Application ID**.
4. Invite the bot (replace `APP_ID`):
   `https://discord.com/oauth2/authorize?client_id=APP_ID&scope=bot%20applications.commands&permissions=274878106624`
   That grants only: View Channels, Send Messages (Create Posts on forums), Read Message History,
   Send Messages in Threads, and Mention Everyone (so the meeting-day reminder's `@here` pings; the
   bot never sends `@everyone`). No privileged intents. The bot edits, deletes and renames only its own
   posts, which needs no extra permission. Keep the `DART` tag *not* moderator-only, or the bot will
   need Manage Threads to apply it.
   Repeat this step for each server.
5. In each server's forum channel, create a tag named **DART** by hand (the bot would need Manage
   Channels to create it).
6. Once the bot is running, a server admin runs `/agenda setup channel:#your-forum`, optionally with
   `role:@Transit` to ping. The role must be mentionable, or the bot needs Mention Everyone; setup
   says so if not. The first time the commands are registered, Discord can take up to an hour to
   show them.

## Azure deployment
See [infra/README.md](infra/README.md) for the steps. What `infra/main.bicep` creates:
- Container Apps environment and app with `minReplicas=1`, `maxReplicas=1` (a single instance
  avoids duplicate posts), 0.25 vCPU / 0.5 GiB, no ingress.
- Storage account with the `postedmeetingdays` table. Account keys are disabled; a user-assigned
  managed identity gets *Storage Table Data Contributor* on that account only.
- Log Analytics workspace (30 days) for container logs.
- Image from **GHCR** (public, built by GitHub Actions on push to `main`), so no Azure Container Registry.
- **Deploys run from GitHub Actions** after each push to `main`, signing in with OIDC as a managed
  identity that trusts only the repo's `production` environment. Its rights: Contributor on the
  resource group, and role-assignment rights limited by condition to the two roles the template grants.
- The Discord token lives in **Key Vault** (RBAC mode). The container app references it with a
  versionless URL, so a new token set in the vault is picked up within about 30 minutes, with no
  redeploy. Only the bot's identity can read it (*Key Vault Secrets User*).
- `azure_tables.py` uses the async `azure-data-tables` client with `azure-identity`'s
  `DefaultAzureCredential` (managed identity in Azure, `az login` locally).

## Milestones
1. ✅ **Parser:** `source.py` + `agenda_pdf.py` + the presentation matcher, with tests against saved fixtures (board, committee and special-called agendas, plus the edge-case rows above).
2. ✅ **Renderer:** day overview plus per-meeting messages, chunking, link encoding; `DRY_RUN` output reviewed by you.
3. 🟡 **Bot:** (built and unit-tested; needs a live test on a private server) forum post creation, tagging, mention, SQLite state, multiple servers, `/agenda` commands including `setup`.
4. 🟡 **Azure:** Table Storage backend, Dockerfile, Bicep, CI image build and CI deploy job done (OIDC, `infra/setup-github-deploy.sh`); first deploy pending.
5. **Go live:** run `/agenda setup` in the real server; watch the first committee day (Jan 12, 2027) and the board day (Jan 26, 2027).

## Open items
- The Dec 18, 2026 special-called board meeting is upcoming now and is a good first live test.
