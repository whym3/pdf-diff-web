"""Dual automatic/reviewed Excel and printable HTML exports."""

import datetime
import html
import json

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


TYPE_FILLS = {
    "added": "DFF3E3", "deleted": "FDE3E3", "modified": "FFEDD5",
    "moved": "DDEBFB", "formatting": "EEE7FA",
}
TYPE_LABELS = {
    "added": "Added", "deleted": "Deleted", "modified": "Edited",
    "moved": "Moved", "formatting": "Formatting",
}


def _pages_label(payload):
    if not payload:
        return "—"
    first, last = payload["page_first"] + 1, payload["page_last"] + 1
    return str(first) if first == last else f"{first}–{last}"


def _changes_sheet(wb, title, changes):
    ws = wb.create_sheet(title)
    headers = ["#", "Type", "Source", "Status", "Confidence", "Original page",
               "Modified page", "Original text", "Modified text", "Details"]
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="27364B")
    for col, name in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=name)
        cell.font, cell.fill = header_font, header_fill
    wrap = Alignment(wrap_text=True, vertical="top")
    for row, change in enumerate(changes, 2):
        values = [
            row - 1, TYPE_LABELS.get(change.get("type"), change.get("type")),
            change.get("source", "automatic"), change.get("review_status", "active"),
            round(float(change.get("confidence", 1)), 3), _pages_label(change.get("a")),
            _pages_label(change.get("b")), change.get("text_a", ""), change.get("text_b", ""),
            json.dumps(change.get("formatting_deltas") or [], ensure_ascii=False),
        ]
        for col, value in enumerate(values, 1):
            ws.cell(row=row, column=col, value=value).alignment = wrap
        fill = TYPE_FILLS.get(change.get("type"))
        if fill:
            ws.cell(row=row, column=2).fill = PatternFill("solid", fgColor=fill)
    for col, width in enumerate((6, 14, 12, 14, 12, 14, 14, 55, 55, 50), 1):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:J{max(1, len(changes) + 1)}"


def build_xlsx(automatic, status, out_path, reviewed=None):
    reviewed = reviewed or {"changes": automatic.get("changes", []), "audit": []}
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    auto_counts = automatic.get("counts", {})
    review_counts = reviewed.get("counts", auto_counts)
    rows = [
        ("Original file", status.get("orig_name", "original.pdf")),
        ("Modified file", status.get("mod_name", "modified.pdf")),
        ("Engine", automatic.get("engine", "")),
        ("Automatic changes", len(automatic.get("changes", []))),
        ("Reviewed changes", len(reviewed.get("changes", []))),
        ("Formatting changes", review_counts.get("formatting", 0)),
        ("Generated (UTC)", datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")),
    ]
    for row, (label, value) in enumerate(rows, 1):
        summary.cell(row=row, column=1, value=label).font = Font(bold=True)
        summary.cell(row=row, column=2, value=value)
    summary.column_dimensions["A"].width = 24
    summary.column_dimensions["B"].width = 60
    _changes_sheet(wb, "Automatic Changes", automatic.get("changes", []))
    _changes_sheet(wb, "Reviewed Changes", reviewed.get("changes", []))
    audit = wb.create_sheet("Audit Log")
    audit.append(["Timestamp UTC", "Action", "Target", "Note", "Before", "After"])
    for event in reviewed.get("audit", []):
        audit.append([event.get("timestamp_utc"), event.get("action"), event.get("target_id"),
                      event.get("note"), json.dumps(event.get("before"), ensure_ascii=False),
                      json.dumps(event.get("after"), ensure_ascii=False)])
    audit.freeze_panes = "A2"
    wb.save(out_path)


def _runs_html(runs, changed_class):
    return "".join(
        f'<span class="{changed_class}">{html.escape(text)}</span>' if changed else html.escape(text)
        for text, changed in runs
    )


def _cell_html(change, side):
    inline = change.get("inline")
    if inline:
        return _runs_html(inline[side], "cut" if side == "a" else "add")
    return html.escape(change.get(f"text_{side}") or "")


def _table(changes):
    rows = []
    for index, change in enumerate(changes, 1):
        label = "Moved &amp; edited" if change.get("edited") else html.escape(
            TYPE_LABELS.get(change.get("type"), change.get("type", "")))
        rows.append(
            f'<tr><td>{index}</td><td><span class="badge b-{change.get("type")}">{label}</span></td>'
            f'<td>{html.escape(change.get("source", "automatic"))}</td>'
            f'<td>{_pages_label(change.get("a"))}</td><td>{_pages_label(change.get("b"))}</td>'
            f'<td>{_cell_html(change, "a")}</td><td>{_cell_html(change, "b")}</td></tr>')
    return ("<table><thead><tr><th>#</th><th>Type</th><th>Source</th><th>Original page</th>"
            "<th>Modified page</th><th>Original</th><th>Modified</th></tr></thead><tbody>"
            + "".join(rows) + "</tbody></table>")


def build_html(automatic, status, reviewed=None):
    reviewed = reviewed or {"changes": automatic.get("changes", []), "audit": []}
    generated = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    audit_rows = "".join(
        f"<tr><td>{html.escape(event.get('timestamp_utc') or '')}</td>"
        f"<td>{html.escape(event.get('action') or '')}</td>"
        f"<td>{html.escape(event.get('target_id') or '')}</td>"
        f"<td>{html.escape(event.get('note') or '')}</td></tr>"
        for event in reviewed.get("audit", []))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>PDF comparison review</title><style>
body{{font:14px system-ui;color:#172033;margin:32px auto;max-width:1200px;padding:0 20px}}
h1{{margin-bottom:4px}}h2{{margin-top:32px;border-bottom:2px solid #dbe3ef;padding-bottom:8px}}
.meta{{color:#617087}}table{{border-collapse:collapse;width:100%;font-size:12px}}
th,td{{border:1px solid #dbe3ef;padding:7px;vertical-align:top;text-align:left}}th{{background:#27364b;color:white}}
.badge{{font-weight:700;padding:2px 6px;border-radius:4px}}.b-added{{background:#dff3e3}}.b-deleted{{background:#fde3e3}}
.b-modified{{background:#ffedd5}}.b-moved{{background:#ddebfb}}.b-formatting{{background:#eee7fa}}
.cut{{background:#fde3e3;text-decoration:line-through}}.add{{background:#dff3e3}}
</style></head><body><h1>PDF comparison review</h1>
<div class="meta">{html.escape(status.get('orig_name','original.pdf'))} → {html.escape(status.get('mod_name','modified.pdf'))}</div>
<div class="meta">Generated {generated} · Engine {html.escape(automatic.get('engine',''))}</div>
<h2>Automatic analysis</h2>{_table(automatic.get('changes', []))}
<h2>Reviewed result</h2>{_table(reviewed.get('changes', []))}
<h2>Audit log</h2><table><thead><tr><th>Timestamp</th><th>Action</th><th>Target</th><th>Note</th></tr></thead>
<tbody>{audit_rows}</tbody></table></body></html>"""
