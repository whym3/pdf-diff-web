import { pageURL } from './api.js';

const PAGE_GAP = 12;          // must match .page margin-bottom in CSS
const MAX_LOADED_PAGES = 16;  // per pane; images beyond this get evicted
const BASE_RENDER_SCALE = 1.5;

/**
 * One scrollable PDF pane. Renders fixed-size page placeholders from the
 * manifest (so scroll height is exact with nothing loaded), lazy-loads page
 * PNGs via IntersectionObserver, and evicts far-away images to keep browser
 * memory flat on 500-page documents.
 */
export class PdfPane {
  constructor(container, side, jobId, pages, zoomBuckets, callbacks = {}) {
    this.container = container;
    this.side = side;
    this.jobId = jobId;
    this.pages = pages;                 // [{w, h}] in PDF points
    this.zoomBuckets = zoomBuckets;
    this.onPageVisible = callbacks.onPageVisible || null;  // overlay creation hook
    this.onScroll = callbacks.onScroll || null;            // sync-scroll hook

    this.scale = 1.2;                   // CSS px per PDF point
    this.pageEls = [];
    this.imgEls = [];
    this.offsets = [];                  // page top offset in px (content coords)
    this.visible = new Set();
    this.loaded = new Map();            // page -> last-visible sequence
    this.seq = 0;
    this.zoomTimer = null;

    this.#build();
    this.#observe();
    this.container.addEventListener('scroll', () => {
      if (this.onScroll) this.onScroll(this);
    }, { passive: true });
  }

  #build() {
    const frag = document.createDocumentFragment();
    this.pages.forEach((p, i) => {
      const div = document.createElement('div');
      div.className = 'page';
      div.dataset.page = i;
      const img = document.createElement('img');
      img.alt = '';
      img.draggable = false;
      img.addEventListener('load', () => img.classList.add('loaded'));
      const num = document.createElement('div');
      num.className = 'page-num';
      num.textContent = i + 1;
      const overlay = document.createElement('div');
      overlay.className = 'overlay-layer';
      div.append(img, num, overlay);
      frag.append(div);
      this.pageEls.push(div);
      this.imgEls.push(img);
    });
    this.container.append(frag);
    this.#applyScale();
  }

  #applyScale() {
    let y = PAGE_GAP;
    this.offsets = [];
    this.pages.forEach((p, i) => {
      const el = this.pageEls[i];
      el.style.width = `${p.w * this.scale}px`;
      el.style.height = `${p.h * this.scale}px`;
      this.offsets.push(y);
      y += p.h * this.scale + PAGE_GAP;
    });
  }

  #observe() {
    this.observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        const page = Number(entry.target.dataset.page);
        if (entry.isIntersecting) {
          this.visible.add(page);
          this.#loadPage(page);
          if (this.onPageVisible) this.onPageVisible(this, page);
        } else {
          this.visible.delete(page);
        }
      }
      this.#evict();
    }, { root: this.container, rootMargin: '150% 0px' });
    this.pageEls.forEach((el) => this.observer.observe(el));
  }

  get zoomBucket() {
    // smallest server bucket that stays sharp at the current display scale
    const need = this.scale * (window.devicePixelRatio || 1);
    for (const b of this.zoomBuckets) {
      if (b * BASE_RENDER_SCALE >= need) return b;
    }
    return this.zoomBuckets[this.zoomBuckets.length - 1];
  }

  #loadPage(page) {
    const img = this.imgEls[page];
    const url = pageURL(this.jobId, this.side, page, this.zoomBucket);
    if (img.dataset.src !== url) {
      img.classList.remove('loaded');
      img.src = url;
      img.dataset.src = url;
    }
    this.loaded.set(page, ++this.seq);
  }

  #evict() {
    if (this.loaded.size <= MAX_LOADED_PAGES) return;
    const candidates = [...this.loaded.entries()]
      .filter(([page]) => !this.visible.has(page))
      .sort((x, y) => x[1] - y[1]);
    for (const [page] of candidates) {
      if (this.loaded.size <= MAX_LOADED_PAGES) break;
      const img = this.imgEls[page];
      img.removeAttribute('src');
      img.removeAttribute('data-src');
      img.classList.remove('loaded');
      this.loaded.delete(page);
    }
  }

  setScale(scale, anchorViewport = true) {
    scale = Math.min(4, Math.max(0.3, scale));
    if (Math.abs(scale - this.scale) < 1e-4) return;
    // keep the current viewport point stable across the zoom change
    const keep = anchorViewport ? this.viewportTopPoint() : null;
    this.scale = scale;
    this.#applyScale();
    if (keep) this.scrollToPoint(keep.page, keep.y, 0);
    // reload visible pages at the (possibly) new zoom bucket, debounced
    clearTimeout(this.zoomTimer);
    this.zoomTimer = setTimeout(() => {
      for (const page of this.visible) this.#loadPage(page);
    }, 250);
  }

  fitWidth() {
    const maxW = Math.max(...this.pages.map((p) => p.w));
    this.setScale((this.container.clientWidth - 28) / maxW);
  }

  /** {page, y} (PDF points) of the point at the top of the viewport. */
  viewportTopPoint() {
    const top = this.container.scrollTop;
    let lo = 0, hi = this.offsets.length - 1, page = 0;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (this.offsets[mid] <= top) { page = mid; lo = mid + 1; }
      else hi = mid - 1;
    }
    return { page, y: (top - this.offsets[page]) / this.scale };
  }

  /** Scrolls so (page, yPt) sits `fraction` of the way down the viewport. */
  scrollToPoint(page, yPt, fraction = 0.33) {
    page = Math.min(Math.max(page, 0), this.offsets.length - 1);
    const target = this.offsets[page] + yPt * this.scale
      - this.container.clientHeight * fraction;
    this.container.scrollTop = Math.max(0, target);
  }

  contentTopFor(page, yPt) {
    return this.offsets[page] + yPt * this.scale;
  }

  overlayLayer(page) {
    return this.pageEls[page].querySelector('.overlay-layer');
  }
}
