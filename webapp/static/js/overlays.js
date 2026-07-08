/**
 * Highlight overlays: clickable translucent rects positioned in percent of
 * page size (zoom-independent). Created lazily per page on first visibility
 * and kept (cheap DOM; they carry the click targets).
 */

const COLOR_CLASS = { red: 'hl-red', green: 'hl-green', blue: 'hl-blue', orange: 'hl-orange' };

function rectColor(change, side) {
  if (change.type === 'moved') return 'blue';
  if (change.type === 'added') return 'green';
  if (change.type === 'deleted') return 'red';
  return 'orange'; // modified — same color on both sides, matching the list
}

export class OverlayManager {
  constructor(changes, panes, manifest, onHighlightClick, emph) {
    this.changes = changes;
    this.changeById = new Map(changes.map((c) => [c.id, c]));
    this.panes = panes;                  // {a: PdfPane, b: PdfPane}
    this.manifest = manifest;
    this.onHighlightClick = onHighlightClick;
    this.beforeScroll = null;   // hook: called before programmatic navigation
    this.byPage = { a: new Map(), b: new Map() };  // page -> [{rect, changeId, color}]
    this.emphByPage = { a: new Map(), b: new Map() };  // page -> [rect]
    this.builtPages = { a: new Set(), b: new Set() };

    for (const change of changes) {
      for (const side of ['a', 'b']) {
        const payload = change[side];
        if (!payload) continue;
        const color = rectColor(change, side);
        for (const rect of payload.rects) {
          if (!this.byPage[side].has(rect.page)) this.byPage[side].set(rect.page, []);
          this.byPage[side].get(rect.page).push({ rect, changeId: change.id, color });
        }
      }
    }
    // char-level emphasis: the exact characters that differ inside edited words
    for (const side of ['a', 'b']) {
      for (const rect of (emph && emph[side]) || []) {
        if (!this.emphByPage[side].has(rect.page)) this.emphByPage[side].set(rect.page, []);
        this.emphByPage[side].get(rect.page).push(rect);
      }
    }
  }

  ensurePage(side, page) {
    if (this.builtPages[side].has(page)) return;
    this.builtPages[side].add(page);
    const entries = this.byPage[side].get(page);
    const emphs = this.emphByPage[side].get(page);
    if (!entries && !emphs) return;
    const layer = this.panes[side].overlayLayer(page);
    const dims = this.manifest[side].pages[page];
    const frag = document.createDocumentFragment();
    for (const { rect, changeId, color } of entries || []) {
      const div = document.createElement('div');
      div.className = `hl ${COLOR_CLASS[color]}`;
      div.dataset.changeId = changeId;
      div.style.left = `${(rect.x0 / dims.w) * 100}%`;
      div.style.top = `${(rect.y0 / dims.h) * 100}%`;
      div.style.width = `${((rect.x1 - rect.x0) / dims.w) * 100}%`;
      div.style.height = `${((rect.y1 - rect.y0) / dims.h) * 100}%`;
      div.title = 'Click to show this change in the other document';
      div.addEventListener('click', (e) => {
        e.stopPropagation();
        this.onHighlightClick(side, changeId);
      });
      frag.append(div);
    }
    for (const rect of emphs || []) {
      const div = document.createElement('div');
      div.className = 'hl-emph';
      div.style.left = `${(rect.x0 / dims.w) * 100}%`;
      div.style.top = `${(rect.y0 / dims.h) * 100}%`;
      div.style.width = `${((rect.x1 - rect.x0) / dims.w) * 100}%`;
      div.style.height = `${((rect.y1 - rect.y0) / dims.h) * 100}%`;
      frag.append(div);
    }
    layer.append(frag);
  }

  /**
   * Scrolls the given sides to a change and flashes it.
   * sides: array like ['a','b'] or ['b'].
   */
  navigateTo(changeId, sides) {
    const change = this.changeById.get(changeId);
    if (!change) return;
    if (this.beforeScroll) this.beforeScroll();
    for (const side of sides) {
      const pane = this.panes[side];
      const payload = change[side];
      if (payload && payload.rects.length) {
        // topmost rect in document order, not merely first in reading order
        const r = payload.rects.reduce((best, x) =>
          (x.page < best.page || (x.page === best.page && x.y0 < best.y0)) ? x : best,
          payload.rects[0]);
        pane.scrollToPoint(r.page, r.y0);
      } else {
        const anchor = change[`anchor_${side}`] || { page: 0, y: 0 };
        pane.scrollToPoint(anchor.page, anchor.y);
        this.#flashMarker(side, anchor);
      }
    }
    // overlays for the target pages are created asynchronously when the
    // IntersectionObserver fires after the scroll; flash on a short delay
    setTimeout(() => this.#flashRects(changeId, sides), 350);
  }

  #flashRects(changeId, sides) {
    for (const side of sides) {
      const paneEl = this.panes[side].container;
      for (const el of paneEl.querySelectorAll(`.hl[data-change-id="${changeId}"]`)) {
        el.classList.remove('flash');
        void el.offsetWidth; // restart animation
        el.classList.add('flash');
      }
    }
  }

  #flashMarker(side, anchor) {
    const pane = this.panes[side];
    const layer = pane.overlayLayer(anchor.page);
    const dims = this.manifest[side].pages[anchor.page];
    const marker = document.createElement('div');
    marker.className = 'anchor-marker';
    marker.style.top = `${(anchor.y / dims.h) * 100}%`;
    layer.append(marker);
    setTimeout(() => marker.remove(), 2100);
  }
}
