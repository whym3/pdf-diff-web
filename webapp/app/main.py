import asyncio
import contextlib
import json
import os
import shutil

import fitz
from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config, export, jobs, render, search
from .diff_engine import git_self_test

STATIC_DIR = os.path.join(os.path.dirname(__file__), "..", "static")
UPLOAD_CHUNK = 1024 * 1024


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(config.JOBS_DIR, exist_ok=True)
    git_ok = git_self_test()
    jobs.set_git_usable(git_ok)
    app.state.git_ok = git_ok
    print(f"[pdfdiff] git diff engine: {'available' if git_ok else 'UNAVAILABLE - difflib fallback'}"
          f"{' (FORCE_DIFFLIB set)' if config.FORCE_DIFFLIB else ''}")
    sweeper = asyncio.create_task(_sweeper())
    yield
    sweeper.cancel()


async def _sweeper():
    while True:
        await asyncio.sleep(config.SWEEP_INTERVAL_S)
        try:
            await asyncio.to_thread(jobs.sweep_expired)
        except Exception as e:
            print(f"[pdfdiff] sweeper error: {e}")


app = FastAPI(title="PDF Diff Viewer", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=2048)


def _get_job_dir(job_id: str) -> str:
    try:
        jdir = jobs.job_dir(job_id)
    except KeyError:
        raise HTTPException(404, "job not found")
    jobs.touch(jdir)
    return jdir


async def _save_upload(upload: UploadFile, dest: str):
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    written = 0
    with open(dest, "wb") as out:
        while chunk := await upload.read(UPLOAD_CHUNK):
            written += len(chunk)
            if written > limit:
                raise HTTPException(
                    413, f"That file is larger than the {config.MAX_UPLOAD_MB} MB limit. "
                         "Please upload a smaller PDF.")
            out.write(chunk)
    if written == 0:
        raise HTTPException(422, "The uploaded file is empty. Please choose a valid PDF.")


def _validate_pdf(path: str, label: str):
    try:
        doc = fitz.open(path)
    except Exception:
        raise HTTPException(422, f"The {label} file could not be opened as a PDF — "
                                 "it may be damaged. Please try re-saving or re-exporting it.")
    try:
        if not doc.is_pdf:
            raise HTTPException(422, f"The {label} file is not a PDF document. "
                                     "Please choose a PDF.")
        if doc.needs_pass:
            raise HTTPException(422, f"The {label} file is password-protected. "
                                     "Please remove the password and upload it again.")
        if doc.page_count == 0:
            raise HTTPException(422, f"The {label} file contains no pages.")
    finally:
        doc.close()


@app.post("/api/jobs", status_code=201)
async def create_job(original: UploadFile, modified: UploadFile,
                     case_insensitive: bool = Form(False),
                     ignore_quotes: bool = Form(False),
                     ignore_ligatures: bool = Form(False),
                     ignore_numbers: bool = Form(False),
                     join_hyphenated: bool = Form(True),
                     ignore_furniture: bool = Form(True)):
    job_id = jobs.create_job()
    jdir = os.path.join(config.JOBS_DIR, job_id)
    try:
        await _save_upload(original, os.path.join(jdir, "upload_a.pdf"))
        await _save_upload(modified, os.path.join(jdir, "upload_b.pdf"))
        _validate_pdf(os.path.join(jdir, "upload_a.pdf"), "original")
        _validate_pdf(os.path.join(jdir, "upload_b.pdf"), "modified")
    except Exception:
        shutil.rmtree(jdir, ignore_errors=True)
        raise
    jobs.set_names(job_id, original.filename, modified.filename)
    jobs.submit(job_id, {
        "case_insensitive": case_insensitive,
        "ignore_quotes": ignore_quotes,
        "ignore_ligatures": ignore_ligatures,
        "ignore_numbers": ignore_numbers,
        "join_hyphenated": join_hyphenated,
        "ignore_furniture": ignore_furniture,
    })
    return {"job_id": job_id}


@app.post("/api/jobs/{job_id}/recompare", status_code=202)
async def recompare_job(job_id: str,
                        case_insensitive: bool = Form(False),
                        ignore_quotes: bool = Form(False),
                        ignore_ligatures: bool = Form(False),
                        ignore_numbers: bool = Form(False),
                        join_hyphenated: bool = Form(True),
                        ignore_furniture: bool = Form(True)):
    _get_job_dir(job_id)
    try:
        jobs.resubmit(job_id, {
            "case_insensitive": case_insensitive,
            "ignore_quotes": ignore_quotes,
            "ignore_ligatures": ignore_ligatures,
            "ignore_numbers": ignore_numbers,
            "join_hyphenated": join_hyphenated,
            "ignore_furniture": ignore_furniture,
        })
    except RuntimeError:
        raise HTTPException(409, "A comparison is already running for these documents.")
    except KeyError:
        raise HTTPException(409, "The uploaded files for this comparison have expired. "
                                 "Please upload them again.")
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
async def job_status(job_id: str):
    jdir = _get_job_dir(job_id)
    return jobs.read_status(jdir)


def _result_json(jdir: str, name: str):
    path = os.path.join(jdir, "result", name)
    if not os.path.exists(path):
        raise HTTPException(409, "comparison not finished")
    with open(path, encoding="utf-8") as f:
        return JSONResponse(json.load(f))


@app.get("/api/jobs/{job_id}/manifest")
async def job_manifest(job_id: str):
    return _result_json(_get_job_dir(job_id), "manifest.json")


@app.get("/api/jobs/{job_id}/changes")
async def job_changes(job_id: str):
    return _result_json(_get_job_dir(job_id), "changes.json")


@app.get("/api/jobs/{job_id}/anchors/{side}")
async def job_anchors(job_id: str, side: str):
    if side not in ("a", "b"):
        raise HTTPException(404, "side must be a or b")
    return _result_json(_get_job_dir(job_id), f"anchors_{side}.json")


@app.get("/api/jobs/{job_id}/page/{side}/{page_num}")
async def job_page(job_id: str, side: str, page_num: int, zoom: float = 1.0):
    if side not in ("a", "b"):
        raise HTTPException(404, "side must be a or b")
    if not (0.1 <= zoom <= 10):
        raise HTTPException(422, "zoom out of range")
    jdir = _get_job_dir(job_id)
    if not os.path.exists(os.path.join(jdir, f"norm_{side}.pdf")):
        raise HTTPException(409, "document not ready")
    try:
        png_path = await asyncio.to_thread(render.render_page, jdir, side, page_num, zoom)
    except ValueError:
        raise HTTPException(404, "page out of range")
    return FileResponse(png_path, media_type="image/png",
                        headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/jobs/{job_id}/search")
async def job_search(job_id: str, q: str):
    jdir = _get_job_dir(job_id)
    if len(q.strip()) < 2:
        raise HTTPException(422, "query too short")
    if not os.path.exists(os.path.join(jdir, "result", "words_a.json")):
        raise HTTPException(409, "comparison not finished")
    hits_a = await asyncio.to_thread(search.search_side, jdir, "a", q)
    hits_b = await asyncio.to_thread(search.search_side, jdir, "b", q)
    return {"a": hits_a, "b": hits_b}


@app.get("/api/jobs/{job_id}/export.xlsx")
async def job_export(job_id: str):
    jdir = _get_job_dir(job_id)
    changes_path = os.path.join(jdir, "result", "changes.json")
    if not os.path.exists(changes_path):
        raise HTTPException(409, "comparison not finished")
    out_path = os.path.join(jdir, "result", "changes.xlsx")
    if not os.path.exists(out_path):
        with open(changes_path, encoding="utf-8") as f:
            changes_payload = json.load(f)
        status = jobs.read_status(jdir)
        await asyncio.to_thread(export.build_xlsx, changes_payload, status, out_path)
    return FileResponse(
        out_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="pdf-diff-changes.xlsx")


@app.get("/api/jobs/{job_id}/report.html")
async def job_report(job_id: str):
    jdir = _get_job_dir(job_id)
    changes_path = os.path.join(jdir, "result", "changes.json")
    if not os.path.exists(changes_path):
        raise HTTPException(409, "comparison not finished")
    with open(changes_path, encoding="utf-8") as f:
        changes_payload = json.load(f)
    status = jobs.read_status(jdir)
    return HTMLResponse(export.build_html(changes_payload, status))


@app.get("/api/jobs/{job_id}/download/{side}")
async def job_download(job_id: str, side: str):
    if side not in ("a", "b"):
        raise HTTPException(404, "side must be a or b")
    jdir = _get_job_dir(job_id)
    path = os.path.join(jdir, "result", f"annotated_{side}.pdf")
    if not os.path.exists(path):
        raise HTTPException(409, "comparison not finished")
    name = "original_annotated.pdf" if side == "a" else "modified_annotated.pdf"
    return FileResponse(path, media_type="application/pdf", filename=name)


@app.delete("/api/jobs/{job_id}", status_code=204)
async def remove_job(job_id: str):
    try:
        jdir = jobs.job_dir(job_id)
        search.invalidate(jdir)
        jobs.delete_job(job_id)
    except KeyError:
        pass


# sendBeacon can only POST — same cleanup for tab-close best effort
@app.post("/api/jobs/{job_id}/delete", status_code=204)
async def remove_job_beacon(job_id: str):
    try:
        jobs.delete_job(job_id)
    except KeyError:
        pass


@app.get("/api/health")
async def health():
    return {"ok": True, "git": bool(getattr(app.state, "git_ok", False))}


@app.get("/")
async def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
