"""Launch Third Umpire locally (FastAPI + offline web UI)."""

from __future__ import annotations

import threading
import webbrowser

import uvicorn

HOST = "127.0.0.1"
PORT = 8000


def _open_browser() -> None:
    webbrowser.open(f"http://{HOST}:{PORT}")


if __name__ == "__main__":
    print(f"Third Umpire running at http://{HOST}:{PORT} (offline, zero LLM calls)")
    threading.Timer(0.9, _open_browser).start()
    uvicorn.run("server:app", host=HOST, port=PORT, reload=False, log_level="info")
