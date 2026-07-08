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
from app.change_blocks import build_change_blocks
from app.diff_engine import align_words, extract_words_with_styles, git_self_test
from app.normalize import norm_number, norm_token

failures = []


def check(name, cond, extra=""):
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f"  [{extra}]" if extra else ""))
    if not cond:
        failures.append(name)


GIT_OK = git_self_test()


def run_pipeline(path_a, path_b, options=None, use_git=None):
    options = options or {}
    doc_a, doc_b = fitz.open(path_a), fitz.open(path_b)
    extract_kw = dict(ignore_ligatures=bool(options.get("ignore_ligatures")))
    wa = extract_words_with_styles(doc_a, **extract_kw)
    wb = extract_words_with_styles(doc_b, **extract_kw)
    doc_a.close()
    doc_b.close()
    opcodes, engine, engine_error = align_words(
        wa, wb,
        case_insensitive=bool(options.get("case_insensitive")),
        ignore_quotes=bool(options.get("ignore_quotes")),
        ignore_numbers=bool(options.get("ignore_numbers")),
        use_git=GIT_OK if use_git is None else use_git)
    changes, counts = build_change_blocks(wa, wb, opcodes, options)
    return {"changes": changes, "counts": counts, "engine": engine,
            "engine_error": engine_error, "wa": wa, "wb": wb}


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


def test_difflib_fallback_reports_error():
    a = [{"text": t, "unique_id": None, "highlight_color": None} for t in "alpha bravo charlie".split()]
    b = [{"text": t, "unique_id": None, "highlight_color": None} for t in "alpha bravo delta".split()]
    orig = diff_engine.align_words_with_git_diff
    diff_engine.align_words_with_git_diff = _raise_git_error
    try:
        opcodes, engine, err = align_words(a, b, use_git=True)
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
    test_difflib_fallback_reports_error()

    print("\n" + ("ALL CHECKS PASSED" if not failures else f"FAILED: {failures}"))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
