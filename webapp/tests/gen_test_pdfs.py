"""
Generates test PDF pairs with known edits.

usage:
  python tests/gen_test_pdfs.py small out_dir     # 2 pages, 4 known edits
  python tests/gen_test_pdfs.py large out_dir     # ~450 pages, scripted edits
  python tests/gen_test_pdfs.py fixtures out_dir  # accuracy-suite fixtures

The fixture pairs target specific comparison failure modes (identical docs,
typographic characters, line-break hyphenation, repeating headers/footers,
number formats, two-column layout) and are consumed by test_diff_accuracy.py.
"""

import os
import random
import sys

import fitz

WORDS = ("lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod "
         "tempor incididunt ut labore et dolore magna aliqua enim minim veniam "
         "quis nostrud exercitation ullamco laboris nisi aliquip ex ea commodo "
         "consequat duis aute irure in reprehenderit voluptate velit esse cillum "
         "fugiat nulla pariatur excepteur sint occaecat cupidatat non proident").split()


def paragraph(rng, n):
    return " ".join(rng.choice(WORDS) for _ in range(n)).capitalize() + "."


def write_pdf(path, pages_of_paragraphs):
    doc = fitz.open()
    for paragraphs in pages_of_paragraphs:
        page = doc.new_page()  # A4-ish default 595x842
        rect = fitz.Rect(50, 60, 545, 800)
        text = "\n\n".join(paragraphs)
        page.insert_textbox(rect, text, fontsize=11, fontname="helv")
    doc.save(path)
    doc.close()


def make_small(out_dir):
    rng = random.Random(42)
    pages = [[paragraph(rng, 60) for _ in range(5)] for _ in range(2)]
    orig = [list(p) for p in pages]
    mod = [list(p) for p in pages]

    # 1. reword: change some words in page 1, paragraph 1
    mod[0][1] = mod[0][1].replace("lorem", "REWORDED", 3) if "lorem" in mod[0][1] \
        else "REWORDED WORDS HERE " + mod[0][1]
    # 2. delete: remove paragraph 3 of page 1
    del mod[0][3]
    # 3. add: new paragraph on page 2
    mod[1].insert(2, "This is a brand new added paragraph with clearly unique added words.")
    # 4. move: move page 1 paragraph 4 (orig index 4) to end of page 2
    moved = mod[0].pop(2 + 1)  # account for earlier delete shifting indices
    mod[1].append(moved)

    write_pdf(os.path.join(out_dir, "small_original.pdf"), orig)
    write_pdf(os.path.join(out_dir, "small_modified.pdf"), mod)
    print("small pair written:", out_dir)


def make_large(out_dir, n_pages=450):
    rng = random.Random(7)
    pages = [[paragraph(rng, 55) for _ in range(6)] for _ in range(n_pages)]
    orig = [list(p) for p in pages]
    mod = [list(p) for p in pages]

    edit_rng = random.Random(99)
    edits = 0
    for pno in range(0, n_pages, 9):  # ~50 scattered edits
        kind = edits % 3
        para = edit_rng.randrange(len(mod[pno]))
        if kind == 0:
            mod[pno][para] = "EDITED " + mod[pno][para]
        elif kind == 1 and len(mod[pno]) > 2:
            del mod[pno][para]
        else:
            mod[pno].insert(para, f"Inserted paragraph number {edits} with unmistakably new content.")
        edits += 1

    write_pdf(os.path.join(out_dir, "large_original.pdf"), orig)
    write_pdf(os.path.join(out_dir, "large_modified.pdf"), mod)
    print(f"large pair written ({n_pages} pages, {edits} edits):", out_dir)


def write_lines_pdf(path, pages_of_lines, y0=60, dy=16, x=50):
    """
    Explicit line placement (no textbox wrapping) for layout fixtures.
    Uses TextWriter so typographic characters (en dash, curly quotes) keep
    their real code points; insert_text with base-14 fonts mangles them.
    """
    doc = fitz.open()
    font = fitz.Font("helv")
    for lines in pages_of_lines:
        page = doc.new_page()
        tw = fitz.TextWriter(page.rect)
        y = y0
        for line in lines:
            if isinstance(line, tuple):  # ((x, y), text) for absolute placement
                tw.append(line[0], line[1], font=font, fontsize=11)
            else:
                tw.append((x, y), line, font=font, fontsize=11)
                y += dy
        tw.write_text(page)
    doc.save(path)
    doc.close()


def make_identical(out_dir):
    rng = random.Random(5)
    pages = [[paragraph(rng, 50) for _ in range(4)] for _ in range(2)]
    write_pdf(os.path.join(out_dir, "identical_a.pdf"), pages)
    write_pdf(os.path.join(out_dir, "identical_b.pdf"), pages)


def make_unicode(out_dir):
    # only typographic differences: en dash vs hyphen, curly vs straight quotes
    a = [["The well–known “example” isn’t modified here at all",
          "A second line keeps everything exactly the same today"]]
    b = [["The well-known \"example\" isn't modified here at all",
          "A second line keeps everything exactly the same today"]]
    write_lines_pdf(os.path.join(out_dir, "unicode_a.pdf"), a)
    write_lines_pdf(os.path.join(out_dir, "unicode_b.pdf"), b)


def make_hyphen(out_dir):
    # A breaks "comparison" across a line end; B is reflowed without the break
    a = [["A successful compa-",
          "rison shows results clearly and",
          "the story continues here today"]]
    b = [["A successful comparison shows",
          "results clearly and the story",
          "continues here today"]]
    write_lines_pdf(os.path.join(out_dir, "hyphen_a.pdf"), a)
    write_lines_pdf(os.path.join(out_dir, "hyphen_b.pdf"), b)
    # variant: the hyphenated word genuinely differs in B
    b2 = [["A successful comparisons shows",
           "results clearly and the story",
           "continues here today"]]
    write_lines_pdf(os.path.join(out_dir, "hyphen_b2.pdf"), b2)


def _header_footer_pages(paragraphs, per_page, n_pages):
    pages = []
    idx = 0
    for pno in range(n_pages):
        lines = [((50, 30), "ACME Corporation — Confidential")]
        y = 80
        for _ in range(per_page):
            if idx < len(paragraphs):
                for line in paragraphs[idx]:
                    lines.append(((50, y), line))
                    y += 16
                y += 12
                idx += 1
        lines.append(((260, 812), f"Page {pno + 1} of {n_pages}"))
        pages.append(lines)
    return pages


def make_headers(out_dir):
    rng = random.Random(11)
    def para(tag):
        return [f"Paragraph {tag} line one with {rng.choice(WORDS)} {rng.choice(WORDS)} content",
                f"and line two carrying {rng.choice(WORDS)} {rng.choice(WORDS)} onwards"]
    paras_a = [para(f"P{i}") for i in range(1, 13)]
    paras_b = [para_lines[:] for para_lines in paras_a]
    # real edit: reword one line of P5
    paras_b[4] = [paras_b[4][0].replace("line one", "line REVISED"), paras_b[4][1]]
    # reflow: a brand-new paragraph at the start shifts everything one slot
    paras_b.insert(0, ["A completely new opening paragraph appears here first",
                       "spanning two lines of clearly added new text"])
    write_lines_pdf(os.path.join(out_dir, "headers_a.pdf"), _header_footer_pages(paras_a, 2, 6))
    write_lines_pdf(os.path.join(out_dir, "headers_b.pdf"), _header_footer_pages(paras_b, 2, 7))


def make_numbers(out_dir):
    a = [["Total 1,000 units were shipped",
          "Price 5.0 per unit applies",
          "Grand total €1.234,56 payable",
          "Year 2024 closes the books"]]
    b = [["Total 1000 units were shipped",
          "Price 5 per unit applies",
          "Grand total €1234.56 payable",
          "Year 2025 closes the books"]]
    write_lines_pdf(os.path.join(out_dir, "numbers_a.pdf"), a)
    write_lines_pdf(os.path.join(out_dir, "numbers_b.pdf"), b)


def _two_column_page(left_lines, right_lines):
    lines = []
    y = 90  # left column starts lower ...
    for t in left_lines:
        lines.append(((50, y), t))
        y += 16
    y = 60  # ... than the right column (the case block-sort gets wrong)
    for t in right_lines:
        lines.append(((320, y), t))
        y += 16
    return lines


def make_columns(out_dir):
    left = ["First column opening line here",
            "with more left column text",
            "continuing the left side story",
            "and finishing the left column"]
    right = ["Second column starts higher up",
             "with right column content lines",
             "flowing after the left column",
             "in natural reading order last"]
    left_b = list(left)
    left_b[2] = "continuing the CHANGED side story"
    write_lines_pdf(os.path.join(out_dir, "columns_a.pdf"), [_two_column_page(left, right)])
    write_lines_pdf(os.path.join(out_dir, "columns_b.pdf"), [_two_column_page(left_b, right)])


def make_moved_edit(out_dir):
    # a paragraph moves to the end AND several words change; the edits sit
    # close together (every ~4 short words) so no unchanged run reaches
    # git's 20-char moved-block threshold: the move degrades to a plain
    # deletion + addition, the case the moved-and-edited pass repairs
    moved = ["Team plans grow fast with new tools and more",
             "ideas that help us ship good work soon today"]
    moved_edited = ["Team plans scale fast with new apps and more",
                    "ideas which help us ship great work soon today"]
    others = ["Alpha section text stays where it always was before anything else",
              "Beta section keeps its position with several more words of content",
              "Gamma section also remains unchanged in place with steady text"]
    write_lines_pdf(os.path.join(out_dir, "moved_edit_a.pdf"), [moved + others])
    write_lines_pdf(os.path.join(out_dir, "moved_edit_b.pdf"), [others + moved_edited])


def make_repeated_context(out_dir):
    """The same short headings occur in the TOC and in body sections."""
    a = [[
        "Contents",
        "Important information ................................ 1",
        "Identification ....................................... 2",
        "Important information",
        "This chapter explains the essential safety information for the device.",
        "Identification",
        "The document is identified by edition issue date and part number.",
        "Footer",
        "The footer contains the company name device type and document edition.",
    ]]
    b = [[
        "Contents",
        "Important information ................................ 1",
        "Identification ....................................... 2",
        "Important information",
        "How to use the Instructions for Use",
        "Read this document before operating the medical device for the first time.",
        "This chapter explains the essential safety information for the device.",
        "Identification",
        "The document is identified by edition issue date and part number.",
        "Footer",
        "The footer contains the company name device type and document edition.",
    ]]
    write_pdf(os.path.join(out_dir, "repeated_context_a.pdf"), a)
    write_pdf(os.path.join(out_dir, "repeated_context_b.pdf"), b)


def make_semantic_move(out_dir):
    old = "Always disconnect the power supply before opening the device to prevent electric shock."
    rewritten = "Always unplug the power source prior to opening the equipment to avoid electrical shock."
    stable = [
        "Introduction text remains in its original position with enough distinctive words for alignment.",
        "Operating instructions remain unchanged and provide another reliable structural document anchor.",
        "Cleaning instructions also remain unchanged in their original section of this document.",
    ]
    write_pdf(os.path.join(out_dir, "semantic_move_a.pdf"), [[old] + stable])
    write_pdf(os.path.join(out_dir, "semantic_move_b.pdf"), [stable + [rewritten]])


def make_block_split(out_dir):
    whole = ("A paragraph can be split into multiple PDF blocks while every visible word "
             "and its intended reading order remain exactly the same for the reviewer.")
    first = "A paragraph can be split into multiple PDF blocks while every visible word"
    second = "and its intended reading order remain exactly the same for the reviewer."
    write_pdf(os.path.join(out_dir, "block_split_a.pdf"), [[whole]])
    write_pdf(os.path.join(out_dir, "block_split_b.pdf"), [[first, second]])


def _write_table_pdf(path, rows):
    doc = fitz.open()
    page = doc.new_page()
    x = [50, 270, 360, 450, 540]
    y0, row_h = 90, 28
    for n in range(len(rows) + 1):
        y = y0 + n * row_h
        page.draw_line((x[0], y), (x[-1], y), color=(0, 0, 0), width=0.7)
    for xx in x:
        page.draw_line((xx, y0), (xx, y0 + len(rows) * row_h), color=(0, 0, 0), width=0.7)
    for r, cells in enumerate(rows):
        for c, value in enumerate(cells):
            page.insert_text((x[c] + 4, y0 + r * row_h + 18), value, fontsize=9)
    doc.save(path)
    doc.close()


def make_table_guardrails(out_dir):
    a = [
        ["Characteristic", "Low", "Nominal", "High"],
        ["Clearance", "200", "300", "400"],
        ["Flow rate", "200", "300", "400"],
        ["Maximum pressure", "3", "3", "3"],
    ]
    b = [
        ["Characteristic", "Low", "Nominal", "High"],
        ["Clearance", "200", "300", "400"],
        ["Patient weight", "20", "30", "40"],
        ["Flow rate", "200", "300", "400"],
        ["Maximum pressure", "3", "3", "3"],
    ]
    _write_table_pdf(os.path.join(out_dir, "table_guard_a.pdf"), a)
    _write_table_pdf(os.path.join(out_dir, "table_guard_b.pdf"), b)


def make_ambiguous_duplicate(out_dir):
    repeated = ("This standard safety statement is intentionally repeated with enough words "
                "to qualify as a move candidate but it has no unique structural identity.")
    first = "First unique section anchor remains fixed in this document location."
    second = "Second unique section anchor also remains fixed in this document location."
    write_pdf(os.path.join(out_dir, "ambiguous_duplicate_a.pdf"), [[repeated, first, second, repeated]])
    write_pdf(os.path.join(out_dir, "ambiguous_duplicate_b.pdf"), [[first, repeated, second]])


def make_fixtures(out_dir):
    make_identical(out_dir)
    make_unicode(out_dir)
    make_hyphen(out_dir)
    make_headers(out_dir)
    make_numbers(out_dir)
    make_columns(out_dir)
    make_moved_edit(out_dir)
    make_repeated_context(out_dir)
    make_semantic_move(out_dir)
    make_block_split(out_dir)
    make_table_guardrails(out_dir)
    make_ambiguous_duplicate(out_dir)
    make_small(out_dir)
    print("fixture pairs written:", out_dir)


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "small"
    out_dir = sys.argv[2] if len(sys.argv) > 2 else "."
    os.makedirs(out_dir, exist_ok=True)
    if which == "small":
        make_small(out_dir)
    elif which == "fixtures":
        make_fixtures(out_dir)
    else:
        make_large(out_dir)
