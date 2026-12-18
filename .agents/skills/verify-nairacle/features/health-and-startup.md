# Health and startup

Health and startup confirms that the Nairacle FastAPI server boots cleanly with an isolated SQLite database, redirects the root URL to the Mini App, answers health checks, and serves static frontend files.

## Sub-features

- `root-redirect` redirects `GET /` to `/app/`.
- `health-endpoint` returns HTTP `200` with `{"status": "ok", "bot": "..."}` from `GET /health`.
- `openapi-docs` serves Swagger UI at `GET /docs`.
- `static-assets` serves `/app/`, `/app/style.css`, and `/app/app.js` with HTTP `200`.

## How to get to it (user POV)

- Open the deployment root URL (`/`) in a browser or Telegram WebView.
- Query `/health` from Railway, Hugging Face, or UptimeRobot.
- Open `/docs` to inspect the REST API schema.

## Driving it with verify_ctl

Preconditions:

- `verify_ctl.py launch --run-id <RUN_ID> --mode isolated` succeeded.
- `verify_ctl.py doctor --run-id <RUN_ID>` returned exit code `0`.

- **Root redirect.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method GET --path / --save root-redirect`. Response status is `307` and `location` header is `/app/`.
- **Health check.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method GET --path /health --save health-get`. Response status is `200` and JSON body has `status == "ok"`.
- **OpenAPI docs.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method GET --path /docs --save docs-get`. Response status is `200` and body contains `Swagger UI`.
- **Static assets.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method GET --path /app/style.css --save app-css` and `--path /app/app.js --save app-js`. Both return HTTP `200`.

## Gotchas

- Cold startup on Windows takes ~40–50 seconds due to `langchain` and `langchain_google_genai` imports; keep `--timeout` at `90` seconds or higher.
- `GET /health` reports `"bot": "unavailable"` if Telegram bot initialization fails (for example offline or bad token), while still returning HTTP `200` and `"status": "ok"`.
