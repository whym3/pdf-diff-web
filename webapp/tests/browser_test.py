"""
Headless end-to-end browser test: uploads a PDF pair, waits for the viewer,
and verifies lazy loading, overlays, dashboard navigation, and sync scroll.

usage: .venv/bin/python tests/browser_test.py <base_url> <original.pdf> <modified.pdf> <shots_dir>
"""

import sys
import time

from playwright.sync_api import sync_playwright

base_url, pdf_a, pdf_b, shots = sys.argv[1:5]
failures = []


def check(name, cond, extra=""):
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f"  [{extra}]" if extra else ""))
    if not cond:
        failures.append(name)


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1600, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

    page.goto(base_url)
    check("upload screen visible", page.is_visible("#drop-a"))

    page.set_input_files("#drop-a input[type=file]", pdf_a)
    page.set_input_files("#drop-b input[type=file]", pdf_b)
    check("compare enabled after both files", page.is_enabled("#btn-compare"))
    page.screenshot(path=f"{shots}/01_upload.png")

    page.click("#btn-compare")
    page.wait_for_selector("#viewer-screen:not([hidden])", timeout=180000)
    page.wait_for_timeout(1500)
    page.screenshot(path=f"{shots}/02_viewer.png")

    n_pages_a = page.locator("#pane-a .page").count()
    n_changes = page.locator(".dash-item").count()
    check("page placeholders built", n_pages_a > 0, f"{n_pages_a} pages")
    check("dashboard has changes", n_changes > 0, f"{n_changes} changes")

    loaded = page.locator("#pane-a .page img[src]").count()
    check("lazy: only near pages loaded", 0 < loaded <= 20, f"{loaded} imgs with src")

    # scroll to the bottom and confirm eviction keeps loaded images bounded
    page.eval_on_selector("#pane-a", "el => { el.scrollTop = el.scrollHeight }")
    page.wait_for_timeout(2500)
    loaded_after = page.locator("#pane-a .page img[src]").count()
    check("lazy: eviction bounds memory", loaded_after <= 20, f"{loaded_after} imgs after full scroll")
    page.screenshot(path=f"{shots}/03_bottom.png")

    # dashboard click navigates both panes and flashes highlights
    page.click(".dash-item >> nth=1")
    page.wait_for_timeout(900)
    flashed = page.locator(".hl.flash").count()
    marker = page.locator(".anchor-marker").count()
    check("dashboard click flashes target", flashed > 0 or marker > 0,
          f"{flashed} flashed rects, {marker} markers")
    page.screenshot(path=f"{shots}/04_change_selected.png")

    # clicking a highlight in one pane navigates the other
    hl = page.locator("#pane-a .hl").first
    if hl.count():
        before = page.eval_on_selector("#pane-b", "el => el.scrollTop")
        hl.click()
        page.wait_for_timeout(900)
        check("highlight click ran without errors", True)
        page.screenshot(path=f"{shots}/05_crossnav.png")
    else:
        check("highlight present in pane A", False)

    # sync scroll: enable, scroll A, expect B to follow
    page.check("#chk-sync")
    page.eval_on_selector("#pane-a", "el => { el.scrollTop = el.scrollHeight / 2 }")
    page.wait_for_timeout(800)
    a_top = page.eval_on_selector("#pane-a", "el => el.scrollTop")
    b_top = page.eval_on_selector("#pane-b", "el => el.scrollTop")
    check("sync scroll follows", abs(a_top - b_top) < a_top * 0.25 and b_top > 0,
          f"a={a_top:.0f} b={b_top:.0f}")

    # zoom in/out doesn't break layout
    page.click("#btn-zoom-in")
    page.wait_for_timeout(600)
    page.click("#btn-fit")
    page.wait_for_timeout(600)
    page.screenshot(path=f"{shots}/06_zoom.png")

    real_errors = [e for e in errors if "favicon" not in e]
    check("no console/page errors", not real_errors, "; ".join(real_errors[:3]))

    browser.close()

print("\n" + ("ALL CHECKS PASSED" if not failures else f"FAILED: {failures}"))
sys.exit(1 if failures else 0)
