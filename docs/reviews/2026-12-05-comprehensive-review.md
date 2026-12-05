# Comprehensive review, 2026-12-05

Scope: the whole repository at `7799ccf` (backend `app/`, frontend
`frontend/`, deploy and CI files, docs). Goal: find what keeps the project
from being dependable for its users and easy to maintain, and say what to
change first.

## Verdict

The scaffolding around the code is in good shape: CI with lint, SAST and
dependency audits, a runbook, backups, a changelog, 162 passing backend
tests. The weak part is the product's core path. Three things account for
most of the findings below:

1. **The transfer loop has no test and loses or damages data on ordinary
   input.** No test drives `TransferEngine._run_inner`. In copy mode one poll
   or location message aborts the job, formatted text is re-sent with literal
   markdown markers, and chats longer than 50,000 messages are cut without a
   word.
2. **Multi-user mode (the hosted instance) does not survive a restart.**
   Every deploy logs every user out, the encrypted sessions kept in SQLite
   cannot be decrypted once both accounts are logged in, and login does not
   use the API credentials the onboarding wizard collects.
3. **Jobs live only in memory, in the server and in the browser.** A page
   refresh hides a running job with no way back to pause or cancel it; a
   server restart ends it; cancel does not free the engine until its current
   sleep ends.

Security-class findings (seven) are not in this file. The repository is
public and `SECURITY.md` routes such reports privately; they were handed to
the maintainer separately.

## How to read this

- **Evidence.** `[tested]` means the behaviour was reproduced with a script
  or a throwaway test against a temporary database, mocked Telegram clients
  and, where it matters, real Telethon 1.46.0 objects. `[code-read]` means
  the lines were re-read and the conclusion follows from them, but nothing
  was run; those are capped at severity M and say what would confirm them.
- **Severity.** H: user-visible breakage or data loss on realistic input.
  M: silent misbehaviour, a broken contract, or divergence between the two
  modes. L: edge case or hygiene.
- Nothing was run against the hosted instance beyond two read-only GETs
  (`/health`, `/api/setup/mode`, the latter reporting multi-user mode).
- Baseline at review time: `pytest` 162 passed, `ruff check` and
  `ruff format --check` clean.

## Findings

### Transfer engine, copy mode, live forwarding

**engine-1 (H) [tested] Copy mode: one message with non-file media aborts
the whole job.**
`app/message_copy.py:65` raises `RuntimeError` when `download_media` returns
nothing and the message has no text. Run through a real Telethon client
object, `download_media` returned `None` for a poll, a location, a venue, a
dice and a contact, and `copy_message` raised for each.
`app/error_strategies.py:57` maps unknown errors to `fail`, and
`app/transfer_engine.py:518` re-raises, so the job ends as `failed` with
"Unexpected error". Reproduced at engine level: three messages, the middle
one of this kind, result `status=failed transferred=1/3`. Re-running does
not help, because the job stops at the same message every time. The live
forwarder stops itself on the same input (`app/live_forwarder.py:218-222`;
reproduced: one poll in copy mode left `active=False`).
Fix direction: a typed "unsupported media" error mapped to `skip` with a
reason the UI can show; later, re-send media kinds that Telegram accepts as
media objects (see architecture C).

**engine-2 (H) [tested] Copy mode re-sends formatted text with markdown
markers and misplaced formatting.**
`app/message_copy.py:44,55,60,63,68` send `msg.text` together with
`formatting_entities=msg.entities`. In Telethon `Message.text` is the text
*unparsed through the client's parse mode*; the raw text is `msg.message`.
Reproduced with a real `Message`: raw `hello world` with bold on "world" is
sent as `hello **world**`, and the bold entity (offset 6, length 5) now
covers `**wor`. A link becomes `see [docs](https://example.com)`. Any
message with bold, italic, code or a text link is affected.
Fix direction: send `msg.message` with `msg.entities`; measure the caption
limit on the raw text.

**engine-3 (H) [tested] Chats over 50,000 messages are truncated silently,
oldest messages first.**
`app/transfer_engine.py:257-267` collects newest to oldest and stops at
`max_messages`; the job then reports `completed`. Reproduced with a cap of
3 over 5 messages: only ids 3, 4, 5 were forwarded. In single-user mode the
cap is the constructor default, because `app/main.py:133` builds the engine
without `max_messages`; `MAX_MESSAGES_PER_JOB` in `.env.example:17` has no
effect there. A re-run collects the same newest 50,000, so the older part
is unreachable unless the user thinks of a date filter.
The same design holds every `Message` object in memory for the whole job:
about 2.4 KiB per text-only message measured with `tracemalloc`, so about
116 MiB for a 50,000-message job, against a 512 MB container limit
(media-bearing messages are larger; not measured).
Fix direction: iterate in pages from oldest to newest and process each page
before fetching the next (architecture B); if a cap stays, report it in the
result instead of `completed`.

**engine-4 (M) [tested] De-duplication crosses destinations when the target
is Saved Messages.**
`app/database.py:188-201` drops the destination filter when `dest_chat_id`
is `None`, which is what a Saved Messages job passes
(`app/transfer_engine.py:217-222`). Reproduced: after a job from chat 100
to group 555, a new job from chat 100 to Saved Messages finished with
`forwarded=0 skipped=2`. The key also has no source account, so the same
chat id read from the other account is treated as the same source (not
reproduced).
Fix direction: key checkpoints by source account, source chat, target type
and target chat.

**engine-5 (M) [tested] Cancel does not stop the task, so a new job is
refused until the current sleep ends.**
`cancel()` (`app/transfer_engine.py:130-133`) only sets a flag. The task
keeps sleeping in the batch cooldown (line 402, 15 s), the long pause (1 to
3 min) or a FloodWait (line 532, as long as Telegram says), and `start()`
(line 90-91) answers 409 "already in progress" while the UI shows
"cancelled". Reproduced with a 15 s cooldown.
Fix direction: make the waits cancellable, or cancel the task and finalise
in one place.

**engine-6 (M) [tested] Live forwarding drops the message that hit a
FloodWait.**
`app/live_forwarder.py:214-217` sleeps and records the flood, then returns:
no retry, no `failed` count. Reproduced: one forward attempt, stats all
zero.

**engine-7 (M) [tested] A failed job is stored with zero counts.**
`app/transfer_engine.py:449` writes `failed` without counters. Reproduced:
the history row says `transferred_count=0` while one message had been
sent.

**engine-8 (M) [code-read] Up to 19 sent messages are re-sent after a hard
kill.**
`record_message` does not commit (`app/database.py:153-168`); the engine
commits every `batch_size` messages (`app/transfer_engine.py:405-407`). A
SIGKILL (the runbook's exit 137, or `docker stop` after its timeout) loses
the uncommitted `done` rows, and the next run sends those messages again.
Each message already costs about 3 s, so a commit per message is free.
Would confirm: kill the process mid-batch and count rows.

**engine-9 (M) [code-read] Copy mode turns a text message with a link
preview into a photo post.**
For such messages `msg.media` is a web-page preview, and Telethon's
`download_media` picks the preview's photo or document
(`telethon/client/downloads.py`, web-page branch). The copy path then
uploads that file with the text as caption. Would confirm: one real message
with a link preview through copy mode.

**engine-10 (L) [tested] The account-age delay multiplier never applies.**
`app/transfer_engine.py:605` reads a `date` attribute that Telethon's
`User` does not have, so the multiplier stays 1.0. `CLAUDE.md:139` still
lists "new accounts: all delays x2" as behaviour.

**engine-11 (L) [code-read] Smaller engine points.**
The keyword whitelist lets media-only messages through
(`app/transfer_engine.py:341`). A message that hits FloodWait three times
is counted as failed with no row and no event (lines 526-554). `date_to`
collection adds a day (line 239) that the loop then cuts off (line 313),
so `total` is too high and the bar stops short of 100%. The daily cap is
kept in memory and resets on restart; after the cap is hit each manual
resume moves one message until 24 h have passed.

### Multi-user sessions and login

**auth-1 (H) [tested] A restart logs every user out, and stored sessions
cannot be restored.**
Three separate causes; the first two were reproduced, the third is from
reading the code:
- Only `/api/user/*` reaches the rebuild path (`app/middleware.py:117`).
  The routes the app actually uses look in the in-memory registry only
  (`app/middleware.py:65`, `app/routes/auth.py:195`,
  `app/routes/transfer.py:63`, `app/routes/live.py:50`). After clearing the
  registry, a valid cookie gets an empty `/api/auth/status` and 401 from
  `/api/chats/account_a`, and the frontend sends the user back to
  onboarding.
- When the second account logs in, the row's `user_id` and credentials are
  re-keyed to that account's id (`app/routes/auth.py:110-148`), while the
  first account's session blob stays encrypted under the first id. Rebuild
  then logs "Failed to decrypt session_a" and returns 401.
- A rebuilt context has no engine and no live forwarder
  (`app/middleware.py:268-278`), so transfers would answer "Please
  re-login" even if decryption worked.
Net effect on the hosted instance: every `docker compose up -d` ends all
sessions, running jobs and live forwards, and the encrypted data kept at
rest serves no purpose.

**auth-2 (H) [tested] Multi-user login does not use the credentials the
user submits.**
`app/routes/auth.py:245-250` builds the login client from the server's
`TELEGRAM_API_ID` / `TELEGRAM_API_HASH`. With none configured, send-code
answers 500 "Telegram API credentials not configured" right after a
successful `/api/setup/credentials`. With them configured, both logins ran
with the server's id although the user had submitted another. `README.md:41`
says each user provides their own. The suite does not catch this because
every multi-user test sets the server variables. What the production
`.env` contains was not checked; either hosted login is down or the
credentials step collects something that is not used for login.

**auth-3 (H) [tested] Single-user mode: an abandoned login blocks that
phone number until the process restarts.**
A second send-code for a phone number that already has a pending login is
refused (`app/routes/auth.py`, `send_code`), and in single-user mode the
pending entry is never removed. Reproduced: same phone 20 minutes later,
past the 15 minute lifetime, still 409. The login form has no "resend
code" or "change number"
(`frontend/src/features/onboarding/LoginStep.tsx:44`), so a reload after
requesting a code is enough to get stuck.

**auth-4 (M) [tested] `MAX_SESSIONS_PER_USER` has no effect.**
The per-user count is taken before the real Telegram user id is known
(`app/user_context.py:66`), so it is always 0, and the index is not updated
when the id arrives (`app/routes/auth.py:148`). Reproduced: after both
logins the context carries the real id while the index still holds the
placeholder.

**auth-5 (M) [code-read] The relay group is never persisted, so each new
session manager creates another one.**
Every caller uses `ensure_relay_group()` without `db` or `user_token`
(`app/transfer_engine.py:186,197`, `app/live_forwarder.py:93,106`), so the
save at `app/telegram_client.py:181-184` never runs and the `relay_groups`
table stays empty. With auth-1, each restart followed by a relayed transfer
leaves one more "TMM Relay" supergroup in the user's account. Would
confirm: two session managers over the same mocked accounts.

### API

**api-1 (M) [tested] `estimate-count` with a date range walks the whole
chat history.**
`app/routes/transfer.py:204-213` iterates from the oldest message and only
caps the number of matches. Reproduced: 30,000 messages older than
`date_from` meant 30,000 iterations for a count of 0. The frontend calls
this on every chat selection and date change. It also uses `reverse=True`,
which the engine avoids because it "hangs on some chat types"
(`app/transfer_engine.py:227`), with no timeout.
Fix direction: pass `offset_date` and bound the number of iterations.

**api-2 (L) [code-read] Unvalidated dates and entity lookups answer 500.**
`datetime.fromisoformat` on query strings
(`app/routes/transfer.py:201-202`, `app/routes/chats.py`), and unguarded
`get_entity` in chat info and live start.

### Frontend

**web-1 (H) [tested] Refreshing the page during a job hides the job and its
controls.**
`frontend/src/pages/DashboardPage.tsx:10` chooses the view from an
in-memory store that starts as `idle`; the only call to
`/api/transfer/status` is inside the progress view
(`frontend/src/features/dashboard/TransferProgress.tsx:101`). A throwaway
test with the server reporting a running job rendered the builder and made
no status call. From there "Start Transfer" answers "A transfer job is
already running" (`TransferBuilder.tsx:116`) and nothing in the UI can
pause or cancel it. Jobs run for hours; a refresh is ordinary input.

**web-2 (M) [tested] After a job ends the progress view reconnects once a
second, and a failed job shows "Connection lost" as its reason.**
The server closes the stream after a terminal event
(`app/routes/transfer.py:117`). `useSSE` treats that as an error and
reconnects; `retries` resets on every open
(`frontend/src/hooks/useSSE.ts:35-53`), so the limit of 10 is never
reached: in a throwaway test, 15 terminal cycles opened more than 11
connections. The error handler
(`TransferProgress.tsx:113-115`) overwrites `lastError`, and `handleFailed`
(line 77) ignores the reason the server sends.

**web-3 (M) [code-read] The date range uses local calendar days stamped as
UTC.**
`TransferBuilder.tsx:85,88` format the picked local date and append `Z`;
the calendar dots are computed in UTC (`app/routes/chats.py:247`). A user
at UTC+8 who picks 1 December gets 1 December 08:00 to 2 December 07:59
local time.

### Deploy, CI, configuration, docs

**ops-1 (H) [tested] The restore runbook leaves the database read-only for
the app.**
`OPERATIONS.md:174,179` chown the restored files to `100:101`. The image's
user is `999:999` (`Dockerfile:25`, `useradd --system` on Debian).
Reproduced in a throwaway volume: after the documented `cp` and `chown`,
uid 999 reads the database but a write fails with "attempt to write a
readonly database". The procedure fails exactly when it is needed.
Fix direction: chown by name inside the app image, or to `999:999`, and add
a post-restore write check.

**ops-2 (M) [tested] A `.env` written from `.env.example` crashes startup
outside Docker.**
`app/config.py:93` reads `.env` with pydantic-settings' default of
rejecting unknown keys. `CORS_ORIGINS`, `DOMAIN`, `TLS_MODE`, `APP_TAG` and
`PORT` are not fields; with `CORS_ORIGINS` and `DOMAIN` in the file,
`Settings()` raised "Extra inputs are not permitted". In Docker the file is not in the image, so it works there.
`CORS_ORIGINS` is read with `os.getenv` at import (`app/main.py:166`), so
outside Docker it would be ignored even if accepted.

**ops-3 (M) [tested] Docs describe behaviour the code does not have.**
- `README.md:34`: single-user is "the default". The code default is
  multi-user (`app/config.py:8`); only `.env.example` sets it to true.
- `README.md:41`: each user's own API credentials (see auth-2).
- `README.md:109`: "No message storage". Message content is not stored,
  but single-user mode keeps message ids and per-chat metadata in SQLite;
  the sentence should say what is kept.
- `CLAUDE.md:127`: use `iter_messages(reverse=True)`. The engine avoids it
  on purpose.
- `CLAUDE.md:139`: new-account multiplier (see engine-10).
- `.env.example:17,19`: `MAX_MESSAGES_PER_JOB` (multi-user only) and
  `MAX_SESSIONS_PER_USER` (no effect, auth-4).

**ops-4 (M) [tested] `npm run lint` cannot run, and CI never builds or
lints the frontend on a pull request.**
`frontend/package.json:12` calls `eslint`, which is not a dependency and
has no config ("eslint: not found"). CI runs `tsc -b` and the tests
(`.github/workflows/ci.yml:55-56`); `vite build` happens only in the Docker
job, which runs on push to `main`.

**ops-5 (L) [code-read] Builds are not reproducible and the dependency
queue is stale.**
`npm install` instead of `npm ci` (`Dockerfile:7`, `ci.yml:52`); Python
dependencies are resolved at image build with no lock file
(`Dockerfile:20`). Python 3.11 is declared supported but only 3.12 is
tested (`ci.yml:17,31`). 17 Dependabot pull requests are open, the oldest
from 2026-05-21. Version strings disagree (`pyproject.toml` 0.3.0,
`frontend/package.json` 0.1.0) and the changelog has no 0.2.0.

**ops-6 (L) [code-read] Test coverage misses the core.**
22 backend test files, none of which runs the transfer loop; engine-1 to
engine-7 all sit there. 4 frontend test files for 29 `.tsx` files, none
rendering a component.

**ops-7 (L) [code-read] Versioned files carry a home-directory path.**
`OPERATIONS.md:148` and `scripts/backup.sh:19`.

### Dimensions with nothing more to report

- Parity between the two modes: the divergences found are the ones listed
  above (history, export and de-duplication exist only in single-user
  mode; `relay_groups` only in multi-user mode and unused there).
  Architecture A removes the cause.
- Committed secrets: none found in tracked files.
- Backup script: the two earlier fixes (cron `USER`, rollback pin) hold;
  no new finding besides ops-1.

## Architecture: what to change

These are recommendations, not defects. Each says what it rests on.

**A. One way to resolve "who is calling".** Five helpers do this today
(`_get_session_manager`, `resolve_session_manager`, `_get_engine`,
`_get_live_forwarder`, `require_user`), each branching on the mode, and
only one of them knows how to rebuild a context. auth-1 is the direct
result. One FastAPI dependency should return a context in both modes
(single-user is one implicit context), run the binding check, refresh
`last_active`, and rebuild from the database when needed. Basis: inference
from auth-1; FastAPI dependencies are the framework's documented
mechanism for this.

**B. A durable job model.** Persist the job and a per-message checkpoint
for every mode, iterate the source in pages, resume unfinished jobs at
startup, make every wait cancellable. This removes engine-3, engine-5,
engine-8, the restart half of auth-1, and gives web-1 something to restore.
It needs a decision from the maintainer: multi-user mode is "RAM only" by
design, and checkpoints mean storing message ids (not content) for hosted
users. Basis: inference from the findings; the id-only checkpoint already
exists for single-user mode.

**C. An explicit table of message kinds for copy mode.** For each kind
(text, photo, document, album, poll, location, contact, link preview,
service message): re-upload, re-send the media object, or skip with a
stated reason, each with a fixture test built from real Telethon objects.
Covers engine-1, engine-2, engine-9. Basis: inference; which kinds Telegram
accepts as re-sendable media objects must be checked against Telethon's
docs per kind before implementing.

**D. Schema versions.** The schema is `CREATE TABLE IF NOT EXISTS` only, so
B and engine-4 cannot change a column on an existing volume. SQLite's
`PRAGMA user_version` plus an ordered list of migration functions is enough
at this size. Basis: confirmed fact about SQLite; the choice against a
migration framework is a judgement of scale.

**E. A fake Telegram client for tests.** Most findings above were
reproduced with about 40 lines of mocks around the engine. Turning that
into a shared fixture is the enabler for every engine fix, since each fix
should start from a failing test. Basis: this review's own scripts.

**F. CI that fails where users would.** Frontend lint and `vite build` on
pull requests, lock files for both ecosystems, the Python version matrix
matching what `pyproject.toml` claims, and a decision on the Dependabot
queue (merge, or ignore majors that are not planned). Basis: industry
convention.

Not recommended at this scale: a different database, a task queue, more
than one worker, a metrics stack. Telethon sessions pin the app to one
process, and `OPERATIONS.md` already records the monitoring omissions as
deliberate.

## Usability: what users would notice

Suggestions, in the order of expected benefit.

1. **Come back to a running job** after a refresh or a second tab (web-1),
   and after a restart once B exists.
2. **Tell users how long it will take before they start.** The daily cap is
   1,500 messages, so a 50,000-message chat needs at least 34 days, and
   after the cap the job waits for a manual resume. The confirm dialog
   shows only a message count. Showing the duration, and resuming on its
   own when the 24 h window reopens, would prevent most surprises.
3. **Show what the server already reports.** The engine emits per-file
   progress, per-message skip and failure reasons, rate-limit events and
   the effective mode (forward, relay, copy); the progress view listens to
   none of them (`TransferProgress.tsx:117-130`). A large upload looks
   frozen and a silent downgrade to copy mode is invisible.
4. **A login form that can go back.** Resend code, change number, and a
   message that says how long to wait (auth-3). Telethon also offers QR
   login (`TelegramClient.qr_login`), which avoids typing a code into a
   third-party site; worth evaluating for the hosted instance.
5. **Dates in the user's time zone** (web-3).
6. **A list of what was not transferred**, with reasons, and a "retry
   failed" action; in multi-user mode there is no export today.

## Roadmap

One row is one pull request. Batches are independent unless the last
column says otherwise. Security batches are tracked privately and should
go first.

| # | Batch | Findings | Sev | Depends on |
|---|-------|----------|-----|------------|
| 0 | Private security batches | (private) | H/M | none |
| 1 | Restore runbook ownership and post-restore check | ops-1 | H | none |
| 2 | Fake Telegram client fixture, first engine-loop tests | ops-6, arch E | enabler | none |
| 3 | Copy mode: raw text with entities; unsupported media skips | engine-1, engine-2, engine-9 | H | 2 |
| 4 | Decide and fix which credentials multi-user login uses | auth-2 | H | maintainer decision |
| 5a | One context dependency for every route; rebuild restores engine and forwarder | auth-1, auth-4 | H | 4 |
| 5b | Encryption key id that does not change when the second account logs in | auth-1 | H | 5a |
| 6 | Pending-login lifetime; resend and change number | auth-3 | H | none |
| 7 | Dashboard restores the server's job state; SSE stops on terminal events | web-1, web-2 | H | none |
| 8 | Cancellable waits; commit per message; counts on failure | engine-5, engine-7, engine-8 | M | 2 |
| 9 | Schema version; checkpoint key with account and target | engine-4, arch D | M | 2 |
| 10 | Paged iteration, no silent cap | engine-3 | H | 2, 9 |
| 11 | Live forwarder retry after FloodWait; relay group persistence | engine-6, auth-5 | M | 5a |
| 12 | Bounded `estimate-count`; date validation; time-zone-correct range | api-1, api-2, web-3 | M | none |
| 13 | Settings accept deployment keys; CORS through settings | ops-2 | M | none |
| 14 | Docs match behaviour; remove or implement the account-age rule | ops-3, engine-10, ops-7 | M | 4 |
| 15 | Frontend lint and build in CI; lock files; Python matrix | ops-4, ops-5 | M | none |
| 16 | Durable jobs in multi-user mode, resume at startup | arch B | feature | 5b, 9, 10, maintainer decision |

Legend: `#` is the suggested order; `Findings` are the ids used above;
`Sev` is the highest severity in the batch (H, M, L as defined in "How to
read this"; "enabler" and "feature" are not defect fixes); `Depends on`
lists batch numbers that must merge first, or a decision only the
maintainer can make.

Batch 10 is listed after 9 although it is H, because paging changes how
checkpoints are read; batch 3 and batch 7 are the quickest H fixes.

## Decisions only the maintainer can make

1. **auth-2**: should the hosted instance log users in with the server's
   API credentials (drop the credentials step) or with their own (fix the
   login path)? The onboarding flow, the README and the stored data all
   follow from this.
2. **Architecture B**: may multi-user mode store message ids as
   checkpoints? Without that, hosted jobs cannot resume and re-runs
   duplicate.
3. **What the production `.env` contains** for `TELEGRAM_API_ID`; it
   decides whether auth-2 is an outage or a design mismatch.
