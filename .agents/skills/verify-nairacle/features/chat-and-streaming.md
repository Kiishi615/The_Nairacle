# Chat and SSE streaming

Chat and SSE streaming accepts a user question on an owned session and streams tool progress (`tool_start`, `tool_end`), tokens (`token`), and the final message (`done`) over Server-Sent Events, or returns a single JSON message from the non-streaming fallback endpoint.

## Sub-features

- `stream-ownership-guard` rejects `POST /api/sessions/{id}/messages/stream` with `404` for an unknown session and `403` for another user's session before invoking the agent.
- `sync-ownership-guard` rejects `POST /api/sessions/{id}/messages` with `404` or `403` before invoking the agent.
- `live-sse-stream` streams `tool_start`/`tool_end`/`token`/`done` events and persists both user and assistant messages in SQLite (paid external API boundary).

## How to get to it (user POV)

- Type a research question in `#msg-input` and press Enter or click `#btn-send` in `/app/`.
- Send a text message to the Nairacle Telegram bot.

## Driving it with verify_ctl

Preconditions:

- `verify_ctl.py launch --run-id <RUN_ID> --mode isolated` succeeded and `doctor` passed.

- **Unknown session stream guard (zero LLM cost).** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method POST --path /api/sessions/nonexistent-id/messages/stream --user-id 9001 --json "{\"content\": \"test\"}" --save stream-404`. Response status is `404` and zero external LLM calls occur.
- **Unknown session sync guard (zero LLM cost).** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py request --run-id <RUN_ID> --method POST --path /api/sessions/nonexistent-id/messages --user-id 9001 --json "{\"content\": \"test\"}" --save sync-404`. Response status is `404`.
- **Live research streaming (full mode only, consumes API credits).** Only when explicitly verifying live LLM/tool behavior: launch `--mode full`, create a session, POST to `/api/sessions/<ID>/messages/stream`, verify `event: done`, then re-read `GET /api/sessions/<ID>/messages` to confirm both messages persisted.

## Gotchas

- Never invoke live chat endpoints against a valid owned session during routine offline/isolated verification unless you explicitly intend to call Google Gemini, OpenAI embeddings, Pinecone, and Tavily.
- In `api.py`, `stream_message` saves the user message before streaming starts; if the stream errors mid-flight, an error fallback message is still saved as the assistant reply.
