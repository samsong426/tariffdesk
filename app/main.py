"""
TariffDesk desktop app entry point.

Starts a local FastAPI server on a random available port, then opens a
native OS window via PyWebView pointing at localhost.  Nothing is hosted
externally — all computation happens on the user's machine.

Usage:
    python -m app.main
    # or after packaging:
    open TariffDesk.app   (Mac)
    TariffDesk.exe        (Windows)
"""

import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn
import webview

# When packaged with PyInstaller the bundle root is sys._MEIPASS;
# during development it's the repo root.
if getattr(sys, "frozen", False):
    _REPO_ROOT = Path(sys._MEIPASS)  # type: ignore[attr-defined]
else:
    _REPO_ROOT = Path(__file__).parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from app.api import app as fastapi_app  # noqa: E402 — must come after sys.path patch


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_server(port: int, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def main() -> None:
    port = _free_port()

    server_thread = threading.Thread(
        target=uvicorn.run,
        kwargs={"app": fastapi_app, "host": "127.0.0.1", "port": port, "log_level": "error"},
        daemon=True,
    )
    server_thread.start()

    if not _wait_for_server(port):
        sys.exit("TariffDesk: server failed to start")

    window = webview.create_window(
        title="TariffDesk",
        url=f"http://127.0.0.1:{port}",
        width=1280,
        height=820,
        min_size=(960, 640),
        text_select=True,
    )
    webview.start(debug=False)


if __name__ == "__main__":
    main()
