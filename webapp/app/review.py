"""Persistent manual review overlay, audit log, and reviewed annotations."""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import tempfile
import uuid
from collections import Counter

import fitz

from .analysis import DEFAULT_COLORS


VERSION = 1
ALLOWED_TYPES = set(DEFAULT_COLORS)


class ReviewConflict(RuntimeError):
    pass


def _path(jdir):
    return os.path.join(jdir, "review.json")


def _automatic_path(jdir):
    return os.path.join(jdir, "result", "changes.json")


def _atomic_json(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _default():
    return {
        "version": VERSION,
        "review_revision": 0,
        "saved": False,
        "dirty": False,
        "title": "",
        "ignored": [],
        "overrides": {},
        "manual_changes": [],
        "audit": [],
        "undo_stack": [],
        "redo_stack": [],
    }


def load(jdir):
    try:
        with open(_path(jdir), encoding="utf-8") as handle:
            state = json.load(handle)
        if state.get("version") != VERSION:
            return _default()
        return state
    except (OSError, json.JSONDecodeError):
        return _default()


def save(jdir, state):
    _atomic_json(_path(jdir), state)


def _core(state):
    return {
        "ignored": copy.deepcopy(state["ignored"]),
        "overrides": copy.deepcopy(state["overrides"]),
        "manual_changes": copy.deepcopy(state["manual_changes"]),
    }


def _restore_core(state, core):
    for key in ("ignored", "overrides", "manual_changes"):
        state[key] = copy.deepcopy(core[key])


def _event(action, target=None, before=None, after=None, note=""):
    return {
        "event_id": str(uuid.uuid4()),
        "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "action": action,
        "target_id": target,
        "before": before,
        "after": after,
        "note": (note or "")[:1000],
    }


def _automatic(jdir):
    with open(_automatic_path(jdir), encoding="utf-8") as handle:
        return json.load(handle)


def _find_change(auto, state, change_id):
    for change in auto.get("changes", []):
        if change.get("id") == change_id:
            return change
    for change in state["manual_changes"]:
        if change.get("id") == change_id:
            return change
    return None


def apply_action(jdir, action, expected_revision=None):
    state = load(jdir)
    if expected_revision is not None and int(expected_revision) != state["review_revision"]:
        raise ReviewConflict("Review changed in another tab; reload before applying this action.")
    auto = _automatic(jdir)
    kind = action.get("action")
    target = action.get("change_id")
    note = action.get("note", "")
    before = _core(state)

    if kind == "ignore":
        if not _find_change(auto, state, target):
            raise ValueError("unknown change")
        if target not in state["ignored"]:
            state["ignored"].append(target)
    elif kind == "restore":
        state["ignored"] = [item for item in state["ignored"] if item != target]
    elif kind == "reclassify":
        if not _find_change(auto, state, target):
            raise ValueError("unknown change")
        change_type = action.get("type")
        if change_type not in ALLOWED_TYPES:
            raise ValueError("invalid change type")
        color = action.get("color") or DEFAULT_COLORS[change_type]
        if not isinstance(color, str) or not color.startswith("#") or len(color) != 7:
            raise ValueError("invalid color")
        state["overrides"][target] = {"type": change_type, "color": color, "note": note}
    elif kind == "add_manual":
        change_type = action.get("type")
        if change_type not in ALLOWED_TYPES:
            raise ValueError("invalid change type")
        a, b = action.get("a"), action.get("b")
        if change_type == "added" and not b:
            raise ValueError("added changes require a modified-document region")
        if change_type == "deleted" and not a:
            raise ValueError("deleted changes require an original-document region")
        if change_type in {"modified", "moved", "formatting"} and (not a or not b):
            raise ValueError("paired regions are required for this change type")
        manual = {
            "id": f"manual-{uuid.uuid4().hex[:12]}",
            "type": change_type,
            "snippet": action.get("snippet") or "Manually marked region",
            "text_a": action.get("text_a", ""), "text_b": action.get("text_b", ""),
            "a": a, "b": b,
            "anchor_a": _anchor(a), "anchor_b": _anchor(b),
            "source": "manual", "review_status": "active",
            "color": action.get("color") or DEFAULT_COLORS[change_type],
            "confidence": 1.0, "match_method": "manual",
            "note": note,
        }
        state["manual_changes"].append(manual)
        target = manual["id"]
    elif kind == "reset":
        state["ignored"] = []
        state["overrides"] = {}
        state["manual_changes"] = []
    else:
        raise ValueError("unsupported review action")

    after = _core(state)
    state["undo_stack"].append({"before": before, "after": after, "action": kind, "target": target})
    state["redo_stack"] = []
    state["review_revision"] += 1
    state["dirty"] = True
    state["audit"].append(_event(kind, target, before, after, note))
    save(jdir, state)
    invalidate_artifacts(jdir)
    return payload(jdir, state=state, automatic=auto)


def _anchor(side):
    if not side or not side.get("rects"):
        return {"page": 0, "y": 0}
    rect = side["rects"][0]
    return {"page": rect["page"], "y": rect["y0"]}


def undo(jdir, expected_revision=None):
    state = load(jdir)
    if expected_revision is not None and int(expected_revision) != state["review_revision"]:
        raise ReviewConflict("Review changed in another tab; reload before undoing.")
    if not state["undo_stack"]:
        return payload(jdir, state=state)
    entry = state["undo_stack"].pop()
    before = _core(state)
    _restore_core(state, entry["before"])
    state["redo_stack"].append(entry)
    state["review_revision"] += 1
    state["dirty"] = True
    state["audit"].append(_event("undo", entry.get("target"), before, _core(state)))
    save(jdir, state)
    invalidate_artifacts(jdir)
    return payload(jdir, state=state)


def redo(jdir, expected_revision=None):
    state = load(jdir)
    if expected_revision is not None and int(expected_revision) != state["review_revision"]:
        raise ReviewConflict("Review changed in another tab; reload before redoing.")
    if not state["redo_stack"]:
        return payload(jdir, state=state)
    entry = state["redo_stack"].pop()
    before = _core(state)
    _restore_core(state, entry["after"])
    state["undo_stack"].append(entry)
    state["review_revision"] += 1
    state["dirty"] = True
    state["audit"].append(_event("redo", entry.get("target"), before, _core(state)))
    save(jdir, state)
    invalidate_artifacts(jdir)
    return payload(jdir, state=state)


def effective_changes(automatic, state):
    ignored = set(state["ignored"])
    effective = []
    ignored_changes = []
    for original in automatic.get("changes", []):
        change = copy.deepcopy(original)
        change.setdefault("source", "automatic")
        change.setdefault("review_status", "active")
        override = state["overrides"].get(change["id"])
        if override:
            change.update({"type": override["type"], "color": override["color"],
                           "review_status": "reclassified", "review_note": override.get("note", "")})
        if change["id"] in ignored:
            change["review_status"] = "ignored"
            ignored_changes.append(change)
        else:
            effective.append(change)
    for manual in state["manual_changes"]:
        change = copy.deepcopy(manual)
        override = state["overrides"].get(change["id"])
        if override:
            change.update({"type": override["type"], "color": override["color"],
                           "review_status": "reclassified"})
        if change["id"] in ignored:
            change["review_status"] = "ignored"
            ignored_changes.append(change)
        else:
            effective.append(change)
    return effective, ignored_changes


def _counts(changes, words_changed=0):
    counter = Counter(change.get("type") for change in changes)
    return {key: counter[key] for key in ("added", "deleted", "modified", "moved", "formatting")} | {
        "words_changed": words_changed,
    }


def payload(jdir, state=None, automatic=None):
    state = state or load(jdir)
    automatic = automatic or _automatic(jdir)
    changes, ignored = effective_changes(automatic, state)
    return {
        "review_revision": state["review_revision"],
        "saved": state["saved"], "dirty": state.get("dirty", False), "title": state["title"],
        "changes": changes, "ignored_changes": ignored,
        "counts": _counts(changes, automatic.get("counts", {}).get("words_changed", 0)),
        "automatic_counts": automatic.get("counts", {}),
        "audit": state["audit"],
        "can_undo": bool(state["undo_stack"]), "can_redo": bool(state["redo_stack"]),
    }


def mark_saved(jdir, title, expected_revision=None):
    state = load(jdir)
    if expected_revision is not None and int(expected_revision) != state["review_revision"]:
        raise ReviewConflict("Review changed in another tab; reload before saving.")
    before = {"saved": state["saved"], "title": state["title"]}
    state["saved"] = True
    state["dirty"] = False
    state["title"] = (title or "Saved PDF review").strip()[:160]
    state["review_revision"] += 1
    state["audit"].append(_event("save_review", None, before,
                                 {"saved": True, "title": state["title"]}))
    save(jdir, state)
    return payload(jdir, state=state)


def invalidate_artifacts(jdir):
    result = os.path.join(jdir, "result")
    for name in ("changes.xlsx", "reviewed_a.pdf", "reviewed_b.pdf", "review-package.zip"):
        try:
            os.unlink(os.path.join(result, name))
        except OSError:
            pass


def build_reviewed_pdf(jdir, side, out_path):
    automatic = _automatic(jdir)
    state = load(jdir)
    changes, _ = effective_changes(automatic, state)
    doc = fitz.open(os.path.join(jdir, f"norm_{side}.pdf"))
    for change in changes:
        side_payload = change.get(side)
        if not side_payload:
            continue
        color = change.get("color") or DEFAULT_COLORS.get(change.get("type"), "#7857b8")
        rgb = tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
        for rect_data in side_payload.get("rects", []):
            try:
                page = doc[int(rect_data["page"])]
                rect = fitz.Rect(rect_data["x0"], rect_data["y0"], rect_data["x1"], rect_data["y1"])
                annot = page.add_rect_annot(rect)
                annot.set_colors(stroke=rgb, fill=rgb)
                annot.set_opacity(0.22)
                annot.set_info(title="PDFComparer Review")
                annot.update()
            except Exception:
                continue
    doc.save(out_path)
    doc.close()
