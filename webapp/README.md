# PDF Diff Viewer — Web App

Browser-based word-level PDF comparison, built on the diff engine of the
desktop app in the parent directory (GPL — this web app is a derivative work
and is distributed under the same license, see `../LICENSE`).

- Drop your **original** and **modified** PDFs into the two boxes.
- Differences are highlighted in the side-by-side view:
  **red** = deleted, **green** = added, **blue** = moved.
- The left dashboard lists every change; clicking a change (or a highlight in
  either PDF) scrolls to and flashes the corresponding spot in the other PDF.
- Pages are rendered lazily and evicted as you scroll, so 400–500 page
  documents stay fast and memory-flat in the browser.
- Text search (Ctrl+F) finds phrases in both PDFs and jumps between matches.
- The change list can be exported as an Excel file (toolbar → Excel).
- Light/dark theme toggle (bottom-right), remembered across sessions.
- Comparison uses `git diff --no-index --diff-algorithm=histogram
  --color-moved` under the hood (bundled in the Docker image), with a
  difflib fallback.

## Run

```bash
cd webapp
docker compose up --build
```

Open http://localhost:8000

## Configuration (environment variables)

| Variable        | Default | Meaning                                   |
|-----------------|---------|-------------------------------------------|
| `MAX_UPLOAD_MB` | 200     | Per-file upload limit                     |
| `JOB_TTL_S`     | 7200    | Idle seconds before a job's data is wiped |
| `MAX_WORKERS`   | 2       | Concurrent comparisons                    |
| `FORCE_DIFFLIB` | (unset) | Set to `1` to disable the git engine      |

Job data lives in a tmpfs (`/data`) and disappears when the container stops.
For low-RAM hosts switch the compose file to the named-volume variant
(commented inline).

## Standalone executable (no Docker)

You can build a single-file executable that people run by double-clicking —
Python, the web server, PyMuPDF, the frontend, and even git are bundled.
It starts a local server and opens the browser automatically.

Executables are per-OS: build on macOS for macOS, on Windows for Windows.

```bash
cd webapp
pip install -r requirements.txt pyinstaller

# macOS / Linux (bundles the system git binary):
python build_exe.py --bundle-system-git

# Windows — MinGit (portable git) is downloaded automatically on first build:
python build_exe.py
```

Result: `dist/pdf-diff-viewer` (`dist\pdf-diff-viewer.exe` on Windows),
~50 MB. Job data is stored in `~/.pdf-diff-viewer/data` and cleaned up
after the usual TTL.

**Faster startup (recommended on Windows):** add `--onedir` to build a
folder instead of a single file — the app files sit next to the exe, so
nothing is unpacked at launch and startup is near-instant:

```bash
python build_exe.py --onedir
```

Ship the whole `dist/pdf-diff-viewer/` folder (zip it); users run the
`pdf-diff-viewer.exe` inside it.

Notes:
- Without a bundled/vendored git, the executable uses git from PATH, or
  falls back to difflib (moves shown as delete + add).
- macOS Gatekeeper blocks unsigned downloads: right-click → Open the first
  time, or `xattr -d com.apple.quarantine pdf-diff-viewer`.

## Development without Docker

```bash
cd webapp
pip install -r requirements.txt
uvicorn app.main:app --reload
```

`git` must be on PATH for move detection; otherwise the app falls back to
difflib automatically.

### Engine smoke test

```bash
python -m app.diff_engine original.pdf modified.pdf
```

## Notes

- Comparison of two ~500-page text PDFs typically takes on the order of a
  minute; the UI shows progress phases while it runs.
- Scanned/image-only PDFs contain no extractable text; the UI warns when a
  document appears to have none.
- Annotated copies of both PDFs (highlights baked in) can be downloaded from
  the toolbar.
