"""Excel (.xlsx) export of the change list."""

import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

TYPE_FILLS = {
    "added": "DFF3E3",
    "deleted": "FDE3E3",
    "modified": "FFEDD5",
    "moved": "DDEBFB",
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
