# PDF Diff Viewer — Web App

Browser-based word-level PDF comparison, built on the diff engine of the
desktop app in the parent directory (GPL — this web app is a derivative work
and is distributed under the same license, see `../LICENSE`).

- Drop your **original** and **modified** PDFs into the two boxes.
- Differences are highlighted in the side-by-side view:
  **red** = deleted, **green** = added, **orange** = edited, **blue** = moved.
- The left dashboard lists every change with an old→new preview; the exact
  characters that changed inside a word are marked in the list and on the
  page images. Clicking a change (or a highlight in either PDF) scrolls to
  and flashes the corresponding spot in the other PDF.
- Comparison options: ignore case / quote style / ligatures / number
  formatting ("1,000" = "1000"), join words split across line ends, and
  skip repeating headers, footers and page numbers. Options can be changed
  from the viewer (⚙ Settings) and re-run without re-uploading.
- Invisible differences (non-breaking spaces, soft hyphens, dash variants)
  are never reported.
- A paragraph that was moved *and* slightly reworded shows as one
  "moved & edited" entry; clean two-column layouts compare in natural
  reading order.
- Printable report (toolbar → Report) for sharing results by mail/print.
- Pages are rendered lazily and evicted as you scroll, so 400–500 page
  documents stay fast and memory-flat in the browser.
- Text search (Ctrl+F) finds phrases in both PDFs and jumps between matches.
- The change list can be exported as an Excel file (toolbar → Excel).
- Light/dark theme toggle (bottom-right), remembered across sessions.
- Comparison uses the layout-aware `structured-v2` engine. It aligns PDF
  blocks with their surrounding context before doing word-level diffs and
  uses a bundled local MiniLM ONNX model only to pair moved-and-edited
  passages. No document text leaves the app. The former Git engine is kept
  only as an explicit rollback option.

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
| `FORCE_DIFFLIB` | (unset) | Legacy mode only: disable the Git matcher |
| `DIFF_ENGINE`   | structured | Use `legacy` only for rollback/testing |

Job data lives in a tmpfs (`/data`) and disappears when the container stops.
For low-RAM hosts switch the compose file to the named-volume variant
(commented inline).

## Development without Docker

```bash
cd webapp
pip install -r requirements.txt
uvicorn app.main:app --reload
```

The structured engine does not require Git. With `DIFF_ENGINE=legacy`, Git
must be on `PATH` or that legacy mode falls back to difflib.

## Building the standalone Windows exe

The app can be shipped as a single `PDFDiffViewer.exe` (no Docker, no Python,
no Git required on the target machine — a portable Git is bundled inside).

One-time setup, from `webapp/`:

1. Create a build venv and install the app plus PyInstaller:

   ```powershell
   python -m venv .buildvenv
   .buildvenv\Scripts\pip install -r requirements.txt pyinstaller
   ```

2. Provide the portable Git to bundle: download [MinGit](https://github.com/git-for-windows/git/releases)
   (or PortableGit) and extract it to `webapp/git`, so that `webapp/git/cmd/git.exe` exists.

Then build:

```powershell
.buildvenv\Scripts\python -m PyInstaller pdfdiffviewer.spec --noconfirm
```

The result is `dist/PDFDiffViewer.exe`. Double-clicking it starts the server
on port 8987 (falling back to a free port) and opens the browser; closing the
console window stops it. The console only shows a short notice for end users;
server logs go to `%LOCALAPPDATA%\PDFDiffViewer\logs\server.log` and job data
is kept under `%LOCALAPPDATA%\PDFDiffViewer\data`.

Environment overrides: `PDFDIFF_PORT` (fixed port), `PDFDIFF_NO_BROWSER=1`
(don't open the browser), `PDFDIFF_DEBUG=1` (show server logs in the console).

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
