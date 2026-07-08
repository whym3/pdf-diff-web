"""
Generates test PDF pairs with known edits.

usage:
  python tests/gen_test_pdfs.py small out_dir   # 2 pages, 4 known edits
  python tests/gen_test_pdfs.py large out_dir   # ~450 pages, scripted edits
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


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "small"
    out_dir = sys.argv[2] if len(sys.argv) > 2 else "."
    os.makedirs(out_dir, exist_ok=True)
    if which == "small":
        make_small(out_dir)
    else:
        make_large(out_dir)
