"""
Entry point for the packaged Windows build (PyInstaller onefile).

The bundle ships the FastAPI app, the static frontend, and a portable Git
under git/. At runtime PyInstaller extracts everything to a temp directory
exposed as sys._MEIPASS; this script points PATH at the bundled git so the
diff engine finds it on machines without Git installed, keeps job data
under %LOCALAPPDATA% instead of the throwaway extraction dir, then starts
uvicorn and opens the default browser.

Environment overrides (mainly for testing):
  PDFDIFF_PORT        fixed port instead of 8987/auto
  PDFDIFF_NO_BROWSER  set to 1 to skip opening the browser
"""

import multiprocessing
import os
import socket
import sys
import threading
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


def main():
    bundle = _bundle_dir()
    git_cmd = os.path.join(bundle, "git", "cmd")
    if os.path.isdir(git_cmd):
        os.environ["PATH"] = git_cmd + os.pathsep + os.environ.get("PATH", "")

    data_root = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
    os.environ.setdefault("DATA_DIR", os.path.join(data_root, "PDFDiffViewer", "data"))

    port = int(os.environ.get("PDFDIFF_PORT", "0")) or _pick_port(DEFAULT_PORT)
    url = f"http://127.0.0.1:{port}"
    print(f"[pdfdiff] serving on {url} (close this window to stop)")
    if os.environ.get("PDFDIFF_NO_BROWSER", "") not in ("1", "true", "yes"):
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()

    # imported here so DATA_DIR/PATH above are set before app.config loads
    import uvicorn
    from app.main import app

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
