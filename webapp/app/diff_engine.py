"""
Core PDF diff engine, ported from the desktop app (pdf_viewer_app.py, GPL).

Pipeline:
  extract_words_with_styles(doc)  -> ordered word dicts with page/bbox
  align_words_*(words_a, words_b) -> mutates words in place (unique_id /
                                     highlight_color) and returns opcodes
                                     [(tag, i1, i2, j1, j2, is_moved), ...]
  apply_annotations_to_pdf_pages  -> bakes highlight annotations into a doc
"""

import difflib
import os
import re
import shutil
import subprocess
import tempfile

from collections import defaultdict
from statistics import median

import fitz

from .normalize import norm_token

LINE_TOLERANCE_Y = 3
GIT_TIMEOUT_S = 600


def _font_family(name):
    """Normalize embedded subset / style suffixes without guessing aliases."""
    name = re.sub(r"^[A-Z]{6}\+", "", name or "Unknown")
    name = re.sub(r"(?:[-,](?:Bold|Italic|Oblique|Regular|Roman|Medium|Semibold|Light))+$",
                  "", name, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", name).strip().lower()


def _page_style_spans(page):
    spans = []
    try:
        raw = page.get_text("rawdict")
    except Exception:
        return spans
    for block in raw.get("blocks", []):
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                bbox = span.get("bbox")
                if not bbox:
                    continue
                flags = int(span.get("flags", 0))
                spans.append({
                    "rect": fitz.Rect(bbox),
                    "font_family": _font_family(span.get("font")),
                    "font_name": span.get("font") or "Unknown",
                    "font_size": round(float(span.get("size", 0)), 3),
                    "font_color": int(span.get("color", 0)),
                    "alpha": int(span.get("alpha", 255)),
                    "superscript": bool(flags & 1),
                    "italic": bool(flags & 2),
                    "serif": bool(flags & 4),
                    "monospace": bool(flags & 8),
                    "bold": bool(flags & 16),
                    "character_spacing": _span_character_spacing(span),
                })
    return spans


def _span_character_spacing(span):
    chars = span.get("chars") or []
    gaps = []
    for left, right in zip(chars, chars[1:]):
        try:
            gap = float(right["bbox"][0]) - float(left["bbox"][2])
            if abs(gap) <= 5:
                gaps.append(gap)
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return round(median(gaps), 3) if gaps else 0.0


def _page_text_decorations(page):
    """Horizontal drawing strokes that reliably overlap text baselines/middles."""
    segments = []
    try:
        drawings = page.get_drawings()
    except Exception:
        return segments
    for drawing in drawings:
        for item in drawing.get("items", []):
            try:
                if item[0] == "l":
                    p0, p1 = item[1], item[2]
                    if abs(p0.y - p1.y) <= 1.0 and abs(p1.x - p0.x) >= 2:
                        segments.append((min(p0.x, p1.x), max(p0.x, p1.x), (p0.y + p1.y) / 2))
                elif item[0] == "re":
                    rect = fitz.Rect(item[1])
                    if rect.height <= 2.0 and rect.width >= 2:
                        segments.append((rect.x0, rect.x1, (rect.y0 + rect.y1) / 2))
            except (IndexError, TypeError, AttributeError):
                continue
    return segments


def _text_decoration(segments, x0, y0, x1, y1):
    underline = strike = False
    height = max(1.0, y1 - y0)
    for sx0, sx1, sy in segments:
        overlap = min(x1, sx1) - max(x0, sx0)
        if overlap < max(2.0, (x1 - x0) * 0.35):
            continue
        if abs(sy - y1) <= max(2.2, height * 0.18):
            underline = True
        if abs(sy - (y0 + y1) / 2) <= max(1.8, height * 0.15):
            strike = True
    return underline, strike


def _style_for_rect(spans, rect):
    center = fitz.Point((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2)
    for span in spans:
        if center in span["rect"]:
            return {key: value for key, value in span.items() if key != "rect"}
    best, best_area = None, 0.0
    for span in spans:
        overlap = span["rect"] & rect
        area = max(0.0, overlap.width) * max(0.0, overlap.height)
        if area > best_area:
            best, best_area = span, area
    if best:
        return {key: value for key, value in best.items() if key != "rect"}
    return {
        "font_family": "unknown", "font_name": "Unknown", "font_size": 0.0,
        "font_color": 0, "alpha": 255, "superscript": False,
        "italic": False, "serif": False, "monospace": False, "bold": False,
        "character_spacing": 0.0,
    }


class GitDiffError(Exception):
    """Raised when git diff fails or its output cannot be parsed coherently."""


def _monotonic_alignment(short_pos, long_pos):
    """
    Order-preserving minimal-cost matching of every item in `short_pos`
    to a distinct item in `long_pos` (both sorted, values in [0, 1]).
    Returns [(short_idx, long_idx), ...].
    """
    n, m = len(short_pos), len(long_pos)
    INF = float("inf")
    dp = [[INF] * (m + 1) for _ in range(n + 1)]
    for j in range(m + 1):
        dp[0][j] = 0.0
    for i in range(1, n + 1):
        for j in range(i, m - n + i + 1):
            skip = dp[i][j - 1]
            take = dp[i - 1][j - 1] + abs(short_pos[i - 1] - long_pos[j - 1])
            dp[i][j] = take if take <= skip else skip
    pairs = []
    i, j = n, m
    while i > 0:
        if dp[i][j] == dp[i][j - 1] and j > i:
            j -= 1
        else:
            pairs.append((i - 1, j - 1))
            i -= 1
            j -= 1
    pairs.reverse()
    return pairs


_HYPHEN_CHARS = "-‐‑­"  # hyphen, unicode hyphens, soft hyphen

# column detection (conservative: only clean 2-column layouts reorder)
COLUMN_SPAN_SHARE = 0.55      # blocks wider than this share of the page span it
COLUMN_MIN_GUTTER_PT = 18
COLUMN_MIN_HEIGHT_SHARE = 0.3
COLUMN_MIN_OVERLAP = 0.5


def _order_blocks(block_boxes, page_width):
    """
    Reading-order sort keys for a page's blocks, or None to keep the
    historical (top-left y, x) order. Wide blocks (titles, full-width
    paragraphs) split the page into vertical segments; if a segment's
    narrow blocks form exactly two x-clusters separated by a clear gutter,
    both tall and vertically overlapping, that segment reads left column
    first, then right. Anything else keeps the default order, so
    single-column documents are ordered exactly as before.
    """
    if not block_boxes:
        return None
    spanning = sorted(
        (bno for bno, bb in block_boxes.items()
         if (bb[2] - bb[0]) > COLUMN_SPAN_SHARE * page_width),
        key=lambda bno: (block_boxes[bno][1], block_boxes[bno][0]))

    def segment_of(bb_top):
        return sum(1 for s in spanning if block_boxes[s][3] <= bb_top + 1)

    segments = defaultdict(list)
    for bno, bb in block_boxes.items():
        if bno not in spanning:
            segments[segment_of(bb[1])].append(bno)

    columns = {}   # block_no -> 0 (left) / 1 (right)
    any_columns = False
    for seg_blocks in segments.values():
        if len(seg_blocks) < 2:
            continue
        # merge block x-intervals into clusters (10pt slack)
        intervals = sorted((block_boxes[b][0], block_boxes[b][2], b) for b in seg_blocks)
        clusters = []
        for x0, x1, bno in intervals:
            if clusters and x0 <= clusters[-1]["x1"] + 10:
                clusters[-1]["x1"] = max(clusters[-1]["x1"], x1)
                clusters[-1]["blocks"].append(bno)
            else:
                clusters.append({"x0": x0, "x1": x1, "blocks": [bno]})
        if len(clusters) != 2:
            continue
        if clusters[1]["x0"] - clusters[0]["x1"] < COLUMN_MIN_GUTTER_PT:
            continue
        spans = []
        for c in clusters:
            spans.append((min(block_boxes[b][1] for b in c["blocks"]),
                          max(block_boxes[b][3] for b in c["blocks"])))
        heights = [y1 - y0 for y0, y1 in spans]
        seg_h = max(s[1] for s in spans) - min(s[0] for s in spans)
        if seg_h <= 0 or min(heights) < COLUMN_MIN_HEIGHT_SHARE * seg_h:
            continue
        overlap = min(spans[0][1], spans[1][1]) - max(spans[0][0], spans[1][0])
        if overlap < COLUMN_MIN_OVERLAP * min(heights):
            continue
        for col, c in enumerate(clusters):
            for b in c["blocks"]:
                columns[b] = col
        any_columns = True

    if not any_columns:
        return None

    keys = {}
    for bno, bb in block_boxes.items():
        if bno in spanning:
            keys[bno] = (segment_of(bb[1]), 2, bb[1], bb[0])
        else:
            keys[bno] = (segment_of(bb[1]), columns.get(bno, 0), bb[1], bb[0])
    return keys


def _join_hyphenated(all_words_data):
    """
    Joins words split across line ends ("compa-" + "rison" -> "comparison")
    so pure reflow stops producing false diffs. Conservative: the fragment
    must end the line with a hyphen, the continuation must start the next
    line on the same page with a lowercase letter. The merged word keeps the
    first fragment's bbox and carries the continuation's bbox in
    "extra_frags" (same page), which merge_line_rects expands.
    """
    out = []
    i = 0
    while i < len(all_words_data):
        w = all_words_data[i]
        nxt = all_words_data[i + 1] if i + 1 < len(all_words_data) else None
        if (nxt is not None
                and len(w["text"]) > 1
                and w["text"][-1] in _HYPHEN_CHARS
                and w["line_id"] != nxt["line_id"]
                and w["page_num"] == nxt["page_num"]
                and nxt["text"][:1].islower()):
            merged = dict(w)
            merged["text"] = w["text"][:-1] + nxt["text"]
            merged["extra_frags"] = [{"x0": nxt["x0"], "y0": nxt["y0"],
                                      "x1": nxt["x1"], "y1": nxt["y1"]}]
            out.append(merged)
            i += 2
        else:
            out.append(w)
            i += 1
    return out


def extract_words_with_styles(pdf_document, ignore_ligatures=False, dehyphenate=False):
    """
    Extracts all words from a PyMuPDF document with their coordinates,
    ordered by block reading order then line then x. Calls remove_rotation()
    on every page, so the document's geometry is normalized as a side effect
    (render pages from this same document, or from a copy saved after this).
    """
    all_words_data = []

    for page_num, page in enumerate(pdf_document):
        page.remove_rotation()
        style_spans = _page_style_spans(page)
        decorations = _page_text_decorations(page)
        if ignore_ligatures:
            words_data = page.get_text("words", flags=0)
        else:
            words_data = page.get_text("words")
        table_boxes = []
        try:
            # find_tables() is deliberately gated: running its geometric
            # detector on every prose-only page dominates 400-500 page jobs.
            # Ruled tables expose multiple vector drawing paths, while plain
            # text pages normally expose none.
            drawings = page.get_drawings()
            if len(drawings) >= 4:
                table_boxes = [fitz.Rect(table.bbox) for table in page.find_tables().tables]
        except Exception:
            # Vector-free and unusually complex pages may not support table
            # discovery. Structured-v3 falls back to conservative line/column
            # heuristics in that case.
            table_boxes = []
        top_left_in_block = dict()
        block_boxes = dict()

        grouped_lines = []
        for word_info in words_data:
            x0, y0, x1, y1, word_text, block_no, _, _ = word_info[:8]
            word_center_y = (y0 + y1) / 2
            added_to_existing_line = False

            if block_no not in top_left_in_block:
                top_left_in_block[block_no] = x0, y0
                block_boxes[block_no] = [x0, y0, x1, y1]
            else:
                if y0 < top_left_in_block[block_no][1] or (
                    y0 == top_left_in_block[block_no][1] and x0 < top_left_in_block[block_no][0]
                ):
                    top_left_in_block[block_no] = x0, y0
                bb = block_boxes[block_no]
                bb[0] = min(bb[0], x0)
                bb[1] = min(bb[1], y0)
                bb[2] = max(bb[2], x1)
                bb[3] = max(bb[3], y1)

            for line_group in grouped_lines:
                if abs(line_group['y_center'] - word_center_y) < LINE_TOLERANCE_Y and line_group['block_no'] == block_no:
                    line_group['words'].append(word_info)
                    line_group['y_center'] = sum((w[1] + w[3]) / 2 for w in line_group['words']) / len(line_group['words'])
                    added_to_existing_line = True
                    break

            if not added_to_existing_line:
                grouped_lines.append({
                    'y_center': word_center_y,
                    'words': [word_info],
                    'block_no': block_no,
                })

        block_keys = _order_blocks(block_boxes, page.rect.width)
        if block_keys is None:
            # historical order: block top-left (y, x), then line y
            grouped_lines.sort(key=lambda lg: (
                top_left_in_block[lg['block_no']][1],
                top_left_in_block[lg['block_no']][0],
                lg['y_center'],
            ))
        else:
            # column-aware order: left column before right within a segment
            grouped_lines.sort(key=lambda lg: block_keys[lg['block_no']] + (lg['y_center'],))

        block_spacing = {}
        for block_no, box in block_boxes.items():
            prior_bottoms = []
            width = max(1.0, box[2] - box[0])
            for other_no, other in block_boxes.items():
                if other_no == block_no or other[3] > box[1] + 0.5:
                    continue
                overlap = min(box[2], other[2]) - max(box[0], other[0])
                if overlap >= min(width, max(1.0, other[2] - other[0])) * 0.3:
                    prior_bottoms.append(other[3])
            block_spacing[block_no] = round(max(0.0, box[1] - max(prior_bottoms)), 3) if prior_bottoms else 0.0

        for line_idx, line_group in enumerate(grouped_lines):
            line_group['words'].sort(key=lambda w: w[0])
            previous_x1 = None
            line_x0 = min(w[0] for w in line_group['words'])
            line_x1 = max(w[2] for w in line_group['words'])
            left_margin = line_x0
            right_margin = page.rect.width - line_x1
            if abs(left_margin - right_margin) <= max(4, page.rect.width * 0.015):
                alignment = "center"
            elif right_margin <= max(4, page.rect.width * 0.015):
                alignment = "right"
            else:
                alignment = "left"
            for word_info in line_group['words']:
                x0, y0, x1, y1, word_text, block_no, _, _ = word_info[:8]
                center = fitz.Point((x0 + x1) / 2, (y0 + y1) / 2)
                table_no = next((n for n, box in enumerate(table_boxes) if center in box), None)
                style = _style_for_rect(style_spans, fitz.Rect(x0, y0, x1, y1))
                underline, strike = _text_decoration(decorations, x0, y0, x1, y1)
                all_words_data.append({
                    "text": word_text,
                    "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "page_num": page_num,
                    "line_id": (page_num, line_idx),
                    # Keep the PDF's structural identity.  The legacy global
                    # matcher ignored this information; structured-v3 groups
                    # words into layout-aware comparison units with it.
                    "block_no": block_no,
                    "block_id": (page_num, block_no),
                    "page_width": page.rect.width,
                    "page_height": page.rect.height,
                    "table_id": ((page_num, table_no) if table_no is not None else None),
                    **style,
                    "underline": underline,
                    "strike": strike,
                    "alignment": alignment,
                    "word_gap": round(max(0.0, x0 - previous_x1), 3) if previous_x1 is not None else 0.0,
                    "line_height": round(y1 - y0, 3),
                    "paragraph_spacing": block_spacing.get(block_no, 0.0),
                    "unique_id": None,
                    "highlight_color": None,
                })
                previous_x1 = x1
    if dehyphenate:
        all_words_data = _join_hyphenated(all_words_data)
    return all_words_data


# a line signature must appear on more than this share of pages to count
# as page furniture (headers/footers); small docs also need > 3 pages
FURNITURE_PAGE_SHARE = 0.6
_PAGE_NUM_RE = re.compile(
    r"(?:page|seite)?\s*[-–—]?\s*\d{1,4}\s*[-–—]?\s*(?:(?:of|/|von)\s*\d{1,4})?")


def detect_repeating_lines(words, page_count, page_heights):
    """
    Finds page furniture: lines whose (digit-masked text, y-band, x-band)
    signature repeats on most pages — running headers, footers, "Page N of
    M" — plus page-number-like lines in the top/bottom 10% of the page.
    Returns the set of line_ids to exclude from comparison.
    """
    lines = defaultdict(list)
    for w in words:
        lines[w["line_id"]].append(w)

    sigs = {}
    sig_pages = defaultdict(set)
    margin_pos_pages = defaultdict(set)
    for lid, ws in lines.items():
        text = " ".join(norm_token(w["text"], case_insensitive=True) for w in ws)
        text = re.sub(r"\d+", "#", text)
        sig = (text,
               int(min(w["y0"] for w in ws) // 20),
               int(min(w["x0"] for w in ws) // 40))
        sigs[lid] = sig
        sig_pages[sig].add(lid[0])
        page_h = page_heights[lid[0]] or 1
        y_mid = (min(w["y0"] for w in ws) + max(w["y1"] for w in ws)) / 2
        if y_mid <= 0.07 * page_h or y_mid >= 0.93 * page_h:
            lane = "top" if y_mid <= 0.07 * page_h else "bottom"
            pos_sig = (lane, int(y_mid // 8), int(min(w["x0"] for w in ws) // 40))
            margin_pos_pages[pos_sig].add(lid[0])

    threshold = max(3, FURNITURE_PAGE_SHARE * page_count)
    furniture = {lid for lid, sig in sigs.items() if len(sig_pages[sig]) > threshold}
    # Revision-dependent running headers may have different text while
    # occupying the same physical slot on almost every page. Their repeated
    # margin position is sufficient evidence when furniture suppression is
    # explicitly enabled.
    for lid, ws in lines.items():
        page_h = page_heights[lid[0]] or 1
        y_mid = (min(w["y0"] for w in ws) + max(w["y1"] for w in ws)) / 2
        if y_mid <= 0.07 * page_h or y_mid >= 0.93 * page_h:
            lane = "top" if y_mid <= 0.07 * page_h else "bottom"
            pos_sig = (lane, int(y_mid // 8), int(min(w["x0"] for w in ws) // 40))
            if len(margin_pos_pages[pos_sig]) > threshold:
                furniture.add(lid)

    for lid, ws in lines.items():
        if lid in furniture or len(ws) > 5:
            continue
        text = " ".join(w["text"] for w in ws).strip().lower()
        if not any(ch.isdigit() for ch in text):
            continue
        page_h = page_heights[lid[0]] or 1
        y_mid = (min(w["y0"] for w in ws) + max(w["y1"] for w in ws)) / 2
        if (y_mid < 0.1 * page_h or y_mid > 0.9 * page_h) and _PAGE_NUM_RE.fullmatch(text):
            furniture.add(lid)
    return furniture


def helper_case_quotes(words_data1, words_data2, case_insensitive, ignore_quotes,
                       ignore_numbers=False):
    a_compare = [norm_token(w["text"], case_insensitive=case_insensitive,
                            fold_quotes=ignore_quotes, fold_numbers=ignore_numbers)
                 for w in words_data1]
    b_compare = [norm_token(w["text"], case_insensitive=case_insensitive,
                            fold_quotes=ignore_quotes, fold_numbers=ignore_numbers)
                 for w in words_data2]
    return a_compare, b_compare


class GitSequenceMatcher:
    """
    difflib-compatible matcher backed by `git diff --no-index --color-moved`.
    Yields 6-tuple opcodes (tag, i1, i2, j1, j2, is_moved).
    """

    def __init__(self, a, b):
        self.a = a
        self.b = b
        self.temp_dir = None

    def _create_temp_files(self):
        self.temp_dir = tempfile.mkdtemp(prefix="pdfdiff-")
        path_a = os.path.join(self.temp_dir, "a.txt")
        path_b = os.path.join(self.temp_dir, "b.txt")
        # repr() keeps each word on one line (newlines escaped), which the
        # line<->word index mapping depends on.
        with open(path_a, 'w', encoding='utf-8') as f_a:
            for item in self.a:
                f_a.write(repr(item) + '\n')
        with open(path_b, 'w', encoding='utf-8') as f_b:
            for item in self.b:
                f_b.write(repr(item) + '\n')
        return path_a, path_b

    def _cleanup_temp_files(self):
        if self.temp_dir:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None

    def get_opcodes(self):
        path_a, path_b = self._create_temp_files()
        try:
            command = [
                'git',
                '--no-pager',
                'diff',
                '--no-index',
                '--no-ext-diff',
                '--diff-algorithm=histogram',
                '--color=always',
                '--color-moved',
                '--unified=99999999',
                path_a,
                path_b,
            ]
            # Neutralize user/system git config so custom diff colors or
            # algorithms cannot break the ANSI parsing below.
            env = dict(os.environ)
            env.update({
                'GIT_CONFIG_GLOBAL': os.devnull,
                'GIT_CONFIG_SYSTEM': os.devnull,
                'GIT_CONFIG_NOSYSTEM': '1',
                'GIT_PAGER': 'cat',
            })
            try:
                process = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    env=env,
                    timeout=GIT_TIMEOUT_S,
                )
            except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
                raise GitDiffError(f"git diff failed to run: {e}") from e

            diff_output = process.stdout

            if process.returncode == 0 and not diff_output.strip():
                # identical files: git returns 0 with empty stdout
                num_lines = len(self.a)
                return [('equal', 0, num_lines, 0, num_lines, False)]
            if process.returncode not in (0, 1):
                raise GitDiffError(f"git diff exited with {process.returncode}: {process.stderr[:500]}")

            COLOR_RED_FG = r'\x1b\[31m'            # deletions
            COLOR_GREEN_FG = r'\x1b\[32m'          # insertions
            COLOR_BOLD_MAGENTA_FG = r'\x1b\[1;35m' # deletions (move)
            COLOR_BLUE_FG = r'\x1b\[1;34m'         # deletions (move)
            COLOR_BOLD_CYAN_FG = r'\x1b\[1;36m'    # insertions (move)
            COLOR_BOLD_YELLOW_FG = r'\x1b\[1;33m'  # insertions (move)
            COLOR_RED_BG = r'\x1b\[41m'

            current_a_idx = 0
            current_b_idx = 0

            lines = diff_output.splitlines()
            in_hunk = False

            # (internal_tag, content, a_start, a_end, b_start, b_end)
            granular_changes = []

            for line in lines:
                line_without_ansi = re.sub(r'\x1b\[[0-9;]*m', '', line)

                if line.startswith('\x1b[1mdiff --git') or line_without_ansi.startswith('diff --git'):
                    in_hunk = True
                    continue
                if not in_hunk:
                    continue

                if line_without_ansi.strip().startswith('index ') or \
                   line_without_ansi.strip().startswith('--- ') or \
                   line_without_ansi.strip().startswith('+++ '):
                    continue

                if line_without_ansi.strip().startswith('@@'):
                    match = re.match(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', line_without_ansi.strip())
                    if match:
                        current_a_idx = int(match.group(1)) - 1
                        current_b_idx = int(match.group(3)) - 1
                    continue

                tag = None
                content_to_match = ''

                if re.search(f'^{COLOR_BOLD_MAGENTA_FG}-', line) or re.search(f'^{COLOR_BLUE_FG}-', line):
                    tag = 'moved_delete'
                    content_to_match = line_without_ansi[1:].strip()
                elif re.search(f'^{COLOR_BOLD_CYAN_FG}\\+', line) or re.search(f'^{COLOR_BOLD_YELLOW_FG}\\+', line) or line.strip().endswith(f'{COLOR_RED_BG}'):
                    tag = 'moved_insert'
                    content_to_match = line_without_ansi[1:].strip()
                elif re.search(f'^{COLOR_RED_FG}-', line):
                    tag = 'delete'
                    content_to_match = line_without_ansi[1:].strip()
                elif re.search(f'^{COLOR_GREEN_FG}\\+', line):
                    tag = 'insert'
                    content_to_match = line_without_ansi[1:].strip()
                elif line_without_ansi.startswith(' '):
                    tag = 'equal'
                    content_to_match = line_without_ansi[1:].strip()
                else:
                    continue

                if tag and content_to_match:
                    if tag == 'delete' or tag == 'moved_delete':
                        granular_changes.append((tag, content_to_match, current_a_idx, current_a_idx + 1, current_b_idx, current_b_idx))
                        current_a_idx += 1
                    elif tag == 'insert' or tag == 'moved_insert':
                        granular_changes.append((tag, content_to_match, current_a_idx, current_a_idx, current_b_idx, current_b_idx + 1))
                        current_b_idx += 1
                    elif tag == 'equal':
                        granular_changes.append((tag, content_to_match, current_a_idx, current_a_idx + 1, current_b_idx, current_b_idx + 1))
                        current_a_idx += 1
                        current_b_idx += 1

            # --- Move detection: pair moved_delete/moved_insert with equal content ---
            moved_candidates = {}
            for idx, (g_tag, g_content, g_a1, g_a2, g_b1, g_b2) in enumerate(granular_changes):
                if g_tag in ['moved_delete', 'moved_insert']:
                    moved_candidates.setdefault(g_content, []).append((g_a1, g_b1, g_tag, idx))

            # Pair by closest relative document position (order-preserving),
            # so repeated strings (boilerplate, headings) pair with the
            # matching copy instead of the first free one.
            is_moved_flags = {}
            len_a = max(1, len(self.a))
            len_b = max(1, len(self.b))
            for content, candidates in moved_candidates.items():
                deletes = [c for c in candidates if c[2] == 'moved_delete']
                inserts = [c for c in candidates if c[2] == 'moved_insert']
                if not deletes or not inserts:
                    continue
                d_pos = [c[0] / len_a for c in deletes]
                i_pos = [c[1] / len_b for c in inserts]
                if len(deletes) <= len(inserts):
                    matched = [(deletes[si][3], inserts[li][3])
                               for si, li in _monotonic_alignment(d_pos, i_pos)]
                else:
                    matched = [(deletes[li][3], inserts[si][3])
                               for si, li in _monotonic_alignment(i_pos, d_pos)]
                for d_idx, i_idx in matched:
                    is_moved_flags[d_idx] = True
                    is_moved_flags[i_idx] = True

            # --- Consolidation into difflib-style opcodes (with is_moved flag) ---
            final_opcodes_pre_replace = []
            current_tag = None
            current_i1, current_i2, current_j1, current_j2 = -1, -1, -1, -1
            current_is_moved_flag = False

            for idx, (g_tag, g_content, g_a1, g_a2, g_b1, g_b2) in enumerate(granular_changes):
                actual_tag = g_tag
                if actual_tag in ['moved_delete', 'moved_insert']:
                    actual_tag = 'delete' if g_tag == 'moved_delete' else 'insert'

                is_moved_for_this_item = is_moved_flags.get(idx, False)

                if current_tag is None:
                    current_tag = actual_tag
                    current_i1, current_i2 = g_a1, g_a2
                    current_j1, current_j2 = g_b1, g_b2
                    current_is_moved_flag = is_moved_for_this_item
                    continue

                can_extend = False
                if actual_tag == current_tag and is_moved_for_this_item == current_is_moved_flag:
                    if actual_tag == 'equal':
                        if g_a1 == current_i2 and g_b1 == current_j2:
                            can_extend = True
                    elif actual_tag == 'delete':
                        if g_a1 == current_i2:
                            can_extend = True
                    elif actual_tag == 'insert':
                        if g_b1 == current_j2:
                            can_extend = True

                if can_extend:
                    current_i2 = g_a2
                    current_j2 = g_b2
                else:
                    final_opcodes_pre_replace.append((current_tag, current_i1, current_i2, current_j1, current_j2, current_is_moved_flag))
                    current_tag = actual_tag
                    current_i1, current_i2 = g_a1, g_a2
                    current_j1, current_j2 = g_b1, g_b2
                    current_is_moved_flag = is_moved_for_this_item

            if current_tag is not None:
                final_opcodes_pre_replace.append((current_tag, current_i1, current_i2, current_j1, current_j2, current_is_moved_flag))

            # --- Merge adjacent non-moved delete+insert into 'replace' ---
            consolidated_opcodes = []
            i = 0
            while i < len(final_opcodes_pre_replace):
                current_op = final_opcodes_pre_replace[i]
                tag, i1, i2, j1, j2, is_moved = current_op

                if (tag == 'delete' and not is_moved) and i + 1 < len(final_opcodes_pre_replace):
                    next_op = final_opcodes_pre_replace[i + 1]
                    next_tag, next_i1, next_i2, next_j1, next_j2, next_is_moved = next_op
                    if (next_tag == 'insert' and not next_is_moved) and i2 == next_i1 and j2 == next_j1:
                        consolidated_opcodes.append(('replace', i1, i2, j1, next_j2, False))
                        i += 2
                        continue

                consolidated_opcodes.append(current_op)
                i += 1

            opcodes = sorted(consolidated_opcodes, key=lambda x: (x[1], x[3]))
            return opcodes
        finally:
            self._cleanup_temp_files()


def _apply_opcodes(words_data1, words_data2, opcodes):
    """
    Walks opcodes with running counters (mirroring the original desktop
    logic) and assigns unique_id / highlight_color in place. Raises
    GitDiffError if the opcode walk does not consume both sequences exactly.
    """
    common_word_id_counter = 0
    idx1_current = 0
    idx2_current = 0
    for tag, i1, i2, j1, j2, is_moved in opcodes:
        if tag == 'equal':
            for k in range(i2 - i1):
                common_id = f"common-word-{common_word_id_counter}"
                words_data1[idx1_current + k]["unique_id"] = common_id
                words_data2[idx2_current + k]["unique_id"] = common_id
                words_data1[idx1_current + k]["highlight_color"] = None
                words_data2[idx2_current + k]["highlight_color"] = None
                common_word_id_counter += 1
            idx1_current += (i2 - i1)
            idx2_current += (j2 - j1)
        elif tag == 'delete':
            color = "blue" if is_moved else "red"
            for k in range(i2 - i1):
                words_data1[idx1_current + k]["unique_id"] = None
                words_data1[idx1_current + k]["highlight_color"] = color
            idx1_current += (i2 - i1)
        elif tag == 'insert':
            color = "blue" if is_moved else "green"
            for k in range(j2 - j1):
                words_data2[idx2_current + k]["unique_id"] = None
                words_data2[idx2_current + k]["highlight_color"] = color
            idx2_current += (j2 - j1)
        elif tag == 'replace':
            for k in range(i2 - i1):
                words_data1[idx1_current + k]["unique_id"] = None
                words_data1[idx1_current + k]["highlight_color"] = "orange"
            for k in range(j2 - j1):
                words_data2[idx2_current + k]["unique_id"] = None
                words_data2[idx2_current + k]["highlight_color"] = "orange"
            idx1_current += (i2 - i1)
            idx2_current += (j2 - j1)
    if idx1_current != len(words_data1) or idx2_current != len(words_data2):
        raise GitDiffError(
            f"opcode walk desynchronized: consumed {idx1_current}/{len(words_data1)} "
            f"and {idx2_current}/{len(words_data2)} words"
        )


def align_words_with_difflib(words_data1, words_data2, case_insensitive=False, ignore_quotes=False,
                             ignore_numbers=False):
    a_compare, b_compare = helper_case_quotes(words_data1, words_data2, case_insensitive,
                                              ignore_quotes, ignore_numbers)
    s = difflib.SequenceMatcher(None, a_compare, b_compare, autojunk=False)
    opcodes = [(tag, i1, i2, j1, j2, False) for tag, i1, i2, j1, j2 in s.get_opcodes()]
    _apply_opcodes(words_data1, words_data2, opcodes)
    return opcodes


def align_words_with_git_diff(words_data1, words_data2, case_insensitive=False, ignore_quotes=False,
                              ignore_numbers=False):
    a_compare, b_compare = helper_case_quotes(words_data1, words_data2, case_insensitive,
                                              ignore_quotes, ignore_numbers)
    s = GitSequenceMatcher(a_compare, b_compare)
    opcodes = s.get_opcodes()
    _apply_opcodes(words_data1, words_data2, opcodes)
    return opcodes


def git_self_test():
    """
    Verifies that git is present and its colored diff output parses into
    sane opcodes. Returns True if the git path is usable.
    """
    try:
        subprocess.run(['git', '--version'], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except Exception:
        return False
    try:
        a = ["alpha", "bravo", "charlie", "delta", "echo"]
        b = ["alpha", "xray", "charlie", "delta", "echo", "foxtrot"]
        opcodes = GitSequenceMatcher(a, b).get_opcodes()
        tags = {op[0] for op in opcodes}
        if 'equal' not in tags or not ({'replace'} & tags or {'delete', 'insert'} & tags):
            return False
        # the opcode walk must consume both sequences exactly
        wa = [{"text": w, "unique_id": None, "highlight_color": None} for w in a]
        wb = [{"text": w, "unique_id": None, "highlight_color": None} for w in b]
        _apply_opcodes(wa, wb, opcodes)
        return True
    except GitDiffError:
        return False


def merge_line_rects(words):
    """
    Merges word rects that sit on the same visual line into wider rects.
    `words` must all be on the same page and in reading order.
    Returns a list of fitz.Rect.
    """
    if not words:
        return []
    rects = []
    for w in words:
        rects.append(fitz.Rect(w["x0"], w["y0"], w["x1"], w["y1"]))
        # continuation boxes of dehyphenated words (always on the same page)
        for f in w.get("extra_frags", ()):
            rects.append(fitz.Rect(f["x0"], f["y0"], f["x1"], f["y1"]))
    merged = []
    current = rects[0]
    for next_rect in rects[1:]:
        y_tolerance = 10
        x_tolerance = 10
        if (abs(current.y0 - next_rect.y0) < y_tolerance and
                abs(current.y1 - next_rect.y1) < y_tolerance and
                next_rect.x0 <= current.x1 + x_tolerance):
            current = current | next_rect
        else:
            merged.append(current)
            current = next_rect
    merged.append(current)
    return merged


def _char_spans_to_rects(page, word, spans):
    """
    Rects covering the given char spans of a word. Uses per-char boxes from
    rawdict when they line up with the word text, otherwise splits the word
    bbox proportionally.
    """
    text = word["text"]
    boxes = None
    try:
        clip = fitz.Rect(word["x0"] - 0.5, word["y0"] - 0.5,
                         word["x1"] + 0.5, word["y1"] + 0.5)
        chars = [ch
                 for block in page.get_text("rawdict", clip=clip).get("blocks", [])
                 for line in block.get("lines", [])
                 for span in line.get("spans", [])
                 for ch in span.get("chars", [])]
        if "".join(c["c"] for c in chars) == text:
            boxes = [fitz.Rect(c["bbox"]) for c in chars]
    except Exception:
        boxes = None

    rects = []
    for s, e in spans:
        if boxes and e <= len(boxes):
            r = fitz.Rect(boxes[s])
            for b in boxes[s + 1:e]:
                r |= b
        else:
            step = (word["x1"] - word["x0"]) / max(1, len(text))
            r = fitz.Rect(word["x0"] + s * step, word["y0"],
                          word["x0"] + e * step, word["y1"])
        rects.append(r)
    return rects


def compute_emph_rects(pdf_document, words_data):
    """
    Resolves the changed-char spans that the inline diff recorded on word
    dicts (word["_emph"]) into page rects for the emphasis overlays.
    Consumes the private keys. Returns [{page, x0, y0, x1, y1}, ...].
    """
    by_page = defaultdict(list)
    for w in words_data:
        spans = w.pop("_emph", None)
        # dehyphenated merged words span two lines; skip their char boxes
        if spans and not w.get("extra_frags"):
            by_page[w["page_num"]].append((w, spans))
    out = []
    for page_num, items in sorted(by_page.items()):
        page = pdf_document.load_page(page_num)
        for w, spans in items:
            for r in _char_spans_to_rects(page, w, spans):
                out.append({"page": page_num,
                            "x0": round(r.x0, 2), "y0": round(r.y0, 2),
                            "x1": round(r.x1, 2), "y1": round(r.y1, 2)})
    return out


def apply_annotations_to_pdf_pages(pdf_document, words_data):
    """Bakes translucent highlight annotations into the document."""
    if not pdf_document or pdf_document.is_closed:
        return
    words_by_page = defaultdict(list)
    for word in words_data:
        if word["highlight_color"]:
            words_by_page[word["page_num"]].append(word)
    color_map = {
        "red": (1.0, 0.0, 0.0),
        "green": (0.0, 1.0, 0.0),
        "blue": (0.0, 0.5, 1.0),
        "orange": (1.0, 0.6, 0.0),
        "purple": (0.48, 0.34, 0.72),
    }
    for page_num in range(pdf_document.page_count):
        page = pdf_document.load_page(page_num)
        annotations_to_delete = [
            annot for annot in page.annots()
            if annot.type[0] == fitz.PDF_ANNOT_HIGHLIGHT and annot.info.get("title") == "PDFComparer"
        ]
        for annot in annotations_to_delete:
            try:
                page.delete_annot(annot)
            except Exception:
                pass
        page_words = words_by_page[page_num]
        if not page_words:
            continue
        by_color = defaultdict(list)
        for word in page_words:
            by_color[word["highlight_color"]].append(word)
        for color, color_words in by_color.items():
            for merged_rect in merge_line_rects(color_words):
                try:
                    annot = page.add_highlight_annot(merged_rect)
                    annot.set_colors(stroke=color_map.get(color, (0.0, 0.0, 0.0)))
                    annot.set_opacity(0.3)
                    annot.set_info(title="PDFComparer")
                    annot.update()
                except Exception:
                    pass


def align_words(words_data1, words_data2, case_insensitive=False, ignore_quotes=False,
                ignore_numbers=False, use_git=True, engine="structured",
                semantic_matching=True):
    """
    Aligns the two word sequences, preferring git (move detection) and
    falling back to difflib on any git failure.
    Returns (opcodes, engine_used, engine_error) where engine_error is the
    git failure text when the difflib fallback had to be used.
    """
    if engine == "structured":
        from .structured_diff import align_structured
        options = {
            "case_insensitive": case_insensitive,
            "ignore_quotes": ignore_quotes,
            "ignore_numbers": ignore_numbers,
            "semantic_matching": semantic_matching,
        }
        opcodes, metadata = align_structured(words_data1, words_data2, options)
        _apply_opcodes(words_data1, words_data2, opcodes)
        return opcodes, "structured-v3", metadata

    engine_error = None
    if use_git:
        try:
            return (align_words_with_git_diff(words_data1, words_data2, case_insensitive,
                                              ignore_quotes, ignore_numbers), "git", None)
        except GitDiffError as e:
            engine_error = str(e)
            for w in words_data1 + words_data2:
                w["unique_id"] = None
                w["highlight_color"] = None
    return (align_words_with_difflib(words_data1, words_data2, case_insensitive,
                                     ignore_quotes, ignore_numbers), "difflib", engine_error)


if __name__ == "__main__":
    # Smoke test: python -m app.diff_engine a.pdf b.pdf
    import sys
    import time
    if len(sys.argv) != 3:
        print("usage: python -m app.diff_engine original.pdf modified.pdf")
        sys.exit(1)
    print("git self-test:", "OK" if git_self_test() else "FAILED (difflib fallback)")
    t0 = time.time()
    doc_a, doc_b = fitz.open(sys.argv[1]), fitz.open(sys.argv[2])
    wa = extract_words_with_styles(doc_a)
    wb = extract_words_with_styles(doc_b)
    print(f"extracted {len(wa)} + {len(wb)} words in {time.time()-t0:.1f}s")
    t0 = time.time()
    opcodes, engine, _ = align_words(wa, wb, use_git=git_self_test())
    changed = sum(1 for w in wa + wb if w["highlight_color"])
    print(f"aligned via {engine} in {time.time()-t0:.1f}s: "
          f"{len(opcodes)} opcodes, {changed} highlighted words")
