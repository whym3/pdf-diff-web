import asyncio
import contextlib
import json
import os
import shutil
import zipfile
from typing import Optional

import fitz
from fastapi import Body, FastAPI, Form, HTTPException, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config, export, jobs, render, review, search
from .diff_engine import git_self_test

STATIC_DIR = os.path.join(os.path.dirname(__file__), "..", "static")
UPLOAD_CHUNK = 1024 * 1024


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(config.JOBS_DIR, exist_ok=True)
    git_ok = git_self_test() if config.DIFF_ENGINE == "legacy" else False
    jobs.set_git_usable(git_ok)
    app.state.git_ok = git_ok
    if config.DIFF_ENGINE == "legacy":
        print(f"[pdfdiff] legacy git engine: "
              f"{'available' if git_ok else 'UNAVAILABLE - difflib fallback'}"
              f"{' (FORCE_DIFFLIB set)' if config.FORCE_DIFFLIB else ''}")
    else:
        print("[pdfdiff] comparison engine: structured-v3")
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
                     ignore_furniture: Optional[bool] = Form(None),
                     ignore_headers: bool = Form(True),
                     ignore_footers: bool = Form(True),
                     ignore_page_numbers: bool = Form(True),
                     ignore_toc: bool = Form(False),
                     compare_formatting: bool = Form(True),
                     semantic_matching: bool = Form(True),
                     exclusions: str = Form("")):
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
    try:
        exclusion_data = json.loads(exclusions) if exclusions else {}
    except json.JSONDecodeError:
        raise HTTPException(422, "Manual exclusions must be valid JSON.")
    options = {
        "case_insensitive": case_insensitive,
        "ignore_quotes": ignore_quotes,
        "ignore_ligatures": ignore_ligatures,
        "ignore_numbers": ignore_numbers,
        "join_hyphenated": join_hyphenated,
        "ignore_headers": ignore_headers,
        "ignore_footers": ignore_footers,
        "ignore_page_numbers": ignore_page_numbers,
        "ignore_toc": ignore_toc,
        "compare_formatting": compare_formatting,
        "semantic_matching": semantic_matching,
        "exclusions": exclusion_data,
    }
    if ignore_furniture is not None:
        options["ignore_furniture"] = ignore_furniture
    jobs.submit(job_id, options)
    return {"job_id": job_id}


@app.post("/api/jobs/{job_id}/recompare", status_code=202)
async def recompare_job(job_id: str,
                        case_insensitive: bool = Form(False),
                        ignore_quotes: bool = Form(False),
                        ignore_ligatures: bool = Form(False),
                        ignore_numbers: bool = Form(False),
                        join_hyphenated: bool = Form(True),
                        ignore_furniture: Optional[bool] = Form(None),
                        ignore_headers: bool = Form(True),
                        ignore_footers: bool = Form(True),
                        ignore_page_numbers: bool = Form(True),
                        ignore_toc: bool = Form(False),
                        compare_formatting: bool = Form(True),
                        semantic_matching: bool = Form(True),
                        exclusions: str = Form("")):
    _get_job_dir(job_id)
    try:
        try:
            exclusion_data = json.loads(exclusions) if exclusions else {}
        except json.JSONDecodeError:
            raise HTTPException(422, "Manual exclusions must be valid JSON.")
        options = {
            "case_insensitive": case_insensitive,
            "ignore_quotes": ignore_quotes,
            "ignore_ligatures": ignore_ligatures,
            "ignore_numbers": ignore_numbers,
            "join_hyphenated": join_hyphenated,
            "ignore_headers": ignore_headers,
            "ignore_footers": ignore_footers,
            "ignore_page_numbers": ignore_page_numbers,
            "ignore_toc": ignore_toc,
            "compare_formatting": compare_formatting,
            "semantic_matching": semantic_matching,
            "exclusions": exclusion_data,
        }
        if ignore_furniture is not None:
            options["ignore_furniture"] = ignore_furniture
        jobs.resubmit(job_id, options)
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


@app.get("/api/jobs/{job_id}/review")
async def job_review(job_id: str):
    return review.payload(_get_job_dir(job_id))


@app.post("/api/jobs/{job_id}/review/actions")
async def review_action(job_id: str, command: dict = Body(...)):
    jdir = _get_job_dir(job_id)
    try:
        return review.apply_action(jdir, command, command.get("expected_revision"))
    except review.ReviewConflict as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.post("/api/jobs/{job_id}/review/undo")
async def review_undo(job_id: str, command: dict = Body(default={})):
    try:
        return review.undo(_get_job_dir(job_id), command.get("expected_revision"))
    except review.ReviewConflict as exc:
        raise HTTPException(409, str(exc))


@app.post("/api/jobs/{job_id}/review/redo")
async def review_redo(job_id: str, command: dict = Body(default={})):
    try:
        return review.redo(_get_job_dir(job_id), command.get("expected_revision"))
    except review.ReviewConflict as exc:
        raise HTTPException(409, str(exc))


@app.post("/api/jobs/{job_id}/review/save")
async def review_save(job_id: str, command: dict = Body(default={})):
    jdir = _get_job_dir(job_id)
    try:
        payload = review.mark_saved(jdir, command.get("title"), command.get("expected_revision"))
    except review.ReviewConflict as exc:
        raise HTTPException(409, str(exc))
    jobs._write_status(jdir, saved=True, session_title=payload["title"])
    return payload


@app.get("/api/sessions")
async def saved_sessions():
    sessions = []
    if not os.path.isdir(config.JOBS_DIR):
        return {"sessions": sessions}
    for entry in os.scandir(config.JOBS_DIR):
        if not entry.is_dir():
            continue
        state = review.load(entry.path)
        if not state.get("saved"):
            continue
        status = jobs.read_status(entry.path)
        sessions.append({
            "job_id": entry.name,
            "title": state.get("title") or "Saved PDF review",
            "orig_name": status.get("orig_name", "original.pdf"),
            "mod_name": status.get("mod_name", "modified.pdf"),
            "review_revision": state.get("review_revision", 0),
            "updated_at": (state.get("audit") or [{}])[-1].get("timestamp_utc"),
        })
    sessions.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return {"sessions": sessions}


@app.delete("/api/sessions/{job_id}", status_code=204)
async def delete_saved_session(job_id: str):
    try:
        jobs.delete_job(job_id, force=True)
    except KeyError:
        pass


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
        reviewed = review.payload(jdir)
        await asyncio.to_thread(export.build_xlsx, changes_payload, status, out_path, reviewed)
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
    return HTMLResponse(export.build_html(changes_payload, status, review.payload(jdir)))


@app.get("/api/jobs/{job_id}/download/{side}")
async def job_download(job_id: str, side: str, mode: str = "automatic"):
    if side not in ("a", "b"):
        raise HTTPException(404, "side must be a or b")
    jdir = _get_job_dir(job_id)
    if mode not in ("automatic", "reviewed"):
        raise HTTPException(422, "mode must be automatic or reviewed")
    name_part = "annotated" if mode == "automatic" else "reviewed"
    path = os.path.join(jdir, "result", f"{name_part}_{side}.pdf")
    if mode == "reviewed" and not os.path.exists(path):
        await asyncio.to_thread(review.build_reviewed_pdf, jdir, side, path)
    if not os.path.exists(path):
        raise HTTPException(409, "comparison not finished")
    name = f"{'original' if side == 'a' else 'modified'}_{mode}.pdf"
    return FileResponse(path, media_type="application/pdf", filename=name)


@app.get("/api/jobs/{job_id}/review-package.zip")
async def review_package(job_id: str):
    jdir = _get_job_dir(job_id)
    result_dir = os.path.join(jdir, "result")
    package = os.path.join(result_dir, "review-package.zip")
    if not os.path.exists(package):
        changes_path = os.path.join(result_dir, "changes.json")
        with open(changes_path, encoding="utf-8") as handle:
            automatic = json.load(handle)
        reviewed = review.payload(jdir)
        status = jobs.read_status(jdir)
        xlsx = os.path.join(result_dir, "changes.xlsx")
        await asyncio.to_thread(export.build_xlsx, automatic, status, xlsx, reviewed)
        for side in ("a", "b"):
            reviewed_pdf = os.path.join(result_dir, f"reviewed_{side}.pdf")
            if not os.path.exists(reviewed_pdf):
                await asyncio.to_thread(review.build_reviewed_pdf, jdir, side, reviewed_pdf)
        report_path = os.path.join(result_dir, "review-report.html")
        with open(report_path, "w", encoding="utf-8") as handle:
            handle.write(export.build_html(automatic, status, reviewed))
        audit_path = os.path.join(result_dir, "audit.json")
        with open(audit_path, "w", encoding="utf-8") as handle:
            json.dump(reviewed.get("audit", []), handle, ensure_ascii=False, indent=2)
        with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
            names = {
                "annotated_a.pdf": "automatic/original.pdf",
                "annotated_b.pdf": "automatic/modified.pdf",
                "reviewed_a.pdf": "reviewed/original.pdf",
                "reviewed_b.pdf": "reviewed/modified.pdf",
                "changes.xlsx": "comparison.xlsx",
                "review-report.html": "report.html",
                "audit.json": "audit.json",
            }
            for source, target in names.items():
                archive.write(os.path.join(result_dir, source), target)
    return FileResponse(package, media_type="application/zip", filename="pdf-review-package.zip")


@app.delete("/api/jobs/{job_id}", status_code=204)
async def remove_job(job_id: str):
    try:
        jdir = jobs.job_dir(job_id)
        search.invalidate(jdir)
        jobs.delete_job(job_id, force=True)
    except KeyError:
        pass


# sendBeacon can only POST — same cleanup for tab-close best effort
@app.post("/api/jobs/{job_id}/delete", status_code=204)
async def remove_job_beacon(job_id: str):
    try:
        jobs.delete_job(job_id, force=False)
    except KeyError:
        pass


@app.get("/api/health")
async def health():
    return {"ok": True, "git": bool(getattr(app.state, "git_ok", False))}


@app.get("/")
async def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
