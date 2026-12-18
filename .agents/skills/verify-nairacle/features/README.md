# Nairacle verification map

This directory is the maintained source for verifying user-facing behavior of Nairacle (`research-agent-deploy`). Read this index before driving the app, then follow the matching feature recipe.

## Baseline preconditions

- Launch Nairacle via `python .agents\skills\verify-nairacle\scripts\verify_ctl.py launch --run-id <RUN_ID> --mode isolated`.
- Confirm `NAIRACLE_DB_PATH` points to `%TEMP%\nairacle-verify\<RUN_ID>\sessions.db` (automatic in `launch`) so `research_agent/sessions.db` is never modified.
- Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py doctor --run-id <RUN_ID>` and require exit code `0`.
- Never drive a server instance that was not started by the current verification run.

## Driving conventions

- Start every recipe from a clean `doctor`-verified run unless its preconditions specify `APP_ENV=prod` or `--mode full`.
- Treat every command as literal and keep flags unchanged.
- Use `verify_ctl.py request` for HTTP API and webhook checks, and `verify_ctl.py ui-capture` for browser UI checks.
- Always run `verify_ctl.py cleanup --run-id <RUN_ID>` at the end, even after failures. Cleanup removes scratch state and temp SQLite files, never `logs/verification/<RUN_ID>/`.

## Proof and skip reporting

- Capture both the action and the resulting state, not only a summary sentence.
- UI proof includes both the screenshot PNG and the JSON report with DOM summary, console messages, page errors, and failed requests.
- Mutation proof (`POST`/`PUT`/`DELETE` sessions) includes a read-only follow-up `GET` confirming persisted state in SQLite.
- Report skipped external-provider paths (live LLM chat, Pinecone, Tavily, PostgreSQL in isolated mode) with the exact unmet precondition rather than claiming them verified.

## Feature entry contract

Each feature file starts with an H1 title and one summary paragraph, followed by exactly four H2 sections in order:
1. `Sub-features`
2. `How to get to it (user POV)`
3. `Driving it with verify_ctl`
4. `Gotchas`

## Features

- [Health and startup](./health-and-startup.md) covers root redirect, `/health`, `/docs`, and static asset delivery.
- [Mini App UI](./mini-app-ui.md) covers browser rendering of `/app/`, welcome screen, suggestion cards, sidebar, and responsive viewports.
- [Sessions and auth](./sessions-and-auth.md) covers session CRUD, cross-user ownership checks, and `APP_ENV=prod` auth enforcement.
- [Telegram webhook](./telegram-webhook.md) covers `POST /webhook` secret-token boundary validation.
- [Chat and SSE streaming](./chat-and-streaming.md) covers `/api/sessions/{id}/messages/stream` and `/api/sessions/{id}/messages` contracts and live-provider boundaries.
