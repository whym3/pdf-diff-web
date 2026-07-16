"""
In-process accuracy tests over generated PDF fixtures: extraction →
alignment → change blocks, no server needed. Verifies both the expected
change counts per failure-mode fixture and the unit behavior of the
normalization helpers.

usage: python tests/test_diff_accuracy.py [work_dir]
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fitz

import gen_test_pdfs as gen
from app import diff_engine
from app import structured_diff
from app.analysis import (add_standard_metadata, apply_exclusions, attach_formatting_deltas,
                          build_formatting_changes, counts_for,
                          detect_document_elements)
from app.change_blocks import build_change_blocks
from app.diff_engine import (
    align_words,
    compute_emph_rects,
    detect_repeating_lines,
    extract_words_with_styles,
    git_self_test,
)
from app.export import build_html
from app.normalize import norm_number, norm_token

failures = []


def check(name, cond, extra=""):
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f"  [{extra}]" if extra else ""))
    if not cond:
        failures.append(name)


GIT_OK = git_self_test()


def run_pipeline(path_a, path_b, options=None, use_git=None):
    """Mirrors the jobs._run_compare wiring, in-process."""
    options = options or {}
    docs = {"a": fitz.open(path_a), "b": fitz.open(path_b)}
    words = {}
    for side in ("a", "b"):
        words[side] = extract_words_with_styles(
            docs[side],
            ignore_ligatures=bool(options.get("ignore_ligatures")),
            dehyphenate=bool(options.get("join_hyphenated")))

    suppressed = {"a": 0, "b": 0}
    cmp_words = dict(words)
    granular_exclusions = any(key in options for key in (
        "ignore_headers", "ignore_footers", "ignore_page_numbers", "ignore_toc", "exclusions"))
    if granular_exclusions:
        for side in ("a", "b"):
            elements = detect_document_elements(words[side], docs[side])
            cmp_words[side], suppressed[side] = apply_exclusions(
                words[side], elements, options, side)
    elif options.get("ignore_furniture"):
        for side in ("a", "b"):
            heights = [p.rect.height for p in docs[side]]
            furn = detect_repeating_lines(words[side], docs[side].page_count, heights)
            if furn:
                suppressed[side] = len(furn)
                cmp_words[side] = [w for w in words[side] if w["line_id"] not in furn]

    opcodes, engine, engine_error = align_words(
        cmp_words["a"], cmp_words["b"],
        case_insensitive=bool(options.get("case_insensitive")),
        ignore_quotes=bool(options.get("ignore_quotes")),
        ignore_numbers=bool(options.get("ignore_numbers")),
        use_git=GIT_OK if use_git is None else use_git,
        semantic_matching=bool(options.get("semantic_matching", True)))
    changes, counts = build_change_blocks(cmp_words["a"], cmp_words["b"], opcodes, options)
    add_standard_metadata(changes)
    if options.get("compare_formatting"):
        attach_formatting_deltas(changes, cmp_words["a"], cmp_words["b"])
        changes.extend(build_formatting_changes(cmp_words["a"], cmp_words["b"], changes))
        for number, change in enumerate(changes):
            change["id"] = f"chg-{number}"
        counts = counts_for(changes, counts.get("words_changed", 0))
    emph = {side: compute_emph_rects(docs[side], cmp_words[side]) for side in ("a", "b")}
    for side in ("a", "b"):
        docs[side].close()
    return {"changes": changes, "counts": counts, "engine": engine,
            "engine_error": engine_error, "wa": cmp_words["a"], "wb": cmp_words["b"],
            "suppressed": suppressed, "emph": emph}


def runs_text(runs):
    return "".join(text for text, _ in runs)


def test_normalize_units():
    cases = [
        (norm_number("1,000"), "1000"),
        (norm_number("5.0"), "5"),
        (norm_number("1.234,56"), "1234.56"),
        (norm_number("1.234.567"), "1234567"),
        (norm_number("1.234"), "1.234"),      # ambiguous: untouched
        (norm_number("1.5"), "1.5"),
        (norm_number("2024"), "2024"),
        (norm_number("5,25"), "5.25"),
        (norm_number("€1.234,56"), "€1234.56"),
        (norm_number("hello"), "hello"),
        (norm_token("ﬁnance"), "finance"),     # NFKC ligature
        (norm_token("well–known"), "well-known"),
        (norm_token("co­operation"), "cooperation"),
        (norm_token("“Hi”", fold_quotes=True), '"Hi"'),
        (norm_token("WORD", case_insensitive=True), "word"),
        (norm_token("1,000", fold_numbers=True), "1000"),
    ]
    bad = [(g, w) for g, w in cases if g != w]
    check("normalize unit cases", not bad, f"{bad[:3]}" if bad else f"{len(cases)} cases")


def test_identical(fx):
    res = run_pipeline(fx("identical_a.pdf"), fx("identical_b.pdf"))
    check("identical docs -> 0 changes", len(res["changes"]) == 0,
          f"{len(res['changes'])} changes, engine={res['engine']}")
    check("identical docs -> words_changed 0", res["counts"]["words_changed"] == 0)


def test_unicode(fx):
    res = run_pipeline(fx("unicode_a.pdf"), fx("unicode_b.pdf"),
                       options={"ignore_quotes": True})
    check("typographic-only differences -> 0 changes", len(res["changes"]) == 0,
          f"{len(res['changes'])} changes: " +
          "; ".join(f"{c['type']}:{c['snippet'][:40]}" for c in res["changes"][:3]))


def test_small_pair(fx):
    res = run_pipeline(fx("small_original.pdf"), fx("small_modified.pdf"))
    changes, counts = res["changes"], res["counts"]
    check("small pair detects changes", len(changes) > 0, f"{len(changes)}")
    check("small pair counts words", counts["words_changed"] > 0, str(counts))
    check("small pair detects the exact paragraph move", counts["moved"] == 1, str(counts))


def test_inline_diff(fx):
    # without number folding the four edited lines are four modified blocks
    res = run_pipeline(fx("numbers_a.pdf"), fx("numbers_b.pdf"))
    modified = [c for c in res["changes"] if c["type"] == "modified"]
    check("numbers pair (folding off) -> 4 modified", len(modified) == 4,
          f"{[(c['type'], c['snippet']) for c in res['changes']]}")
    check("modified changes carry inline runs",
          modified and all("inline" in c for c in modified), f"{len(modified)} modified")
    ok = True
    detail = ""
    for c in modified:
        for side, key in (("a", "text_a"), ("b", "text_b")):
            txt = runs_text(c["inline"][side])
            want = c[key]
            if not want.endswith("…") and txt != want:
                ok = False
                detail = f"{c['id']}/{side}: {txt[:40]!r} != {want[:40]!r}"
    check("inline runs reconstruct block text", ok, detail)
    has_char_level = any(
        any(chg for _, chg in c["inline"]["a"]) and any(not chg for _, chg in c["inline"]["a"])
        for c in modified)
    check("char-level marking present in inline runs", has_char_level)


def test_number_folding(fx):
    res = run_pipeline(fx("numbers_a.pdf"), fx("numbers_b.pdf"),
                       options={"ignore_numbers": True})
    changes = res["changes"]
    check("numbers pair (folding on) -> only the real change", len(changes) == 1,
          f"{[(c['type'], c['snippet']) for c in changes]}")
    if len(changes) == 1:
        check("real number change survives folding",
              "2024" in changes[0]["text_a"] and "2025" in changes[0]["text_b"],
              changes[0]["snippet"])


def test_dehyphenation(fx):
    on = run_pipeline(fx("hyphen_a.pdf"), fx("hyphen_b.pdf"),
                      options={"join_hyphenated": True})
    check("hyphenated reflow (joining on) -> 0 changes", len(on["changes"]) == 0,
          f"{[(c['type'], c['snippet']) for c in on['changes']]}")
    off = run_pipeline(fx("hyphen_a.pdf"), fx("hyphen_b.pdf"))
    check("hyphenated reflow (joining off) shows false diffs",
          len(off["changes"]) > 0, f"{len(off['changes'])}")
    real = run_pipeline(fx("hyphen_a.pdf"), fx("hyphen_b2.pdf"),
                        options={"join_hyphenated": True})
    check("genuine change in a hyphenated word still found",
          len(real["changes"]) == 1 and real["changes"][0]["type"] == "modified"
          and "comparison" in real["changes"][0]["text_a"],
          f"{[(c['type'], c['text_a'], c['text_b']) for c in real['changes']]}")


def test_furniture(fx):
    on = run_pipeline(fx("headers_a.pdf"), fx("headers_b.pdf"),
                      options={"ignore_furniture": True})
    types = sorted(c["type"] for c in on["changes"])
    check("headers pair (suppression on) -> only the real edits",
          types == ["added", "modified"],
          f"{[(c['type'], c['snippet'][:45]) for c in on['changes']]}")
    check("suppressed line counts reported",
          on["suppressed"]["a"] > 0 and on["suppressed"]["b"] > 0,
          str(on["suppressed"]))
    off = run_pipeline(fx("headers_a.pdf"), fx("headers_b.pdf"))
    check("suppression off shows header/page-number noise (documented)",
          len(off["changes"]) > len(on["changes"]),
          f"off={len(off['changes'])} on={len(on['changes'])}")
    check("enabled furniture stays out of body move matching",
          off["counts"]["moved"] == 0, str(off["counts"]))


def test_emph_rects(fx):
    res = run_pipeline(fx("numbers_a.pdf"), fx("numbers_b.pdf"))
    rects = res["emph"]["a"] + res["emph"]["b"]
    check("char-level emphasis rects computed", len(rects) >= 2, f"{len(rects)} rects")
    check("emphasis rects have positive area",
          all(r["x1"] > r["x0"] and r["y1"] > r["y0"] for r in rects))


def test_manual_exclusions(fx):
    doc = fitz.open(fx("numbers_a.pdf"))
    words = extract_words_with_styles(doc)
    elements = detect_document_elements(words, doc)
    first = words[0]
    region = {"page": first["page_num"], "x0": first["x0"] - 1, "y0": first["y0"] - 1,
              "x1": first["x1"] + 1, "y1": first["y1"] + 1}
    kept, suppressed = apply_exclusions(words, elements,
        {"ignore_headers": False, "ignore_footers": False, "ignore_page_numbers": False,
         "exclusions": {"a": {"pages": [], "regions": [region]}}}, "a")
    check("drag-selected exclusion removes only words inside its geometry",
          suppressed >= 1 and first not in kept and len(kept) < len(words),
          f"kept={len(kept)} suppressed={suppressed}")
    kept_page, _ = apply_exclusions(words, elements,
        {"ignore_headers": False, "ignore_footers": False, "ignore_page_numbers": False,
         "exclusions": {"a": {"pages": [0], "regions": []}}}, "a")
    check("manual page exclusion removes the selected page", not kept_page)
    doc.close()


def test_html_report(fx):
    res = run_pipeline(fx("numbers_a.pdf"), fx("numbers_b.pdf"))
    payload = {"changes": res["changes"], "counts": res["counts"],
               "engine": res["engine"], "warning": None,
               "suppressed": res["suppressed"]}
    html_text = build_html(payload, {"orig_name": "a.pdf", "mod_name": "b.pdf"})
    check("report contains automatic and reviewed result tables",
          "Automatic analysis" in html_text and "Reviewed result" in html_text
          and html_text.count('class="badge') == 2 * len(res["changes"]),
          "%s result rows / %s changes" %
          (html_text.count('class="badge'), len(res["changes"])))
    check("report marks old/new inline",
          'class="cut"' in html_text and 'class="add"' in html_text)


def test_columns(fx):
    doc = fitz.open(fx("columns_a.pdf"))
    order = [w["text"] for w in extract_words_with_styles(doc)]
    doc.close()
    check("two-column page reads left column first",
          order[0] == "First" and order[-1] == "last", " ".join(order[:5]) + " …")
    res = run_pipeline(fx("columns_a.pdf"), fx("columns_b.pdf"))
    check("column pair -> exactly the 1 real change",
          len(res["changes"]) == 1 and res["changes"][0]["type"] == "modified",
          f"{[(c['type'], c['snippet'][:40]) for c in res['changes']]}")


def test_moved_and_edited(fx):
    res = run_pipeline(fx("moved_edit_a.pdf"), fx("moved_edit_b.pdf"))
    moved = [c for c in res["changes"] if c["type"] == "moved" and c.get("edited")]
    check("moved+edited paragraph becomes one change",
          len(moved) == 1 and len(res["changes"]) == 1,
          f"{[(c['type'], c.get('edited'), c['snippet'][:40]) for c in res['changes']]}")
    check("moved+edited carries an inline sub-diff",
          bool(moved) and "inline" in moved[0]
          and any(chg for _, chg in moved[0]["inline"]["b"]))


def test_repeated_context(fx):
    res = run_pipeline(fx("repeated_context_a.pdf"), fx("repeated_context_b.pdf"),
                       options={"semantic_matching": False})
    check("repeated TOC/body headings are not false moves",
          res["counts"]["moved"] == 0,
          f"{[(c['type'], c['snippet'][:45]) for c in res['changes']]}")
    changed = " ".join(c["text_b"] for c in res["changes"])
    check("inserted contextual content is still reported",
          "How to use" in changed and "first time" in changed, changed[:160])


def test_block_split(fx):
    res = run_pipeline(fx("block_split_a.pdf"), fx("block_split_b.pdf"),
                       options={"semantic_matching": False})
    check("one-to-many PDF block split produces no change",
          len(res["changes"]) == 0,
          f"{[(c['type'], c['snippet']) for c in res['changes']]}")


def test_semantic_move(fx):
    res = run_pipeline(fx("semantic_move_a.pdf"), fx("semantic_move_b.pdf"),
                       options={"semantic_matching": True})
    moved = [c for c in res["changes"] if c["type"] == "moved"]
    check("semantic rewrite is paired as moved and edited",
          len(moved) == 1 and moved[0].get("edited")
          and moved[0].get("match_method") == "moved_semantic",
          f"{[(c['type'], c.get('match_method'), c.get('match_confidence')) for c in res['changes']]}")
    check("semantic pairing preserves exact inline edits",
          bool(moved and moved[0].get("inline")
               and any(changed for _, changed in moved[0]["inline"]["a"])
               and any(changed for _, changed in moved[0]["inline"]["b"])))


def test_semantic_unavailable_fallback(fx):
    class Unavailable:
        available = False
        error = "test model load failure"

    original = structured_diff._SEMANTIC
    structured_diff._SEMANTIC = Unavailable()
    try:
        res = run_pipeline(fx("semantic_move_a.pdf"), fx("semantic_move_b.pdf"),
                           options={"semantic_matching": True})
    finally:
        structured_diff._SEMANTIC = original
    info = res["engine_error"]
    check("missing semantic runtime falls back without failing comparison",
          res["engine"] == "structured-v3" and isinstance(info, dict)
          and not info["semantic_available"] and len(res["changes"]) > 0,
          str(info))


def test_formatting_comparison(work_dir):
    path_a = os.path.join(work_dir, "formatting_a.pdf")
    path_b = os.path.join(work_dir, "formatting_b.pdf")
    path_jitter = os.path.join(work_dir, "formatting_jitter.pdf")
    for path, size, color in ((path_a, 11.0, (0, 0, 0)),
                              (path_b, 14.0, (0.25, 0.05, 0.55)),
                              (path_jitter, 11.15, (0, 0, 0))):
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 100), "Formatting must remain explainable.",
                         fontsize=size, color=color)
        doc.save(path)
        doc.close()
    changed = run_pipeline(path_a, path_b, options={"compare_formatting": True})
    formatting = [c for c in changed["changes"] if c["type"] == "formatting"]
    attributes = {delta["attribute"] for change in formatting
                  for delta in change.get("formatting_deltas", [])}
    check("format-only edits are standalone explainable changes",
          bool(formatting) and {"font_size", "color"}.issubset(attributes),
          str(attributes))
    jitter = run_pipeline(path_a, path_jitter, options={"compare_formatting": True})
    check("minor font-size rendering jitter is ignored",
          not any(c["type"] == "formatting" for c in jitter["changes"]),
          str([(c["type"], c.get("formatting_deltas")) for c in jitter["changes"]]))

    content_a = os.path.join(work_dir, "content_format_a.pdf")
    content_b = os.path.join(work_dir, "content_format_b.pdf")
    for path, text, size, color in (
            (content_a, "The approved dose remains five milligrams daily.", 11, (0, 0, 0)),
            (content_b, "The approved dose becomes ten milligrams daily.", 14, (0.3, 0, 0.5))):
        doc = fitz.open(); page = doc.new_page()
        page.insert_text((72, 100), text, fontsize=size, color=color)
        doc.save(path); doc.close()
    simultaneous = run_pipeline(content_a, content_b, options={"compare_formatting": True})
    content_changes = [change for change in simultaneous["changes"] if change["type"] == "modified"]
    check("content changes retain attached formatting evidence",
          len(content_changes) == 1 and bool(content_changes[0].get("formatting_deltas"))
          and not any(change["type"] == "formatting" for change in simultaneous["changes"]),
          str([(change["type"], change.get("formatting_deltas")) for change in simultaneous["changes"]]))

    underline_a = os.path.join(work_dir, "underline_a.pdf")
    underline_b = os.path.join(work_dir, "underline_b.pdf")
    for path, decorated in ((underline_a, False), (underline_b, True)):
        doc = fitz.open(); page = doc.new_page()
        page.insert_text((72, 100), "Underlined safety term", fontsize=11)
        if decorated:
            page.draw_line((72, 102), (178, 102), color=(0, 0, 0), width=0.8)
        doc.save(path); doc.close()
    underline = run_pipeline(underline_a, underline_b, options={"compare_formatting": True})
    underline_attrs = {delta["attribute"] for change in underline["changes"]
                       for delta in change.get("formatting_deltas", [])}
    check("vector-backed underline changes are detected", "underline" in underline_attrs,
          str(underline_attrs))


def test_table_guardrails(fx):
    res = run_pipeline(fx("table_guard_a.pdf"), fx("table_guard_b.pdf"),
                       options={"semantic_matching": True})
    check("repeated table values are never classified as moved",
          res["counts"]["moved"] == 0,
          f"{[(c['type'], c['snippet']) for c in res['changes']]}")
    check("inserted table row remains visible",
          any("Patient weight" in c["text_b"] for c in res["changes"]),
          f"{[(c['type'], c['text_b']) for c in res['changes']]}")


def test_ambiguous_duplicate(fx):
    res = run_pipeline(fx("ambiguous_duplicate_a.pdf"), fx("ambiguous_duplicate_b.pdf"),
                       options={"semantic_matching": True})
    check("ambiguous duplicate passages are not guessed as moves",
          res["counts"]["moved"] == 0,
          f"{[(c['type'], c['snippet'][:55]) for c in res['changes']]}")


def test_monotonic_alignment():
    pairs = diff_engine._monotonic_alignment([0.8], [0.1, 0.75])
    check("position pairing picks the nearest copy", pairs == [(0, 1)], str(pairs))
    pairs2 = diff_engine._monotonic_alignment([0.1, 0.9], [0.05, 0.5, 0.95])
    check("position pairing stays monotonic", pairs2 == [(0, 0), (1, 2)], str(pairs2))


def test_difflib_fallback_reports_error():
    a = [{"text": t, "unique_id": None, "highlight_color": None} for t in "alpha bravo charlie".split()]
    b = [{"text": t, "unique_id": None, "highlight_color": None} for t in "alpha bravo delta".split()]
    orig = diff_engine.align_words_with_git_diff
    diff_engine.align_words_with_git_diff = _raise_git_error
    try:
        opcodes, engine, err = align_words(a, b, use_git=True, engine="legacy")
    finally:
        diff_engine.align_words_with_git_diff = orig
    check("difflib fallback reports engine + error",
          engine == "difflib" and err and "boom" in err, f"engine={engine} err={err}")


def _raise_git_error(*args, **kwargs):
    raise diff_engine.GitDiffError("boom")


def main():
    work = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="pdfdiff-fixtures-")
    os.makedirs(work, exist_ok=True)
    gen.make_fixtures(work)
    fx = lambda name: os.path.join(work, name)

    print(f"git engine available: {GIT_OK}")
    test_normalize_units()
    test_identical(fx)
    test_unicode(fx)
    test_small_pair(fx)
    test_inline_diff(fx)
    test_number_folding(fx)
    test_dehyphenation(fx)
    test_furniture(fx)
    test_emph_rects(fx)
    test_manual_exclusions(fx)
    test_html_report(fx)
    test_columns(fx)
    test_moved_and_edited(fx)
    test_repeated_context(fx)
    test_block_split(fx)
    test_semantic_move(fx)
    test_semantic_unavailable_fallback(fx)
    test_formatting_comparison(work)
    test_table_guardrails(fx)
    test_ambiguous_duplicate(fx)
    test_monotonic_alignment()
    test_difflib_fallback_reports_error()

    print("\n" + ("ALL CHECKS PASSED" if not failures else f"FAILED: {failures}"))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
