# Sessions and auth

Sessions and auth lets an authenticated Telegram or anonymous web user create, list, switch, rename, and delete research sessions while preventing access to another user's sessions and enforcing authentication in `prod` mode.

## Sub-features

- `session-crud` creates, lists, switches, renames, and deletes a session with SQLite persistence.
- `ownership-isolation` returns `403` when a different user requests or mutates another user's session, and `404` for an unknown session ID.
- `prod-auth-gate` rejects requests with no `X-Telegram-Init-Data` and no `X-Anonymous-User-Id` (or tampered `X-Telegram-Init-Data`) with HTTP `401` when `APP_ENV=prod`.

## How to get to it (user POV)

- Click `New Chat`, select a session in `Recent`, or call `/api/sessions*` from the Mini App frontend.

## Driving it with verify_ctl

Preconditions:

- `verify_ctl.py launch --run-id <RUN_ID> --mode isolated` succeeded and `doctor` passed.

- **Create session.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method POST --path /api/sessions --user-id 9001 --save session-create`. Response status is `201` with `id` and `title: "Untitled"`.
- **Confirm persistence.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method GET --path /api/sessions --user-id 9001 --save session-list`. Response status is `200` and `sessions` contains the created session ID.
- **Rename session.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method PUT --path /api/sessions/<SESSION_ID>/rename --user-id 9001 --json "{\"title\": \"NGX Banking Review\"}" --save session-rename`. Follow with `GET /api/sessions` and confirm `title == "NGX Banking Review"`.
- **Enforce ownership.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method GET --path /api/sessions/<SESSION_ID>/messages --user-id 9002 --save session-403`. Response status is `403`.
- **Delete session.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method DELETE --path /api/sessions/<SESSION_ID> --user-id 9001 --save session-delete`. Follow with `GET /api/sessions` and confirm the session is removed.
- **Prod auth boundary.** Launch a separate run with `--env prod` and run `request --method GET --path /api/sessions --save sessions-unauthed-401` (no `--user-id`, no `--telegram-init-data`). Response status is `401`.

## Gotchas

- `research_agent/auth.py` evaluates `APP_ENV` at module import time; switching between `dev` and `prod` auth requires launching a fresh instance with `--env prod`.
- In `APP_ENV=prod`, passing `X-Anonymous-User-Id` still authenticates as that numeric web user (by design for standalone web deployment). Test `401` by omitting both headers or sending a tampered `X-Telegram-Init-Data`.
