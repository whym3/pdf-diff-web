"""
Builds the change dashboard payload from aligned word lists + opcodes:
  - change blocks: grouped, typed changes with merged line-rects per side
  - sync-scroll anchors: downsampled unique_id -> (page, y) maps
"""

from .diff_engine import merge_line_rects

SNIPPET_HEAD = 8
SNIPPET_TAIL = 4
ANCHOR_Y_BAND_PT = 30


def _snippet(words):
    texts = [w["text"] for w in words]
    if len(texts) <= SNIPPET_HEAD + SNIPPET_TAIL + 2:
        return " ".join(texts)
    return " ".join(texts[:SNIPPET_HEAD]) + " … " + " ".join(texts[-SNIPPET_TAIL:])


def _side_payload(words):
    if not words:
        return None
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
    return {
        "page_first": words[0]["page_num"],
        "page_last": words[-1]["page_num"],
        "rects": rects,
    }


def _anchor_near(words, index):
    """Nearest word with a unique_id at/before `index`, else after; -> {page, y}."""
    for i in range(min(index, len(words) - 1), -1, -1):
        if words[i]["unique_id"] is not None:
            return {"page": words[i]["page_num"], "y": round(words[i]["y0"], 2)}
    for i in range(min(index + 1, len(words)), len(words)):
        if words[i]["unique_id"] is not None:
            return {"page": words[i]["page_num"], "y": round(words[i]["y0"], 2)}
    if words:
        i = max(0, min(index, len(words) - 1))
        return {"page": words[i]["page_num"], "y": round(words[i]["y0"], 2)}
    return {"page": 0, "y": 0}


def _norm_text(words):
    return " ".join(w["text"] for w in words).strip().lower()


def build_change_blocks(words_a, words_b, opcodes):
    """
    Returns (changes, counts). Walks opcodes with the same running counters
    the aligner uses, so ranges always index the actual word lists.
    """
    raw = []
    ia = 0
    ib = 0
    for tag, i1, i2, j1, j2, is_moved in opcodes:
        na, nb = i2 - i1, j2 - j1
        if tag == 'equal':
            ia += na
            ib += nb
            continue
        entry = {"tag": tag, "is_moved": is_moved,
                 "a_range": (ia, ia + na) if tag in ('delete', 'replace') else (ia, ia),
                 "b_range": (ib, ib + nb) if tag in ('insert', 'replace') else (ib, ib)}
        if tag in ('delete', 'replace'):
            ia += na
        if tag in ('insert', 'replace'):
            ib += nb
        raw.append(entry)

    # Merge adjacent same-type blocks separated by <=1 equal word (noise from
    # tokenized diffs). Ranges are half-open over the actual word lists.
    merged = []
    for entry in raw:
        if merged:
            prev = merged[-1]
            same_type = (prev["tag"] == entry["tag"] and prev["is_moved"] == entry["is_moved"])
            gap_a = entry["a_range"][0] - prev["a_range"][1]
            gap_b = entry["b_range"][0] - prev["b_range"][1]
            if same_type and 0 <= gap_a <= 1 and 0 <= gap_b <= 1:
                prev["a_range"] = (prev["a_range"][0], entry["a_range"][1])
                prev["b_range"] = (prev["b_range"][0], entry["b_range"][1])
                continue
        merged.append(dict(entry))

    # Build blocks
    blocks = []
    for n, entry in enumerate(merged):
        wa = words_a[entry["a_range"][0]:entry["a_range"][1]]
        wb = words_b[entry["b_range"][0]:entry["b_range"][1]]
        if entry["tag"] == 'replace':
            btype = "modified"
        elif entry["tag"] == 'delete':
            btype = "moved" if entry["is_moved"] else "deleted"
        else:
            btype = "moved" if entry["is_moved"] else "added"
        blocks.append({
            "id": f"chg-{n}",
            "type": btype,
            "moved_side": ("a" if entry["tag"] == 'delete' else "b") if entry["is_moved"] else None,
            "snippet": _snippet(wb or wa),
            "a": _side_payload(wa),
            "b": _side_payload(wb),
            "anchor_a": _anchor_near(words_a, entry["a_range"][0] - 1),
            "anchor_b": _anchor_near(words_b, entry["b_range"][0] - 1),
            "_text": _norm_text(wa or wb),
        })

    # Pair moved-out (side a) with moved-in (side b) blocks by exact text, in order.
    unpaired_in = {}
    for block in blocks:
        if block["type"] == "moved" and block["moved_side"] == "b":
            unpaired_in.setdefault(block["_text"], []).append(block)
    consumed = set()
    for block in blocks:
        if block["type"] == "moved" and block["moved_side"] == "a":
            partners = unpaired_in.get(block["_text"])
            if partners:
                partner = partners.pop(0)
                block["b"] = partner["b"]
                block["anchor_b"] = partner["anchor_b"]
                consumed.add(partner["id"])
    blocks = [b for b in blocks if b["id"] not in consumed]

    counts = {"added": 0, "deleted": 0, "modified": 0, "moved": 0}
    changes = []
    for n, block in enumerate(blocks):
        block.pop("_text", None)
        block.pop("moved_side", None)
        block["id"] = f"chg-{n}"
        counts[block["type"]] += 1
        changes.append(block)
    return changes, counts


def build_anchors(words_a, words_b):
    """
    Downsampled sync-scroll anchors: at most one matched word per
    (page, 30pt y-band) on side a; the same ids are emitted for side b.
    Output per side: {"ids": [...], "page": [...], "y": [...]} sorted by (page, y).
    """
    b_by_id = {w["unique_id"]: w for w in words_b if w["unique_id"] is not None}
    seen_bands = set()
    picked = []
    for w in words_a:
        uid = w["unique_id"]
        if uid is None or uid not in b_by_id:
            continue
        band = (w["page_num"], int(w["y0"] // ANCHOR_Y_BAND_PT))
        if band in seen_bands:
            continue
        seen_bands.add(band)
        picked.append(w)

    def side_arrays(entries):
        entries = sorted(entries, key=lambda e: (e["page_num"], e["y0"]))
        return {
            "ids": [e["unique_id"] for e in entries],
            "page": [e["page_num"] for e in entries],
            "y": [round(e["y0"], 2) for e in entries],
        }

    anchors_a = side_arrays(picked)
    anchors_b = side_arrays([b_by_id[w["unique_id"]] for w in picked])
    return anchors_a, anchors_b
