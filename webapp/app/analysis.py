"""Document element classification and conservative formatting comparison."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from statistics import median

from .diff_engine import merge_line_rects


PAGE_NUMBER_RE = re.compile(
    r"^(?:page|seite)?\s*[-–—]?\s*\d{1,4}\s*[-–—]?\s*(?:(?:of|/|von)\s*\d{1,4})?$",
    re.IGNORECASE,
)
TOC_TITLE_RE = re.compile(r"^(?:table of )?contents$|^index$", re.IGNORECASE)
TOC_LINE_RE = re.compile(r"\.{3,}\s*\d{1,4}$|\s\d{1,4}$")

DEFAULT_COLORS = {
    "added": "#1b7a3d",
    "deleted": "#b3261e",
    "modified": "#b06000",
    "moved": "#1b5fa8",
    "formatting": "#7857b8",
}


def _line_groups(words):
    groups = defaultdict(list)
    for word in words:
        groups[word["line_id"]].append(word)
    return groups


def detect_document_elements(words, doc):
    """Return high-confidence header/footer/page-number lines and TOC pages."""
    groups = _line_groups(words)
    signatures = defaultdict(set)
    line_data = {}
    for line_id, line_words in groups.items():
        page = line_id[0]
        page_h = float(doc[page].rect.height or 1)
        page_w = float(doc[page].rect.width or 1)
        text = " ".join(w["text"] for w in line_words).strip()
        normalized = re.sub(r"\d+", "#", " ".join(text.lower().split()))
        x0 = min(w["x0"] for w in line_words)
        y0 = min(w["y0"] for w in line_words)
        y1 = max(w["y1"] for w in line_words)
        lane = "header" if (y0 + y1) / 2 <= page_h * 0.12 else (
            "footer" if (y0 + y1) / 2 >= page_h * 0.88 else "body"
        )
        signature = (normalized, lane, round(x0 / page_w, 1))
        signatures[signature].add(page)
        line_data[line_id] = (text, lane, signature)

    min_repeat = max(3, math.ceil(doc.page_count * 0.6))
    headers, footers, page_numbers = set(), set(), set()
    for line_id, (text, lane, signature) in line_data.items():
        repeated = len(signatures[signature]) >= min_repeat
        if lane == "header" and repeated:
            headers.add(line_id)
        if lane == "footer" and repeated:
            footers.add(line_id)
        if lane != "body" and PAGE_NUMBER_RE.fullmatch(" ".join(text.split())):
            page_numbers.add(line_id)

    toc_pages = []
    toc_confidence = {}
    for page_num, page in enumerate(doc):
        page_lines = [
            " ".join(w["text"] for w in ws).strip()
            for lid, ws in groups.items() if lid[0] == page_num
        ]
        if not page_lines:
            continue
        title = any(TOC_TITLE_RE.fullmatch(line) for line in page_lines[:5])
        leader_ratio = sum(bool(TOC_LINE_RE.search(line)) for line in page_lines) / len(page_lines)
        try:
            internal_links = sum(1 for link in page.get_links() if link.get("kind") == 1)
        except Exception:
            internal_links = 0
        link_ratio = internal_links / max(1, len(page_lines))
        confidence = min(1.0, (0.45 if title else 0.0) + 0.75 * leader_ratio + 0.5 * link_ratio)
        if confidence >= 0.72:
            toc_pages.append(page_num)
            toc_confidence[str(page_num)] = round(confidence, 3)

    return {
        "headers": headers,
        "footers": footers,
        "page_numbers": page_numbers,
        "toc_pages": toc_pages,
        "toc_confidence": toc_confidence,
    }


def apply_exclusions(words, elements, options, side):
    excluded_lines = set()
    if options.get("ignore_headers", True):
        excluded_lines.update(elements["headers"])
    if options.get("ignore_footers", True):
        excluded_lines.update(elements["footers"])
    if options.get("ignore_page_numbers", True):
        excluded_lines.update(elements["page_numbers"])
    excluded_pages = set(elements["toc_pages"] if options.get("ignore_toc", False) else [])

    manual = (options.get("exclusions") or {}).get(side, {})
    excluded_pages.update(int(page) for page in manual.get("pages", []) if str(page).isdigit())
    regions = manual.get("regions", [])

    def retained(word):
        if word["line_id"] in excluded_lines or word["page_num"] in excluded_pages:
            return False
        cx = (word["x0"] + word["x1"]) / 2
        cy = (word["y0"] + word["y1"]) / 2
        for region in regions:
            if (int(region.get("page", -1)) == word["page_num"]
                    and float(region.get("x0", 0)) <= cx <= float(region.get("x1", 0))
                    and float(region.get("y0", 0)) <= cy <= float(region.get("y1", 0))):
                return False
        return True

    kept = [word for word in words if retained(word)]
    return kept, len(words) - len(kept)


def _side_payload(words):
    if not words:
        return None
    rects = []
    by_page = defaultdict(list)
    for word in words:
        by_page[word["page_num"]].append(word)
    for page, page_words in sorted(by_page.items()):
        for rect in merge_line_rects(page_words):
            rects.append({
                "page": page,
                "x0": round(rect.x0, 2), "y0": round(rect.y0, 2),
                "x1": round(rect.x1, 2), "y1": round(rect.y1, 2),
            })
    return {"page_first": min(by_page), "page_last": max(by_page), "rects": rects}


def _rgb(color):
    color = int(color or 0)
    return ((color >> 16) & 255, (color >> 8) & 255, color & 255)


def _color_distance(a, b):
    ra, ga, ba = _rgb(a)
    rb, gb, bb = _rgb(b)
    return math.sqrt((ra - rb) ** 2 + (ga - gb) ** 2 + (ba - bb) ** 2)


def _style_delta(a, b, size_noise, allow_layout=False):
    deltas = []
    if a.get("font_family") != b.get("font_family"):
        deltas.append({"attribute": "font_family", "before": a.get("font_family"),
                       "after": b.get("font_family")})
    size_a, size_b = float(a.get("font_size") or 0), float(b.get("font_size") or 0)
    size_threshold = max(0.35, size_noise * 4)
    if abs(size_a - size_b) > size_threshold:
        deltas.append({"attribute": "font_size", "before": round(size_a, 2),
                       "after": round(size_b, 2), "unit": "pt"})
    for key in ("bold", "italic", "superscript", "monospace", "underline", "strike"):
        if bool(a.get(key)) != bool(b.get(key)):
            deltas.append({"attribute": key, "before": bool(a.get(key)),
                           "after": bool(b.get(key))})
    if _color_distance(a.get("font_color"), b.get("font_color")) > 18:
        deltas.append({"attribute": "color", "before": "#%06x" % int(a.get("font_color") or 0),
                       "after": "#%06x" % int(b.get("font_color") or 0)})
    # Layout attributes are meaningful only when the complete source line is
    # paired with the same complete target line.  Comparing them on isolated
    # equal words creates false positives whenever surrounding edits reflow a
    # paragraph or a repeated word is associated with another occurrence.
    if allow_layout and a.get("alignment") != b.get("alignment"):
        deltas.append({"attribute": "alignment", "before": a.get("alignment"),
                       "after": b.get("alignment")})
    gap_a, gap_b = float(a.get("word_gap") or 0), float(b.get("word_gap") or 0)
    if allow_layout and abs(gap_a - gap_b) > max(1.5, 0.35 * max(abs(gap_a), abs(gap_b), 1)):
        deltas.append({"attribute": "word_spacing", "before": round(gap_a, 2),
                       "after": round(gap_b, 2), "unit": "pt"})
    char_a, char_b = float(a.get("character_spacing") or 0), float(b.get("character_spacing") or 0)
    if allow_layout and abs(char_a - char_b) > 0.35:
        deltas.append({"attribute": "character_spacing", "before": round(char_a, 2),
                       "after": round(char_b, 2), "unit": "pt"})
    height_a, height_b = float(a.get("line_height") or 0), float(b.get("line_height") or 0)
    if allow_layout and abs(height_a - height_b) > max(0.75, size_noise * 5):
        deltas.append({"attribute": "line_height", "before": round(height_a, 2),
                       "after": round(height_b, 2), "unit": "pt"})
    para_a, para_b = float(a.get("paragraph_spacing") or 0), float(b.get("paragraph_spacing") or 0)
    stable_block = a.get("page_num") == b.get("page_num") and a.get("block_no") == b.get("block_no")
    if allow_layout and stable_block and abs(para_a - para_b) > 2.0:
        deltas.append({"attribute": "paragraph_spacing", "before": round(para_a, 2),
                       "after": round(para_b, 2), "unit": "pt"})
    return deltas


def build_formatting_changes(words_a, words_b, content_changes=None):
    """Compare typography only for text words already paired as equal."""
    excluded_a, excluded_b = set(), set()
    for change in content_changes or []:
        if change.get("type") == "formatting":
            continue
        touched_a = _words_in_payload(words_a, change.get("a"))
        touched_b = _words_in_payload(words_b, change.get("b"))
        blocks_a = {word.get("block_id") for word in touched_a}
        blocks_b = {word.get("block_id") for word in touched_b}
        excluded_a.update(id(word) for word in words_a if word.get("block_id") in blocks_a)
        excluded_b.update(id(word) for word in words_b if word.get("block_id") in blocks_b)
    by_id_b = {word.get("unique_id"): word for word in words_b if word.get("unique_id")}
    pairs = [(word, by_id_b[word["unique_id"]]) for word in words_a
             if word.get("unique_id") in by_id_b
             and id(word) not in excluded_a
             and id(by_id_b[word["unique_id"]]) not in excluded_b
             and not word.get("highlight_color")
             and not by_id_b[word["unique_id"]].get("highlight_color")]
    small_size_deltas = [abs(float(a.get("font_size") or 0) - float(b.get("font_size") or 0))
                         for a, b in pairs]
    near_zero = [delta for delta in small_size_deltas if delta <= 0.35]
    size_noise = median(near_zero) if near_zero else 0.0

    line_text_a = {line_id: " ".join(word["text"] for word in line_words).casefold()
                   for line_id, line_words in _line_groups(words_a).items()}
    line_text_b = {line_id: " ".join(word["text"] for word in line_words).casefold()
                   for line_id, line_words in _line_groups(words_b).items()}
    groups = []
    current = None
    for a, b in pairs:
        allow_layout = line_text_a.get(a["line_id"]) == line_text_b.get(b["line_id"])
        deltas = _style_delta(a, b, size_noise, allow_layout=allow_layout)
        if not deltas:
            current = None
            continue
        signature = tuple(item["attribute"] for item in deltas)
        adjacent = (current and current["signature"] == signature
                    and current["a"][-1]["line_id"] == a["line_id"]
                    and current["b"][-1]["line_id"] == b["line_id"])
        if adjacent:
            current["a"].append(a)
            current["b"].append(b)
            current["deltas"] = deltas
        else:
            current = {"signature": signature, "a": [a], "b": [b], "deltas": deltas}
            groups.append(current)

    changes = []
    for group in groups:
        wa, wb = group["a"], group["b"]
        for word in wa + wb:
            word["highlight_color"] = "purple"
        confidence = min(0.99, 0.9 + 0.02 * len(group["deltas"]))
        changes.append({
            "id": "",
            "type": "formatting",
            "snippet": " ".join(word["text"] for word in wb)[:400],
            "text_a": " ".join(word["text"] for word in wa)[:400],
            "text_b": " ".join(word["text"] for word in wb)[:400],
            "a": _side_payload(wa), "b": _side_payload(wb),
            "anchor_a": {"page": wa[0]["page_num"], "y": round(wa[0]["y0"], 2)},
            "anchor_b": {"page": wb[0]["page_num"], "y": round(wb[0]["y0"], 2)},
            "formatting_deltas": group["deltas"],
            "match_method": "formatting_equal_text",
            "match_confidence": confidence,
            "confidence": confidence,
            "color": DEFAULT_COLORS["formatting"],
            "source": "automatic",
        })
    return changes


def _words_in_payload(words, payload):
    if not payload:
        return []
    rects = payload.get("rects", [])
    selected = []
    for word in words:
        cx, cy = (word["x0"] + word["x1"]) / 2, (word["y0"] + word["y1"]) / 2
        if any(rect["page"] == word["page_num"] and rect["x0"] <= cx <= rect["x1"]
               and rect["y0"] <= cy <= rect["y1"] for rect in rects):
            selected.append(word)
    return selected


def attach_formatting_deltas(changes, words_a, words_b):
    """Attach conservative typography evidence to paired content changes.

    Text association remains authoritative.  Positional pairing here is used
    only to explain an additional, clearly detectable style change.
    """
    for change in changes:
        if change.get("type") not in {"modified", "moved"} or not change.get("a") or not change.get("b"):
            continue
        selected_a = _words_in_payload(words_a, change["a"])
        selected_b = _words_in_payload(words_b, change["b"])
        if not selected_a or not selected_b:
            continue
        ratio = len(selected_a) / len(selected_b)
        if not 0.5 <= ratio <= 2.0:
            continue
        pair_count = min(len(selected_a), len(selected_b))
        deltas = []
        for index in range(pair_count):
            ia = min(len(selected_a) - 1, round(index * (len(selected_a) - 1) / max(1, pair_count - 1)))
            ib = min(len(selected_b) - 1, round(index * (len(selected_b) - 1) / max(1, pair_count - 1)))
            deltas.extend(_style_delta(selected_a[ia], selected_b[ib], 0.0, allow_layout=False))
        unique = {}
        for delta in deltas:
            unique[(delta["attribute"], str(delta.get("before")), str(delta.get("after")))] = delta
        # Require either repetition across the passage or a high-signal
        # family/weight/color difference. This avoids attributing a single
        # extraction anomaly to a wording edit.
        counts = Counter(delta["attribute"] for delta in deltas)
        accepted = [delta for delta in unique.values()
                    if counts[delta["attribute"]] >= 2
                    or delta["attribute"] in {"font_family", "bold", "italic", "color"}]
        if accepted:
            change["formatting_deltas"] = accepted
    return changes


def add_standard_metadata(changes):
    for change in changes:
        change.setdefault("source", "automatic")
        change.setdefault("review_status", "active")
        change.setdefault("confidence", change.get("match_confidence", 1.0))
        change.setdefault("color", DEFAULT_COLORS.get(change.get("type"), "#7857b8"))
    return changes


def counts_for(changes, words_changed=0):
    counts = Counter(change.get("type") for change in changes)
    return {
        "added": counts["added"], "deleted": counts["deleted"],
        "modified": counts["modified"], "moved": counts["moved"],
        "formatting": counts["formatting"], "words_changed": words_changed,
    }
