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
import sys
import tempfile

from collections import defaultdict

import fitz

LINE_TOLERANCE_Y = 3
GIT_TIMEOUT_S = 600


def _resolve_git_exe():
    """
    Git binary lookup order: PDFDIFF_GIT env var, a git bundled into a
    PyInstaller executable (vendor/git at build time -> git/ in the bundle),
    then PATH.
    """
    env_git = os.environ.get("PDFDIFF_GIT")
    if env_git and os.path.isfile(env_git):
        return env_git
    bundle_base = getattr(sys, "_MEIPASS", None)
    if bundle_base:
        for rel in ("git/bin/git", "git/git",
                    "git/cmd/git.exe", "git/bin/git.exe", "git/mingw64/bin/git.exe"):
            cand = os.path.join(bundle_base, rel)
            if os.path.isfile(cand):
                return cand
    return shutil.which("git") or "git"


GIT_EXE = _resolve_git_exe()


class GitDiffError(Exception):
    """Raised when git diff fails or its output cannot be parsed coherently."""


def extract_words_with_styles(pdf_document, ignore_ligatures=False):
    """
    Extracts all words from a PyMuPDF document with their coordinates,
    ordered by block reading order then line then x. Calls remove_rotation()
    on every page, so the document's geometry is normalized as a side effect
    (render pages from this same document, or from a copy saved after this).
    """
    all_words_data = []

    for page_num, page in enumerate(pdf_document):
        page.remove_rotation()
        if ignore_ligatures:
            words_data = page.get_text("words", flags=0)
        else:
            words_data = page.get_text("words")
        top_left_in_block = dict()

        grouped_lines = []
        for word_info in words_data:
            x0, y0, x1, y1, word_text, block_no, _, _ = word_info[:8]
            word_center_y = (y0 + y1) / 2
            added_to_existing_line = False

            if block_no not in top_left_in_block:
                top_left_in_block[block_no] = x0, y0
            else:
                if y0 < top_left_in_block[block_no][1] or (
                    y0 == top_left_in_block[block_no][1] and x0 < top_left_in_block[block_no][0]
                ):
                    top_left_in_block[block_no] = x0, y0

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

        grouped_lines.sort(key=lambda lg: (
            top_left_in_block[lg['block_no']][1],
            top_left_in_block[lg['block_no']][0],
            lg['y_center'],
        ))

        for line_group in grouped_lines:
            line_group['words'].sort(key=lambda w: w[0])
            for word_info in line_group['words']:
                x0, y0, x1, y1, word_text, _, _, _ = word_info[:8]
                all_words_data.append({
                    "text": word_text,
                    "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "page_num": page_num,
                    "unique_id": None,
                    "highlight_color": None,
                })
    return all_words_data


def helper_case_quotes(words_data1, words_data2, case_insensitive, ignore_quotes):
    a_compare = [word_info["text"] for word_info in words_data1]
    b_compare = [word_info["text"] for word_info in words_data2]
    if case_insensitive:
        a_compare = [word.lower() for word in a_compare]
        b_compare = [word.lower() for word in b_compare]
    if ignore_quotes:
        a_compare = [word.replace("‘", "'").replace("’", "'").replace("ʼ", "'").replace('“', '"').replace('”', '"') for word in a_compare]
        b_compare = [word.replace("‘", "'").replace("’", "'").replace("ʼ", "'").replace('“', '"').replace('”', '"') for word in b_compare]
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
                GIT_EXE,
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

            is_moved_flags = {}
            for content, candidates in moved_candidates.items():
                deletes = [c for c in candidates if c[2] == 'moved_delete']
                inserts = [c for c in candidates if c[2] == 'moved_insert']
                matched_deletes = set()
                matched_inserts = set()
                for d_a1, d_b1, d_tag, d_idx in deletes:
                    if d_idx in matched_deletes:
                        continue
                    for i_a1, i_b1, i_tag, i_idx in inserts:
                        if i_idx in matched_inserts:
                            continue
                        is_moved_flags[d_idx] = True
                        is_moved_flags[i_idx] = True
                        matched_deletes.add(d_idx)
                        matched_inserts.add(i_idx)
                        break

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
                words_data1[idx1_current + k]["highlight_color"] = "red"
            for k in range(j2 - j1):
                words_data2[idx2_current + k]["unique_id"] = None
                words_data2[idx2_current + k]["highlight_color"] = "green"
            idx1_current += (i2 - i1)
            idx2_current += (j2 - j1)
    if idx1_current != len(words_data1) or idx2_current != len(words_data2):
        raise GitDiffError(
            f"opcode walk desynchronized: consumed {idx1_current}/{len(words_data1)} "
            f"and {idx2_current}/{len(words_data2)} words"
        )


def align_words_with_difflib(words_data1, words_data2, case_insensitive=False, ignore_quotes=False):
    a_compare, b_compare = helper_case_quotes(words_data1, words_data2, case_insensitive, ignore_quotes)
    s = difflib.SequenceMatcher(None, a_compare, b_compare, autojunk=False)
    opcodes = [(tag, i1, i2, j1, j2, False) for tag, i1, i2, j1, j2 in s.get_opcodes()]
    _apply_opcodes(words_data1, words_data2, opcodes)
    return opcodes


def align_words_with_git_diff(words_data1, words_data2, case_insensitive=False, ignore_quotes=False):
    a_compare, b_compare = helper_case_quotes(words_data1, words_data2, case_insensitive, ignore_quotes)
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
        subprocess.run([GIT_EXE, '--version'], check=True,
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
    rects = [fitz.Rect(w["x0"], w["y0"], w["x1"], w["y1"]) for w in words]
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
                use_git=True):
    """
    Aligns the two word sequences, preferring git (move detection) and
    falling back to difflib on any git failure.
    Returns (opcodes, engine_used).
    """
    if use_git:
        try:
            return align_words_with_git_diff(words_data1, words_data2, case_insensitive, ignore_quotes), "git"
        except GitDiffError:
            for w in words_data1 + words_data2:
                w["unique_id"] = None
                w["highlight_color"] = None
    return align_words_with_difflib(words_data1, words_data2, case_insensitive, ignore_quotes), "difflib"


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
    opcodes, engine = align_words(wa, wb, use_git=git_self_test())
    changed = sum(1 for w in wa + wb if w["highlight_color"])
    print(f"aligned via {engine} in {time.time()-t0:.1f}s: "
          f"{len(opcodes)} opcodes, {changed} highlighted words")
