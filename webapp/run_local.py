"""
Standalone launcher for the PDF Diff Viewer.

Starts the web server on a free local port and opens the browser.
This is the entry point for the PyInstaller executable (see build_exe.py),
and also works directly:  python run_local.py
"""

import os
import socket
import threading
import webbrowser

from pathlib import Path


def find_free_port(start=8000, end=8100):
    for port in range(start, end):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free port found")


def main():
    # Job data lives in the user's home dir (survives nothing beyond TTL,
    # same as the Docker deployment).
    os.environ.setdefault("DATA_DIR", str(Path.home() / ".pdf-diff-viewer" / "data"))
    os.makedirs(os.environ["DATA_DIR"], exist_ok=True)

    import uvicorn
    from app.main import app  # imported after DATA_DIR is set

    port = find_free_port()
    url = f"http://127.0.0.1:{port}"
    print()
    print("=" * 52)
    print(f"  PDF Diff Viewer running at  {url}")
    print("  Press Ctrl+C to quit.")
    print("=" * 52)
    print()
    if not os.environ.get("PDFDIFF_NO_BROWSER"):
        threading.Timer(1.2, webbrowser.open, [url]).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
