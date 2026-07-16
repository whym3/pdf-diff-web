# MedCompare — Medical PDF Review

Browser-based word-level PDF comparison, built on the diff engine of the
desktop app in the parent directory (GPL — this web app is a derivative work
and is distributed under the same license, see `../LICENSE`).

- Drop your **original** and **modified** PDFs into the two boxes.
- Differences are highlighted in the side-by-side view: **red** = deleted,
  **green** = added, **orange** = edited, **blue** = moved, and **purple** =
  formatting-only. Each type can be hidden independently in both PDFs and
  the review queue.
- The left dashboard lists every change with an old→new preview; the exact
  characters that changed inside a word are marked in the list and on the
  page images. Clicking a change (or a highlight in either PDF) scrolls to
  and flashes the corresponding spot in the other PDF.
- Comparison options include text normalization, local semantic association,
  formatting comparison, separately detected headers, footers, page numbers,
  optional TOC exclusion, manual page ranges, and drag-selected regions.
  Re-comparing archives the prior analysis and review revision.
- Invisible differences (non-breaking spaces, soft hyphens, dash variants)
  are never reported.
- A paragraph that was moved *and* slightly reworded shows as one
  "moved & edited" entry; clean two-column layouts compare in natural
  reading order.
- Reviewers can ignore/restore results, reclassify them, choose a highlight
  color, add notes, and draw one- or two-sided manual changes. Undo/redo and
  the append-only UTC audit history keep automatic analysis separate from
  reviewer corrections.
- Saving a review protects it from TTL cleanup and adds it to Saved Reviews.
- Exports contain both the immutable automatic analysis and the effective
  reviewed result: Excel, printable HTML, annotated PDFs, or a complete ZIP.
- Pages are rendered lazily and evicted as you scroll, so 400–500 page
  documents stay fast and memory-flat in the browser.
- Text search (Ctrl+F) finds phrases in both PDFs and jumps between matches.
- Light/dark theme, responsive document tabs, keyboard navigation, offline
  errors, review conflicts, and saved-session management are built in.
- Comparison uses the layout-aware `structured-v3` engine. It aligns PDF
  blocks with their surrounding context before doing word-level diffs and
  uses a bundled local MiniLM ONNX model only to pair moved-and-edited
  passages. No document text leaves the app. The former Git engine is kept
  only as an explicit rollback option.

## Run

```bash
cd webapp
docker compose up --build
```

Open <http://localhost:8000>.

## Configuration (environment variables)

| Variable        | Default | Meaning                                   |
|-----------------|---------|-------------------------------------------|
| `MAX_UPLOAD_MB` | 200     | Per-file upload limit                     |
| `JOB_TTL_S`     | 7200    | Idle seconds before a job's data is wiped |
| `MAX_WORKERS`   | 2       | Concurrent comparisons                    |
| `FORCE_DIFFLIB` | (unset) | Legacy mode only: disable the Git matcher |
| `DIFF_ENGINE`   | structured | Use `legacy` only for rollback/testing |

Job and saved-review data lives under `DATA_DIR`. The default Compose setup
uses tmpfs, so saved reviews survive page close and TTL cleanup but not a
container restart. Use the named-volume variant commented in
`docker-compose.yml` for restart persistence.

## Development without Docker

```bash
cd webapp
pip install -r requirements.txt
uvicorn app.main:app --reload
```

The structured engine does not require Git. With `DIFF_ENGINE=legacy`, Git
must be on `PATH` or that legacy mode falls back to difflib.

Run the regression suites from the project root after installing the
development dependencies:

```bash
python webapp/tests/test_diff_accuracy.py /tmp/pdfdiff-fixtures
python webapp/tests/test_review.py
# Start uvicorn, then:
python webapp/tests/browser_test.py http://127.0.0.1:8000 \
  original.pdf revised.pdf /tmp/pdfdiff-screenshots
```

## Review API

Existing job, page, search, and download routes remain compatible. Review
state uses optimistic `review_revision` checks:

- `GET /api/jobs/{id}/review`
- `POST /api/jobs/{id}/review/actions`
- `POST /api/jobs/{id}/review/undo`
- `POST /api/jobs/{id}/review/redo`
- `POST /api/jobs/{id}/review/save`
- `GET /api/sessions`
- `DELETE /api/sessions/{id}`

`GET /api/jobs/{id}/review-package.zip` produces the combined audit package.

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
  document appears to have none. OCR, image comparison, and vector-art
  comparison are intentionally deferred.
- Annotated copies of both PDFs (highlights baked in) can be downloaded from
  the toolbar.
- Underline/strike detection is limited to reliably identifiable vector
  strokes. Formatting analysis intentionally prefers no result over a noisy
  result when PDF generators encode typography ambiguously.
