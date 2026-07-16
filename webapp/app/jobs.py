"""Job lifecycle: directories, status files, the compare worker, TTL cleanup."""

import json
import os
import secrets
import shutil
import tempfile
import time

from concurrent.futures import ThreadPoolExecutor

import fitz

from . import config, review, search
from .analysis import (add_standard_metadata, apply_exclusions, attach_formatting_deltas,
                       build_formatting_changes,
                       counts_for, detect_document_elements)
from .change_blocks import build_anchors, build_change_blocks
from .diff_engine import (
    align_words,
    apply_annotations_to_pdf_pages,
    compute_emph_rects,
    detect_repeating_lines,
    extract_words_with_styles,
)

# Words below this total on both sides -> likely scanned/image-only PDFs.
MIN_WORDS_WARNING = 20

_executor = ThreadPoolExecutor(max_workers=config.MAX_WORKERS)
_git_usable = False


def set_git_usable(value: bool):
    global _git_usable
    _git_usable = value


def job_dir(job_id: str) -> str:
    # job ids are token_urlsafe: reject anything path-like defensively
    if not job_id or any(c in job_id for c in "/\\."):
        raise KeyError(job_id)
    path = os.path.join(config.JOBS_DIR, job_id)
    if not os.path.isdir(path):
        raise KeyError(job_id)
    return path


def touch(jdir: str):
    marker = os.path.join(jdir, "touched")
    try:
        with open(marker, "a"):
            os.utime(marker, None)
    except OSError:
        pass


def _write_status(jdir: str, **fields):
    path = os.path.join(jdir, "status.json")
    current = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                current = json.load(f)
        except (OSError, json.JSONDecodeError):
            pass
    current.update(fields)
    fd, tmp = tempfile.mkstemp(dir=jdir, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(current, f)
    os.replace(tmp, path)


def read_status(jdir: str) -> dict:
    try:
        with open(os.path.join(jdir, "status.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {"status": "error", "phase": None, "progress": 0, "error": "status unavailable"}


def create_job() -> str:
    """Creates the job directory; caller then streams the uploads into it."""
    os.makedirs(config.JOBS_DIR, exist_ok=True)
    job_id = secrets.token_urlsafe(16)
    jdir = os.path.join(config.JOBS_DIR, job_id)
    os.makedirs(jdir)
    _write_status(jdir, status="queued", phase="queued", progress=0.0,
                  error=None, created_at=time.time(), analysis_revision=1,
                  saved=False)
    touch(jdir)
    return job_id


def set_names(job_id: str, orig_name: str, mod_name: str):
    jdir = job_dir(job_id)
    _write_status(jdir, orig_name=(orig_name or "original.pdf")[:120],
                  mod_name=(mod_name or "modified.pdf")[:120])


def submit(job_id: str, options: dict):
    jdir = job_dir(job_id)
    _write_status(jdir, options=options)
    _executor.submit(_run_compare_safe, jdir, options)


def resubmit(job_id: str, options: dict):
    """Re-runs the comparison of an existing job with new options, reusing
    the uploaded PDFs. Raises KeyError if the job/uploads are gone and
    RuntimeError if a comparison is currently running."""
    jdir = job_dir(job_id)
    if read_status(jdir).get("status") in ("queued", "processing"):
        raise RuntimeError("comparison already running")
    for name in ("upload_a.pdf", "upload_b.pdf"):
        if not os.path.exists(os.path.join(jdir, name)):
            raise KeyError(job_id)
    status = read_status(jdir)
    analysis_revision = int(status.get("analysis_revision", 1))
    archive = os.path.join(jdir, "revisions", str(analysis_revision))
    os.makedirs(archive, exist_ok=True)
    result_path = os.path.join(jdir, "result")
    if os.path.isdir(result_path):
        shutil.move(result_path, os.path.join(archive, "result"))
    review_path = os.path.join(jdir, "review.json")
    if os.path.exists(review_path):
        shutil.move(review_path, os.path.join(archive, "review.json"))
    search.invalidate(jdir)
    _write_status(jdir, status="queued", phase="queued", progress=0.0,
                  error=None, user_message=None, engine_error=None,
                  options=options, analysis_revision=analysis_revision + 1)
    touch(jdir)
    _executor.submit(_run_compare_safe, jdir, options)


def delete_job(job_id: str, force=False):
    jdir = job_dir(job_id)
    if review.load(jdir).get("saved") and not force:
        return False
    shutil.rmtree(jdir, ignore_errors=True)
    return True


def _user_error_message(e: Exception) -> str:
    if isinstance(e, MemoryError):
        return ("The computer ran out of memory while comparing these documents. "
                "Try closing other programs, or compare smaller documents.")
    return ("Something went wrong while comparing the documents. Please try again — "
            "if it keeps failing, one of the PDFs may be damaged or unusually complex.")


def _run_compare_safe(jdir: str, options: dict):
    try:
        _run_compare(jdir, options)
    except Exception as e:
        _write_status(jdir, status="error", phase="failed", error=str(e)[:500],
                      user_message=_user_error_message(e))


def _word_row(w):
    row = [w["text"], w["page_num"],
           round(w["x0"], 2), round(w["y0"], 2),
           round(w["x1"], 2), round(w["y1"], 2)]
    if w.get("extra_frags"):
        row.append([[round(f["x0"], 2), round(f["y0"], 2),
                     round(f["x1"], 2), round(f["y1"], 2)] for f in w["extra_frags"]])
    return row


def _run_compare(jdir: str, options: dict):
    ignore_ligatures = bool(options.get("ignore_ligatures"))
    case_insensitive = bool(options.get("case_insensitive"))
    ignore_quotes = bool(options.get("ignore_quotes"))
    ignore_numbers = bool(options.get("ignore_numbers"))
    join_hyphenated = bool(options.get("join_hyphenated", True))
    if "ignore_furniture" in options:
        options.setdefault("ignore_headers", bool(options["ignore_furniture"]))
        options.setdefault("ignore_footers", bool(options["ignore_furniture"]))
        options.setdefault("ignore_page_numbers", bool(options["ignore_furniture"]))
    options.setdefault("ignore_headers", True)
    options.setdefault("ignore_footers", True)
    options.setdefault("ignore_page_numbers", True)
    options.setdefault("ignore_toc", False)
    options.setdefault("compare_formatting", True)
    semantic_matching = bool(options.get("semantic_matching", True))

    docs = {}
    words = {}
    manifest = {"zoom_buckets": config.ZOOM_BUCKETS}
    detected = {}
    for side, progress in (("a", 0.05), ("b", 0.20)):
        _write_status(jdir, status="processing", phase=f"extracting_{side}", progress=progress)
        doc = fitz.open(os.path.join(jdir, f"upload_{side}.pdf"))
        # extract_words_with_styles normalizes rotation in place; the copy
        # saved below is the geometry every rendered page and rect refers to.
        words[side] = extract_words_with_styles(doc, ignore_ligatures=ignore_ligatures,
                                                dehyphenate=join_hyphenated)
        detected[side] = detect_document_elements(words[side], doc)
        doc.save(os.path.join(jdir, f"norm_{side}.pdf"))
        manifest[side] = {
            "page_count": doc.page_count,
            "pages": [{"w": round(p.rect.width, 2), "h": round(p.rect.height, 2)} for p in doc],
        }
        docs[side] = doc

    warning = None
    if len(words["a"]) + len(words["b"]) < MIN_WORDS_WARNING:
        warning = "The documents contain almost no extractable text (scanned images?). Comparison may be empty."

    suppressed = {"a": 0, "b": 0}
    cmp_words = {}
    for side in ("a", "b"):
        cmp_words[side], suppressed[side] = apply_exclusions(
            words[side], detected[side], options, side)

    _write_status(jdir, phase="aligning", progress=0.35,
                  pages={"a": manifest["a"]["page_count"], "b": manifest["b"]["page_count"]})
    legacy = config.DIFF_ENGINE == "legacy"
    git_expected = legacy and _git_usable and not config.FORCE_DIFFLIB
    opcodes, engine, engine_info = align_words(
        cmp_words["a"], cmp_words["b"],
        case_insensitive=case_insensitive,
        ignore_quotes=ignore_quotes,
        ignore_numbers=ignore_numbers,
        use_git=git_expected,
        engine="legacy" if legacy else "structured",
        semantic_matching=semantic_matching,
    )
    if engine == "difflib" and git_expected:
        note = ("Precise move detection was unavailable for this comparison, "
                "so moved text may appear as deleted and added instead.")
        warning = f"{warning} {note}" if warning else note
        _write_status(jdir, engine_error=(engine_info or "")[:500])
    if engine == "structured-v3" and semantic_matching and not engine_info.get("semantic_available"):
        note = ("Semantic passage matching was unavailable; layout-aware deterministic "
                "comparison was used instead.")
        warning = f"{warning} {note}" if warning else note

    _write_status(jdir, phase="building_results", progress=0.70)
    changes, counts = build_change_blocks(cmp_words["a"], cmp_words["b"], opcodes, options)
    add_standard_metadata(changes)
    if options.get("compare_formatting", True):
        attach_formatting_deltas(changes, cmp_words["a"], cmp_words["b"])
        changes.extend(build_formatting_changes(cmp_words["a"], cmp_words["b"], changes))
    for number, change in enumerate(changes):
        change["id"] = f"chg-{number}"
    counts = counts_for(changes, counts.get("words_changed", 0))
    emph = {side: compute_emph_rects(docs[side], cmp_words[side]) for side in ("a", "b")}
    anchors_a, anchors_b = build_anchors(cmp_words["a"], cmp_words["b"])

    result_dir = os.path.join(jdir, "result")
    os.makedirs(result_dir, exist_ok=True)

    def dump(name, obj):
        fd, tmp = tempfile.mkstemp(dir=result_dir, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        os.replace(tmp, os.path.join(result_dir, name))

    dump("manifest.json", manifest)
    semantic_model = engine_info.get("semantic_model") if isinstance(engine_info, dict) else None
    semantic_available = bool(engine_info.get("semantic_available")) if isinstance(engine_info, dict) else False
    detected_payload = {
        side: {
            "toc_pages": detected[side]["toc_pages"],
            "toc_confidence": detected[side]["toc_confidence"],
            "headers": len(detected[side]["headers"]),
            "footers": len(detected[side]["footers"]),
            "page_numbers": len(detected[side]["page_numbers"]),
        } for side in ("a", "b")
    }
    dump("changes.json", {"changes": changes, "counts": counts,
                          "engine": engine, "warning": warning,
                          "semantic_model": semantic_model,
                          "semantic_available": semantic_available,
                          "emph": emph, "suppressed": suppressed,
                          "detected_elements": detected_payload,
                          "analysis_revision": read_status(jdir).get("analysis_revision", 1)})
    dump("anchors_a.json", anchors_a)
    dump("anchors_b.json", anchors_b)
    for side in ("a", "b"):
        dump(f"words_{side}.json", [_word_row(w) for w in words[side]])

    _write_status(jdir, phase="annotating", progress=0.90)
    for side in ("a", "b"):
        apply_annotations_to_pdf_pages(docs[side], cmp_words[side])
        docs[side].save(os.path.join(result_dir, f"annotated_{side}.pdf"))
        docs[side].close()

    _write_status(jdir, status="done", phase="done", progress=1.0,
                  engine=engine, warning=warning,
                  semantic_model=semantic_model,
                  semantic_available=semantic_available,
                  analysis_revision=read_status(jdir).get("analysis_revision", 1))


def sweep_expired():
    """Deletes job dirs whose last touch is older than the TTL."""
    if not os.path.isdir(config.JOBS_DIR):
        return
    now = time.time()
    for entry in os.scandir(config.JOBS_DIR):
        if not entry.is_dir():
            continue
        if review.load(entry.path).get("saved"):
            continue
        marker = os.path.join(entry.path, "touched")
        try:
            last = os.stat(marker).st_mtime
        except OSError:
            last = entry.stat().st_mtime
        if now - last > config.JOB_TTL_S:
            shutil.rmtree(entry.path, ignore_errors=True)
