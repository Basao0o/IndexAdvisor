"""Native desktop window (pywebview + local FastAPI server) — no browser needed."""
from __future__ import annotations

import os
import socket
import threading
import time
import urllib.request


def _free_port(preferred: int = 18765) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]


def _wait_ready(url: str, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=0.5):
                return
        except Exception:
            time.sleep(0.05)


def launch_desktop(dsn: str) -> int:
    """Start the FastAPI backend on a local port and open it in a native desktop window."""
    os.environ["DATABASE_URL"] = dsn
    import uvicorn
    import webview
    from .api import app

    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    _wait_ready(f"{url}/api/config")

    webview.create_window("SQL Query & Index Advisor", url, width=1220, height=820, min_size=(860, 580))
    webview.start()
    server.should_exit = True
    return 0
