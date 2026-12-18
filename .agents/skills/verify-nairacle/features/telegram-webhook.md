# Telegram webhook

Telegram webhook accepts incoming Telegram Bot API updates at `POST /webhook` only when the `X-Telegram-Bot-Api-Secret-Token` header matches `WEBHOOK_SECRET`.

## Sub-features

- `webhook-reject-missing-secret` returns HTTP `403` when `X-Telegram-Bot-Api-Secret-Token` is absent.
- `webhook-reject-wrong-secret` returns HTTP `403` when the header does not match `WEBHOOK_SECRET`.

## How to get to it (user POV)

- Telegram Bot API posts JSON updates to `POST /webhook` with the secret token registered via `set_webhook.py`.

## Driving it with verify_ctl

Preconditions:

- `verify_ctl.py launch --run-id <RUN_ID> --mode isolated` succeeded and `doctor` passed.

- **Missing secret.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method POST --path /webhook --json "{}" --save webhook-no-secret`. Response status is `403` with `detail == "Invalid secret token"`.
- **Invalid secret.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method POST --path /webhook --secret wrong-secret --json "{}" --save webhook-bad-secret`. Response status is `403` with `detail == "Invalid secret token"`.

## Gotchas

- Do not post synthetic valid-secret Telegram updates with fake `chat.id` values when the real Telegram bot token is active; `handle_message` will invoke live LLM APIs and try to reply via Telegram.
- `verify_ctl.py` automatically redacts `X-Telegram-Bot-Api-Secret-Token` from saved proof JSON.
