"""Layout-aware, accuracy-first alignment for extracted PDF words.

The legacy engine flattened a whole document into one token stream.  This
module keeps PDF block/page context, establishes unambiguous block anchors,
aligns the regions between them, and only then performs word-level diffs.
Move detection is deliberately conservative: ambiguous and short candidates
remain additions/deletions instead of being guessed as moves.
"""

from __future__ import annotations

import bisect
import math
import os
import re
import sys
import threading
from collections import Counter, defaultdict
from difflib import SequenceMatcher

from .normalize import norm_token


MOVE_MIN_WORDS = 8
MOVE_MIN_CHARS = 40
AMBIGUITY_MARGIN = 0.08
SEMANTIC_THRESHOLD = 0.86
DETERMINISTIC_MOVE_THRESHOLD = 0.75
MAX_DP_UNITS = 160
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"

_HEADING_NO = re.compile(r"^(?:\d+(?:\.\d+)*\.?|[A-Z])$")
_PAGE_END = re.compile(r"^(?:page\s+)?\d+(?:\s+(?:of|/)\s+\d+)?$", re.I)
_BULLET = re.compile(r"^(?:[-*•▪◦‣]|\(?\d+[.)]|[a-zA-Z][.)])$")
_CALLOUT = {"warning", "caution", "note", "danger", "tip", "important"}


def _normalizer(options):
    options = options or {}
    return lambda text: norm_token(
        text,
        case_insensitive=bool(options.get("case_insensitive")),
        fold_quotes=bool(options.get("ignore_quotes")),
        fold_numbers=bool(options.get("ignore_numbers")),
    )


def _text(words, norm):
    return " ".join(norm(w["text"]) for w in words).strip()


def _line_groups(words):
    groups = []
    current = []
    lid = None
    for word in words:
        if lid is not None and word.get("line_id") != lid:
            groups.append(current)
            current = []
        current.append(word)
        lid = word.get("line_id")
    if current:
        groups.append(current)
    return groups


def _classify(words, page_median_height):
    first = words[0]
    page_h = max(1.0, first.get("page_height", 1.0))
    y0 = min(w["y0"] for w in words)
    y1 = max(w["y1"] for w in words)
    # Use narrow physical margin lanes here. Repeating furniture is detected
    # separately across pages; a broad 10-12% band incorrectly captures body
    # text in compact technical manuals.
    lane = "header" if y1 <= page_h * 0.07 else "footer" if y0 >= page_h * 0.93 else "body"
    raw = " ".join(w["text"] for w in words).strip()
    lines = _line_groups(words)
    heights = [max(1.0, w["y1"] - w["y0"]) for w in words]
    tall = (sum(heights) / len(heights)) >= page_median_height * 1.16
    last_is_page = bool(words and _PAGE_END.match(words[-1]["text"].strip()))
    dot_leader = "..." in raw or "…" in raw
    if lane != "body":
        kind = lane
    elif (dot_leader or last_is_page) and len(words) <= 28 and len(lines) <= 2:
        kind = "toc"
    elif sum(w.get("table_id") is not None for w in words) >= max(1, len(words) // 2):
        kind = "table"
    elif words[0]["text"].strip().lower().rstrip(":") in _CALLOUT:
        kind = "callout"
    elif _BULLET.match(words[0]["text"].strip()):
        kind = "list"
    elif tall or (len(words) <= 14 and _HEADING_NO.match(words[0]["text"].strip())):
        kind = "heading"
    else:
        # Dense blocks with repeated x starts are treated as table-like.  It
        # is intentionally conservative; false table classification merely
        # disables semantic/move matching for the region.
        line_starts = Counter(round(line[0]["x0"] / 12) for line in lines if line)
        stable_columns = sorted(x for x, n in line_starts.items() if n >= 2)
        separated = bool(stable_columns and stable_columns[-1] - stable_columns[0] >= 4)
        kind = "table" if len(lines) >= 4 and len(stable_columns) >= 2 and separated else "body"
    return kind, lane


def build_units(words, options=None):
    """Group consecutive words by PDF block and attach structural features."""
    norm = _normalizer(options)
    page_heights = defaultdict(list)
    for w in words:
        page_heights[w["page_num"]].append(max(1.0, w["y1"] - w["y0"]))
    medians = {}
    for page, vals in page_heights.items():
        vals.sort()
        medians[page] = vals[len(vals) // 2]

    units = []
    start = 0
    while start < len(words):
        block_id = words[start].get("block_id", (words[start]["page_num"], words[start].get("block_no", start)))
        end = start + 1
        while end < len(words) and words[end].get("block_id") == block_id:
            end += 1
        ws = words[start:end]
        kind, lane = _classify(ws, medians.get(ws[0]["page_num"], 10.0))
        normalized = _text(ws, norm)
        units.append({
            "start": start,
            "end": end,
            "words": ws,
            "text": normalized,
            "tokens": normalized.split(),
            "kind": kind,
            "lane": lane,
            "page": ws[0]["page_num"],
            "x": min(w["x0"] for w in ws) / max(1.0, ws[0].get("page_width", 1.0)),
            "y": min(w["y0"] for w in ws) / max(1.0, ws[0].get("page_height", 1.0)),
        })
        for w in ws:
            w["region_type"] = kind
            w["region_lane"] = lane
        start = end
    for i, unit in enumerate(units):
        before = units[i - 1]["tokens"][-8:] if i and units[i - 1]["lane"] == unit["lane"] else []
        after = units[i + 1]["tokens"][:8] if i + 1 < len(units) and units[i + 1]["lane"] == unit["lane"] else []
        unit["context"] = " ".join(before + after)
    return units


def _trigrams(text):
    compact = re.sub(r"\s+", " ", text)
    if len(compact) < 3:
        return {compact} if compact else set()
    return {compact[i:i + 3] for i in range(len(compact) - 2)}


def _compatible(a, b):
    if a["lane"] != b["lane"]:
        return False
    if "table" in (a["kind"], b["kind"]):
        return a["kind"] == b["kind"]
    if "toc" in (a["kind"], b["kind"]):
        return a["kind"] == b["kind"]
    if a["kind"] in ("header", "footer") or b["kind"] in ("header", "footer"):
        return a["kind"] == b["kind"]
    return True


def _similarity(a, b):
    if not _compatible(a, b):
        return 0.0
    if a["text"] == b["text"]:
        return 1.0
    token_ratio = SequenceMatcher(None, a["tokens"], b["tokens"], autojunk=False).ratio()
    ta, tb = _trigrams(a["text"]), _trigrams(b["text"])
    char_score = len(ta & tb) / max(1, len(ta | tb))
    type_score = 1.0 if a["kind"] == b["kind"] else 0.55
    ca, cb = _trigrams(a.get("context", "")), _trigrams(b.get("context", ""))
    context_score = len(ca & cb) / max(1, len(ca | cb))
    layout_score = max(0.0, 1.0 - abs(a["x"] - b["x"]) - 0.35 * abs(a["y"] - b["y"]))
    return (0.47 * token_ratio + 0.25 * char_score + 0.12 * context_score
            + 0.09 * type_score + 0.07 * layout_score)


def _span_unit(units, start, count):
    subset = units[start:start + count]
    words = [w for u in subset for w in u["words"]]
    tokens = [t for u in subset for t in u["tokens"]]
    return {
        "start": subset[0]["start"], "end": subset[-1]["end"], "words": words,
        "tokens": tokens, "text": " ".join(tokens), "kind": subset[0]["kind"],
        "lane": subset[0]["lane"], "page": subset[0]["page"],
        "x": subset[0]["x"], "y": subset[0]["y"],
        "context": " ".join(u.get("context", "") for u in subset),
    }


def _unique_anchors(a, b):
    ca = Counter(u["text"] for u in a if u["text"])
    cb = Counter(u["text"] for u in b if u["text"])
    bpos = {u["text"]: j for j, u in enumerate(b) if u["text"] and cb[u["text"]] == 1}
    pairs = [(i, bpos[u["text"]]) for i, u in enumerate(a)
             if u["text"] and ca[u["text"]] == 1 and u["text"] in bpos
             and _compatible(u, b[bpos[u["text"]]])]
    # Longest increasing subsequence by target index produces non-crossing
    # anchors while retaining exact section identity.
    tails, tail_pair, prev = [], [], [-1] * len(pairs)
    for k, (_, j) in enumerate(pairs):
        p = bisect.bisect_left(tails, j)
        if p == len(tails):
            tails.append(j)
            tail_pair.append(k)
        else:
            tails[p] = j
            tail_pair[p] = k
        if p:
            prev[k] = tail_pair[p - 1]
    if not tail_pair:
        return []
    out, k = [], tail_pair[-1]
    while k >= 0:
        out.append(pairs[k])
        k = prev[k]
    return list(reversed(out))


def _align_segment(a, b, ai0, ai1, bj0, bj1):
    """Needleman-Wunsch alignment with 1:1, 1:2, 2:1, 1:3 and 3:1 units."""
    na, nb = ai1 - ai0, bj1 - bj0
    if not na or not nb:
        return []
    if na > MAX_DP_UNITS or nb > MAX_DP_UNITS:
        # Huge unanchored regions are intentionally not globally fuzzy
        # matched.  Their word-level gap remains an honest replace rather
        # than risking a confident-looking cross-document mismatch.
        return []
    gap = -0.30
    dp = [[-1e9] * (nb + 1) for _ in range(na + 1)]
    choice = [[None] * (nb + 1) for _ in range(na + 1)]
    dp[0][0] = 0.0
    for i in range(na + 1):
        for j in range(nb + 1):
            base = dp[i][j]
            if base <= -1e8:
                continue
            if i < na and base + gap > dp[i + 1][j]:
                dp[i + 1][j], choice[i + 1][j] = base + gap, (i, j, 1, 0)
            if j < nb and base + gap > dp[i][j + 1]:
                dp[i][j + 1], choice[i][j + 1] = base + gap, (i, j, 0, 1)
            for ac, bc in ((1, 1), (1, 2), (2, 1), (1, 3), (3, 1)):
                if i + ac > na or j + bc > nb:
                    continue
                ua = _span_unit(a, ai0 + i, ac)
                ub = _span_unit(b, bj0 + j, bc)
                sim = _similarity(ua, ub)
                if sim < 0.42:
                    continue
                score = base + (sim - 0.42) * 2.2 - 0.04 * (ac + bc - 2)
                if score > dp[i + ac][j + bc]:
                    dp[i + ac][j + bc] = score
                    choice[i + ac][j + bc] = (i, j, ac, bc)
    pairs = []
    i, j = na, nb
    while i or j:
        ch = choice[i][j]
        if ch is None:
            break
        pi, pj, ac, bc = ch
        if ac and bc:
            pairs.append((ai0 + pi, ac, bj0 + pj, bc, "ordered", _similarity(
                _span_unit(a, ai0 + pi, ac), _span_unit(b, bj0 + pj, bc))))
        i, j = pi, pj
    return list(reversed(pairs))


class _SemanticEncoder:
    """Lazy, shared CPU ONNX sentence encoder; unavailable is non-fatal."""

    def __init__(self):
        self.available = False
        self.error = None
        try:
            import numpy as np
            import onnxruntime as ort
            from tokenizers import Tokenizer

            root = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(__file__)))
            candidates = [
                os.path.join(os.path.dirname(__file__), "models", "all-MiniLM-L6-v2"),
                os.path.join(root, "app", "models", "all-MiniLM-L6-v2"),
            ]
            model_dir = next((p for p in candidates if os.path.isdir(p)), candidates[0])
            model_path = os.path.join(model_dir, "model_quint8_avx2.onnx")
            tokenizer_path = os.path.join(model_dir, "tokenizer.json")
            if not os.path.exists(model_path) or not os.path.exists(tokenizer_path):
                raise FileNotFoundError("bundled semantic model assets are missing")
            self.np = np
            self.tokenizer = Tokenizer.from_file(tokenizer_path)
            self.session = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
            self.inputs = {item.name for item in self.session.get_inputs()}
            self.available = True
        except Exception as exc:  # optional accuracy aid, never a hard dependency
            self.error = str(exc)

    def _chunks(self, text):
        ids = self.tokenizer.encode(text, add_special_tokens=False).ids
        if not ids:
            return []
        chunks = []
        for start in range(0, len(ids), 140):  # 180 tokens, 40 overlap
            piece = ids[start:start + 180]
            chunks.append(self.tokenizer.decode(piece))
            if start + 180 >= len(ids):
                break
        return chunks

    def encode(self, texts):
        vectors = []
        for text in texts:
            chunk_vecs = []
            for chunk in self._chunks(text):
                enc = self.tokenizer.encode(chunk)
                ids = enc.ids[:256]
                attn = enc.attention_mask[:256]
                feed = {
                    "input_ids": self.np.asarray([ids], dtype=self.np.int64),
                    "attention_mask": self.np.asarray([attn], dtype=self.np.int64),
                }
                if "token_type_ids" in self.inputs:
                    feed["token_type_ids"] = self.np.zeros((1, len(ids)), dtype=self.np.int64)
                outputs = self.session.run(None, {k: v for k, v in feed.items() if k in self.inputs})
                sentence = next((o for o in outputs if len(o.shape) == 2 and o.shape[0] == 1), None)
                if sentence is None:
                    token_embeddings = outputs[0]
                    mask = self.np.asarray(attn, dtype=self.np.float32)[None, :, None]
                    sentence = (token_embeddings * mask).sum(axis=1) / self.np.maximum(mask.sum(axis=1), 1e-9)
                vec = sentence[0].astype(self.np.float32)
                vec /= max(float(self.np.linalg.norm(vec)), 1e-9)
                chunk_vecs.append(vec)
            if not chunk_vecs:
                vectors.append(None)
            else:
                vec = self.np.mean(self.np.stack(chunk_vecs), axis=0)
                vec /= max(float(self.np.linalg.norm(vec)), 1e-9)
                vectors.append(vec)
        return vectors


_SEMANTIC = None
_SEMANTIC_LOCK = threading.Lock()


def semantic_encoder():
    global _SEMANTIC
    if _SEMANTIC is None:
        with _SEMANTIC_LOCK:
            if _SEMANTIC is None:
                _SEMANTIC = _SemanticEncoder()
    return _SEMANTIC


def _eligible_move(unit):
    return (unit["kind"] not in ("table", "toc", "header", "footer")
            and len(unit["tokens"]) >= MOVE_MIN_WORDS
            and len(unit["text"]) >= MOVE_MIN_CHARS)


def _candidate_pairs(a_units, b_units, unmatched_a, unmatched_b, semantic_matching):
    """Conservative reciprocal-best move pairing with ambiguity margins."""
    aa = [i for i in unmatched_a if _eligible_move(a_units[i])]
    bb = [j for j in unmatched_b if _eligible_move(b_units[j])]
    if not aa or not bb:
        enc = semantic_encoder() if semantic_matching else None
        return [], enc

    sem = semantic_encoder() if semantic_matching else None
    avec = bvec = None
    if sem and sem.available:
        avec = sem.encode([a_units[i]["text"] for i in aa])
        bvec = sem.encode([b_units[j]["text"] for j in bb])

    scores = {}
    for x, i in enumerate(aa):
        ua = a_units[i]
        for y, j in enumerate(bb):
            ub = b_units[j]
            if not _compatible(ua, ub):
                continue
            ratio = len(ub["tokens"]) / max(1, len(ua["tokens"]))
            if not 0.5 <= ratio <= 2.0:
                continue
            deterministic = _similarity(ua, ub)
            lexical = SequenceMatcher(None, ua["tokens"], ub["tokens"], autojunk=False).ratio()
            semantic = float(avec[x].dot(bvec[y])) if avec and avec[x] is not None and bvec[y] is not None else 0.0
            exact = ua["text"] == ub["text"]
            if exact:
                score, method = 1.0, "moved_exact"
            elif max(deterministic, lexical) >= DETERMINISTIC_MOVE_THRESHOLD:
                score, method = max(deterministic, lexical), "moved_exact"
            elif semantic >= SEMANTIC_THRESHOLD:
                score, method = semantic, "moved_semantic"
            else:
                continue
            scores[(i, j)] = (score, method)

    best_a, best_b = {}, {}
    for i in aa:
        ranked = sorted(((v[0], j, v[1]) for (ii, j), v in scores.items() if ii == i), reverse=True)
        if ranked:
            best_a[i] = (ranked[0], ranked[1][0] if len(ranked) > 1 else -1.0)
    for j in bb:
        ranked = sorted(((v[0], i, v[1]) for (i, jj), v in scores.items() if jj == j), reverse=True)
        if ranked:
            best_b[j] = (ranked[0], ranked[1][0] if len(ranked) > 1 else -1.0)

    out = []
    for i, ((score, j, method), second_a) in best_a.items():
        reverse = best_b.get(j)
        if not reverse or reverse[0][1] != i:
            continue
        second_b = reverse[1]
        # Repeated exact text is not distinctive enough to call a move.
        if (sum(1 for u in a_units if u["text"] == a_units[i]["text"]) > 1
                or sum(1 for u in b_units if u["text"] == b_units[j]["text"]) > 1):
            continue
        if score - max(second_a, second_b) < AMBIGUITY_MARGIN:
            continue
        out.append((i, j, method, round(score, 4)))
    return out, sem


def _equal_pairs(words_a, words_b, aligned, norm):
    pairs = []
    for ai, ac, bj, bc, _, _ in aligned:
        ua = _span_unit(words_a["units"], ai, ac)
        ub = _span_unit(words_b["units"], bj, bc)
        sa = [norm(w["text"]) for w in words_a["words"][ua["start"]:ua["end"]]]
        sb = [norm(w["text"]) for w in words_b["words"][ub["start"]:ub["end"]]]
        sm = SequenceMatcher(None, sa, sb, autojunk=False)
        for match in sm.get_matching_blocks():
            for k in range(match.size):
                pairs.append((ua["start"] + match.a + k, ub["start"] + match.b + k))
    return sorted(set(pairs))


def _opcodes_from_pairs(n_a, n_b, pairs):
    opcodes = []
    i = j = p = 0
    while p < len(pairs):
        pi, pj = pairs[p]
        if pi < i or pj < j:
            p += 1
            continue
        if pi > i or pj > j:
            tag = "replace" if pi > i and pj > j else "delete" if pi > i else "insert"
            opcodes.append((tag, i, pi, j, pj, False))
        ei, ej = pi + 1, pj + 1
        p += 1
        while p < len(pairs) and pairs[p] == (ei, ej):
            ei += 1
            ej += 1
            p += 1
        opcodes.append(("equal", pi, ei, pj, ej, False))
        i, j = ei, ej
    if i < n_a or j < n_b:
        tag = "replace" if i < n_a and j < n_b else "delete" if i < n_a else "insert"
        opcodes.append((tag, i, n_a, j, n_b, False))
    return opcodes


def _mark_move_words(words, unit, pair_id, method, confidence):
    for word in words[unit["start"]:unit["end"]]:
        word["move_pair_id"] = pair_id
        word["match_method"] = method
        word["match_confidence"] = confidence


def _range_unit(words, start, end, norm):
    ws = words[start:end]
    normalized = _text(ws, norm)
    first = ws[0]
    return {
        "start": start, "end": end, "words": ws, "text": normalized,
        "tokens": normalized.split(), "kind": first.get("region_type", "body"),
        "lane": first.get("region_lane", "body"), "page": first["page_num"],
        "x": first["x0"] / max(1.0, first.get("page_width", 1.0)),
        "y": first["y0"] / max(1.0, first.get("page_height", 1.0)),
        "context": "",
    }


def _count_phrase(document_text, phrase):
    if not phrase:
        return 0
    return (" " + document_text + " ").count(" " + phrase + " ")


def _recover_ordered_runs(words_a, words_b, opcodes, norm):
    """Recover edited passages displaced only by pagination/reflow.

    This pass is intentionally position-bound. It prevents a changed header
    or inserted paragraph from turning the following in-order body passage
    into a move, while rejecting genuine relocations whose relative token
    position changed substantially.
    """
    deleted = [_range_unit(words_a, i1, i2, norm)
               for tag, i1, i2, _, _, _ in opcodes if tag == "delete" and i2 > i1]
    inserted = [_range_unit(words_b, j1, j2, norm)
                for tag, _, _, j1, j2, _ in opcodes if tag == "insert" and j2 > j1]
    scores = {}
    for i, a in enumerate(deleted):
        for j, b in enumerate(inserted):
            if not _compatible(a, b):
                continue
            rel_a = a["start"] / max(1, len(words_a))
            rel_b = b["start"] / max(1, len(words_b))
            if abs(rel_a - rel_b) > 0.20:
                continue
            lexical = SequenceMatcher(None, a["tokens"], b["tokens"], autojunk=False).ratio()
            if lexical >= 0.55:
                scores[(i, j)] = lexical
    best_a = {}
    best_b = {}
    for i in range(len(deleted)):
        ranked = sorted(((score, j) for (ii, j), score in scores.items() if ii == i), reverse=True)
        if ranked:
            best_a[i] = (ranked[0], ranked[1][0] if len(ranked) > 1 else -1.0)
    for j in range(len(inserted)):
        ranked = sorted(((score, i) for (i, jj), score in scores.items() if jj == j), reverse=True)
        if ranked:
            best_b[j] = (ranked[0], ranked[1][0] if len(ranked) > 1 else -1.0)

    pairs = []
    for i, ((score, j), second_a) in best_a.items():
        reverse = best_b.get(j)
        if not reverse or reverse[0][1] != i:
            continue
        if score - max(second_a, reverse[1]) < AMBIGUITY_MARGIN:
            continue
        a, b = deleted[i], inserted[j]
        sm = SequenceMatcher(None, a["tokens"], b["tokens"], autojunk=False)
        for match in sm.get_matching_blocks():
            for k in range(match.size):
                pairs.append((a["start"] + match.a + k, b["start"] + match.b + k))
        for w in a["words"] + b["words"]:
            w["match_method"] = "ordered"
            w["match_confidence"] = round(score, 4)
    return pairs


def align_structured(words_a, words_b, options=None):
    """Return difflib-compatible opcodes plus structured engine metadata."""
    options = options or {}
    norm = _normalizer(options)
    units_a = build_units(words_a, options)
    units_b = build_units(words_b, options)
    anchors = _unique_anchors(units_a, units_b)

    aligned = []
    pa = pb = 0
    for ai, bj in anchors:
        aligned.extend(_align_segment(units_a, units_b, pa, ai, pb, bj))
        aligned.append((ai, 1, bj, 1, "ordered", 1.0))
        pa, pb = ai + 1, bj + 1
    aligned.extend(_align_segment(units_a, units_b, pa, len(units_a), pb, len(units_b)))

    used_a = {i for ai, ac, _, _, _, _ in aligned for i in range(ai, ai + ac)}
    used_b = {j for _, _, bj, bc, _, _ in aligned for j in range(bj, bj + bc)}
    unmatched_a = [i for i in range(len(units_a)) if i not in used_a]
    unmatched_b = [j for j in range(len(units_b)) if j not in used_b]
    moves, sem = _candidate_pairs(units_a, units_b, unmatched_a, unmatched_b,
                                  bool(options.get("semantic_matching", True)))
    # A small relative-position shift is pagination/reflow, not a relocation.
    # Leave it for the ordered recovery pass below.
    moves = [m for m in moves
             if abs(units_a[m[0]]["start"] / max(1, len(words_a))
                    - units_b[m[1]]["start"] / max(1, len(words_b))) > 0.12]

    wrapped_a = {"units": units_a, "words": words_a}
    wrapped_b = {"units": units_b, "words": words_b}
    equal = _equal_pairs(wrapped_a, wrapped_b, aligned, norm)
    opcodes = _opcodes_from_pairs(len(words_a), len(words_b), equal)
    recovered = _recover_ordered_runs(words_a, words_b, opcodes, norm)
    if recovered:
        equal = sorted(set(equal + recovered))
        opcodes = _opcodes_from_pairs(len(words_a), len(words_b), equal)

    # A PyMuPDF block can contain several logical paragraphs. Detect moves
    # inside the unmatched word runs too, using the same reciprocal and
    # ambiguity rules as block moves. This replaces the legacy post-hoc
    # matcher without reintroducing duplicate-snippet guesses.
    deleted_runs = [_range_unit(words_a, i1, i2, norm)
                    for tag, i1, i2, _, _, _ in opcodes if tag == "delete" and i2 > i1]
    inserted_runs = [_range_unit(words_b, j1, j2, norm)
                     for tag, _, _, j1, j2, _ in opcodes if tag == "insert" and j2 > j1]
    submoves = []
    if deleted_runs and inserted_runs:
        submoves, sub_sem = _candidate_pairs(
            deleted_runs, inserted_runs, range(len(deleted_runs)), range(len(inserted_runs)),
            bool(options.get("semantic_matching", True)))
        if sem is None:
            sem = sub_sem
        doc_a_text = _text(words_a, norm)
        doc_b_text = _text(words_b, norm)
        submoves = [m for m in submoves
                    if _count_phrase(doc_a_text, deleted_runs[m[0]]["text"]) == 1
                    and _count_phrase(doc_b_text, inserted_runs[m[1]]["text"]) == 1
                    and abs(deleted_runs[m[0]]["start"] / max(1, len(words_a))
                            - inserted_runs[m[1]]["start"] / max(1, len(words_b))) > 0.12]

    move_a_ranges, move_b_ranges = [], []
    for n, (ai, bj, method, confidence) in enumerate(moves):
        uid = f"structured-move-{n}"
        _mark_move_words(words_a, units_a[ai], uid, method, confidence)
        _mark_move_words(words_b, units_b[bj], uid, method, confidence)
        move_a_ranges.append((units_a[ai]["start"], units_a[ai]["end"]))
        move_b_ranges.append((units_b[bj]["start"], units_b[bj]["end"]))
    offset = len(moves)
    for n, (ai, bj, method, confidence) in enumerate(submoves, start=offset):
        uid = f"structured-move-{n}"
        _mark_move_words(words_a, deleted_runs[ai], uid, method, confidence)
        _mark_move_words(words_b, inserted_runs[bj], uid, method, confidence)
        move_a_ranges.append((deleted_runs[ai]["start"], deleted_runs[ai]["end"]))
        move_b_ranges.append((inserted_runs[bj]["start"], inserted_runs[bj]["end"]))

    # A non-monotonic move often occupies both sides of one broad replace
    # gap. Split that gap so each side can be represented and paired as a
    # moved block by the existing change payload builder.
    def split_points(start, end, ranges):
        points = {start, end}
        for s, e in ranges:
            if start < s < end:
                points.add(s)
            if start < e < end:
                points.add(e)
        ordered = sorted(points)
        return list(zip(ordered, ordered[1:]))

    expanded = []
    for tag, i1, i2, j1, j2, moved in opcodes:
        a_overlap = tag == "replace" and any(i1 < e and i2 > s for s, e in move_a_ranges)
        b_overlap = tag == "replace" and any(j1 < e and j2 > s for s, e in move_b_ranges)
        if tag == "replace" and (a_overlap or b_overlap):
            for s0, s1 in split_points(i1, i2, move_a_ranges):
                flag = any(s0 >= ms and s1 <= me for ms, me in move_a_ranges)
                expanded.append(("delete", s0, s1, j1, j1, flag))
            for s0, s1 in split_points(j1, j2, move_b_ranges):
                flag = any(s0 >= ms and s1 <= me for ms, me in move_b_ranges)
                expanded.append(("insert", i2, i2, s0, s1, flag))
        else:
            expanded.append((tag, i1, i2, j1, j2, moved))

    marked = []
    for tag, i1, i2, j1, j2, preset in expanded:
        is_move = ((tag == "delete" and any(i1 >= s and i2 <= e for s, e in move_a_ranges))
                   or (tag == "insert" and any(j1 >= s and j2 <= e for s, e in move_b_ranges))
                   or preset)
        marked.append((tag, i1, i2, j1, j2, is_move))

    for ai, ac, bj, bc, method, confidence in aligned:
        ua, ub = _span_unit(units_a, ai, ac), _span_unit(units_b, bj, bc)
        for w in words_a[ua["start"]:ua["end"]] + words_b[ub["start"]:ub["end"]]:
            w.setdefault("match_method", method)
            w.setdefault("match_confidence", round(confidence, 4))

    return marked, {
        "semantic_model": MODEL_NAME if options.get("semantic_matching", True) else None,
        "semantic_available": bool(sem and sem.available),
        "semantic_error": (sem.error if sem and not sem.available else None),
        "anchors": len(anchors),
        "units": {"a": len(units_a), "b": len(units_b)},
        "moves": len(moves) + len(submoves),
    }
