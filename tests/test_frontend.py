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
    assert "touch-action: pan-y;" in css
    assert not re.search(r"var\(--accent(?:-(?:soft|border))?[,\s)]", css)
    session_menu_block = re.search(r"\.session-menu\s*\{([^}]*)\}", css)
    assert session_menu_block is not None
    assert "backdrop-filter" not in session_menu_block.group(1)
    assert "var(--surface-popover)" in session_menu_block.group(1)
    assert "var(--shadow-popover)" in session_menu_block.group(1)

    dark_block = css.split('[data-theme="light"]', 1)[0]
    light_block = css.split('[data-theme="light"]', 1)[1].split("*, *::before", 1)[0]

    for theme_name, block in (("dark", dark_block), ("light", light_block)):
        assert "--surface-popover:" in block, f"[{theme_name}] missing --surface-popover"
        assert "--shadow-popover:" in block, f"[{theme_name}] missing --shadow-popover"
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
    assert "offsetWidth" not in js

    for unused in ("background.jpg", "profile-photo.png", "profile-photo.webp"):
        assert not (APP_DIR / unused).exists(), f"Unused asset should stay deleted: {unused}"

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

                if state.stream_mode == "partial_drop":
                    self.wfile.write(
                        b'event: token\ndata: {"content":"Partial GTCO earnings note..."}\n\n'
                    )
                    self.wfile.flush()
                    time.sleep(0.01)
                    self.wfile.write(
                        b'event: error\ndata: {"message":"Connection interrupted mid-stream."}\n\n'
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
            context = browser.new_context(
                viewport={"width": 390, "height": 844},
                color_scheme="dark",
            )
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


def test_playwright_popover_tokens_and_sidebar_swipe():
    playwright = pytest.importorskip("playwright.sync_api")
    state = _MockState()
    server, base_url = _start_mock_server(state)

    try:
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 390, "height": 844},
                color_scheme="dark",
            )
            page = context.new_page()
            page.route(
                "https://telegram.org/**",
                lambda route: route.fulfill(status=200, content_type="application/javascript", body=""),
            )

            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"{base_url}/app/", wait_until="networkidle")
            page.evaluate(
                """() => {
                    const now = Date.now();
                    const sessions = Array.from({ length: 20 }, (_, i) => {
                        const iso = new Date(now - i * 60_000).toISOString();
                        return { id: `s-${i}`, title: `Market brief ${i + 1}`, created_at: iso, updated_at: iso, messages: [] };
                    });
                    localStorage.setItem('nairacle_theme_v1', 'dark');
                    localStorage.setItem('nairacle_sessions_v2', JSON.stringify({ sessions }));
                }"""
            )
            page.reload(wait_until="networkidle")
            page.click("#btn-menu")
            page.wait_for_selector("#session-list .session-row")

            # F1: Bottom session menu renders opaque without backdrop-filter and flips upward
            page.evaluate(
                """() => {
                    const nav = document.querySelector('#sidebar-nav');
                    nav.scrollTop = nav.scrollHeight;
                }"""
            )
            page.locator(".session-row").last.hover()
            page.locator(".session-more").last.click()
            page.wait_for_selector(".session-menu")
            menu_info = page.evaluate(
                """() => {
                    const menu = document.querySelector('.session-menu');
                    const nav = document.querySelector('#sidebar-nav');
                    const cs = getComputedStyle(menu);
                    const mr = menu.getBoundingClientRect();
                    const nr = nav.getBoundingClientRect();
                    return {
                        flipsUp: menu.classList.contains('session-menu--up'),
                        backdrop: cs.backdropFilter,
                        bg: cs.backgroundColor,
                        menuBottom: mr.bottom,
                        navBottom: nr.bottom,
                        vh: window.innerHeight,
                    };
                }"""
            )
            assert menu_info["flipsUp"] is True
            assert menu_info["backdrop"] in ("none", "")
            assert menu_info["bg"] == "rgb(16, 25, 25)"
            assert menu_info["menuBottom"] <= min(menu_info["navBottom"], menu_info["vh"])
            light_menu_bg = page.evaluate(
                """() => {
                    document.documentElement.setAttribute('data-theme', 'light');
                    const bg = getComputedStyle(document.querySelector('.session-menu')).backgroundColor;
                    document.documentElement.setAttribute('data-theme', 'dark');
                    return bg;
                }"""
            )
            assert light_menu_bg == "rgb(252, 253, 251)"

            # F2: Rename input focus ring & Save button resolved accent tokens (dark + light)
            page.locator(".session-rename").last.click()
            page.wait_for_selector(".session-rename-input")
            f2_info = page.evaluate(
                """() => {
                    const input = document.querySelector('.session-rename-input');
                    const save = document.querySelector('.session-confirm__btn--save');
                    input.focus();
                    const read = () => {
                        const ics = getComputedStyle(input);
                        const scs = getComputedStyle(save);
                        return {
                            inputShadow: ics.boxShadow,
                            inputBorder: ics.borderColor,
                            saveBg: scs.backgroundColor,
                            saveColor: scs.color,
                        };
                    };
                    const dark = read();
                    document.documentElement.setAttribute('data-theme', 'light');
                    const light = read();
                    document.documentElement.setAttribute('data-theme', 'dark');
                    return { dark, light };
                }"""
            )
            assert f2_info["dark"]["inputShadow"] != "none"
            assert f2_info["dark"]["inputBorder"] == "rgb(134, 226, 192)"
            assert f2_info["dark"]["saveBg"] == "rgb(238, 244, 242)"
            assert f2_info["dark"]["saveColor"] == "rgb(13, 20, 20)"
            assert f2_info["light"]["inputShadow"] != "none"
            assert f2_info["light"]["inputBorder"] == "rgb(11, 107, 63)"
            assert f2_info["light"]["saveBg"] == "rgb(20, 29, 26)"
            assert f2_info["light"]["saveColor"] == "rgb(245, 247, 245)"
            page.keyboard.press("Escape")

            # F11: Sidebar touch-action + pointerId/cancel-safe swipe-to-dismiss
            swipe_info = page.evaluate(
                """() => {
                    const sidebar = document.querySelector('#sidebar');
                    const fire = (target, type, init) =>
                        target.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, ...init }));
                    const touchAction = getComputedStyle(sidebar).touchAction;

                    // Non-primary pointer swipe must be ignored
                    fire(sidebar, 'pointerdown', { pointerId: 2, isPrimary: false, clientX: 220, clientY: 200 });
                    fire(sidebar, 'pointerup', { pointerId: 2, isPrimary: false, clientX: 80, clientY: 200 });
                    const openAfterNonPrimary = sidebar.classList.contains('open');

                    // Mismatched pointerId pointerup must be ignored
                    fire(sidebar, 'pointerdown', { pointerId: 1, isPrimary: true, clientX: 220, clientY: 200 });
                    fire(sidebar, 'pointerup', { pointerId: 3, isPrimary: false, clientX: 80, clientY: 200 });
                    const openAfterMismatch = sidebar.classList.contains('open');

                    // pointercancel resets tracking so subsequent pointerup is ignored
                    fire(sidebar, 'pointercancel', { pointerId: 1, isPrimary: true, clientX: 160, clientY: 200 });
                    fire(sidebar, 'pointerup', { pointerId: 1, isPrimary: true, clientX: 80, clientY: 200 });
                    const openAfterCancel = sidebar.classList.contains('open');

                    // Window blur resets tracking so subsequent pointerup is ignored
                    fire(sidebar, 'pointerdown', { pointerId: 4, isPrimary: true, clientX: 220, clientY: 200 });
                    window.dispatchEvent(new Event('blur'));
                    fire(sidebar, 'pointerup', { pointerId: 4, isPrimary: true, clientX: 80, clientY: 200 });
                    const openAfterBlur = sidebar.classList.contains('open');

                    // Valid primary swipe-left closes sidebar and restores focus
                    fire(sidebar, 'pointerdown', { pointerId: 5, isPrimary: true, clientX: 220, clientY: 200 });
                    fire(sidebar, 'pointerup', { pointerId: 5, isPrimary: true, clientX: 80, clientY: 205 });
                    const openAfterValidSwipe = sidebar.classList.contains('open');
                    const activeId = document.activeElement ? document.activeElement.id : '';

                    return {
                        touchAction,
                        openAfterNonPrimary,
                        openAfterMismatch,
                        openAfterCancel,
                        openAfterBlur,
                        openAfterValidSwipe,
                        activeId,
                    };
                }"""
            )
            assert swipe_info["touchAction"] == "pan-y"
            assert swipe_info["openAfterNonPrimary"] is True
            assert swipe_info["openAfterMismatch"] is True
            assert swipe_info["openAfterCancel"] is True
            assert swipe_info["openAfterBlur"] is True
            assert swipe_info["openAfterValidSwipe"] is False
            assert swipe_info["activeId"] == "btn-menu"

            # F11: Real Chromium CDP touch gesture over #sidebar-nav closes on left swipe and preserves vertical scroll
            touch_ctx = browser.new_context(
                viewport={"width": 390, "height": 844},
                has_touch=True,
                is_mobile=True,
                color_scheme="dark",
            )
            tpage = touch_ctx.new_page()
            tpage.route(
                "https://telegram.org/**",
                lambda route: route.fulfill(status=200, content_type="application/javascript", body=""),
            )
            tpage.goto(f"{base_url}/app/", wait_until="networkidle")
            tpage.evaluate(
                """() => {
                    const now = Date.now();
                    const sessions = Array.from({ length: 18 }, (_, i) => {
                        const iso = new Date(now - i * 60_000).toISOString();
                        return { id: `t-${i}`, title: `NGX Note ${i + 1}`, created_at: iso, updated_at: iso, messages: [] };
                    });
                    localStorage.setItem('nairacle_sessions_v2', JSON.stringify({ sessions }));
                }"""
            )
            tpage.reload(wait_until="networkidle")
            tpage.click("#btn-menu")
            tpage.wait_for_selector("#sidebar.open")
            assert (
                tpage.evaluate("() => getComputedStyle(document.querySelector('#sidebar-nav')).touchAction")
                == "pan-y"
            )
            cdp = touch_ctx.new_cdp_session(tpage)

            def _touch_drag(x0: int, y0: int, x1: int, y1: int, steps: int = 8) -> None:
                cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x0, "y": y0, "id": 1}]})
                for step in range(1, steps + 1):
                    nx = int(x0 + (x1 - x0) * step / steps)
                    ny = int(y0 + (y1 - y0) * step / steps)
                    cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": nx, "y": ny, "id": 1}]})
                cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

            # Vertical drag scrolls #sidebar-nav without closing drawer
            _touch_drag(140, 420, 140, 220)
            tpage.wait_for_timeout(120)
            assert tpage.evaluate("() => document.querySelector('#sidebar').classList.contains('open')") is True
            assert tpage.evaluate("() => document.querySelector('#sidebar-nav').scrollTop") > 0

            # Horizontal left swipe directly over #sidebar-nav closes drawer cleanly
            _touch_drag(210, 320, 40, 320)
            tpage.wait_for_timeout(120)
            assert tpage.evaluate("() => document.querySelector('#sidebar').classList.contains('open')") is False
            touch_ctx.close()

            assert page_errors == []
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_table_sticky_mobile_feather_and_chevron_contracts():
    css = STYLE_CSS.read_text(encoding="utf-8")
    dark_block = css.split('[data-theme="light"]', 1)[0]
    light_block = css.split('[data-theme="light"]', 1)[1].split("*, *::before", 1)[0]

    for theme_name, block in (("dark", dark_block), ("light", light_block)):
        tokens = _parse_css_tokens(block)
        for tok in ("--table-sticky-bg", "--table-sticky-head-bg", "--table-sticky-alt-bg"):
            assert tok in tokens, f"[{theme_name}] missing opaque hex token {tok}"
        assert _contrast_ratio(tokens["--text-primary"], tokens["--table-sticky-bg"]) >= 4.5
        assert _contrast_ratio(tokens["--text-primary"], tokens["--table-sticky-alt-bg"]) >= 4.5
        assert _contrast_ratio(tokens["--text-muted"], tokens["--table-sticky-head-bg"]) >= 4.5

    assert ".msg__sources summary svg" in css
    assert ".msg__sources[open] summary svg" in css
    assert "rotate(90deg)" in css
    reduced_block = css.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert re.search(r"\.msg__sources\s+summary\s+svg\s*\{\s*transition:\s*none;\s*\}", reduced_block)

    playwright = pytest.importorskip("playwright.sync_api")
    state = _MockState()
    server, base_url = _start_mock_server(state)

    wide_table_md = (
        "## NGX Banking Screen\n\n"
        "| Ticker | Close (NGN) | Day Chg | P/E | Div Yield | Mkt Cap (NGN bn) | 52W High |\n"
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |\n"
        "| GTCO | 52.80 | +1.4% | 3.1x | 7.6% | 1,554.0 | 55.00 |\n"
        "| ZENITHBANK | 44.10 | +0.9% | 2.8x | 9.1% | 1,384.6 | 47.20 |\n"
        "| UBA | 31.50 | +2.3% | 2.4x | 11.4% | 1,077.3 | 34.00 |\n"
        "| ACCESSCORP | 24.90 | -0.4% | 2.2x | 8.8% | 885.1 | 27.50 |\n"
    )
    seed_script = """(md) => {
        const now = new Date().toISOString();
        localStorage.setItem('nairacle_sessions_v2', JSON.stringify({
            sessions: [{
                id: 'ngx-wide-1',
                title: 'NGX Banking Screen',
                created_at: now,
                updated_at: now,
                messages: [
                    { role: 'user', content: 'Compare tier-1 NGX banks', created_at: now },
                    {
                        role: 'assistant',
                        content: md,
                        created_at: now,
                        sources: [{ label: 'ngxgroup.com', url: 'https://ngxgroup.com', title: 'NGX' }]
                    }
                ]
            }]
        }));
    }"""

    try:
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)

            # Mobile 390x844
            mobile = browser.new_context(
                viewport={"width": 390, "height": 844},
                color_scheme="dark",
                reduced_motion="reduce",
            )
            page = mobile.new_page()
            page.route(
                "https://telegram.org/**",
                lambda route: route.fulfill(status=200, content_type="application/javascript", body=""),
            )
            page.goto(f"{base_url}/app/", wait_until="networkidle")
            page.evaluate(seed_script, wide_table_md)
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".msg--ai .table-wrap")

            mobile_metrics = page.evaluate(
                """() => {
                    const msg = document.querySelector('.msg--ai');
                    const avatar = msg.querySelector('.msg__avatar-wrap');
                    const mascot = msg.querySelector('.nairacle-mascot--sm');
                    const bubble = msg.querySelector('.msg__bubble--ai');
                    const msgs = document.querySelector('#messages');
                    const wrap = msg.querySelector('.table-wrap');
                    const th1 = wrap.querySelector('th:first-child');
                    const td1 = wrap.querySelector('td:first-child');
                    const td2 = wrap.querySelector('td:nth-child(2)');
                    const chatArea = document.querySelector('#chat-area');
                    const copyBtn = msg.querySelector('.copy-btn');
                    chatArea.scrollTop = chatArea.scrollHeight;
                    const chatRect = chatArea.getBoundingClientRect();
                    const bubbleRect = bubble.getBoundingClientRect();
                    const copyRect = copyBtn.getBoundingClientRect();

                    const th1Before = th1.getBoundingClientRect().left;
                    const td2Before = td2.getBoundingClientRect().left;
                    const hasOverflowInitial = wrap.classList.contains('has-overflow-right');
                    const maskInitial = getComputedStyle(wrap).maskImage || getComputedStyle(wrap).webkitMaskImage;

                    wrap.scrollLeft = wrap.scrollWidth;
                    wrap.dispatchEvent(new Event('scroll'));
                    const th1After = th1.getBoundingClientRect().left;
                    const td2After = td2.getBoundingClientRect().left;
                    const hasOverflowEnd = wrap.classList.contains('has-overflow-right');

                    const summarySvg = msg.querySelector('.msg__sources summary svg');
                    const svgTransition = getComputedStyle(summarySvg).transitionDuration;

                    return {
                        pageOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                        msgDir: getComputedStyle(msg).flexDirection,
                        msgAlign: getComputedStyle(msg).alignItems,
                        avatarW: avatar.getBoundingClientRect().width,
                        avatarH: avatar.getBoundingClientRect().height,
                        mascotW: mascot.getBoundingClientRect().width,
                        bubbleW: bubbleRect.width,
                        msgsW: msgs.getBoundingClientRect().width,
                        bubblePad: getComputedStyle(bubble).padding,
                        chatPadBottom: getComputedStyle(chatArea).paddingBottom,
                        chatMask: getComputedStyle(chatArea).maskImage || getComputedStyle(chatArea).webkitMaskImage,
                        bubbleClearOfFade: chatRect.bottom - bubbleRect.bottom,
                        copyClearOfFade: chatRect.bottom - copyRect.bottom,
                        stickyPos: getComputedStyle(th1).position,
                        stickyBg: getComputedStyle(td1).backgroundColor,
                        stickyHeadBg: getComputedStyle(th1).backgroundColor,
                        stickyBorderR: getComputedStyle(td1).borderRightWidth,
                        th1Delta: Math.abs(th1After - th1Before),
                        td2Moved: td2Before - td2After,
                        hasOverflowInitial,
                        maskInitial,
                        hasOverflowEnd,
                        svgTransition,
                    };
                }"""
            )
            assert mobile_metrics["pageOverflow"] == 0
            assert mobile_metrics["msgDir"] == "column"
            assert mobile_metrics["msgAlign"] == "stretch"
            assert mobile_metrics["avatarW"] == 28
            assert mobile_metrics["avatarH"] == 28
            assert mobile_metrics["mascotW"] == 28
            assert abs(mobile_metrics["bubbleW"] - mobile_metrics["msgsW"]) <= 1
            assert mobile_metrics["bubblePad"] == "14px 16px"
            assert mobile_metrics["chatPadBottom"] == "32px"
            assert "linear-gradient" in mobile_metrics["chatMask"]
            assert mobile_metrics["bubbleClearOfFade"] >= 24
            assert mobile_metrics["copyClearOfFade"] >= 24
            assert mobile_metrics["stickyPos"] == "sticky"
            assert mobile_metrics["stickyBg"] == "rgb(23, 32, 32)"
            assert mobile_metrics["stickyHeadBg"] == "rgb(32, 41, 41)"
            assert mobile_metrics["stickyBorderR"] == "1px"
            assert mobile_metrics["th1Delta"] <= 1
            assert mobile_metrics["td2Moved"] > 50
            assert mobile_metrics["hasOverflowInitial"] is True
            assert "linear-gradient" in mobile_metrics["maskInitial"]
            assert mobile_metrics["hasOverflowEnd"] is False
            assert mobile_metrics["svgTransition"] == "0s"

            # Open Research sources -> chevron rotates 90deg even under reduced motion
            page.locator(".msg__sources summary").click()
            transform = page.evaluate(
                "() => getComputedStyle(document.querySelector('.msg__sources summary svg')).transform"
            )
            assert transform == "matrix(0, 1, -1, 0, 0, 0)"

            # Light mode sticky surface stays opaque & matches light palette
            page.click("#btn-theme")
            light_sticky = page.evaluate(
                """() => ({
                    theme: document.documentElement.getAttribute('data-theme'),
                    tdBg: getComputedStyle(document.querySelector('.table-wrap td:first-child')).backgroundColor,
                    thBg: getComputedStyle(document.querySelector('.table-wrap th:first-child')).backgroundColor,
                })"""
            )
            assert light_sticky["theme"] == "light"
            assert light_sticky["tdBg"] == "rgb(247, 248, 246)"
            assert light_sticky["thBg"] == "rgb(236, 238, 235)"
            mobile.close()

            # Desktop 1280x800
            desktop = browser.new_context(viewport={"width": 1280, "height": 800})
            dpage = desktop.new_page()
            dpage.route(
                "https://telegram.org/**",
                lambda route: route.fulfill(status=200, content_type="application/javascript", body=""),
            )
            dpage.goto(f"{base_url}/app/", wait_until="networkidle")
            dpage.evaluate(seed_script, wide_table_md)
            dpage.reload(wait_until="networkidle")
            dpage.wait_for_selector(".msg--ai .table-wrap")

            desktop_metrics = dpage.evaluate(
                """() => {
                    const chatArea = document.querySelector('#chat-area');
                    const msg = document.querySelector('.msg--ai');
                    const copyBtn = msg.querySelector('.copy-btn');
                    const bubble = msg.querySelector('.msg__bubble--ai');
                    chatArea.scrollTop = chatArea.scrollHeight;
                    const chatRect = chatArea.getBoundingClientRect();
                    return {
                        pageOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                        msgDir: getComputedStyle(msg).flexDirection,
                        chatPadBottom: getComputedStyle(chatArea).paddingBottom,
                        chatMask: getComputedStyle(chatArea).maskImage || getComputedStyle(chatArea).webkitMaskImage,
                        bubbleClearOfFade: chatRect.bottom - bubble.getBoundingClientRect().bottom,
                        copyClearOfFade: chatRect.bottom - copyBtn.getBoundingClientRect().bottom,
                    };
                }"""
            )
            assert desktop_metrics["pageOverflow"] == 0
            assert desktop_metrics["msgDir"] == "row"
            assert desktop_metrics["chatPadBottom"] == "36px"
            assert "linear-gradient" in desktop_metrics["chatMask"]
            assert desktop_metrics["bubbleClearOfFade"] >= 24
            assert desktop_metrics["copyClearOfFade"] >= 24
            desktop.close()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_info_panel_popover_welcome_scroll_and_topbar_brand():
    playwright = pytest.importorskip("playwright.sync_api")
    state = _MockState()
    server, base_url = _start_mock_server(state)

    try:
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 320, "height": 568})
            page = context.new_page()
            page.route(
                "https://telegram.org/**",
                lambda route: route.fulfill(status=200, content_type="application/javascript", body=""),
            )
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"{base_url}/app/", wait_until="networkidle")

            # F8: Mobile welcome shows Nairacle brand wordmark in topbar when thread title is empty
            assert page.locator("#topbar-brand").is_visible()
            assert (page.locator("#topbar-brand").text_content() or "").strip() == "Nairacle"
            assert (page.locator("#thread-title").text_content() or "").strip() == ""

            # F7: 320x568 compact welcome fits cleanly with no overlap or horizontal overflow
            compact = page.evaluate(
                """() => {
                    const btn = document.querySelector('#btn-menu').getBoundingClientRect();
                    const title = document.querySelector('.welcome__title').getBoundingClientRect();
                    const mascot = document.querySelector('.welcome__mascot').getBoundingClientRect();
                    const input = document.querySelector('.input-wrap').getBoundingClientRect();
                    const mainStyle = getComputedStyle(document.querySelector('#main-content'));
                    return {
                        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                        btnBottom: btn.bottom,
                        titleTop: title.top,
                        mascotW: mascot.width,
                        mascotH: mascot.height,
                        inputBottom: input.bottom,
                        vh: window.innerHeight,
                        mainOverflowY: mainStyle.overflowY,
                    };
                }"""
            )
            assert compact["overflow"] == 0
            assert compact["btnBottom"] <= compact["titleTop"]
            assert compact["mascotW"] == 92
            assert compact["mascotH"] == 92
            assert compact["inputBottom"] <= compact["vh"]
            assert compact["mainOverflowY"] == "auto"

            # F4: Info panel opens as absolute top-right popover with zero layout shift and focus management
            input_top_before = page.evaluate("() => document.querySelector('.input-wrap').getBoundingClientRect().top")
            page.click("#btn-info")
            assert page.locator("#info-panel").is_visible()
            assert page.evaluate("() => document.activeElement.id") == "btn-info-close"
            panel_geom = page.evaluate(
                """() => {
                    const p = document.querySelector('#info-panel');
                    const r = p.getBoundingClientRect();
                    const cs = getComputedStyle(p);
                    return {
                        position: cs.position,
                        right: r.right,
                        left: r.left,
                        vw: window.innerWidth,
                        bg: cs.backgroundColor,
                        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                        inputTop: document.querySelector('.input-wrap').getBoundingClientRect().top,
                        inputBottom: document.querySelector('.input-wrap').getBoundingClientRect().bottom,
                        vh: window.innerHeight,
                    };
                }"""
            )
            assert panel_geom["position"] == "absolute"
            assert panel_geom["left"] >= 0
            assert panel_geom["right"] <= panel_geom["vw"]
            assert panel_geom["overflow"] == 0
            assert panel_geom["inputTop"] == input_top_before
            assert panel_geom["inputBottom"] <= panel_geom["vh"]
            initial_theme = page.evaluate("() => document.documentElement.getAttribute('data-theme')")
            expected_initial_bg = (
                "rgb(252, 253, 251)" if initial_theme == "light" else "rgb(16, 25, 25)"
            )
            expected_toggled_bg = (
                "rgb(16, 25, 25)" if initial_theme == "light" else "rgb(252, 253, 251)"
            )
            assert panel_geom["bg"] == expected_initial_bg

            # Escape closes popover and restores focus to #btn-info
            page.keyboard.press("Escape")
            assert page.locator("#info-panel").is_hidden()
            assert page.evaluate("() => document.activeElement.id") == "btn-info"

            # Close button closes popover and restores focus to #btn-info
            page.click("#btn-info")
            assert page.locator("#info-panel").is_visible()
            page.click("#btn-info-close")
            assert page.locator("#info-panel").is_hidden()
            assert page.evaluate("() => document.activeElement.id") == "btn-info"

            # Outside click dismisses popover cleanly (without stealing focus) & toggled theme uses high-opacity surface
            page.click("#btn-theme")
            page.click("#btn-info")
            assert (
                page.evaluate("() => getComputedStyle(document.querySelector('#info-panel')).backgroundColor")
                == expected_toggled_bg
            )
            # Clicking inside popover keeps it open; clicking outside dismisses cleanly without stealing focus
            page.locator(".info-panel__body").click()
            assert page.locator("#info-panel").is_visible()
            page.locator("#topbar-brand").click()
            assert page.locator("#info-panel").is_hidden()
            assert page.evaluate("() => document.activeElement.id") != "btn-info"

            # F7: Very short viewport scrolls .main--welcome instead of clipping top
            page.set_viewport_size({"width": 320, "height": 380})
            short = page.evaluate(
                """() => {
                    const main = document.querySelector('#main-content');
                    const btn = document.querySelector('#btn-menu').getBoundingClientRect();
                    const title = document.querySelector('.welcome__title').getBoundingClientRect();
                    return {
                        scrollHeight: main.scrollHeight,
                        clientHeight: main.clientHeight,
                        btnBottom: btn.bottom,
                        titleTop: title.top,
                    };
                }"""
            )
            assert short["scrollHeight"] > short["clientHeight"]
            assert short["btnBottom"] <= short["titleTop"]

            # F7: 390x844 mobile welcome keeps btnBottom <= titleTop and 0px overflow
            page.set_viewport_size({"width": 390, "height": 844})
            mobile = page.evaluate(
                """() => {
                    const btn = document.querySelector('#btn-menu').getBoundingClientRect();
                    const title = document.querySelector('.welcome__title').getBoundingClientRect();
                    return {
                        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                        btnBottom: btn.bottom,
                        titleTop: title.top,
                    };
                }"""
            )
            assert mobile["overflow"] == 0
            assert mobile["btnBottom"] <= mobile["titleTop"]

            # F8: Desktop sidebar expanded hides #topbar-brand; collapsing sidebar shows it
            page.set_viewport_size({"width": 1280, "height": 800})
            page.wait_for_function("() => document.querySelector('#topbar-brand').hidden === true")
            assert page.locator("#topbar-brand").is_hidden()
            page.click("#btn-menu")
            assert page.locator("#topbar-brand").is_visible()

            # F8: Active thread title hides #topbar-brand even when desktop sidebar is collapsed
            page.locator(".suggestion-card").first.click()
            page.wait_for_selector(".msg--ai .msg__sources")
            assert page.locator("#topbar-brand").is_hidden()
            assert (page.locator("#thread-title").text_content() or "").strip() != ""

            # F8: Clicking + New chat returns to welcome and restores #topbar-brand when sidebar is collapsed
            page.click("#btn-menu")
            page.click("#btn-new-chat")
            page.click("#btn-menu")
            assert (page.locator("#thread-title").text_content() or "").strip() == ""
            assert page.locator("#topbar-brand").is_visible()

            assert page_errors == []
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_batch_b_streaming_recovery_focus_shortcuts_and_perf():
    playwright = pytest.importorskip("playwright.sync_api")
    state = _MockState()
    server, base_url = _start_mock_server(state)

    try:
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 390, "height": 844},
                has_touch=True,
                is_mobile=True,
                color_scheme="dark",
            )
            page = context.new_page()
            page.route(
                "https://telegram.org/**",
                lambda route: route.fulfill(status=200, content_type="application/javascript", body=""),
            )
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"{base_url}/app/", wait_until="networkidle")

            # F10/F14/F16/F21: Skip link, tooltips, 7-day disclosure, async bg decode
            assert page.locator("a.skip-link[href='#msg-input']").count() == 1
            assert page.locator(".app-bg__img--dark").get_attribute("decoding") == "async"
            assert page.locator(".app-bg__img--light").get_attribute("decoding") == "async"
            assert "7 days" in (page.locator("#info-panel").text_content() or "")
            assert page.locator("#btn-menu").get_attribute("title")
            assert page.locator("#btn-theme").get_attribute("title")
            assert page.locator("#btn-info").get_attribute("title")

            # F15: Mobile topbar + New chat hidden on welcome
            assert page.locator("#btn-topbar-new").is_hidden()

            # F17: Exactly one visible h1 on welcome
            assert (
                page.evaluate(
                    "() => Array.from(document.querySelectorAll('h1')).filter(h => h.offsetParent !== null).length"
                )
                == 1
            )

            # F12: Mobile drawer open moves focus immediately into dialog and sets #main-content inert
            page.locator("#btn-menu").focus()
            page.keyboard.press("Enter")
            drawer_state = page.evaluate(
                """() => ({
                    open: document.querySelector('#sidebar').classList.contains('open'),
                    vis: getComputedStyle(document.querySelector('#sidebar')).visibility,
                    mainInert: document.querySelector('#main-content').inert,
                    activeId: document.activeElement ? document.activeElement.id : '',
                })"""
            )
            assert drawer_state == {
                "open": True,
                "vis": "visible",
                "mainInert": True,
                "activeId": "btn-new-chat",
            }
            page.keyboard.press("Escape")
            assert page.evaluate("() => document.querySelector('#main-content').inert") is False
            assert page.evaluate("() => document.activeElement.id") == "btn-menu"

            # F9: Partial stream drop displays warning + Retry, restores draft, does not persist broken partial,
            # and Retry replaces the failed turn cleanly without duplicate user/error bubbles
            state.stream_mode = "partial_drop"
            page.fill("#msg-input", "Summarize GTCO earnings")
            page.click("#btn-send")
            page.wait_for_selector(".msg__partial-note")
            assert "Connection interrupted mid-stream." in page.locator(".msg__partial-note").inner_text()
            assert page.locator("#msg-input").input_value() == "Summarize GTCO earnings"
            assert page.locator("#messages .msg--user").count() == 1
            assert page.locator("#messages .msg--ai").count() == 1
            cached_after_partial = page.evaluate(
                "() => JSON.parse(localStorage.getItem('nairacle_sessions_v2') || '{\"sessions\":[]}').sessions"
            )
            assert all(len(s.get("messages", [])) == 0 for s in cached_after_partial)

            state.stream_mode = "ok"
            page.locator(".msg__error-actions button", has_text="Retry").click()
            page.wait_for_selector(".msg--ai .msg__sources")
            assert page.locator("#messages .msg--user").count() == 1
            assert page.locator("#messages .msg--ai").count() == 1
            assert page.locator(".msg__partial-note").count() == 0

            # F17: Active chat has exactly one visible h1 (#thread-title)
            h1_active = page.evaluate(
                """() => Array.from(document.querySelectorAll('h1'))
                    .filter(h => h.offsetParent !== null)
                    .map(h => h.id)"""
            )
            assert h1_active == ["thread-title"]

            # F13/F20: No backdrop-filter on AI bubble; light mode disabled send remains visible
            assert page.locator("#msg-input").input_value() == ""
            assert page.locator("#btn-send").is_disabled()
            perf_and_theme = page.evaluate(
                """() => {
                    const ai = document.querySelector('.msg__bubble--ai');
                    const send = document.querySelector('#btn-send');
                    send.style.transition = 'none';
                    document.documentElement.setAttribute('data-theme', 'light');
                    const out = {
                        aiBlur: getComputedStyle(ai).backdropFilter,
                        lightDisabledSendBg: getComputedStyle(send).backgroundColor,
                    };
                    document.documentElement.setAttribute('data-theme', 'dark');
                    send.style.transition = '';
                    return out;
                }"""
            )
            assert perf_and_theme["aiBlur"] in ("none", "")
            assert perf_and_theme["lightDisabledSendBg"] == "rgba(16, 26, 22, 0.08)"

            # F15: Mobile topbar + New chat visible in active chat and returns to welcome
            assert page.locator("#btn-topbar-new").is_visible()
            topbar_new_rect = page.locator("#btn-topbar-new").bounding_box()
            assert topbar_new_rect is not None and topbar_new_rect["width"] >= 44 and topbar_new_rect["height"] >= 44

            # F10/F14/F16/F18: Sidebar menu keyboard focus, ArrowDown, Escape focus return, updated_at meta, opacity 1 on touch
            page.evaluate(
                """() => {
                    const data = JSON.parse(localStorage.getItem('nairacle_sessions_v2'));
                    data.sessions[0].created_at = '2026-12-01T10:00:00.000Z';
                    data.sessions[0].updated_at = '2026-12-19T10:00:00.000Z';
                    localStorage.setItem('nairacle_sessions_v2', JSON.stringify(data));
                }"""
            )
            page.reload(wait_until="networkidle")
            page.click("#btn-menu")
            assert "19" in (page.locator(".session-item__meta").first.text_content() or "")
            assert page.locator(".session-item").first.get_attribute("title") == "Summarize GTCO earnings"
            assert (
                page.evaluate("() => getComputedStyle(document.querySelector('.session-more')).opacity")
                == "1"
            )
            page.locator(".session-more").first.click()
            assert page.evaluate("() => document.activeElement?.classList.contains('session-rename')") is True
            page.keyboard.press("ArrowDown")
            assert page.evaluate("() => document.activeElement?.classList.contains('session-delete')") is True
            page.keyboard.press("Escape")
            assert page.evaluate("() => document.activeElement?.classList.contains('session-more')") is True
            page.keyboard.press("Escape")

            # F15: Clicking mobile topbar + New chat starts fresh welcome
            page.click("#btn-topbar-new")
            assert page.locator("#welcome").is_visible()
            assert page.locator("#btn-topbar-new").is_hidden()

            # F17: '/' focuses composer and Ctrl+K starts new chat
            page.locator("#btn-info").focus()
            page.keyboard.press("/")
            assert page.evaluate("() => document.activeElement.id") == "msg-input"

            # Compact input starts single-line, expands on multiline input, and collapses when cleared
            h_empty = page.locator(".input-box").bounding_box()["height"]
            assert h_empty <= 64
            page.fill("#msg-input", "Line 1\nLine 2\nLine 3\nLine 4")
            h_multi = page.locator(".input-box").bounding_box()["height"]
            assert h_multi > h_empty + 30
            page.fill("#msg-input", "")
            h_cleared = page.locator(".input-box").bounding_box()["height"]
            assert h_cleared <= 64

            assert page_errors == []
            context.close()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
