---
name: verify-nairacle
description: Drive the real Nairacle FastAPI service, Telegram Mini App web UI, session REST/SSE API, and Telegram webhook boundary on an isolated loopback instance to prove behavior and capture durable evidence. Use when verifying changes to Nairacle UI, endpoints, auth, sessions, webhook handling, or startup readiness.
---

# Verify Nairacle

Scripted verification skill for **Nairacle** (`research-agent-deploy` / `Kiishi615/The_Nairacle`). Drives the real FastAPI service (`research_agent/main.py`) on an isolated loopback port with a disposable SQLite session database and captures durable HTTP, DOM, and screenshot proof in `logs/verification/<RUN_ID>/`.

## Launch

Start an isolated uvicorn instance with the bundled helper. Never drive a shared `localhost:8000` or `localhost:7860` server started outside this run.

Isolated mode (default; uses a disposable SQLite DB via `NAIRACLE_DB_PATH`, clears `DATABASE_URL` to skip remote PostgreSQL startup, and disables LangSmith tracing):

```powershell
python .agents\skills\verify-nairacle\scripts\verify_ctl.py launch --run-id <RUN_ID> --mode isolated
```

Production-auth check (`APP_ENV=prod`, rejects unauthenticated requests with `401` unless `X-Telegram-Init-Data` HMAC or `X-Anonymous-User-Id` is valid):

```powershell
python .agents\skills\verify-nairacle\scripts\verify_ctl.py launch --run-id <RUN_ID> --mode isolated --env prod
```

Full mode (keeps `DATABASE_URL` from `.env` for read-only stock DB verification while still isolating `NAIRACLE_DB_PATH` so `research_agent/sessions.db` is untouched):

```powershell
python .agents\skills\verify-nairacle\scripts\verify_ctl.py launch --run-id <RUN_ID> --mode full
```

What `launch` guarantees before returning `0`:
- Allocates a free loopback port on `127.0.0.1` (unless `--port` is passed) so concurrent runs do not collide.
- Sets `NAIRACLE_DB_PATH` to `%TEMP%\nairacle-verify\<RUN_ID>\sessions.db` so verification never touches `research_agent/sessions.db`.
- Starts `python -m uvicorn research_agent.main:app --host 127.0.0.1 --port <PORT>` with stdout/stderr captured in `%TEMP%\nairacle-verify\<RUN_ID>\server.log`.
- Waits (default `--timeout 180`s because cold LangChain + Google GenAI imports can take 45–120s on Windows) until `server.log` contains both `[STARTUP] Ready to serve requests.` and `Application startup complete`, AND `GET /health` returns HTTP `200` with `{"status": "ok", ...}`.
- Records `pid`, `port`, `base_url`, `mode`, `app_env`, `db_path`, `scratch_dir`, `evidence_dir`, and `git_rev` in `%TEMP%\nairacle-verify\<RUN_ID>\state.json`.
- On Windows tool runners that terminate child processes when a command exits (Job Objects), either chain `launch`, drive steps, and `cleanup` in one shell invocation or pass `--stay-alive` under a daemon task runner and terminate with `cleanup --run-id <RUN_ID>`.

Note on network behavior in `isolated` mode: `research_agent.main` still calls `bot_app.initialize()` if `TELEGRAM_API_KEY` is present in `.env`, and `research_agent.agent` initializes the Pinecone client handle. No LLM, Tavily, or Postgres queries run unless you invoke chat endpoints or `--mode full`.

Teardown uses `cleanup --run-id <RUN_ID>` (see **Cleanup**). Always run cleanup even after a failed verification step.

## Doctor

Run this read-only check before driving any feature, or whenever behavior looks unexpected:

```powershell
python .agents\skills\verify-nairacle\scripts\verify_ctl.py doctor --run-id <RUN_ID>
```

`doctor` verifies:
- The tracked PID from `state.json` is alive.
- The isolated SQLite file at `state.json["db_path"]` exists on disk.
- `GET /` redirects (`307`) to `/app/`.
- `GET /health` returns HTTP `200` with `status == "ok"`.
- `GET /app/` returns HTTP `200` with `Nairacle` in the HTML document.
- Writes `logs/verification/<RUN_ID>/doctor.json` and exits `0` only if all checks pass.

## Drive

Read [features/README.md](./features/README.md) first, then follow the matching feature recipe:

- [Health and startup](./features/health-and-startup.md): `GET /`, `GET /health`, `GET /docs`, and static `/app/*` assets.
- [Mini App UI](./features/mini-app-ui.md): Playwright browser load of `/app/`, welcome view, suggestion cards, sidebar toggle, mobile and desktop viewports, and console/network error checks.
- [Sessions and auth](./features/sessions-and-auth.md): `/api/sessions` CRUD, ownership isolation (`403`/`404`), and `APP_ENV=prod` auth enforcement (`401`).
- [Telegram webhook](./features/telegram-webhook.md): `POST /webhook` secret-token `403` boundary check.
- [Chat and SSE streaming](./features/chat-and-streaming.md): `/api/sessions/{id}/messages/stream` and `/api/sessions/{id}/messages` contracts and external paid-provider boundaries.

Common drive invocations:

```powershell
# HTTP probe with saved evidence
python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method GET --path /health --save health-get

# Create and list sessions as an isolated anonymous web user
python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method POST --path /api/sessions --user-id 9001 --save session-create
python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method GET --path /api/sessions --user-id 9001 --save session-list

# Telegram webhook unauthorized probe (must return 403)
python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method POST --path /webhook --secret wrong-secret --json "{}" --save webhook-403

# Playwright UI screenshot + DOM/console proof (desktop & mobile)
python .agents\skills\verify-nairacle\scripts\verify_ctl.py ui-capture --run-id <RUN_ID> --viewport 1280x800 --save ui-desktop
python .agents\skills\verify-nairacle\scripts\verify_ctl.py ui-capture --run-id <RUN_ID> --viewport 390x844 --save ui-mobile
```

## Evidence

Proof artifacts are written to `logs/verification/<RUN_ID>/` (ignored by Git via `logs/` in `.gitignore`, preserved across cleanup).

Proof standards:
- Exercise the real HTTP routes and real browser DOM; do not call internal helpers as a substitute for user-facing endpoints or UI.
- Capture both the action (request method/path/headers or browser viewport/selector) and the resulting state (status code, response body, DOM state, screenshot, console/network errors, and server log tail).
- Verify side effects alongside visible output (for example, re-querying `GET /api/sessions` after `POST`/`PUT`/`DELETE` to prove SQLite persistence).
- Never persist secrets (`X-Telegram-Init-Data`, `X-Telegram-Bot-Api-Secret-Token`, `Authorization`) in proof files; `verify_ctl.py` redacts them automatically.
- External paid APIs (Google Gemini, Anthropic Opus, OpenAI embeddings, Pinecone, Tavily) are not silently mocked as live proof. Report live chat/tool paths as skipped when running offline/isolated without explicit approval to spend API credits.
- Note that `research_agent/config.py` still writes rotating logs under `research_agent/logs/<env>/`; concurrent runs isolate ports, `sessions.db`, and `server.log`, but share `research_agent/logs/<env>/`.

## Cleanup

Tear down the exact process started for `<RUN_ID>` and remove `%TEMP%\nairacle-verify\<RUN_ID>\` while preserving `logs/verification/<RUN_ID>/`:

```powershell
python .agents\skills\verify-nairacle\scripts\verify_ctl.py cleanup --run-id <RUN_ID>
```

Never kill processes by image name (`uvicorn` or `python.exe`). `cleanup` reads the recorded PID from `state.json`, terminates only that process tree, removes `%TEMP%\nairacle-verify\<RUN_ID>\`, and prints the preserved `logs/verification/<RUN_ID>/` path and file count.

## Helpers

`scripts/verify_ctl.py` lives at `.agents/skills/verify-nairacle/scripts/verify_ctl.py`:

| Subcommand | Purpose |
|---|---|
| `launch [--run-id ID] [--port PORT] [--mode isolated\|full] [--env dev\|prod] [--timeout 90]` | Start an isolated uvicorn server with a disposable SQLite DB, wait for startup + `/health`, write `state.json`. |
| `doctor --run-id ID` | Verify process alive, isolated DB file exists, `/` redirect, `/health`, and `/app/` HTML. |
| `request --run-id ID --method M --path P [--user-id N] [--secret TOK] [--json BODY] [--save NAME]` | Send an HTTP request and save redacted JSON proof. |
| `ui-capture --run-id ID [--path /app/] [--viewport WxH] [--click-selector SEL] [--save NAME]` | Render the Mini App in headless Chromium via Playwright and save screenshot PNG + DOM/console JSON proof. |
| `cleanup --run-id ID` | Terminate only the tracked PID, delete scratch state and temp DB, and keep `logs/verification/<RUN_ID>/`. |
