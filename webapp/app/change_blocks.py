"""
Builds the change dashboard payload from aligned word lists + opcodes:
  - change blocks: grouped, typed changes with merged line-rects per side
  - sync-scroll anchors: downsampled unique_id -> (page, y) maps
"""

import difflib

from .diff_engine import merge_line_rects
from .normalize import norm_token

SNIPPET_HEAD = 8
SNIPPET_TAIL = 4
EXPORT_TEXT_CAP = 400
ANCHOR_Y_BAND_PT = 30
# above this many moved words per side, skip fine-grained move pairing
MAX_MOVE_PAIR_WORDS = 30000
# minimum char-level similarity for refining a replaced word pair
CHAR_DIFF_MIN_RATIO = 0.4
# moved-and-edited detection: candidate deleted/added block pairs
MOVE_EDIT_MIN_WORDS = 8
MOVE_EDIT_MIN_RATIO = 0.75
MOVE_EDIT_MAX_BLOCKS = 200


def _norm_fn(options):
    """Word normalizer matching the options the aligner used, so move
    pairing and inline diffs agree with the alignment."""
    options = options or {}
    ci = bool(options.get("case_insensitive"))
    fq = bool(options.get("ignore_quotes"))
    fn = bool(options.get("ignore_numbers"))
    return lambda t: norm_token(t, case_insensitive=ci, fold_quotes=fq, fold_numbers=fn)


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


def _append_run(runs, text, changed):
    if not text:
        return
    if runs and runs[-1][1] == changed:
        runs[-1][0] += text
    else:
        runs.append([text, changed])


def _sep(runs):
    if runs:
        runs[-1][0] += " "


def _char_refine(runs_a, runs_b, word_a, word_b):
    """
    Char-level diff of a similar replaced word pair. Appends mixed runs and
    records the changed spans on the word dicts (word["_emph"]) so page
    overlays can emphasize the exact characters later.
    """
    ta, tb = word_a["text"], word_b["text"]
    spans_a, spans_b = [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ta, tb, autojunk=False).get_opcodes():
        if tag == 'equal':
            _append_run(runs_a, ta[i1:i2], False)
            _append_run(runs_b, tb[j1:j2], False)
        else:
            if i2 > i1:
                _append_run(runs_a, ta[i1:i2], True)
                spans_a.append((i1, i2))
            if j2 > j1:
                _append_run(runs_b, tb[j1:j2], True)
                spans_b.append((j1, j2))
    if spans_a:
        word_a["_emph"] = spans_a
    if spans_b:
        word_b["_emph"] = spans_b


def _cap_runs(runs, cap=EXPORT_TEXT_CAP):
    total = 0
    for n, (text, changed) in enumerate(runs):
        if total + len(text) > cap:
            return runs[:n] + [[text[:max(0, cap - total)] + "…", changed]]
        total += len(text)
    return runs


def _inline_runs(wa, wb, norm):
    """
    Old→new preview of a modified block: [[text, changed], ...] per side,
    word-aligned with char-level refinement for similar word pairs. The
    concatenated run texts reconstruct the block text (capped like
    _full_text).
    """
    seq_a = [norm(w["text"]) for w in wa]
    seq_b = [norm(w["text"]) for w in wb]
    sm = difflib.SequenceMatcher(None, seq_a, seq_b, autojunk=False)
    runs_a, runs_b = [], []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == 'equal':
            for k in range(i2 - i1):
                _sep(runs_a)
                _append_run(runs_a, wa[i1 + k]["text"], False)
                _sep(runs_b)
                _append_run(runs_b, wb[j1 + k]["text"], False)
        elif tag == 'delete':
            for k in range(i1, i2):
                _sep(runs_a)
                _append_run(runs_a, wa[k]["text"], True)
        elif tag == 'insert':
            for k in range(j1, j2):
                _sep(runs_b)
                _append_run(runs_b, wb[k]["text"], True)
        else:  # replace: pair words positionally, refine similar pairs
            na, nb = i2 - i1, j2 - j1
            for k in range(max(na, nb)):
                word_a = wa[i1 + k] if k < na else None
                word_b = wb[j1 + k] if k < nb else None
                if (word_a and word_b and
                        difflib.SequenceMatcher(None, word_a["text"], word_b["text"]).ratio()
                        >= CHAR_DIFF_MIN_RATIO):
                    _sep(runs_a)
                    _sep(runs_b)
                    _char_refine(runs_a, runs_b, word_a, word_b)
                else:
                    if word_a:
                        _sep(runs_a)
                        _append_run(runs_a, word_a["text"], True)
                    if word_b:
                        _sep(runs_b)
                        _append_run(runs_b, word_b["text"], True)
    return {"a": _cap_runs(runs_a), "b": _cap_runs(runs_b)}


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


def _pair_moved_blocks(blocks, words_a, words_b, norm):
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

    seq_a = [norm(words_a[i]["text"]) for i in a_idx]
    seq_b = [norm(words_b[i]["text"]) for i in b_idx]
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


def _pair_structured_moves(blocks, words_a, words_b, norm):
    """Pair structured-v2 move sides by their explicit reciprocal id.

    Unlike git color-moved, this also works when a passage was rewritten so
    heavily that it has few exact equal words left.
    """
    by_pair = {}
    for block in blocks:
        for pair_id in block.get("_move_pair_ids", ()):
            by_pair.setdefault(pair_id, []).append(block)
    removed = set()
    for pair_id, candidates in by_pair.items():
        outs = [b for b in candidates if b.get("moved_side") == "a"]
        ins = [b for b in candidates if b.get("moved_side") == "b"]
        if not outs or not ins:
            continue
        out, target = outs[0], ins[0]
        wa = words_a[slice(*out["_a_range"])]
        wb = words_b[slice(*target["_b_range"])]
        if not wa or not wb:
            continue
        target["a"] = _side_payload(wa)
        target["text_a"] = _full_text(wa)
        target["anchor_a"] = {"page": wa[0]["page_num"], "y": round(wa[0]["y0"], 2)}
        target["_a_range"] = out["_a_range"]
        target["match_method"] = next(
            (w.get("match_method") for w in wb + wa if w.get("match_method")),
            "moved_exact",
        )
        target["match_confidence"] = min(
            (float(w.get("match_confidence", 1.0)) for w in wb + wa), default=1.0)
        different = [norm(w["text"]) for w in wa] != [norm(w["text"]) for w in wb]
        if different:
            target["edited"] = True
            target["inline"] = _inline_runs(wa, wb, norm)
        for w in wa + wb:
            w["highlight_color"] = "blue"
        removed.update(b["id"] for b in outs)
    return removed


def _pair_edited_moves(blocks, words_a, words_b, norm):
    """
    Text that was moved AND slightly edited fails the exact-content move
    pairing and shows up as an unrelated deletion + addition. This pass
    pairs large deleted/added blocks of similar size and high token
    similarity into one "moved & edited" entry with an inline sub-diff.
    Returns the ids of deleted blocks that were merged away.
    """
    dels = [b for b in blocks if b["type"] == "deleted"
            and b["_a_range"][1] - b["_a_range"][0] >= MOVE_EDIT_MIN_WORDS]
    adds = [b for b in blocks if b["type"] == "added"
            and b["_b_range"][1] - b["_b_range"][0] >= MOVE_EDIT_MIN_WORDS]
    if not dels or not adds or max(len(dels), len(adds)) > MOVE_EDIT_MAX_BLOCKS:
        return set()

    del_tokens = {b["id"]: [norm(w["text"]) for w in words_a[slice(*b["_a_range"])]]
                  for b in dels}
    add_tokens = {b["id"]: [norm(w["text"]) for w in words_b[slice(*b["_b_range"])]]
                  for b in adds}
    candidates = []
    for db in dels:
        ta = del_tokens[db["id"]]
        sa = set(ta)
        for ab in adds:
            tb = add_tokens[ab["id"]]
            if not 0.7 <= len(tb) / len(ta) <= 1.43:  # sizes within ±30%
                continue
            sb = set(tb)
            if len(sa & sb) < 0.5 * min(len(sa), len(sb)):
                continue
            ratio = difflib.SequenceMatcher(None, ta, tb, autojunk=False).ratio()
            if ratio >= MOVE_EDIT_MIN_RATIO:
                candidates.append((ratio, db, ab))

    candidates.sort(key=lambda c: -c[0])
    used, removed = set(), set()
    for ratio, db, ab in candidates:
        if db["id"] in used or ab["id"] in used:
            continue
        used.update((db["id"], ab["id"]))
        wa = words_a[slice(*db["_a_range"])]
        wb = words_b[slice(*ab["_b_range"])]
        ab["type"] = "moved"
        ab["edited"] = True
        ab["a"] = _side_payload(wa)
        ab["text_a"] = _full_text(wa)
        ab["anchor_a"] = {"page": wa[0]["page_num"], "y": round(wa[0]["y0"], 2)}
        ab["_a_range"] = db["_a_range"]
        ab["inline"] = _inline_runs(wa, wb, norm)
        for w in wa + wb:  # annotated PDFs match the viewer's blue
            w["highlight_color"] = "blue"
        removed.add(db["id"])
    return removed


def build_change_blocks(words_a, words_b, opcodes, options=None):
    """
    Returns (changes, counts). Walks opcodes with the same running counters
    the aligner uses, so ranges always index the actual word lists.
    """
    norm = _norm_fn(options)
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
        block = {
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
            "_move_pair_ids": sorted({w.get("move_pair_id") for w in wa + wb
                                      if w.get("move_pair_id")}),
            "match_method": next((w.get("match_method") for w in wa + wb
                                  if w.get("match_method")), "ordered"),
            "match_confidence": min((float(w.get("match_confidence", 1.0))
                                     for w in wa + wb), default=1.0),
        }
        if btype == "modified":
            block["inline"] = _inline_runs(wa, wb, norm)
        blocks.append(block)

    consumed = _pair_structured_moves(blocks, words_a, words_b, norm)
    blocks = [b for b in blocks if b["id"] not in consumed]

    consumed = _pair_moved_blocks(blocks, words_a, words_b, norm)
    blocks = [b for b in blocks if b["id"] not in consumed]

    # structured-v2 already performs reciprocal, ambiguity-aware moved-edit
    # matching. The legacy similarity pass is intentionally disabled there;
    # otherwise it can re-introduce the exact repeated-snippet false moves
    # that the structured engine rejected.
    if not any("region_type" in w for w in words_a + words_b):
        merged_away = _pair_edited_moves(blocks, words_a, words_b, norm)
        blocks = [b for b in blocks if b["id"] not in merged_away]

    counts = {"added": 0, "deleted": 0, "modified": 0, "moved": 0, "words_changed": 0}
    changes = []
    for n, block in enumerate(blocks):
        na = block["_a_range"][1] - block["_a_range"][0]
        nb = block["_b_range"][1] - block["_b_range"][0]
        counts["words_changed"] += max(na, nb)
        block.pop("moved_side", None)
        block.pop("_move_pair_ids", None)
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
