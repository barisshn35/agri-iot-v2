#!/usr/bin/env python3
from __future__ import annotations

import argparse
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MONITOR = Path(__file__).resolve().parent.parent
BROWSERS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "/usr/bin/chromium",
    "/usr/bin/google-chrome",
)


def login(port: int, user: str, password: str) -> str:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request("POST", "/login", json.dumps({"username": user, "password": password}),
                       {"Content-Type": "application/json"})
    response = connection.getresponse()
    response.read()
    if response.status != 200:
        raise SystemExit(f"login failed with {response.status}")
    cookie = response.getheader("Set-Cookie") or ""
    return cookie.split(";", 1)[0]


def start_proxy(target_port: int, cookie: str) -> ThreadingHTTPServer:
    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            connection = http.client.HTTPConnection("127.0.0.1", target_port, timeout=30)
            connection.request("GET", self.path, headers={"Cookie": cookie})
            response = connection.getresponse()
            body = response.read()
            self.send_response(response.status)
            for name, value in response.getheaders():
                if name.lower() not in ("transfer-encoding", "connection", "content-length"):
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def browser_path(explicit: str | None) -> str:
    for candidate in ([explicit] if explicit else []) + list(BROWSERS):
        if candidate and Path(candidate).exists():
            return candidate
    found = shutil.which("chromium") or shutil.which("google-chrome") or shutil.which("msedge")
    if not found:
        raise SystemExit("no Chromium-based browser found; pass --browser")
    return found


def capture(browser: str, url: str, out: Path, theme: str, lang: str, width: int, height: int) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        command = [browser, "--headless=new", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--hide-scrollbars", "--no-first-run",
                   f"--user-data-dir={profile}", f"--lang={lang}", f"--window-size={width},{height}",
                   "--virtual-time-budget=8000", f"--screenshot={out}", url]
        scheme = "0" if theme == "dark" else "1"
        command.insert(1, f"--blink-settings=preferredColorScheme={scheme}")
        if theme == "dark":
            command.insert(1, "--force-dark-mode")
        subprocess.run(command, check=True, capture_output=True, timeout=120)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Screenshots of a running demo panel, light and dark")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--login", default=str(MONITOR / ".demo" / "login.txt"))
    parser.add_argument("--out", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--pages", default="overview")
    parser.add_argument("--lang", default="en-GB")
    parser.add_argument("--width", type=int, default=1600)
    parser.add_argument("--height", type=int, default=1100)
    parser.add_argument("--browser")
    parser.add_argument("--query", default="screenshot=1")
    parser.add_argument("--tag", default="")
    args = parser.parse_args(argv)
    user, password = Path(args.login).read_text(encoding="utf-8").split()[:2]
    proxy = start_proxy(args.port, login(args.port, user, password))
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    browser = browser_path(args.browser)
    for page in args.pages.split(","):
        for theme in ("light", "dark"):
            tag = f"-{args.tag}" if args.tag else ""
            target = out / f"{args.name}-{page}{tag}-{theme}.png"
            query = f"?{args.query}" if args.query else ""
            capture(browser, f"http://127.0.0.1:{proxy.server_port}/#/{page}{query}", target, theme, args.lang,
                    args.width, args.height)
            print(target)
    proxy.shutdown()
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    sys.exit(main())
