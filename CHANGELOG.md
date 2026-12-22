# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.5.0] - 2026-12-23

### Added

- A new transfer page. Any number of chats can be selected at once (all of them, or all groups, channels or private chats), and by default each arrives in a new chat of its own. The page adds up the messages of all selected chats and says how long the transfer takes; while it runs, it shows how every chat is doing and lets you skip one, leave out waiting ones or stop everything.
- A new landing page in both languages. It shows what the tool does with a demonstration to try out, says who does not need it (Telegram can change the number of an account by itself), what cannot be brought along, and how long a transfer takes.
- Login by QR code: scan it with a phone on which the account is already logged in, instead of waiting for a code. Accounts with a two-step verification password are asked for it afterwards.
- The interface is available in Traditional Chinese. The browser's language decides, and a selector in the navigation changes it.
- The setup page explains what the API credentials are for and what to do when my.telegram.org only answers "ERROR".
- Several chats can be transferred as one piece of work: they run one after another at one pace, a chat that fails does not stop the ones after it, and chats that are still waiting can be taken out. After a server restart, Continue picks up the whole list where it stopped. If an account stops working, the chat in hand and the remaining ones are kept for later instead of failing one by one.
- A history page, on hosted instances too (for one's own transfers only): what was transferred, which messages could not be and why, and an export of the message log. Any earlier transfer (or list of chats) can be run again with one click; it sends only what is new or failed before.
- A transfer can create its own destination: a private group (or, for a channel, a channel) in the destination account, named after the source chat. A later transfer of the same chat goes on in the same place, and a chat with nothing to transfer creates nothing.
- Copy mode can write the author and the original date into the first line of every message. Telegram itself gives every transferred message the date of the transfer.
- Albums stay albums. Photos, videos and files that were sent as one album arrive as one album, in every mode; they used to arrive as separate messages. Each message of an album still waits its turn at the rate limiter and counts towards the daily cap.
- Copy mode keeps replies: a copied message that answered another one answers its copy, also when the first message was copied by an earlier transfer. (Telegram does not keep replies on forwarded messages.)
- For operators of a multi-user site: `OFFER_SITE_CREDENTIALS=true` lets visitors use the site's Telegram API credentials instead of getting their own. Off by default.

### Changed

- Live forwarding sends new messages one after another, in the order they arrive.
- Visitors of the landing page load only that page; the application follows when it is opened.
- The tool's own relay group no longer appears in the list of chats to transfer.
- Copy mode no longer downloads and re-uploads files that Telegram already has. The destination account sends them again by reference, taken from the source chat if it can see it, else from the relay group. Voice messages, round videos and stickers stay what they are, and the 2 GB upload limit no longer applies to them. Files are still downloaded and uploaded when the source chat protects its content; they, too, now keep their kind. The pace per message is unchanged.

### Fixed

- A file or album that Telegram refuses ended the whole job with "Unexpected error". An album is then sent message by message, and only the refused file is left out, with the reason.
- The history named a chat that a transfer had just created "no longer in the account".
- A login that Telegram had accepted was reported as failed when the connection dropped right afterwards, and the account could then neither be used nor logged in again. The QR code page also gave up at the first request that did not get through.
- After logging in with another Telegram account, the chats of the previous one were still listed for up to five minutes.
- The history showed 0 transferred messages for a transfer that a restart had cut short.
- After a long connection outage, files copied from a chat with protected content could fail because the messages read before it were out of date. They are read again.
- A connection lost while a job was creating its destination chat ended the job, or left it with two chats. The job waits for the connection and looks for the chat first.
- An error from Telegram while reconnecting ended a job, and ended live forwarding without saying so. Both try again, and give the reason if the account was logged out.
- A relay group that the other account could not join (for example because it is in as many groups as Telegram allows) was left behind and another one was created, in copy mode for every file. The same group is now used until the account can join it, and a job that cannot have one asks once.
- Transferring a chat again failed when the account had been removed from the chat created for it, or that chat had been deleted. A new one is created, as intended.
- More messages than the daily cap could be sent within 24 hours when a job or chat started while yesterday's messages were just leaving the count. The cap now holds for any 24 hours.
- Live forwarding stopped for good, without saying so, when the connection to Telegram was lost for longer than a few attempts. It reconnects now for as long as it is on, and fetches the messages it missed.
- The announced duration of a short copy read "at least under a minute".
- The landing page linked to a repository that does not exist, promised files up to 4 GB, and gave self-hosting steps that did not lead to a running app.
- Without a date range, the number of messages and the time a transfer takes were never shown: the count always came out as 0.
- The list of chats ended after the 50 most recent ones, and the list of destinations after 100. All chats are listed now, searching and sorting covers all of them, and channels the destination account cannot post in are not offered as a destination.
- A lost connection no longer costs messages or the job. Telethon gives up reconnecting after three attempts, after which every message failed; a job now waits for the connection, for as long as it takes, and says so on the progress page.
- A few failed attempts by Telegram to serve a request (its own internal errors, or short rate limits in a row) ended the job with "Unexpected error". They are retried, and what cannot be sent is reported per message.
- A destination nobody can write to ends the job at once with a clear reason; it used to skip every message, one by one. A kind of message the destination forbids (such as photos in a group without them) is skipped with a reason instead of ending the job, and slow mode is waited out.
- A forwarded transfer skipped messages the destination account cannot see because it joined the group later. They now go through the relay group.
- Forward mode could forward the wrong messages from a basic (small, old-style) group that both accounts are in. Message ids in basic groups count per account, and the source account's ids were used on the destination account's copy of the group. Such groups now go through the relay group, like private chats.
- Transfers from Account B to Account A that need the relay group failed, because Account B used Account A's access to it. Each account now uses its own.
- After a server restart, a hosted session no longer knew any chat by id: "Continue" on an interrupted transfer could fail or fall back to copying, and another relay group was created. Chats are now looked up in the account's chat list when needed.
- A transfer from a chat that the account no longer has ends with "Chat not found in this account" instead of "Unexpected error".

## [0.4.0] - 2026-12-05

A correctness, security and durability release. It follows a full review of the code (`docs/reviews/2026-12-05-comprehensive-review.md`). The findings of that review, and the security findings reported alongside it, are addressed here, with one exception: a lock file for Python dependencies and the open dependency updates (ops-5) follow in the next release.

Upgrade notes:

- **Security:** read the "Security" section if your copy is reachable by other people or runs in multi-user mode.
- **Docker self-hosters:** the app is no longer reachable from other machines by default. See "Breaking for LAN setups" under "Changed".
- **Database:** the schema is upgraded automatically at startup (to version 5). Take a backup first: going back to 0.3.0 needs it. The 0.3.0 image does not notice the newer schema; it starts, and then fails when it writes the calendar cache. From 0.3.1 on, an image that is older than the database refuses to start (see `OPERATIONS.md`, "Rolling back").
- **Production deploys:** run the `caddy reload` step now listed in `OPERATIONS.md`, or use `scripts/deploy.sh`.
- **Multi-user instances:** server-side `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` are no longer used; each user logs in with the credentials they enter.
- **Hosted (multi-user) instances** now keep a record of each transfer: job settings and message ids, no message content. See the first entry under "Changed" and the README's Security section.
- **Jobs and restarts:** a job that a restart cuts short is no longer marked cancelled; the dashboard offers to continue it.
- **Frontend toolchain:** Node.js 26, React 19, Tailwind CSS 4 and daisyUI 5. Self-hosters who build the image themselves need nothing new; the interface looks slightly different.

### Added

- A transfer that a server restart cut short can be continued. At startup every unfinished job is marked interrupted; the dashboard then shows "A transfer was interrupted by a server restart" with how far it got, and Continue starts it again with the same settings, sending only what is left. Discard removes the offer. Nothing starts again by itself. Continuing is refused if the Telegram accounts logged in are not the ones the job ran with, and a job can be continued once. Works on hosted and single-user instances; single-user instances used to mark such jobs cancelled.
- The transfer progress view now shows what the server already reports: that the source chat is being read before the first message is sent (instead of "0 / 0"), how messages are actually being transferred (forwarding, forwarding through a relay group, or copying, which can differ from what was requested), the download and upload progress of the file in hand, and a list of the messages that were skipped or failed with the reason for each. The list stays on the result screen.

- The confirmation dialog says how long a transfer will take: the sending time at the current rate limits, or, past the daily cap, the number of days, with the conditions under which a job that long stops (a server restart; on a hosted instance, a session not used for `SESSION_EXPIRY_DAYS`). The figure comes from the limiter's settings and is checked against the limiter itself in the tests: about 4.5 s per forwarded message, 4.95 s per copied text message.
- Login form: "Resend code", "Use a different number" and (2FA step) "Start over" buttons, and a link back to the API credentials step in the multi-user wizard. Before, the only way to correct a mistyped phone number or get another code was to reload the page.
- The database now carries a schema version (`PRAGMA user_version`) and is upgraded by ordered migrations at startup, each in one transaction. Both operating modes share one schema. A database written by a newer build is refused with a clear error instead of being opened against a schema the running build does not know; `OPERATIONS.md` describes what that means for rollbacks.

### Changed

- **Hosted (multi-user) instances now keep a record of each transfer**, as single-user instances always have: the job's settings and, per message, its id, its outcome and a short reason. No message text or media. Starting the same transfer again, after a server restart or from another device, therefore sends nothing twice; the progress view says how many messages an earlier job already transferred, and reports a run with nothing left to send as such instead of as "0 transferred". The records belong to the user who started the job. They are deleted by "Delete All My Data" and when the user's last session ends, and one user's records never count for another. README and the landing page state what is stored. If the server stops between sending a message and recording it, that one message is sent again by the next run.
- Job ids are 32 characters (were 8, which collide once a hosted instance has run enough jobs).
- "Delete All My Data" and session expiry now wait for a running job to end before removing data; before, the job was only told to stop.
- Database schema version 5 (`transfers.owner_user_id`). The upgrade runs at startup and keeps all rows. As with every schema change, an older image refuses to start on the upgraded database: to roll back, restore the backup taken before the upgrade.
- A job that reaches the daily message cap now waits for the next 24-hour window and continues by itself. Before, it paused and needed a click on Resume, and then paused again before every following message until the window reopened. The progress view shows when it will continue, in local time, also after a page reload; Pause and Cancel work during the wait.
- Tailwind CSS 3.4 → 4.3 and daisyUI 4 → 5, which have to move together. Styling is now configured in `src/index.css` and `tailwind.config.ts` is gone. The interface takes on daisyUI 5's look: smaller corner radii, tighter spacing, a darker highlight for the active menu item. daisyUI 5 removed the form classes this app used in 62 places (`form-control`, `label-text`, `input-bordered`, `select-bordered`); they are replaced, and four layout regressions found by comparing screenshots of every screen were fixed (menu item width, the account badges in the sidebar, label spacing in forms, the button in the settings "danger zone"). Browsers older than Safari 16.4, Chrome 111 and Firefox 128 are no longer supported by Tailwind 4.
- The Docker image runs on Python 3.15 (was 3.12). CI's main backend job follows the image; the second job stays on 3.11, the oldest supported version. `pyproject.toml` lists 3.13 to 3.15 as supported.
- Frontend test tooling: Vitest 4 → 5, jsdom 29 → 31, `@testing-library/jest-dom` 6 → 8. No test needed changing.
- Vite 5.4 → 8.4 with `@vitejs/plugin-react` 4 → 6. Vite 8 bundles with Rolldown instead of esbuild and Rollup; on this code the production JavaScript is 3.6% smaller (478 kB against 496 kB, 141.5 kB against 147.0 kB gzipped) and builds in about half the time. `vite.config.ts` uses `import.meta.dirname` instead of `__dirname`, as Vite's native config loader requires.
- `zustand` 4.5 → 5.1. The stores use the curried `create<T>()(...)` form and every component selects a single field, which is the usage version 5 keeps unchanged.
- `react-router` 7.18 → 8.5. Version 8 needs React 19.2.7 or later and removes the `react-router-dom` package, which the app had already stopped using; the declarative routing API it uses is unchanged.
- React 18.3 → 19.3 (with `react-dom` and their type packages). No source changes were needed: the app already used the new JSX transform, `createRoot`, and no API that React 19 removed.
- Frontend dependencies updated within their declared ranges (103 packages in the lock file, among them TanStack Query and Virtual, PostCSS, Autoprefixer, Vitest, Testing Library).
- The frontend is built with Node.js 26 (the current LTS line) in the Docker image and in CI, up from 22. `package-lock.json` is written by the same npm major (11) that developers on Node 26 use; the npm 10 in the Node 22 image could no longer update the lock file at all (`Cannot read properties of null (reading 'edgesOut')`).
- CI: `actions/checkout` 4 → 7, `actions/setup-python` 5 → 7, `docker/setup-buildx-action` 3 → 4, `docker/setup-qemu-action` 3 → 4, `github/codeql-action` 3 → 4.
- Python dependencies are now pinned, with hashes, in `uv.lock`. The Docker image and both CI test jobs install exactly those versions and fail if the lock file no longer matches `pyproject.toml`; before, every image build resolved the newest versions allowed by the ranges in `pyproject.toml`. `pip-audit` now audits the lock file. Dependabot keeps `uv.lock` up to date (the `uv` ecosystem replaces `pip` in its configuration). Run `make lock` after changing a dependency.
- **Breaking for LAN setups:** `docker-compose.yml` now publishes the app on `127.0.0.1` instead of every interface. Single-user mode has no authentication, so the old default exposed both logged-in Telegram accounts to anyone who could reach the port. If you open the UI from another machine, use an SSH tunnel or set `BIND_ADDR=0.0.0.0` in `.env` (new, documented in `.env.example` and the README). The production overlay is unaffected.
- The frontend is now linted. `npm run lint` called ESLint, which was neither installed nor configured, so the command had never run. ESLint is set up with the typescript-eslint and React hooks rule sets, runs in CI with warnings treated as errors, and the seven problems it found are fixed (refs written during render in the SSE hook and the FloodWait timer, a state reset inside an effect in the chat picker).
- CI and the Docker image install frontend dependencies with `npm ci`, so they use exactly the versions in `package-lock.json`. CI also runs the backend tests on Python 3.11, the oldest version `pyproject.toml` declares, next to 3.12.
- Multi-user sessions now end `SESSION_EXPIRY_DAYS` after the last request instead of that long after creation: activity is written to the session row, and the cookie is renewed on each visit. Before, a session (and any live forwarding it ran) was cut off seven days after setup no matter how recently it was used. Sessions that never complete a Telegram login are removed after one hour without a request.
- CI now runs the full frontend production build (`npm run build`) on pull requests. Before, only `tsc -b` ran there and `vite build` first ran in the Docker job after merge, so a change that broke the bundle could merge with green checks.

### Removed

- The "new account" delay multiplier (and its four settings, `NEW_ACCOUNT_DAYS`, `NEW_ACCOUNT_MULTIPLIER`, `MEDIUM_ACCOUNT_DAYS`, `MEDIUM_ACCOUNT_MULTIPLIER`). It read an account creation date that Telegram's API does not provide, so it never changed a delay; each job only spent one extra request on it.

### Fixed

- A FloodWait is now shown while it lasts. The progress view has a countdown for it ("Rate limited by Telegram. Please wait 1:35"), but it only read the flag from progress events, and none is sent during the wait; the server's `rate_limited` event was ignored, so the job just looked stuck. The view also follows a pause or resume made in another tab. A test now requires the view to handle exactly the events the server forwards.
- The duration shown before a transfer starts no longer promises more than one job does. On a hosted instance a job stops at `MAX_MESSAGES_PER_JOB` (50,000), so for a larger chat the dialog now says so and estimates those messages only, instead of the whole chat. Where the message count is itself a lower bound ("may be higher"), the time is given as "at least".
- On a hosted instance a job that is only waiting no longer keeps one of the `MAX_CONCURRENT_JOBS` slots: a paused job, a job auto-paused after repeated FloodWaits, and a job waiting at its daily cap (up to a day) give their slot back and queue for one again to continue. Before, ten such jobs would have kept every other user's job in the queue.
- File download and upload progress now reaches the progress view. The engine broadcast it and the view listened for it, but the progress stream did not forward that event type. Tests now compare the engine's events, the stream's list and the view's subscriptions.
- The daily message cap no longer starts from zero after a server restart (or, on a hosted instance, after an idle session was unloaded). The count was kept in memory only. When a job starts, the messages its owner's jobs transferred in the last 24 hours now count against the cap, and the 24-hour window is taken to have begun with the first of them. One hosted user's messages do not count against another's.
- "Already transferred" is now decided per route: the source Telegram account and chat, and the destination account and target (Saved Messages or a specific chat). Before, a transfer to Saved Messages skipped every message that had ever been transferred from that chat to anywhere, and a chat with the same id read from a different account counted as the same source. Transfers recorded by earlier versions are attributed to the accounts logged in when the first job runs after the upgrade (schema migration 4).
- Dates in the transfer form are now days in the user's own time zone. The date range was sent as UTC days and the calendar marked "days with messages" by UTC date, so for a user at UTC+8 picking 1 December meant 08:00 on the 1st to 07:59 on the 2nd, and a day whose only messages were sent before 08:00 could not be picked at all. The browser's time zone is used for the range, the calendar, and the first and last day of the chat; the calendar cache is keyed by time zone (schema migration 3 rebuilds it).
- Documentation now matches behaviour: the README no longer calls single-user mode "the default" (an unset `SINGLE_USER_MODE` means multi-user mode, which refuses to start without `SERVER_SECRET`); `CLAUDE.md` states the 2 GB copy limit and no longer lists the removed new-account rule; the runbook and `backup.sh` no longer carry a home-directory path.
- The FloodWait countdown reported its expiry from inside a state updater, which React may run twice; under StrictMode the callback fired twice. It now reports from an effect, once.
- Live forwarding no longer loses the message that hit a FloodWait. The forwarder waited as Telegram asked and then moved on, without sending the message or counting it as failed. It now sends the message again after the wait; a message that stays rate-limited three times in a row is reported as failed. Stopping live forwarding during such a wait drops the pending message instead of delivering it later.
- Running outside Docker with a `.env` written from `.env.example` no longer crashes at startup. The settings loader rejected every key it did not know, and the documented file contains keys for docker compose and Caddy (`DOMAIN`, `TLS_MODE`, `APP_TAG`, `PORT`, `BIND_ADDR`). `CORS_ORIGINS` is now a regular setting, so it is also honoured when it comes from `.env` rather than the process environment.
- The relay group used for forwarding from chats the destination account cannot see is now reused. It was never recorded, so every restart or new browser session created another "TMM Relay" supergroup in the user's account and left the old one behind. The group is remembered per pair of Telegram accounts; one that is no longer reachable is replaced.
- The message estimate shown before a transfer no longer reads the whole chat. With a date range it walked the history from the oldest message forward and only limited the number of matches, so a recent range in a long chat meant reading everything before it, on every chat selection and date change. It now reads backwards from the end of the range, stops at its start, and gives up after 3,000 messages, marking the figure as a lower bound.
- Malformed dates in API query strings are rejected as validation errors (422) instead of crashing the request, and asking for an unknown chat's details answers 404. The message list's date range now returns the selected range; it used the start date as the point to read backwards from.
- A transfer no longer silently drops the oldest messages of a large chat. The job collected at most 50,000 messages starting from the newest and then reported "completed", so a longer chat lost its oldest part without any notice, and re-running collected the same newest 50,000 again. Self-hosted (single-user) jobs now have no limit. Where a per-job limit is configured (`MAX_MESSAGES_PER_JOB`, multi-user mode), the job transfers the oldest messages first and the result states how many newer messages are left and from which date to continue.
- A transfer no longer keeps every message of the chat in memory. The job now keeps only message ids (about 25 bytes per message instead of kilobytes). Copy mode reads the messages again in ranges of 200 as it reaches them.
- A FloodWait while reading the source chat no longer fails the job; reading resumes where it stopped.
- The progress bar's total no longer counts messages after the end of the selected date range, so it reaches 100%.
- Multi-user mode: a Telegram login that cannot be stored in the session is now undone and reported as an error. It used to answer "success" with a `warning` field that the login form never displayed, leaving an account that looked logged in but had no transfer engine and would disappear at the next restart.
- Reloading the page during a transfer no longer hides the job. The dashboard chose its view from in-memory state only, so after a reload it showed the "new transfer" form, starting one answered "already running", and nothing in the UI could pause or cancel the job that was running. The dashboard now asks the server for the current job on load and shows its progress and controls, or the result if it finished while the page was closed.
- The progress view stops listening when the job ends. The server closes the event stream after the final event; the page treated that as a lost connection and reconnected about once a second for as long as it stayed open, and a failed job showed "Connection lost" instead of the reason for the failure. The same applied to the live-forwarding feed after it stopped.
- Cancelling a transfer now takes effect at once. Cancel only set a flag that the loop looked at between messages, so the job kept sleeping through its batch cooldown (15 s), long pause (1 to 3 min) or a FloodWait (as long as Telegram asked), and a new job was refused with "already in progress" while the UI showed "cancelled". Waits, message collection and the queue for a job slot are now interrupted, and a file download or upload in progress is aborted. A message that is being sent is still allowed to finish, so it is never left half-recorded.
- Each transferred message is now saved to the checkpoint as soon as it is sent. Checkpoints were committed every 20 messages, so a hard kill (out-of-memory, `docker stop` timeout) lost up to 19 of them and the next run sent those messages again.
- A failed job now keeps its counts in the history instead of showing 0 transferred.
- Waiting out a FloodWait no longer uses up a message's retry attempts. A message that hit FloodWait three times was counted as failed without any record.
- Copy mode no longer fails the whole job on a message it cannot copy. A poll, location, venue, contact or dice message made the download step return nothing, which was treated as an unexpected error and ended the job (and re-running stopped at the same message). Locations, venues, contacts, dice and polls are now re-sent as the media objects they are; kinds that cannot be re-created (games, invoices, expired media) and re-sends Telegram refuses are skipped with a reason, and the job continues. Live forwarding in copy mode skips such a message instead of stopping.
- Copy mode keeps text formatting. It sent Telethon's markdown rendering of the text together with the original formatting entities, so bold text arrived as `hello **world**` with the bold shifted, and links as `[text](url)`. It now sends the raw text with its entities, for messages and captions.
- Copy mode no longer turns a text message with a link preview into a photo post: the preview image was downloaded and re-uploaded with the text as caption. The text is sent as text and Telegram rebuilds the preview.
- Login form: errors now show the server's own message. A fixed "Invalid phone number" was shown for every validation error, including rejected API credentials, and a rate limit without a wait time appeared as "Unknown error".
- Multi-user mode: login now uses the Telegram API credentials each user enters in the credentials step, as the README describes. The login steps were building their client from the server's `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` instead, so on a server without those variables (the documented multi-user setup) "send code" answered 500 and nobody could log in. Rejected credentials are reported as such instead of as an invalid phone number.
- Logging an account out now also removes its stored session from the multi-user session row, so a later restart restores the other account instead of discarding the whole browser session.
- Multi-user mode: a session with both accounts logged in can now be restored after a restart. The session row was re-keyed to the Telegram id of whichever account logged in last, which left the first account's stored session encrypted under a key the row could no longer derive. Each row now has a `key_id` fixed at creation (schema migration 2; existing rows keep decrypting), and credentials are no longer re-encrypted at login.
- `MAX_SESSIONS_PER_USER` now takes effect. It was checked in memory before the Telegram account was known, so it never triggered. The limit is applied when account A logs in: the newest login succeeds and that account's least recently active session is ended.
- Multi-user mode: a restart no longer logs users out of the routes they actually use. Chats, transfers, live forwarding and `/api/auth/status` only looked in the in-memory registry, so after every deploy a valid cookie got "not logged in" and the session stored in SQLite was never read. All routes now resolve the caller through one dependency that rebuilds the session from the database, including its transfer engine and live forwarder, and concurrent requests rebuild it once. Sessions with both accounts logged in still need the encryption-key fix that follows.
- `OPERATIONS.md` restore steps no longer leave the database read-only for the app: restored files were chowned to `100:101` while the container runs as `999:999`, so the first write failed with "attempt to write a readonly database". The steps now set the owner by name inside the app image and end with a check that the database is intact and writable.
- `scripts/backup.sh` no longer aborts under cron, where `USER` is unset: scheduled runs now finish and write `sessions.tar.gz`, `MANIFEST.sha256` and prune old backups. `OPERATIONS.md` documents the actual cron file (`/etc/cron.d/tgmigrate-backup`) and how to verify older backups that have no MANIFEST.
- Rolling back now works: `docker-compose.yml` takes the image tag from `APP_TAG` (default `latest`), and `OPERATIONS.md` pins a `sha-<commit>` tag in `.env` instead of retagging `:latest` locally, which `pull_policy: always` silently undid on the next `up -d`.

### Security

- `react-router` 6.30 → 7.18.7. Every 6.x release is affected by published advisories, among them a denial of service through crafted paths (GHSA-x8j4-g9rr-8j87) and open redirects; the fixes exist only in 7.18.3 and later. The app imports from `react-router` now; `react-router-dom` is no longer a dependency.
Upgrade if you run a self-hosted copy that other people can reach, or a multi-user instance.

- Self-hosted Docker setups published the app on every network interface, and single-user mode has no login of its own. The app is now published on `127.0.0.1` unless `BIND_ADDR` says otherwise (see "Changed").
- Login state is now tied to the caller's session instead of a global table keyed by a `pending_token` cookie. A login step requires the session from the credentials step, asking for a code again replaces the login in progress (so resending, or correcting the phone number, works), and an abandoned login no longer blocks that phone number. In single-user mode it used to block it until the process restarted.
- Deploys now make Caddy load the Caddyfile that was just pulled. `docker compose up -d` leaves a running Caddy untouched when only the Caddyfile changed, and the single-file bind mount kept the old file even across `caddy reload`, so a proxy config change could silently not take effect while the new app image was already running. The production overlay now mounts the `caddy/` directory, and `scripts/deploy.sh` and the runbook reload Caddy after `up -d`.
- The calendar's message-date cache is now keyed by the Telegram account that read the dates instead of the slot name (`account_a` / `account_b`). The old key could return dates cached for a different account's chat with the same id. Cached dates are removed when the account logs out, when a user deletes their data and, in multi-user mode, once older than the session lifetime; rows written under the old key are dropped at startup. The README now states what the cache holds.
- Multi-user mode: a full session registry no longer turns new visitors away while idle sessions hold the slots. The least recently active session that is not running a transfer or live forwarding is unloaded from memory and restored from the database on its next request; only when every session in memory is busy does the server answer 503. A refused setup no longer leaves a row in the database, and a session restored at capacity gets 503 instead of being treated as logged out.
- Production stack: the app now sees each visitor's own address instead of the Caddy container's. uvicorn only trusts forwarded headers from loopback by default, so behind Caddy every request appeared to come from one address and all visitors shared the same rate-limit buckets (for example 3 login codes per 10 minutes for the whole site). `docker-compose.prod.yml` now sets `FORWARDED_ALLOW_IPS`, and the Caddyfile overwrites `X-Forwarded-For` with the client address Caddy resolved, so the value cannot be supplied by the visitor.
- Multi-user mode: pause, resume, cancel, status and the progress stream now apply the same session binding check as the other routes.

## [0.3.0] - 2026-05-21

### Added

- `SECURITY.md` describing the vulnerability disclosure process via GitHub Private Vulnerability Reporting.
- `CHANGELOG.md` and `.editorconfig`.
- `scripts/gcp-bootstrap.md` documenting first-time GCP + Cloudflare provisioning.
- `OPERATIONS.md` runbook covering deploy / restart / backup / restore / incident playbooks.
- `scripts/backup.sh` for crash-consistent SQLite backups (via `VACUUM INTO`) plus sessions tarball; retention configurable via `RETENTION_DAYS`.
- Caddy now trusts Cloudflare's published edge IP ranges and reads the real client IP from `CF-Connecting-IP`.
- `TLS_MODE` env var so the same Caddyfile supports auto Let's Encrypt (self-host) and `tls internal` (behind Cloudflare proxy).
- `LOG_FORMAT` env var for optional JSON-structured logs (`text` remains the default).
- Dependabot config for pip, npm, github-actions, and docker ecosystems (weekly, with minor/patch grouped).
- CI security scans: Bandit (Python SAST), pip-audit (Python deps), audit-ci (npm production deps), Trivy (container image, advisory). Severity gates set to high/critical block, lower tolerated.
- CI now enforces Conventional Commits 1.0.0 for PR titles via amannn/action-semantic-pull-request.
- README badges (license, CI, Python, GHCR image).

### Changed

- CORS allowed origins are now configured via the `CORS_ORIGINS` environment variable instead of being hard-coded.
- `docker-compose.yml` image name corrected from the `ghcr.io/user/...` placeholder to `ghcr.io/bolin8017/telegram-message-migrator`, with `pull_policy: always` so `docker compose up -d` fetches the latest CI image.
- `scripts/deploy.sh` now runs `docker compose pull` before `up -d`.
- `scripts/server-setup.sh` rewritten to target GCP e2-micro Ubuntu 22.04 x86_64.
- README, CLAUDE.md, CONTRIBUTING.md, and `.env.example` updated to reference the hosted instance at <https://tgmigrate.com>.
- CI's docker job now publishes the `:latest` tag on default-branch pushes; sha tag gets a `sha-` prefix for clarity.
- `docker-compose.prod.yml`'s caddy service now reads `.env` so `DOMAIN` and `TLS_MODE` flow through.
- Bumped direct deps for known CVEs and currency: `cryptography` (>=46.0.7), `python-multipart` (>=0.0.27), `pytest` (>=9.0.3), `typescript` 5.9 → 6.0, `react-day-picker` 9 → 10, plus a grouped npm minor/patch update (`@tanstack/react-query`, `@tanstack/react-virtual`, `autoprefixer`, `jsdom`, `postcss`, `vitest`).
- Bumped 5 GitHub Actions: `actions/setup-node` 4→6, `docker/build-push-action` 6→7, `amannn/action-semantic-pull-request` 5→6, `docker/login-action` 3→4, `docker/metadata-action` 5→6.
- `frontend/tsconfig.json` drops deprecated `baseUrl` (TypeScript 6 deprecation).
- Bandit false positives in `app/database.py` and `app/rate_limiter.py` annotated with `# nosec` + rationale so ad-hoc audits stay quiet.

### Removed

- Legacy Jinja2 templates under `app/templates/` and the `jinja2` dependency — the React SPA has been the sole frontend since v0.1.0.
- Oracle Cloud (OCI) provisioning scripts (`scripts/oci-create-instance.sh`, `scripts/oci-grab-setup.sh`).
- Stale `.gitignore` entries for the removed OCI scripts.
- Root-level residues: `routes/`, `__pycache__/`, `data.db*`, `node_modules/`, `.superpowers/`, `.pytest_cache/`, `.ruff_cache/`.
- `frontend/tsconfig.tsbuildinfo` is no longer tracked.

## [0.1.0] - 2026-03-19

### Added

- Initial release: FastAPI + Telethon backend, React SPA frontend.
- Forward and Copy transfer modes with rate limiting.
- Multi-user mode with AES-256-GCM session encryption.
- Live message forwarding via Telethon events.
- Docker Compose + Caddy auto-HTTPS production setup.
