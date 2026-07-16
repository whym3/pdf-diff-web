"""File-backed review-state regression tests (no server required)."""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import review


def sample_change(change_id="chg-0"):
    rect = {"page": 0, "x0": 10, "y0": 20, "x1": 80, "y1": 35}
    side = {"page_first": 0, "page_last": 0, "rects": [rect]}
    return {
        "id": change_id, "type": "modified", "snippet": "dose changed",
        "text_a": "Dose 5 mg", "text_b": "Dose 10 mg", "a": side, "b": side,
        "anchor_a": {"page": 0, "y": 20}, "anchor_b": {"page": 0, "y": 20},
        "source": "automatic", "confidence": 0.98, "match_method": "ordered",
    }


def expect(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"PASS: {message}")


def main():
    jdir = tempfile.mkdtemp(prefix="pdfdiff-review-")
    os.makedirs(os.path.join(jdir, "result"))
    with open(os.path.join(jdir, "result", "changes.json"), "w", encoding="utf-8") as handle:
        json.dump({"changes": [sample_change()], "counts": {"modified": 1, "words_changed": 2}}, handle)

    initial = review.payload(jdir)
    expect(initial["review_revision"] == 0 and len(initial["changes"]) == 1,
           "automatic analysis starts immutable and active")

    ignored = review.apply_action(jdir, {"action": "ignore", "change_id": "chg-0",
                                          "expected_revision": 0, "note": "known noise"})
    expect(not ignored["changes"] and ignored["ignored_changes"][0]["review_status"] == "ignored",
           "a reviewer can ignore an automatic result")
    try:
        review.apply_action(jdir, {"action": "restore", "change_id": "chg-0"}, 0)
    except review.ReviewConflict:
        print("PASS: stale review revisions are rejected")
    else:
        raise AssertionError("stale review revision was accepted")

    restored = review.undo(jdir, ignored["review_revision"])
    expect(len(restored["changes"]) == 1 and restored["can_redo"], "undo restores the prior review")
    ignored_again = review.redo(jdir, restored["review_revision"])
    expect(not ignored_again["changes"], "redo reapplies the review action")

    restored = review.apply_action(jdir, {"action": "restore", "change_id": "chg-0",
                                          "expected_revision": ignored_again["review_revision"]})
    revised = review.apply_action(jdir, {"action": "reclassify", "change_id": "chg-0",
                                         "type": "formatting", "color": "#663399",
                                         "expected_revision": restored["review_revision"]})
    change = revised["changes"][0]
    expect(change["type"] == "formatting" and change["review_status"] == "reclassified",
           "classification and color overrides remain separate from automatic data")

    try:
        review.apply_action(jdir, {"action": "add_manual", "type": "moved", "a": change["a"],
                                   "expected_revision": revised["review_revision"]})
    except ValueError:
        print("PASS: paired manual types require both document regions")
    else:
        raise AssertionError("one-sided moved change was accepted")

    manual = review.apply_action(jdir, {"action": "add_manual", "type": "added", "b": change["b"],
                                        "expected_revision": revised["review_revision"],
                                        "note": "reviewer-found omission"})
    expect(any(c["source"] == "manual" for c in manual["changes"]),
           "manual regions are stored as independent review results")
    saved = review.mark_saved(jdir, "Clinical IFU review")
    expect(saved["saved"] and saved["title"] == "Clinical IFU review" and len(saved["audit"]) >= 7,
           "saving pins the session and preserves append-only audit history")
    try:
        review.mark_saved(jdir, "Stale title", saved["review_revision"] - 1)
    except review.ReviewConflict:
        print("PASS: saving also enforces optimistic review revisions")
    else:
        raise AssertionError("stale save revision was accepted")

    with open(os.path.join(jdir, "result", "changes.json"), encoding="utf-8") as handle:
        automatic = json.load(handle)
    expect(automatic["changes"][0]["type"] == "modified",
           "manual review never mutates the automatic result")


if __name__ == "__main__":
    main()
