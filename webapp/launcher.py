"""
Entry point for the packaged Windows build (PyInstaller onefile).

The bundle ships the FastAPI app, the static frontend, and a portable Git
under git/. At runtime PyInstaller extracts everything to a temp directory
exposed as sys._MEIPASS; this script points PATH at the bundled git so the
diff engine finds it on machines without Git installed, keeps job data
under %LOCALAPPDATA% instead of the throwaway extraction dir, then starts
uvicorn and opens the default browser.

In the packaged app the console window is meant for end users: it only shows
a short "open this URL / close to quit" notice, while the server logs go to
%LOCALAPPDATA%\\PDFDiffViewer\\logs\\server.log.

Environment overrides (mainly for testing):
  PDFDIFF_PORT        fixed port instead of 8987/auto
  PDFDIFF_NO_BROWSER  set to 1 to skip opening the browser
  PDFDIFF_DEBUG       set to 1 to show server logs in the console again
"""

import multiprocessing
import os
import socket
import sys
import threading
import time
import webbrowser

DEFAULT_PORT = 8987


def _bundle_dir():
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def _pick_port(preferred):
    for candidate in (preferred, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", candidate))
                return s.getsockname()[1]
            except OSError:
                continue
    return preferred


def _truthy(name):
    return os.environ.get(name, "") in ("1", "true", "yes")


def main():
    bundle = _bundle_dir()
    git_cmd = os.path.join(bundle, "git", "cmd")
    if os.path.isdir(git_cmd):
        os.environ["PATH"] = git_cmd + os.pathsep + os.environ.get("PATH", "")

    data_root = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
    app_root = os.path.join(data_root, "PDFDiffViewer")
    os.environ.setdefault("DATA_DIR", os.path.join(app_root, "data"))

    port = int(os.environ.get("PDFDIFF_PORT", "0")) or _pick_port(DEFAULT_PORT)
    url = f"http://127.0.0.1:{port}"

    quiet = getattr(sys, "frozen", False) and not _truthy("PDFDIFF_DEBUG")
    if quiet:
        print()
        print("  PDF Diff Viewer is running.")
        print()
        print("      Your browser will open automatically.")
        print(f"      If it doesn't, go to:  {url}")
        print()
        print("      Close this window to quit the app.")
        # everything the server prints from here on goes to the log file,
        # not the console (uvicorn picks up sys.stderr when it starts)
        log_dir = os.path.join(app_root, "logs")
        os.makedirs(log_dir, exist_ok=True)
        sys.stdout = sys.stderr = open(
            os.path.join(log_dir, "server.log"), "a",
            buffering=1, encoding="utf-8", errors="replace")
        print(f"--- started {time.strftime('%Y-%m-%d %H:%M:%S')} on {url} ---")
    else:
        print(f"[pdfdiff] serving on {url} (close this window to stop)")

    if not _truthy("PDFDIFF_NO_BROWSER"):
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()

    # imported here so DATA_DIR/PATH above are set before app.config loads
    import uvicorn
    from app.main import app

    uvicorn.run(app, host="127.0.0.1", port=port,
                log_level="info", access_log=not quiet)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
