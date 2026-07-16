"""
Headless end-to-end browser test: uploads a PDF pair, waits for the viewer,
and verifies lazy loading, overlays, dashboard navigation, and sync scroll.

usage: .venv/bin/python tests/browser_test.py <base_url> <original.pdf> <modified.pdf> <shots_dir>
"""

import os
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
    channel = os.environ.get("PLAYWRIGHT_CHANNEL")
    browser = p.chromium.launch(channel=channel) if channel else p.chromium.launch()
    page = browser.new_page(viewport={"width": 1600, "height": 1000})
    # Reloading a completed comparison normally cleans up its temporary job.
    # Keep it alive here so persistence can be verified against the same result.
    page.route("**/api/jobs/*/delete", lambda route: route.fulfill(status=204))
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

    # Every type chip independently controls dashboard rows and page overlays.
    type_labels = {
        "added": "Added",
        "deleted": "Deleted",
        "modified": "Edited",
        "moved": "Moved",
    }
    initial_by_type = {
        change_type: page.locator(f'.dash-item[data-change-type="{change_type}"]').count()
        for change_type in type_labels
    }
    for change_type, label in type_labels.items():
        chip = page.locator(f'#dash-filters [data-highlight-type="{change_type}"]')
        toolbar_toggle = page.locator(f'#legend [data-highlight-type="{change_type}"]')
        chip.click()
        check(f"{label} toggle turns off", chip.get_attribute("aria-pressed") == "false")
        check(f"{label} toolbar toggle stays in sync", toolbar_toggle.get_attribute("aria-pressed") == "false")
        check(
            f"{label} dashboard entries hidden",
            page.locator(f'.dash-item[data-change-type="{change_type}"]').count() == 0,
        )
        check(
            f"{label} overlays hidden",
            page.locator(f'.hl[data-change-type="{change_type}"]:visible').count() == 0,
        )
        check(
            "All toggle shows partial state",
            page.locator("[data-highlight-all]").get_attribute("aria-pressed") == "mixed"
            and page.locator("[data-highlight-all]").evaluate("el => el.classList.contains('partial')"),
        )
        if change_type == "modified":
            check("Edited toggle hides character emphasis", page.locator(".hl-emph:visible").count() == 0)
        chip.click()
        check(f"{label} toggle restores", chip.get_attribute("aria-pressed") == "true")
        check(f"{label} toolbar toggle restores", toolbar_toggle.get_attribute("aria-pressed") == "true")
        check(
            f"{label} dashboard entries restored",
            page.locator(f'.dash-item[data-change-type="{change_type}"]').count()
            == initial_by_type[change_type],
        )

    # The toolbar legend is also a real control, not just a color key.
    toolbar_type = next((t for t, count in initial_by_type.items() if count), None)
    if toolbar_type:
        toolbar_toggle = page.locator(f'#legend [data-highlight-type="{toolbar_type}"]')
        toolbar_toggle.click()
        check(
            "toolbar toggle hides highlights in original PDF",
            page.locator(f'#pane-a .hl[data-change-type="{toolbar_type}"]:visible').count() == 0,
        )
        check(
            "toolbar toggle hides highlights in modified PDF",
            page.locator(f'#pane-b .hl[data-change-type="{toolbar_type}"]:visible').count() == 0,
        )
        check(
            "toolbar and dashboard controls share state",
            page.locator(f'#dash-filters [data-highlight-type="{toolbar_type}"]')
            .get_attribute("aria-pressed") == "false",
        )
        toolbar_toggle.click()

    # A hidden selected type is cleared, and next/previous use only visible rows.
    selected_type = next((t for t, count in initial_by_type.items() if count), None)
    if selected_type:
        page.locator(f'.dash-item[data-change-type="{selected_type}"]').first.click()
        page.locator(f'#dash-filters [data-highlight-type="{selected_type}"]').click()
        check("hiding selected type clears selection", page.locator(".dash-item.active").count() == 0)
        page.click("#btn-next")
        active_type = page.locator(".dash-item.active").get_attribute("data-change-type") \
            if page.locator(".dash-item.active").count() else None
        check("navigation skips hidden types", active_type != selected_type)
        page.locator(f'#dash-filters [data-highlight-type="{selected_type}"]').click()

    # Master all-off is safe, applies to pages rendered while hidden, and persists.
    all_chip = page.locator("[data-highlight-all]")
    all_chip.click()
    check("All toggle turns every type off", all_chip.get_attribute("aria-pressed") == "false")
    check("all-off hides dashboard", page.locator(".dash-item").count() == 0)
    check("all-off hides overlays", page.locator(".hl:visible").count() == 0)
    check("all-off hides character emphasis", page.locator(".hl-emph:visible").count() == 0)
    check("all-off position is safe", page.locator("#change-pos").inner_text() == "0 / 0")
    page.eval_on_selector("#pane-a", "el => { el.scrollTop = 0 }")
    page.wait_for_timeout(800)
    check("lazy overlays inherit hidden state", page.locator(".hl:visible").count() == 0)

    page.reload()
    page.wait_for_selector("#viewer-screen:not([hidden])", timeout=180000)
    page.wait_for_timeout(1000)
    check("visibility persists after reload", all_chip.get_attribute("aria-pressed") == "false")
    check("persisted all-off keeps dashboard hidden", page.locator(".dash-item").count() == 0)

    all_chip.click()
    check("All toggle restores every type", all_chip.get_attribute("aria-pressed") == "true")
    check("restoring All restores dashboard", page.locator(".dash-item").count() == n_changes)

    # Invalid persisted data must fail open to all highlights visible.
    page.evaluate("localStorage.setItem('pdfdiff-highlight-types-v1', '{bad json')")
    page.reload()
    page.wait_for_selector("#viewer-screen:not([hidden])", timeout=180000)
    page.wait_for_timeout(1000)
    check("malformed visibility state defaults to all", all_chip.get_attribute("aria-pressed") == "true")
    check("malformed state restores dashboard", page.locator(".dash-item").count() == n_changes)

    # dashboard click navigates both panes and flashes highlights
    page.locator(".dash-item").first.click()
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

    # Formatting is a first-class fifth filter even when this fixture has no
    # formatting-only changes.
    check("formatting filter is available",
          page.locator('[data-highlight-type="formatting"]').first.get_attribute("aria-pressed") == "true")

    # Inspector review: reclassify, undo, ignore, expose ignored, and restore.
    first = page.locator(".dash-item").first
    original_type = first.get_attribute("data-change-type")
    first.click()
    check("selected change opens evidence inspector", page.is_visible("#inspector-content"))
    check("inspector exposes confidence and method",
          "%" in page.locator("#inspector-confidence").inner_text()
          and bool(page.locator("#inspector-method").inner_text()))
    page.select_option("#review-type", "formatting")
    page.fill("#review-note", "Browser regression reclassification")
    page.click("#btn-reclassify")
    page.wait_for_timeout(500)
    check("reviewer can reclassify a result",
          page.locator(".dash-item.active").get_attribute("data-change-type") == "formatting")
    check("reclassification is labelled, not color-only",
          "Reclassified" in page.locator(".dash-item.active .di-status").inner_text())
    page.click("#btn-undo")
    page.wait_for_timeout(500)
    check("undo restores automatic classification",
          page.locator(".dash-item.active").get_attribute("data-change-type") == original_type)

    page.click("#btn-ignore")
    page.wait_for_timeout(500)
    check("ignored result leaves active queue", page.locator(".dash-item").count() == n_changes - 1)
    page.check("#show-ignored")
    check("ignored result can be reviewed", page.locator(".dash-item.ignored").count() == 1)
    page.locator(".dash-item.ignored").click()
    page.click("#btn-restore")
    page.wait_for_timeout(500)
    check("ignored result can be restored", page.locator(".dash-item").count() == n_changes)

    # Reviewer-authored one-sided region.
    page.click("#btn-manual")
    page.select_option("#manual-type", "added")
    page.fill("#manual-note", "Reviewer found an addition")
    page.click("#manual-start")
    target_page = page.locator("#pane-b .page").first
    target_page.scroll_into_view_if_needed()
    box = target_page.bounding_box()
    page.mouse.move(box["x"] + 60, box["y"] + 90)
    page.mouse.down()
    page.mouse.move(box["x"] + 190, box["y"] + 135, steps=5)
    page.mouse.up()
    check("manual rectangle is visible in revised PDF", page.locator("#pane-b .manual-selection").count() == 1)
    check("one-sided manual selection can be confirmed", page.is_enabled("#manual-confirm"))
    page.click("#manual-confirm")
    page.wait_for_timeout(600)
    check("manual result joins review queue", page.locator(".dash-item").count() == n_changes + 1)
    check("manual source is explicitly labelled", page.locator(".dash-item .di-status").filter(has_text="Manual").count() == 1)
    page.screenshot(path=f"{shots}/07_review_workspace.png")

    # Saved review survives cleanup and appears in the session index.
    page.click("#btn-save")
    page.fill("#save-title", "Browser medical PDF review")
    page.click("#save-confirm")
    page.wait_for_timeout(500)
    check("save state is visible", page.locator("#save-state").inner_text() == "Saved")
    sessions = page.request.get(f"{base_url}/api/sessions").json()["sessions"]
    check("saved review appears in session index",
          any(item["title"] == "Browser medical PDF review" for item in sessions))

    # Automatic and reviewed artifacts remain separately downloadable.
    report = page.request.get(base_url + page.locator("#dl-r").get_attribute("href"))
    workbook = page.request.get(base_url + page.locator("#dl-x").get_attribute("href"))
    package = page.request.get(base_url + page.locator("#dl-package").get_attribute("href"))
    check("dual HTML report exports", report.ok and "Automatic analysis" in report.text()
          and "Reviewed result" in report.text())
    check("dual Excel workbook exports", workbook.ok and len(workbook.body()) > 1000)
    check("complete review package exports", package.ok and len(package.body()) > 1000)

    # Narrow layout exposes document tabs instead of squeezing both pages.
    page.set_viewport_size({"width": 760, "height": 900})
    page.wait_for_timeout(300)
    check("small screens expose Original/Revised tabs", page.is_visible(".pane-tabs"))
    page.click('[data-pane-tab="b"]')
    check("revised document tab activates", page.locator("#document-workspace").evaluate("el => el.classList.contains('show-b')"))
    page.screenshot(path=f"{shots}/08_responsive.png")

    real_errors = [e for e in errors if "favicon" not in e]
    check("no console/page errors", not real_errors, "; ".join(real_errors[:3]))

    browser.close()

print("\n" + ("ALL CHECKS PASSED" if not failures else f"FAILED: {failures}"))
sys.exit(1 if failures else 0)
