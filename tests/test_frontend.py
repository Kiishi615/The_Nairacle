"""Frontend contract, WCAG contrast, XSS, SSE, and live Playwright UI tests."""

from __future__ import annotations

import json
import mimetypes
import re
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest

APP_DIR = Path(__file__).resolve().parents[1] / "research_agent" / "app"
INDEX_HTML = APP_DIR / "index.html"
STYLE_CSS = APP_DIR / "style.css"
APP_JS = APP_DIR / "app.js"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    return tuple(int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))


def _relative_luminance(hex_color: str) -> float:
    def _chan(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = _hex_to_rgb(hex_color)
    return 0.2126 * _chan(r) + 0.7152 * _chan(g) + 0.0722 * _chan(b)


def _contrast_ratio(fg: str, bg: str) -> float:
    l1 = _relative_luminance(fg)
    l2 = _relative_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _parse_css_tokens(css_text: str) -> dict[str, str]:
    return dict(re.findall(r"(--[a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{6})\s*;", css_text))


# ---------------------------------------------------------------------------
# Static HTML / CSS / JS / Asset Contract Tests
# ---------------------------------------------------------------------------

def test_html_security_accessibility_and_card_integrity():
    html = INDEX_HTML.read_text(encoding="utf-8")

    # Viewport must allow pinch zoom (WCAG 1.4.4)
    assert "user-scalable=no" not in html
    assert "maximum-scale=1" not in html
    assert 'theme-color" content="#0D1414"' in html

    # Vendored local dependencies (no unpinned jsdelivr marked)
    assert "cdn.jsdelivr.net" not in html
    assert 'src="vendor/marked.min.js"' in html
    assert 'src="vendor/purify.min.js"' in html
    assert (APP_DIR / "vendor" / "marked.min.js").is_file()
    assert (APP_DIR / "vendor" / "purify.min.js").is_file()

    # Bespoke blinking Nairacle mascot & calm dark/light backdrops
    assert 'src="nairacle-no-eyes.webp"' in html
    assert 'cx="37" cy="31" rx="2.8" ry="5.2"' in html
    assert 'cx="36.2" cy="29.2" r="1.1"' in html
    assert 'cx="61.6" cy="31" rx="2.8" ry="5.2"' in html
    assert 'cx="60.8" cy="29.2" r="1.1"' in html
    assert 'src="bg-dark.webp"' in html
    assert 'src="bg-light.webp"' in html
    assert 'id="btn-theme"' in html
    assert (APP_DIR / "nairacle-no-eyes.webp").stat().st_size < 65_000
    assert (APP_DIR / "bg-dark.webp").stat().st_size < 50_000
    assert (APP_DIR / "bg-light.webp").stat().st_size < 50_000

    # Copy & removed clutter checks
    assert "New chat" in html
    assert "New thread" not in html
    assert "NGX · CBN · FX" not in html
    assert 'for="msg-input"' in html
    assert 'role="log"' in html
    assert 'id="sr-status"' in html
    assert 'id="error-banner"' in html
    assert 'id="btn-stop"' in html
    assert 'class="cowrie-loader"' in html
    assert 'class="cowrie-shell"' in html

    # Every suggestion card's visible prompt must match data-q and contain no block tags
    cards = re.findall(
        r'<button[^>]*class="suggestion-card[^"]*"[^>]*data-q="([^"]+)"[^>]*>(.*?)</button>',
        html,
        flags=re.S,
    )
    assert len(cards) == 3
    for data_q, body in cards:
        assert not re.search(r"<(div|p)\b", body)
        prompt_match = re.search(r'class="suggestion-card__prompt">([^<]+)<', body)
        assert prompt_match is not None
        assert prompt_match.group(1).strip() == data_q.strip()


def test_css_craft_motion_and_wcag_aa_contrast():
    css = STYLE_CSS.read_text(encoding="utf-8")

    assert "-15ch" not in css
    assert "transition: all" not in css
    assert "transition:all" not in css
    assert "Galaxie Copernicus" in css
    assert "Tiempos Text" in css
    assert "Styrene" in css
    assert "backdrop-filter:" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert "@media (hover: hover) and (pointer: fine)" in css
    assert ":focus-visible" in css
    assert "tabular-nums" in css
    assert ".cowrie-loader" in css
    assert "cowrieGroupChoreo" in css
    assert "cowrieNode1" in css
    assert "cowrieReducedPulse" in css

    dark_block = css.split('[data-theme="light"]', 1)[0]
    light_block = css.split('[data-theme="light"]', 1)[1].split("*, *::before", 1)[0]

    for theme_name, block in (("dark", dark_block), ("light", light_block)):
        tokens = _parse_css_tokens(block)
        pairs = [
            ("--text-primary", "--bg-canvas"),
            ("--text-primary", "--bg-glass-fallback"),
            ("--text-secondary", "--bg-canvas"),
            ("--text-secondary", "--bg-glass-fallback"),
            ("--text-muted", "--bg-canvas"),
            ("--text-muted", "--bg-glass-fallback"),
            ("--text-placeholder", "--bg-glass-fallback"),
            ("--accent-text", "--bg-canvas"),
            ("--accent-text", "--bg-glass-fallback"),
            ("--accent-on", "--accent-btn"),
        ]
        for fg_tok, bg_tok in pairs:
            ratio = _contrast_ratio(tokens[fg_tok], tokens[bg_tok])
            assert ratio >= 4.5, (
                f"[{theme_name}] {fg_tok} ({tokens[fg_tok]}) on {bg_tok} ({tokens[bg_tok]}) = {ratio:.2f}:1 < 4.5:1"
            )


def test_js_has_no_demo_fabrication_and_valid_syntax():
    js = APP_JS.read_text(encoding="utf-8")

    assert "demoSessions" not in js
    assert "demoMessages" not in js
    assert "DOMPurify.sanitize" in js
    assert "AbortController" in js

    node = shutil.which("node")
    if node:
        proc = subprocess.run([node, "--check", str(APP_JS)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr


# ---------------------------------------------------------------------------
# Live Playwright Integration Tests against Local Mock Server
# ---------------------------------------------------------------------------

class _MockState:
    def __init__(self) -> None:
        self.stream_mode = "ok"  # "ok" | "sse_error" | "rate_limit"
        self.chat_requests: list[dict] = []
        self.session_api_hits = 0


def _start_mock_server(state: _MockState) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def _send_json(self, status: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path.startswith("/api/sessions"):
                state.session_api_hits += 1
                self._send_json(500, {"detail": "Browser-cached UI must not call /api/sessions"})
                return

            # Serve static app files under /app/
            if path == "/app" or path == "/app/":
                rel = "index.html"
            elif path.startswith("/app/"):
                rel = path[len("/app/") :]
            else:
                self.send_error(404)
                return

            file_path = (APP_DIR / rel).resolve()
            if not str(file_path).startswith(str(APP_DIR.resolve())) or not file_path.is_file():
                self.send_error(404)
                return

            ctype, _ = mimetypes.guess_type(str(file_path))
            data = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length) if length else b"{}"
            payload = json.loads(body.decode("utf-8") or "{}")

            if path.startswith("/api/sessions"):
                state.session_api_hits += 1
                self._send_json(500, {"detail": "Browser-cached UI must not call /api/sessions"})
                return

            if path == "/api/chat/stream":
                state.chat_requests.append(payload)
                if state.stream_mode == "rate_limit":
                    self._send_json(429, {"detail": "Hourly demo limit reached. Please try again later."})
                    return

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()

                if state.stream_mode == "sse_error":
                    self.wfile.write(
                        b'event: error\ndata: {"message":"Upstream NGX feed timed out."}\n\n'
                    )
                    self.wfile.flush()
                    return

                # Intentionally split event: and data: across separate writes to verify F6 fix
                chunks = [
                    b'event: tool_start\n',
                    b'data: {"tool":"search_knowledge_base","label":"Searching Nairametrics archive for \\"NGX gainers\\""}\n\n',
                    b'event: tool_end\ndata: {"tool":"search_knowledge_base","sources":[{"label":"Knowledge base"}]}\n\n',
                    b'event: tool_start\n',
                    b'data: {"tool":"search_the_internet","label":"Searching the web for \\"NGX gainers\\""}\n\n',
                    b'event: tool_end\ndata: {"tool":"search_the_internet","sources":[{"label":"businessday.ng","url":"https://businessday.ng/ngx","title":"NGX update"},{"label":"bad","url":"javascript:alert(1)"}]}\n\n',
                    b'event: token\n',
                    (
                        'data: {"content":"## NGX Snapshot\\n\\n| Ticker | Close (NGN) | Change |\\n'
                        '| --- | ---: | ---: |\\n| DANGCEM | 412.50 | +2.1% |\\n| GTCO | 52.80 | +1.4% |\\n\\n'
                        '<img src=x onerror=\\"window.__xss=1\\"><script>window.__xss=2</script>'
                        '[Unsafe](javascript:alert(1)) [NGX](https://ngxgroup.com)"}\n\n'
                    ).encode("utf-8"),
                    b'event: done\ndata: {"content":"done-fallback"}',  # No trailing newline (EOF flush test)
                ]
                for chunk in chunks:
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    time.sleep(0.01)
                return

            self.send_error(404)

        def do_DELETE(self) -> None:
            state.session_api_hits += 1
            self.send_error(404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def test_playwright_frontend_workflows_security_and_responsive_layout():
    playwright = pytest.importorskip("playwright.sync_api")
    state = _MockState()
    server, base_url = _start_mock_server(state)

    try:
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 390, "height": 844})
            page = context.new_page()

            # Stub external telegram-web-app.js so offline test has zero external requests
            page.route(
                "https://telegram.org/**",
                lambda route: route.fulfill(status=200, content_type="application/javascript", body=""),
            )

            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # 1. Seed an expired (>7 days old) browser session and confirm it auto-prunes on boot
            page.goto(f"{base_url}/app/", wait_until="networkidle")
            page.evaluate(
                """() => {
                    const oldIso = new Date(Date.now() - 10 * 24 * 60 * 60 * 1000).toISOString();
                    localStorage.setItem('nairacle_sessions_v2', JSON.stringify({
                        sessions: [{ id: 'expired-1', title: 'Expired thread', created_at: oldIso, updated_at: oldIso, messages: [] }]
                    }));
                }"""
            )
            page.reload(wait_until="networkidle")
            page.wait_for_function(
                "() => (document.querySelector('#session-list')?.textContent || '').includes('No chats yet.')"
            )
            assert (page.locator(".sidebar__section-title").text_content() or "").strip() == "Chats"
            assert page.locator("#session-count").count() == 0
            assert "Dangote Cement" not in (page.locator("#session-list").text_content() or "")
            assert state.session_api_hits == 0

            # 2. Mobile header never overlaps welcome & drawer accessibility works
            geom = page.evaluate(
                """() => {
                    const btn = document.querySelector('#btn-menu').getBoundingClientRect();
                    const title = document.querySelector('.welcome__title').getBoundingClientRect();
                    const sidebar = document.querySelector('#sidebar');
                    return {
                        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                        btnBottom: btn.bottom,
                        titleTop: title.top,
                        sidebarInert: sidebar.inert,
                    };
                }"""
            )
            assert geom["overflow"] == 0
            assert geom["btnBottom"] <= geom["titleTop"]
            assert geom["sidebarInert"] is True

            page.click("#btn-menu")
            assert page.locator("#sidebar").get_attribute("role") == "dialog"
            assert page.locator("#sidebar").get_attribute("aria-modal") == "true"
            assert page.evaluate("() => document.querySelector('#sidebar').inert") is False
            page.keyboard.press("Escape")
            assert page.evaluate("() => document.querySelector('#sidebar').inert") is True
            assert page.evaluate("() => document.activeElement.id") == "btn-menu"

            # 3. One-tap suggestion card -> chunk-split SSE -> XSS sanitization + table wrap + zero clip
            page.locator(".suggestion-card").first.click()
            page.wait_for_selector(".msg--ai .msg__sources")

            check = page.evaluate(
                """() => {
                    const userBubble = document.querySelector('.msg--user .msg__bubble').getBoundingClientRect();
                    const tableWrap = document.querySelector('.msg--ai .table-wrap');
                    const safeLink = document.querySelector('.msg--ai a[href="https://ngxgroup.com"]');
                    const badLink = Array.from(document.querySelectorAll('.msg--ai a')).find(a => a.textContent === 'Unsafe');
                    return {
                        xss: window.__xss ?? null,
                        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                        userRight: userBubble.right,
                        vw: window.innerWidth,
                        hasTableWrap: !!tableWrap,
                        safeLinkRel: safeLink ? safeLink.getAttribute('rel') : null,
                        badLinkHref: badLink ? badLink.getAttribute('href') : null,
                        sourcesText: document.querySelector('.msg--ai .msg__sources').textContent,
                    };
                }"""
            )
            assert check["xss"] is None
            assert check["overflow"] == 0
            assert check["userRight"] <= check["vw"]
            assert check["hasTableWrap"] is True
            assert check["safeLinkRel"] == "noopener noreferrer"
            assert check["badLinkHref"] is None
            assert "Knowledge base" in check["sourcesText"]
            assert "Searching knowledge base" not in check["sourcesText"]
            assert "businessday.ng" in check["sourcesText"]
            src_link = page.locator('.msg__sources a.source-chip--link[href="https://businessday.ng/ngx"]')
            assert src_link.count() == 1
            assert src_link.get_attribute("rel") == "noopener noreferrer"
            assert page.locator('.msg__sources a[href^="javascript:"]').count() == 0

            # 4. SSE error event preserved (not overwritten on stream close) + Retry present
            state.stream_mode = "sse_error"
            page.fill("#msg-input", "Trigger SSE error")
            page.click("#btn-send")
            page.wait_for_selector(".msg__bubble--error")
            assert "Upstream NGX feed timed out." in page.locator(".msg__bubble--error").inner_text()
            assert page.locator(".msg__bubble--error button", has_text="Retry").is_visible()

            # 5. Dual-theme switcher toggles dark <-> light cleanly
            initial_theme = page.evaluate("() => document.documentElement.getAttribute('data-theme')")
            page.click("#btn-theme")
            toggled_theme = page.evaluate("() => document.documentElement.getAttribute('data-theme')")
            assert toggled_theme != initial_theme
            assert toggled_theme in ("dark", "light")
            assert page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0

            # 6. History survives full page reload in browser localStorage and sends follow-up context
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".msg--ai .msg__sources")
            assert "NGX Snapshot" in page.locator("#messages").inner_text()
            assert page.locator('.msg__sources a.source-chip--link[href="https://businessday.ng/ngx"]').count() == 1

            state.stream_mode = "ok"
            page.fill("#msg-input", "Follow up on DANGCEM")
            page.click("#btn-send")
            page.wait_for_function("() => document.querySelectorAll('#messages .msg--user').length === 2")
            last_req = state.chat_requests[-1]
            assert last_req["content"] == "Follow up on DANGCEM"
            assert len(last_req["history"]) == 2
            assert last_req["history"][0]["role"] == "user"
            assert last_req["history"][1]["role"] == "assistant"

            # 6b. Sidebar omits message counts; rename & delete live inside hover-revealed overflow menu
            page.click("#btn-menu")
            sidebar_text = page.locator("#session-list").inner_text()
            assert "msg" not in sidebar_text.lower()
            assert page.locator(".session-rename").count() == 0
            assert page.locator(".session-delete").count() == 0
            assert (
                page.evaluate("() => getComputedStyle(document.querySelector('.session-more')).opacity")
                == "0"
            )
            page.locator(".session-row").first.hover()
            page.locator(".session-more").first.click()
            page.locator(".session-rename").first.click()
            rename_input = page.locator(".session-rename-input")
            rename_input.fill("NGX Banking Watchlist")
            rename_input.press("Enter")
            page.wait_for_function(
                "() => (document.querySelector('#session-list')?.textContent || '').includes('NGX Banking Watchlist')"
            )
            assert (page.locator("#thread-title").text_content() or "").strip() == "NGX Banking Watchlist"
            page.reload(wait_until="networkidle")
            assert (page.locator("#thread-title").text_content() or "").strip() == "NGX Banking Watchlist"

            # 7. Prevent duplicate empty chats: New chat creates 1 empty chat, repeated clicks reuse it
            page.click("#btn-menu")
            page.click("#btn-new-chat")
            page.wait_for_function(
                "() => document.querySelectorAll('#session-list .session-item').length === 2"
            )

            # Clicking New chat again while already in an empty chat must NOT create another
            page.click("#btn-menu")
            page.click("#btn-new-chat")
            page.wait_for_timeout(100)
            assert page.locator("#session-list .session-item").count() == 2

            # Switching back to populated chat then clicking New chat reuses the existing empty chat
            page.click("#btn-menu")
            page.locator("#session-list .session-item").nth(1).click()
            page.wait_for_selector("#messages .msg--user")
            page.click("#btn-menu")
            page.click("#btn-new-chat")
            page.wait_for_timeout(100)
            assert page.locator("#session-list .session-item").count() == 2

            # 8. Session delete flow via hover-revealed overflow menu removes from browser storage cleanly
            page.click("#btn-menu")
            page.locator(".session-row").first.hover()
            page.locator(".session-more").first.click()
            page.locator(".session-delete").first.click()
            page.locator(".session-confirm__btn--danger").click()
            page.wait_for_function(
                "() => document.querySelectorAll('#session-list .session-item').length === 1"
            )

            # 9. Rate-limit 429 displays clean message without looping (sidebar still open from step 8)
            state.stream_mode = "rate_limit"
            page.click("#btn-new-chat")
            page.fill("#msg-input", "Rate limited query")
            page.click("#btn-send")
            page.wait_for_selector(".msg__bubble--error")
            assert "Hourly demo limit reached" in page.locator(".msg__bubble--error").inner_text()

            assert state.session_api_hits == 0
            assert page_errors == []
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
