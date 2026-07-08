/**
 * Anchor-based synchronized scrolling. Anchors are matched words sampled
 * one per (page, 30pt band): parallel arrays {ids, page, y} per side,
 * each sorted by that side's (page, y).
 */

export class SyncScroll {
  constructor(panes, anchorsA, anchorsB) {
    this.panes = panes;                       // {a, b}
    this.enabled = false;
    this.suppress = { a: 0, b: 0 };
    this.anchors = { a: anchorsA, b: anchorsB };
    this.posById = {
      a: this.#idMap(anchorsA),
      b: this.#idMap(anchorsB),
    };
    this.pending = { a: false, b: false };
    this.pausedUntil = 0;

    for (const side of ['a', 'b']) {
      panes[side].container.addEventListener('scroll', () => this.#onScroll(side), { passive: true });
    }
  }

  #idMap(anchors) {
    const map = new Map();
    anchors.ids.forEach((id, i) => map.set(id, { page: anchors.page[i], y: anchors.y[i] }));
    return map;
  }

  setEnabled(enabled) {
    this.enabled = enabled;
    if (enabled) this.#align('a'); // snap the other pane on enable
  }

  /**
   * Ignore scroll events for a short window. Called before programmatic
   * navigation (dashboard/highlight clicks) which positions BOTH panes
   * precisely — anchor-based re-alignment must not override that.
   */
  pauseFor(ms = 600) {
    this.pausedUntil = performance.now() + ms;
  }

  #onScroll(side) {
    if (!this.enabled) return;
    if (performance.now() < this.pausedUntil) return;
    if (this.suppress[side] > 0) { this.suppress[side]--; return; }
    if (this.pending[side]) return;
    this.pending[side] = true;
    requestAnimationFrame(() => {
      this.pending[side] = false;
      this.#align(side);
    });
  }

  /** Aligns the *other* pane to the first anchor in `side`'s viewport. */
  #align(side) {
    const other = side === 'a' ? 'b' : 'a';
    const pane = this.panes[side];
    const top = pane.viewportTopPoint();
    const anchors = this.anchors[side];
    const n = anchors.ids.length;
    if (!n) return;

    // binary search: last anchor at/before the viewport top
    let lo = 0, hi = n - 1, idx = 0;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const before = anchors.page[mid] < top.page ||
        (anchors.page[mid] === top.page && anchors.y[mid] <= top.y);
      if (before) { idx = mid; lo = mid + 1; }
      else hi = mid - 1;
    }

    const id = anchors.ids[idx];
    const target = this.posById[other].get(id);
    if (!target) return;

    // keep the same viewport offset the anchor has in the source pane
    const srcDelta = pane.contentTopFor(anchors.page[idx], anchors.y[idx]) - pane.container.scrollTop;
    const otherPane = this.panes[other];
    const newTop = Math.max(0, otherPane.contentTopFor(target.page, target.y) - srcDelta);
    if (Math.abs(newTop - otherPane.container.scrollTop) < 2) return;
    this.suppress[other]++;
    otherPane.container.scrollTop = newTop;
  }
}
