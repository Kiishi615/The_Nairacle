#!/usr/bin/env python3
"""Verification harness controller for Nairacle (research-agent-deploy)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRATCH_ROOT = Path(tempfile.gettempdir()) / "nairacle-verify"
EVIDENCE_ROOT = REPO_ROOT / "logs" / "verification"
READY_MARKERS = (
    "[STARTUP] Ready to serve requests.",
    "Application startup complete",
)
REDACTED_HEADERS = {
    "authorization",
    "x-telegram-init-data",
    "x-telegram-bot-api-secret-token",
}


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _state_path(run_id: str) -> Path:
    return SCRATCH_ROOT / run_id / "state.json"


def _load_state(run_id: str) -> dict:
    path = _state_path(run_id)
    if not path.exists():
        raise SystemExit(f"No verification run state found at {path}. Run `launch` first.")
    return json.loads(path.read_text(encoding="utf-8"))


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        return f'"{pid}"' in proc.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _kill_pid_tree(pid: int) -> None:
    if not _pid_alive(pid):
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            check=False,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and _pid_alive(pid):
            time.sleep(0.1)
        if _pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def _git_rev() -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else "unknown"


def _save_evidence(evidence_dir: Path, name: str, payload: dict) -> Path:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    safe_name = name if name.endswith(".json") else f"{name}.json"
    out = evidence_dir / safe_name
    out.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return out


def _read_log_tail(log_path: Path, max_lines: int = 40) -> list[str]:
    if not log_path.exists():
        return []
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[-max_lines:]


def _redact_headers(headers: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in headers.items():
        out[k] = "<REDACTED>" if k.lower() in REDACTED_HEADERS else v
    return out


def cmd_launch(args: argparse.Namespace) -> int:
    run_id = args.run_id or dt.datetime.now(dt.timezone.utc).strftime("run-%Y%m%d-%H%M%S")
    scratch_dir = SCRATCH_ROOT / run_id
    evidence_dir = EVIDENCE_ROOT / run_id
    state_file = scratch_dir / "state.json"

    if state_file.exists():
        existing = json.loads(state_file.read_text(encoding="utf-8"))
        if _pid_alive(int(existing.get("pid", 0))):
            raise SystemExit(
                f"Run {run_id} is already active (pid={existing['pid']}, url={existing['base_url']}). "
                "Run cleanup or choose a new --run-id."
            )

    scratch_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    port = args.port or _pick_free_port()
    base_url = f"http://127.0.0.1:{port}"
    server_log = scratch_dir / "server.log"
    db_path = scratch_dir / "sessions.db"

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["APP_ENV"] = args.env
    env["NAIRACLE_DB_PATH"] = str(db_path)
    if args.mode == "isolated":
        env["DATABASE_URL"] = ""
        env["LANGSMITH_TRACING"] = "false"
        env["LANGCHAIN_TRACING_V2"] = "false"

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "research_agent.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]

    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS

    log_handle = server_log.open("wb")
    proc = subprocess.Popen(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags,
        start_new_session=(os.name != "nt"),
    )
    log_handle.close()

    state = {
        "run_id": run_id,
        "pid": proc.pid,
        "port": port,
        "base_url": base_url,
        "mode": args.mode,
        "app_env": args.env,
        "db_path": str(db_path),
        "scratch_dir": str(scratch_dir),
        "evidence_dir": str(evidence_dir),
        "server_log": str(server_log),
        "git_rev": _git_rev(),
        "started_at": _utc_now(),
    }
    state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

    deadline = time.monotonic() + float(args.timeout)
    health_ok = False
    markers_ok = False
    last_error = ""

    while time.monotonic() < deadline:
        if not _pid_alive(proc.pid):
            tail = "\n".join(_read_log_tail(server_log, 40))
            raise SystemExit(
                f"Server exited prematurely (pid={proc.pid}). Log tail:\n{tail}"
            )
        log_text = server_log.read_text(encoding="utf-8", errors="replace") if server_log.exists() else ""
        markers_ok = all(marker in log_text for marker in READY_MARKERS)
        if markers_ok:
            try:
                resp = httpx.get(f"{base_url}/health", timeout=2.0)
                if resp.status_code == 200 and resp.json().get("status") == "ok":
                    health_ok = True
                    break
                last_error = f"/health returned {resp.status_code}: {resp.text[:200]}"
            except Exception as exc:
                last_error = str(exc)
        time.sleep(0.5)

    if not (markers_ok and health_ok):
        _kill_pid_tree(proc.pid)
        tail = "\n".join(_read_log_tail(server_log, 40))
        raise SystemExit(
            f"Launch timed out after {args.timeout}s (markers_ok={markers_ok}, health_ok={health_ok}, "
            f"last_error={last_error}). Log tail:\n{tail}"
        )

    _save_evidence(evidence_dir, "launch", {**state, "ready": True, "checked_at": _utc_now()})
    print(json.dumps({"ok": True, **state}, indent=2), flush=True)
    if args.stay_alive:
        try:
            proc.wait()
        except KeyboardInterrupt:
            _kill_pid_tree(proc.pid)
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    base_url = state["base_url"]
    pid = int(state["pid"])
    db_path = Path(state["db_path"])
    checks: dict[str, dict] = {}
    ok = True

    alive = _pid_alive(pid)
    checks["process_alive"] = {"ok": alive, "pid": pid}
    ok = ok and alive

    db_exists = db_path.exists()
    checks["isolated_db_exists"] = {"ok": db_exists, "db_path": str(db_path)}
    ok = ok and db_exists

    with httpx.Client(timeout=5.0, follow_redirects=False) as client:
        try:
            r_root = client.get(f"{base_url}/")
            root_ok = r_root.status_code in (302, 307) and r_root.headers.get("location") == "/app/"
            checks["root_redirect"] = {
                "ok": root_ok,
                "status_code": r_root.status_code,
                "location": r_root.headers.get("location"),
            }
            ok = ok and root_ok
        except Exception as exc:
            checks["root_redirect"] = {"ok": False, "error": str(exc)}
            ok = False

        try:
            r_health = client.get(f"{base_url}/health")
            body = r_health.json()
            health_ok = r_health.status_code == 200 and body.get("status") == "ok"
            checks["health"] = {
                "ok": health_ok,
                "status_code": r_health.status_code,
                "body": body,
            }
            ok = ok and health_ok
        except Exception as exc:
            checks["health"] = {"ok": False, "error": str(exc)}
            ok = False

        try:
            r_app = client.get(f"{base_url}/app/")
            app_ok = r_app.status_code == 200 and "Nairacle" in r_app.text
            checks["mini_app_html"] = {
                "ok": app_ok,
                "status_code": r_app.status_code,
                "content_length": len(r_app.text),
            }
            ok = ok and app_ok
        except Exception as exc:
            checks["mini_app_html"] = {"ok": False, "error": str(exc)}
            ok = False

    payload = {
        "ok": ok,
        "run_id": args.run_id,
        "base_url": base_url,
        "mode": state["mode"],
        "app_env": state["app_env"],
        "git_rev": state["git_rev"],
        "checked_at": _utc_now(),
        "checks": checks,
    }
    _save_evidence(Path(state["evidence_dir"]), "doctor", payload)
    print(json.dumps(payload, indent=2))
    return 0 if ok else 1


def cmd_request(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    base_url = state["base_url"]
    url = f"{base_url}{args.path}"

    headers: dict[str, str] = {}
    if args.user_id is not None:
        headers["X-Anonymous-User-Id"] = str(args.user_id)
    if args.telegram_init_data:
        headers["X-Telegram-Init-Data"] = args.telegram_init_data
    if args.secret is not None:
        headers["X-Telegram-Bot-Api-Secret-Token"] = args.secret
    for raw in args.header or []:
        if "=" not in raw:
            raise SystemExit(f"Invalid --header format (expected Key=Value): {raw}")
        k, v = raw.split("=", 1)
        headers[k.strip()] = v.strip()

    json_body = json.loads(args.json) if args.json else None

    with httpx.Client(timeout=float(args.timeout), follow_redirects=args.follow_redirects) as client:
        resp = client.request(
            args.method.upper(),
            url,
            headers=headers,
            json=json_body,
        )

    try:
        parsed_body = resp.json()
    except Exception:
        parsed_body = resp.text[:4000]

    payload = {
        "timestamp": _utc_now(),
        "run_id": args.run_id,
        "request": {
            "method": args.method.upper(),
            "path": args.path,
            "headers": _redact_headers(headers),
            "json": json_body,
        },
        "response": {
            "status_code": resp.status_code,
            "headers": dict(resp.headers),
            "body": parsed_body,
        },
        "server_log_tail": _read_log_tail(Path(state["server_log"]), 15),
    }

    if args.save:
        out = _save_evidence(Path(state["evidence_dir"]), args.save, payload)
        payload["saved_to"] = str(out)

    print(json.dumps(payload, indent=2))
    return 0


def cmd_ui_capture(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    evidence_dir = Path(state["evidence_dir"])
    evidence_dir.mkdir(parents=True, exist_ok=True)

    width_s, height_s = args.viewport.lower().split("x", 1)
    width, height = int(width_s), int(height_s)
    url = f"{state['base_url']}{args.path}"
    screenshot_path = evidence_dir / f"{args.save}.png"

    from playwright.sync_api import sync_playwright

    console_messages: list[dict] = []
    page_errors: list[str] = []
    failed_requests: list[dict] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()

        page.on(
            "console",
            lambda msg: console_messages.append({"type": msg.type, "text": msg.text}),
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "requestfailed",
            lambda req: failed_requests.append(
                {
                    "url": req.url,
                    "method": req.method,
                    "failure": req.failure,
                }
            ),
        )

        page.goto(url, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(500)

        if args.click_selector:
            page.locator(args.click_selector).first.click(timeout=5000)
            page.wait_for_timeout(400)

        page.screenshot(path=str(screenshot_path), full_page=args.full_page)

        summary = page.evaluate(
            """() => {
                const welcome = document.querySelector('#welcome');
                const chatArea = document.querySelector('#chat-area');
                const sidebar = document.querySelector('#sidebar');
                const sessions = Array.from(document.querySelectorAll('#session-list .session-item')).map(e => e.textContent.trim());
                const cards = Array.from(document.querySelectorAll('.suggestion-card')).map(e => e.textContent.trim());
                const input = document.querySelector('#msg-input');
                const btnSend = document.querySelector('#btn-send');
                return {
                    title: document.title,
                    url: window.location.href,
                    welcomeVisible: welcome ? getComputedStyle(welcome).display !== 'none' : false,
                    chatAreaVisible: chatArea ? getComputedStyle(chatArea).display !== 'none' : false,
                    sidebarClasses: sidebar ? sidebar.className : null,
                    sessionCount: sessions.length,
                    sessions,
                    suggestionCards: cards,
                    inputValue: input ? input.value : null,
                    sendDisabled: btnSend ? btnSend.disabled : null,
                    horizontalOverflowPx: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                };
            }"""
        )

        browser.close()

    payload = {
        "timestamp": _utc_now(),
        "run_id": args.run_id,
        "url": url,
        "viewport": {"width": width, "height": height},
        "click_selector": args.click_selector,
        "screenshot": str(screenshot_path),
        "dom_summary": summary,
        "console_messages": console_messages,
        "page_errors": page_errors,
        "failed_requests": failed_requests,
    }
    out = _save_evidence(evidence_dir, args.save, payload)
    payload["saved_to"] = str(out)
    print(json.dumps(payload, indent=2))
    return 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    pid = int(state["pid"])
    scratch_dir = Path(state["scratch_dir"])
    evidence_dir = Path(state["evidence_dir"])

    _kill_pid_tree(pid)
    time.sleep(0.3)
    still_alive = _pid_alive(pid)

    if scratch_dir.exists():
        shutil.rmtree(scratch_dir, ignore_errors=True)

    preserved_files = sorted(p.name for p in evidence_dir.glob("*")) if evidence_dir.exists() else []
    payload = {
        "ok": not still_alive,
        "run_id": args.run_id,
        "killed_pid": pid,
        "pid_still_alive": still_alive,
        "scratch_removed": not scratch_dir.exists(),
        "evidence_dir": str(evidence_dir),
        "preserved_files": preserved_files,
        "preserved_count": len(preserved_files),
    }
    print(json.dumps(payload, indent=2))
    return 0 if not still_alive else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Verification harness for Nairacle")
    sub = parser.add_subparsers(dest="command", required=True)

    p_launch = sub.add_parser("launch", help="Launch an isolated Nairacle uvicorn instance")
    p_launch.add_argument("--run-id", default="")
    p_launch.add_argument("--port", type=int, default=0)
    p_launch.add_argument("--mode", choices=("isolated", "full"), default="isolated")
    p_launch.add_argument("--env", choices=("dev", "prod"), default="dev")
    p_launch.add_argument("--timeout", type=int, default=180)
    p_launch.add_argument("--stay-alive", action="store_true", help="Keep launcher alive until server stops (for daemon task runners)")
    p_launch.set_defaults(func=cmd_launch)

    p_doc = sub.add_parser("doctor", help="Verify running instance health and isolation")
    p_doc.add_argument("--run-id", required=True)
    p_doc.set_defaults(func=cmd_doctor)

    p_req = sub.add_parser("request", help="Send an HTTP request and record proof")
    p_req.add_argument("--run-id", required=True)
    p_req.add_argument("--method", default="GET")
    p_req.add_argument("--path", required=True)
    p_req.add_argument("--user-id", type=int, default=None)
    p_req.add_argument("--telegram-init-data", default="")
    p_req.add_argument("--secret", default=None)
    p_req.add_argument("--header", action="append", default=[])
    p_req.add_argument("--json", default="")
    p_req.add_argument("--follow-redirects", action="store_true")
    p_req.add_argument("--timeout", type=float, default=15.0)
    p_req.add_argument("--save", default="")
    p_req.set_defaults(func=cmd_request)

    p_ui = sub.add_parser("ui-capture", help="Render Mini App UI in Playwright and save screenshot + DOM proof")
    p_ui.add_argument("--run-id", required=True)
    p_ui.add_argument("--path", default="/app/")
    p_ui.add_argument("--viewport", default="1280x800")
    p_ui.add_argument("--click-selector", default="")
    p_ui.add_argument("--full-page", action="store_true")
    p_ui.add_argument("--save", required=True)
    p_ui.set_defaults(func=cmd_ui_capture)

    p_clean = sub.add_parser("cleanup", help="Stop tracked server and delete scratch state (keep proof)")
    p_clean.add_argument("--run-id", required=True)
    p_clean.set_defaults(func=cmd_cleanup)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
