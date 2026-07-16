/** Rectangle selection for reviewer-authored changes. */
export class ManualReviewSelector {
  constructor(panes, manifest, onConfirm) {
    this.panes = panes;
    this.manifest = manifest;
    this.onConfirm = onConfirm;
    this.active = false;
    this.selections = { a: null, b: null };
    this.elements = { a: null, b: null };
    this.drag = null;
    for (const side of ['a', 'b']) {
      panes[side].container.addEventListener('pointerdown', (event) => this.#down(side, event));
    }
    window.addEventListener('pointermove', (event) => this.#move(event));
    window.addEventListener('pointerup', (event) => this.#up(event));
    document.getElementById('manual-confirm').addEventListener('click', () => this.confirm());
    document.getElementById('manual-cancel').addEventListener('click', () => this.cancel());
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && this.active) this.cancel();
    });
  }

  start(type, note = '', confirmHandler = null) {
    this.cancel(false);
    this.active = true;
    this.type = type;
    this.note = note;
    this.confirmHandler = confirmHandler || this.onConfirm;
    document.body.classList.add('manual-mode');
    document.getElementById('manual-banner').hidden = false;
    const required = this.requiredSides;
    const exclusion = type.startsWith('exclude-');
    document.getElementById('manual-mode-title').textContent = exclusion ? 'Exclusion region mode' : 'Manual review mode';
    document.getElementById('manual-confirm').textContent = exclusion ? 'Add exclusion' : 'Confirm change';
    document.getElementById('manual-instructions').textContent = required.length === 2
      ? 'Drag one rectangle in each document. Press Esc to cancel.'
      : `Drag a rectangle in the ${required[0] === 'a' ? 'original' : 'revised'} document.`;
    this.#status();
  }

  get requiredSides() {
    if (this.type === 'exclude-a') return ['a'];
    if (this.type === 'exclude-b') return ['b'];
    if (this.type === 'added') return ['b'];
    if (this.type === 'deleted') return ['a'];
    return ['a', 'b'];
  }

  #down(side, event) {
    if (!this.active || !this.requiredSides.includes(side)) return;
    const page = event.target.closest('.page');
    if (!page) return;
    event.preventDefault();
    const pageNumber = Number(page.dataset.page);
    const bounds = page.getBoundingClientRect();
    const startX = Math.max(0, Math.min(bounds.width, event.clientX - bounds.left));
    const startY = Math.max(0, Math.min(bounds.height, event.clientY - bounds.top));
    this.elements[side]?.remove();
    const element = document.createElement('div');
    element.className = 'manual-selection';
    page.querySelector('.overlay-layer').append(element);
    this.elements[side] = element;
    this.drag = { side, page, pageNumber, bounds, startX, startY, x: startX, y: startY, element };
    this.#draw();
  }

  #move(event) {
    if (!this.drag) return;
    const { bounds } = this.drag;
    this.drag.x = Math.max(0, Math.min(bounds.width, event.clientX - bounds.left));
    this.drag.y = Math.max(0, Math.min(bounds.height, event.clientY - bounds.top));
    this.#draw();
  }

  #draw() {
    const d = this.drag;
    const x0 = Math.min(d.startX, d.x), y0 = Math.min(d.startY, d.y);
    const x1 = Math.max(d.startX, d.x), y1 = Math.max(d.startY, d.y);
    Object.assign(d.element.style, {
      left: `${x0 / d.bounds.width * 100}%`, top: `${y0 / d.bounds.height * 100}%`,
      width: `${(x1 - x0) / d.bounds.width * 100}%`, height: `${(y1 - y0) / d.bounds.height * 100}%`,
    });
  }

  #up() {
    if (!this.drag) return;
    const d = this.drag;
    const x0 = Math.min(d.startX, d.x), y0 = Math.min(d.startY, d.y);
    const x1 = Math.max(d.startX, d.x), y1 = Math.max(d.startY, d.y);
    if (x1 - x0 < 5 || y1 - y0 < 5) {
      d.element.remove();
      this.elements[d.side] = null;
    } else {
      const dims = this.manifest[d.side].pages[d.pageNumber];
      const rect = { page: d.pageNumber, x0: x0 / d.bounds.width * dims.w,
        y0: y0 / d.bounds.height * dims.h, x1: x1 / d.bounds.width * dims.w,
        y1: y1 / d.bounds.height * dims.h };
      this.selections[d.side] = { page_first: d.pageNumber, page_last: d.pageNumber, rects: [rect] };
    }
    this.drag = null;
    this.#status();
  }

  #status() {
    for (const side of ['a', 'b']) {
      const label = side === 'a' ? 'Original' : 'Revised';
      const required = this.requiredSides.includes(side);
      document.getElementById(`manual-${side}-state`).textContent =
        `${label}: ${this.selections[side] ? 'selected ✓' : required ? 'waiting' : 'not required'}`;
    }
    document.getElementById('manual-confirm').disabled =
      !this.requiredSides.every((side) => this.selections[side]);
  }

  async confirm() {
    if (!this.requiredSides.every((side) => this.selections[side])) return;
    try {
      await this.confirmHandler({ type: this.type, note: this.note,
        a: this.selections.a, b: this.selections.b });
      this.cancel();
    } catch { /* caller presents the error and selection remains editable */ }
  }

  cancel(hide = true) {
    this.active = false;
    this.drag = null;
    this.selections = { a: null, b: null };
    for (const side of ['a', 'b']) { this.elements[side]?.remove(); this.elements[side] = null; }
    document.body.classList.remove('manual-mode');
    document.getElementById('manual-mode-title').textContent = 'Manual review mode';
    document.getElementById('manual-confirm').textContent = 'Confirm change';
    if (hide) document.getElementById('manual-banner').hidden = true;
  }
}
