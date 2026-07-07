import { getJSON } from './api.js';

/**
 * Text search across both panes. Hits come from the server with page +
 * rects (PDF points); highlight divs are created lazily per page like the
 * change overlays, and prev/next walks all hits in document order.
 */
export class SearchManager {
  constructor(jobId, panes, manifest) {
    this.jobId = jobId;
    this.panes = panes;
    this.manifest = manifest;
    this.hits = [];                 // [{side, page, y, rects}]
    this.byPage = { a: new Map(), b: new Map() };  // page -> [hitIdx]
    this.built = { a: new Set(), b: new Set() };
    this.current = -1;
    this.timer = null;
    this.lastQuery = '';

    this.input = document.getElementById('search-input');
    this.countEl = document.getElementById('search-count');
    this.btnPrev = document.getElementById('search-prev');
    this.btnNext = document.getElementById('search-next');

    this.input.addEventListener('input', () => {
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.run(this.input.value), 350);
    });
    this.input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); this.step(e.shiftKey ? -1 : 1); }
      if (e.key === 'Escape') { this.clear(); this.input.value = ''; this.input.blur(); }
      e.stopPropagation();
    });
    this.btnPrev.addEventListener('click', () => this.step(-1));
    this.btnNext.addEventListener('click', () => this.step(1));
    document.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'f') {
        e.preventDefault();
        this.input.focus();
        this.input.select();
      }
    });
  }

  async run(query) {
    query = query.trim();
    if (query.length < 2) { this.clear(); return; }
    if (query === this.lastQuery) return;
    this.lastQuery = query;
    let res;
    try {
      res = await getJSON(`/api/jobs/${this.jobId}/search?q=${encodeURIComponent(query)}`);
    } catch {
      this.countEl.textContent = 'error';
      return;
    }
    if (query !== this.input.value.trim()) return; // stale response

    this.#removeAll();
    this.hits = [];
    for (const side of ['a', 'b']) {
      for (const h of res[side]) this.hits.push({ side, ...h });
    }
    this.hits.sort((x, y) => x.page - y.page || x.y - y.y || (x.side < y.side ? -1 : 1));
    this.byPage = { a: new Map(), b: new Map() };
    this.built = { a: new Set(), b: new Set() };
    this.hits.forEach((h, i) => {
      for (const r of h.rects) {
        if (!this.byPage[h.side].has(r.page)) this.byPage[h.side].set(r.page, []);
        this.byPage[h.side].get(r.page).push(i);
      }
    });
    for (const side of ['a', 'b']) {
      for (const page of this.panes[side].visible) this.ensurePage(side, page);
    }
    this.current = -1;
    this.suffix = res.truncated ? '+' : '';
    this.countA = res.a.length;
    this.countB = res.b.length;
    if (this.hits.length) this.step(1);
    else this.countEl.textContent = 'no matches';
  }

  clear() {
    this.#removeAll();
    this.hits = [];
    this.current = -1;
    this.lastQuery = '';
    this.countEl.textContent = '';
  }

  #removeAll() {
    for (const side of ['a', 'b']) {
      this.panes[side].container.querySelectorAll('.search-hl').forEach((el) => el.remove());
      this.built[side] = new Set();
    }
  }

  ensurePage(side, page) {
    if (this.built[side].has(page)) return;
    this.built[side].add(page);
    const hitIdxs = this.byPage[side].get(page);
    if (!hitIdxs) return;
    const layer = this.panes[side].overlayLayer(page);
    const dims = this.manifest[side].pages[page];
    const frag = document.createDocumentFragment();
    for (const i of new Set(hitIdxs)) {
      for (const r of this.hits[i].rects) {
        if (r.page !== page) continue;
        const div = document.createElement('div');
        div.className = 'search-hl' + (i === this.current ? ' current' : '');
        div.dataset.hitIdx = i;
        div.style.left = `${(r.x0 / dims.w) * 100}%`;
        div.style.top = `${(r.y0 / dims.h) * 100}%`;
        div.style.width = `${((r.x1 - r.x0) / dims.w) * 100}%`;
        div.style.height = `${((r.y1 - r.y0) / dims.h) * 100}%`;
        frag.append(div);
      }
    }
    layer.append(frag);
  }

  step(direction) {
    if (!this.hits.length) return;
    this.current = (this.current + direction + this.hits.length) % this.hits.length;
    const hit = this.hits[this.current];
    this.panes[hit.side].scrollToPoint(hit.page, hit.y);
    this.countEl.textContent =
      `${this.current + 1} / ${this.hits.length}${this.suffix}` +
      ` · ${this.countA}${this.suffix} original · ${this.countB}${this.suffix} modified`;
    this.#markCurrent();
    // page overlays may only exist after the scroll triggers the observer
    setTimeout(() => this.#markCurrent(), 350);
  }

  #markCurrent() {
    for (const side of ['a', 'b']) {
      this.panes[side].container.querySelectorAll('.search-hl.current')
        .forEach((el) => el.classList.remove('current'));
      this.panes[side].container
        .querySelectorAll(`.search-hl[data-hit-idx="${this.current}"]`)
        .forEach((el) => el.classList.add('current'));
    }
  }
}
