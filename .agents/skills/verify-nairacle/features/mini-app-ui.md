# Mini App UI

Mini App UI renders the Nairacle web frontend at `/app/` for both Telegram WebView and standalone browsers, showing the welcome screen, suggestion cards, collapsible session sidebar, and chat composer.

## Sub-features

- `welcome-screen` displays logo, heading, subtitle, and three suggestion cards when no messages are loaded.
- `suggestion-populate` fills the message composer and enables the Send button when a suggestion card is clicked.
- `sidebar-toggle` opens/collapses the session sidebar on desktop and overlays it on mobile.
- `responsive-layout` renders desktop (`1280x800`) and mobile (`390x844`) viewports with zero horizontal overflow and zero uncaught page errors.

## How to get to it (user POV)

- Open `/app/` (or follow the `/` redirect) in a desktop browser or Telegram Mini App mobile WebView.
- Click `#btn-menu` to toggle the sidebar, click a `.suggestion-card` to prefill a query, or type in `#msg-input`.

## Driving it with verify_ctl

Preconditions:

- `verify_ctl.py launch --run-id <RUN_ID> --mode isolated` succeeded.
- `verify_ctl.py doctor --run-id <RUN_ID>` returned exit code `0`.
- Playwright Chromium browser binaries are installed.

- **Desktop render.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py ui-capture --run-id <RUN_ID> --viewport 1280x800 --save ui-desktop`. `ui-desktop.png` and `ui-desktop.json` are saved; `page_errors` is empty, `horizontalOverflowPx` is `0`, and `welcomeVisible` is `true` when the user has no prior sessions.
- **Suggestion card interaction.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py ui-capture --run-id <RUN_ID> --viewport 1280x800 --click-selector ".suggestion-card" --save ui-suggestion-click`. `dom_summary.inputValue` is populated with the card's query and `dom_summary.sendDisabled` becomes `false`.
- **Mobile render.** Run `python .agents\skills\verify-nairacle\scripts\verify_ctl.py ui-capture --run-id <RUN_ID> --viewport 390x844 --save ui-mobile`. `ui-mobile.png` and `ui-mobile.json` show the mobile layout with `page_errors` empty and `horizontalOverflowPx == 0`.

## Gotchas

- `index.html` loads external scripts (`telegram-web-app.js` and `marked.min.js`) from CDNs; in an air-gapped environment those requests fail and appear in `failed_requests`.
- When migrating the UI to React, update `dom_summary` selectors in `scripts/verify_ctl.py` and this feature recipe via `/maintain-verification-skill`.
- `app.js` currently falls back to hardcoded `demoSessions()` if `GET /api/sessions` fails, which can mask API auth errors unless `console_messages` and network responses are inspected.
