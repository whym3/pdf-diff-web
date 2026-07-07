"""On-demand page PNG rendering with a per-job disk cache."""

import os
import tempfile

import fitz

from . import config


def snap_zoom(zoom: float) -> float:
    return min(config.ZOOM_BUCKETS, key=lambda b: abs(b - zoom))


def _prune_cache(cache_dir: str):
    try:
        entries = [(e.stat().st_mtime, e.path) for e in os.scandir(cache_dir) if e.is_file()]
    except FileNotFoundError:
        return
    if len(entries) <= config.PAGE_CACHE_MAX_FILES:
        return
    entries.sort()
    for _, path in entries[: len(entries) - config.PAGE_CACHE_PRUNE_TO]:
        try:
            os.remove(path)
        except OSError:
            pass


def render_page(job_dir: str, side: str, page_num: int, zoom: float) -> str:
    """
    Renders one page of the normalized PDF to PNG (cached). Returns the
    PNG file path. Raises ValueError for an out-of-range page.
    """
    zoom = snap_zoom(zoom)
    cache_dir = os.path.join(job_dir, "cache", "pages")
    os.makedirs(cache_dir, exist_ok=True)
    out_path = os.path.join(cache_dir, f"{side}_{page_num}_{zoom}.png")
    if os.path.exists(out_path):
        os.utime(out_path, None)
        return out_path

    # Open a fresh document per request: PyMuPDF docs are not thread-safe
    # and opening is cheap (pages load lazily).
    doc = fitz.open(os.path.join(job_dir, f"norm_{side}.pdf"))
    try:
        if page_num < 0 or page_num >= doc.page_count:
            raise ValueError(f"page {page_num} out of range")
        page = doc.load_page(page_num)
        scale = zoom * config.BASE_RENDER_SCALE
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), annots=False)
        png_bytes = pix.tobytes("png")
    finally:
        doc.close()

    fd, tmp_path = tempfile.mkstemp(dir=cache_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(png_bytes)
        os.replace(tmp_path, out_path)
    except BaseException:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise

    _prune_cache(cache_dir)
    return out_path
