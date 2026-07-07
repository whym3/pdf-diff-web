"""
Server-side text search over the extracted word lists.

Words per side are stored as [[text, page, x0, y0, x1, y1], ...]. A search
joins the lowercased texts with single spaces and finds the query as a
substring (so phrases spanning word boundaries work), then maps character
offsets back to word indices to produce highlight rects.
"""

import bisect
import json
import os
import threading

from collections import OrderedDict

from .diff_engine import merge_line_rects

CACHE_MAX_ENTRIES = 4
MAX_HITS_PER_SIDE = 500

_cache = OrderedDict()   # (jdir, side) -> (rows, joined, offsets)
_lock = threading.Lock()


def _load(jdir, side):
    key = (jdir, side)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    with open(os.path.join(jdir, "result", f"words_{side}.json"), encoding="utf-8") as f:
        rows = json.load(f)
    texts = [r[0].lower() for r in rows]
    joined = " ".join(texts)
    offsets = []
    pos = 0
    for t in texts:
        offsets.append(pos)
        pos += len(t) + 1
    entry = (rows, joined, offsets)
    with _lock:
        _cache[key] = entry
        _cache.move_to_end(key)
        while len(_cache) > CACHE_MAX_ENTRIES:
            _cache.popitem(last=False)
    return entry


def _hit_payload(rows, w1, w2):
    words = [{"text": rows[k][0], "page_num": rows[k][1],
              "x0": rows[k][2], "y0": rows[k][3],
              "x1": rows[k][4], "y1": rows[k][5]}
             for k in range(w1, w2 + 1)]
    rects = []
    page_words = []
    current_page = words[0]["page_num"]
    for w in words:
        if w["page_num"] != current_page:
            for r in merge_line_rects(page_words):
                rects.append({"page": current_page,
                              "x0": round(r.x0, 2), "y0": round(r.y0, 2),
                              "x1": round(r.x1, 2), "y1": round(r.y1, 2)})
            page_words = []
            current_page = w["page_num"]
        page_words.append(w)
    for r in merge_line_rects(page_words):
        rects.append({"page": current_page,
                      "x0": round(r.x0, 2), "y0": round(r.y0, 2),
                      "x1": round(r.x1, 2), "y1": round(r.y1, 2)})
    return {"page": words[0]["page_num"], "y": round(words[0]["y0"], 2), "rects": rects}


def search_side(jdir, side, query, limit=MAX_HITS_PER_SIDE):
    """Returns (hits, truncated). Hits are in document order."""
    rows, joined, offsets = _load(jdir, side)
    q = " ".join(query.lower().split())
    if not q:
        return [], False
    hits = []
    truncated = False
    start = 0
    while True:
        i = joined.find(q, start)
        if i < 0:
            break
        if len(hits) >= limit:
            truncated = True
            break
        w1 = bisect.bisect_right(offsets, i) - 1
        w2 = bisect.bisect_right(offsets, i + len(q) - 1) - 1
        hits.append(_hit_payload(rows, w1, w2))
        start = i + len(q)
    return hits, truncated


def invalidate(jdir):
    with _lock:
        for side in ("a", "b"):
            _cache.pop((jdir, side), None)
