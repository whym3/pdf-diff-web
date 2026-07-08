"""Excel (.xlsx) and printable HTML exports of the change list."""

import datetime
import html

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

TYPE_FILLS = {
    "added": "DFF3E3",
    "deleted": "FDE3E3",
    "modified": "FFEDD5",
    "moved": "DDEBFB",
}

TYPE_LABELS = {
    "added": "Added",
    "deleted": "Deleted",
    "modified": "Edited",
    "moved": "Moved",
}


def _pages_label(payload):
    if not payload:
        return "—"
    first, last = payload["page_first"] + 1, payload["page_last"] + 1
    return str(first) if first == last else f"{first}–{last}"


def build_xlsx(changes_payload, status, out_path):
    changes = changes_payload.get("changes", [])
    counts = changes_payload.get("counts", {})

    wb = Workbook()
    ws = wb.active
    ws.title = "Changes"

    headers = ["#", "Type", "Original page", "Modified page",
               "Original text", "Modified text"]
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="2A3140")
    for col, name in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=name)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(vertical="center")

    wrap = Alignment(wrap_text=True, vertical="top")
    for i, c in enumerate(changes, 1):
        row = i + 1
        ws.cell(row=row, column=1, value=i).alignment = Alignment(vertical="top")
        type_cell = ws.cell(row=row, column=2, value=c["type"])
        fill = TYPE_FILLS.get(c["type"])
        if fill:
            type_cell.fill = PatternFill("solid", fgColor=fill)
        type_cell.alignment = Alignment(vertical="top")
        ws.cell(row=row, column=3, value=_pages_label(c.get("a"))).alignment = wrap
        ws.cell(row=row, column=4, value=_pages_label(c.get("b"))).alignment = wrap
        ws.cell(row=row, column=5, value=c.get("text_a") or "").alignment = wrap
        ws.cell(row=row, column=6, value=c.get("text_b") or "").alignment = wrap

    for col, width in zip(range(1, 7), (6, 12, 14, 14, 70, 70)):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:F{len(changes) + 1}"

    summary = wb.create_sheet("Summary")
    rows = [
        ("Original file", status.get("orig_name", "original.pdf")),
        ("Modified file", status.get("mod_name", "modified.pdf")),
        ("Total changes", len(changes)),
        ("Added", counts.get("added", 0)),
        ("Deleted", counts.get("deleted", 0)),
        ("Modified", counts.get("modified", 0)),
        ("Moved", counts.get("moved", 0)),
        ("Diff engine", changes_payload.get("engine", "")),
        ("Generated (UTC)", datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M")),
    ]
    for r, (label, value) in enumerate(rows, 1):
        summary.cell(row=r, column=1, value=label).font = Font(bold=True)
        summary.cell(row=r, column=2, value=value)
    summary.column_dimensions["A"].width = 18
    summary.column_dimensions["B"].width = 50

    wb.save(out_path)


def _runs_html(runs, changed_class):
    parts = []
    for text, changed in runs:
        esc = html.escape(text)
        parts.append(f'<span class="{changed_class}">{esc}</span>' if changed else esc)
    return "".join(parts)


def _cell_html(change, side):
    inline = change.get("inline")
    if inline:
        return _runs_html(inline[side], "cut" if side == "a" else "add")
    return html.escape(change.get(f"text_{side}") or "")


def build_html(changes_payload, status):
    """Self-contained, print-friendly HTML report of the comparison."""
    changes = changes_payload.get("changes", [])
    counts = changes_payload.get("counts", {})
    suppressed = changes_payload.get("suppressed") or {}
    warning = changes_payload.get("warning")

    parts = []
    if counts.get("added"):
        parts.append(f"{counts['added']} added")
    if counts.get("deleted"):
        parts.append(f"{counts['deleted']} deleted")
    if counts.get("modified"):
        parts.append(f"{counts['modified']} edited")
    if counts.get("moved"):
        parts.append(f"{counts['moved']} moved")
    summary = (f"{len(changes)} difference{'s' if len(changes) != 1 else ''} found"
               + (" — " + ", ".join(parts) if parts else "")) if changes \
        else "No text differences found — both documents contain the same text."

    notes = []
    if warning:
        notes.append(html.escape(warning))
    n_suppressed = (suppressed.get("a", 0) or 0) + (suppressed.get("b", 0) or 0)
    if n_suppressed:
        notes.append(f"Repeating headers, footers and page numbers were ignored "
                     f"({n_suppressed} lines).")

    rows_html = []
    for i, c in enumerate(changes, 1):
        label = "Moved &amp; edited" if c.get("edited") else TYPE_LABELS.get(c["type"], c["type"])
        rows_html.append(
            f'<tr><td class="n">{i}</td>'
            f'<td><span class="badge b-{c["type"]}">{label}</span></td>'
            f'<td class="pg">{_pages_label(c.get("a"))}</td>'
            f'<td class="pg">{_pages_label(c.get("b"))}</td>'
            f'<td>{_cell_html(c, "a")}</td>'
            f'<td>{_cell_html(c, "b")}</td></tr>')

    generated = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M UTC")
    orig = html.escape(status.get("orig_name", "original.pdf"))
    mod = html.escape(status.get("mod_name", "modified.pdf"))
    notes_html = "".join(f'<p class="note">{n}</p>' for n in notes)

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>PDF comparison report</title>
<style>
  body {{ font-family: -apple-system, "Segoe UI", Roboto, sans-serif; color: #1e2430;
         margin: 32px auto; max-width: 1000px; padding: 0 16px; }}
  h1 {{ font-size: 22px; margin-bottom: 4px; }}
  .meta {{ color: #5a6272; font-size: 13px; margin-bottom: 6px; }}
  .summary {{ font-size: 15px; margin: 12px 0; }}
  .note {{ background: #fff4d6; color: #7a5b00; padding: 8px 12px; border-radius: 6px;
           font-size: 13px; }}
  table {{ border-collapse: collapse; width: 100%; font-size: 13px; }}
  th, td {{ border: 1px solid #d8deea; padding: 6px 8px; text-align: left;
            vertical-align: top; }}
  th {{ background: #2a3140; color: #fff; }}
  td.n, td.pg {{ white-space: nowrap; color: #5a6272; }}
  .badge {{ font-size: 11px; font-weight: 700; text-transform: uppercase;
            padding: 1px 7px; border-radius: 4px; white-space: nowrap; }}
  .b-added {{ background: #dff3e3; color: #1b7a3d; }}
  .b-deleted {{ background: #fde3e3; color: #b3261e; }}
  .b-modified {{ background: #ffedd5; color: #b06000; }}
  .b-moved {{ background: #ddebfb; color: #1b5fa8; }}
  .cut {{ background: #fde3e3; color: #b3261e; text-decoration: line-through; }}
  .add {{ background: #dff3e3; color: #1b7a3d; }}
  @media print {{ body {{ margin: 0; }} .note {{ border: 1px solid #eeda9c; }} }}
</style></head><body>
<h1>PDF comparison report</h1>
<div class="meta">Original: {orig} &nbsp;→&nbsp; Modified: {mod}</div>
<div class="meta">Generated {generated}</div>
<div class="summary">{html.escape(summary)}</div>
{notes_html}
<table>
<thead><tr><th>#</th><th>Type</th><th>Original page</th><th>Modified page</th>
<th>Original text</th><th>Modified text</th></tr></thead>
<tbody>{"".join(rows_html)}</tbody>
</table>
</body></html>"""
