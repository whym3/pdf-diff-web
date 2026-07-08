"""
Builds the change dashboard payload from aligned word lists + opcodes:
  - change blocks: grouped, typed changes with merged line-rects per side
  - sync-scroll anchors: downsampled unique_id -> (page, y) maps
"""

import difflib

from .diff_engine import merge_line_rects

SNIPPET_HEAD = 8
SNIPPET_TAIL = 4
EXPORT_TEXT_CAP = 400
ANCHOR_Y_BAND_PT = 30
# above this many moved words per side, skip fine-grained move pairing
MAX_MOVE_PAIR_WORDS = 30000

_QUOTE_MAP = str.maketrans({"‘": "'", "’": "'", "ʼ": "'", "“": '"', "”": '"'})


def _norm_word(text):
    return text.translate(_QUOTE_MAP).lower()


def _snippet(words):
    texts = [w["text"] for w in words]
    if len(texts) <= SNIPPET_HEAD + SNIPPET_TAIL + 2:
        return " ".join(texts)
    return " ".join(texts[:SNIPPET_HEAD]) + " … " + " ".join(texts[-SNIPPET_TAIL:])


def _full_text(words):
    text = " ".join(w["text"] for w in words)
    if len(text) > EXPORT_TEXT_CAP:
        text = text[:EXPORT_TEXT_CAP] + "…"
    return text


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


def _pair_moved_blocks(blocks, words_a, words_b):
    """
    Word-level pairing of moved text. git's --color-moved flags moved words
    on each side but carries no source<->destination association, and the two
    sides are often blocked differently (a paragraph moved in one piece can
    arrive split around an edit). So: sequence-match the full moved-out word
    stream against the moved-in word stream, then give every moved-in block
    the exact source words (rects) its content came from.

    Returns the ids of moved-out blocks whose content is (mostly) accounted
    for by paired moved-in blocks — those are dropped as standalone entries.
    """
    outs = [b for b in blocks if b["type"] == "moved" and b["moved_side"] == "a"]
    ins = [b for b in blocks if b["type"] == "moved" and b["moved_side"] == "b"]
    removed = set()
    if not outs or not ins:
        return removed

    a_idx = [i for blk in outs for i in range(*blk["_a_range"])]
    b_idx = [i for blk in ins for i in range(*blk["_b_range"])]
    if max(len(a_idx), len(b_idx)) > MAX_MOVE_PAIR_WORDS:
        return removed

    seq_a = [_norm_word(words_a[i]["text"]) for i in a_idx]
    seq_b = [_norm_word(words_b[i]["text"]) for i in b_idx]
    sm = difflib.SequenceMatcher(None, seq_a, seq_b, autojunk=False)
    b2a = {}
    for m in sm.get_matching_blocks():
        for k in range(m.size):
            b2a[m.b + k] = m.a + k

    claimed = set()
    pos = 0
    for blk in ins:
        n = blk["_b_range"][1] - blk["_b_range"][0]
        matched = sorted(a_idx[b2a[p]] for p in range(pos, pos + n) if p in b2a)
        pos += n
        if not matched:
            continue
        src_words = [words_a[i] for i in matched]
        blk["a"] = _side_payload(src_words)
        blk["text_a"] = _full_text(src_words)
        blk["anchor_a"] = {"page": src_words[0]["page_num"],
                           "y": round(src_words[0]["y0"], 2)}
        claimed.update(matched)

    for blk in outs:
        rng = range(*blk["_a_range"])
        if len(rng) == 0:
            continue
        overlap = sum(1 for i in rng if i in claimed)
        if overlap / len(rng) >= 0.5:
            removed.add(blk["id"])
    return removed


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
            "text_a": _full_text(wa),
            "text_b": _full_text(wb),
            "a": _side_payload(wa),
            "b": _side_payload(wb),
            "anchor_a": _anchor_near(words_a, entry["a_range"][0] - 1),
            "anchor_b": _anchor_near(words_b, entry["b_range"][0] - 1),
            "_a_range": entry["a_range"],
            "_b_range": entry["b_range"],
        })

    consumed = _pair_moved_blocks(blocks, words_a, words_b)
    blocks = [b for b in blocks if b["id"] not in consumed]

    counts = {"added": 0, "deleted": 0, "modified": 0, "moved": 0}
    changes = []
    for n, block in enumerate(blocks):
        block.pop("moved_side", None)
        block.pop("_a_range", None)
        block.pop("_b_range", None)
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
