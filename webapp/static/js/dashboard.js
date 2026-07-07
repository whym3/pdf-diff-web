/** Change dashboard: summary, filter chips, clickable list, prev/next. */

export class Dashboard {
  constructor(changes, counts, onSelect) {
    this.changes = changes;
    this.onSelect = onSelect;         // (changeId) => void
    this.filter = 'all';
    this.activeId = null;
    this.listEl = document.getElementById('dash-list');
    this.posEl = document.getElementById('change-pos');

    const total = changes.length;
    document.getElementById('dash-summary').innerHTML =
      `<strong>${total}</strong> change${total === 1 ? '' : 's'} — ` +
      `${counts.added} added, ${counts.deleted} deleted, ` +
      `${counts.modified} modified, ${counts.moved} moved`;

    for (const chip of document.querySelectorAll('#dash-filters .chip')) {
      chip.addEventListener('click', () => {
        document.querySelector('#dash-filters .chip.active')?.classList.remove('active');
        chip.classList.add('active');
        this.filter = chip.dataset.filter;
        this.render();
      });
    }

    document.getElementById('btn-prev').addEventListener('click', () => this.step(-1));
    document.getElementById('btn-next').addEventListener('click', () => this.step(1));
    document.addEventListener('keydown', (e) => {
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;
      if (e.key === 'n') this.step(1);
      if (e.key === 'p') this.step(-1);
    });

    this.render();
  }

  get filtered() {
    return this.filter === 'all'
      ? this.changes
      : this.changes.filter((c) => c.type === this.filter);
  }

  static pagesLabel(change) {
    const fmt = (p) => (p ? `p.${p.page_first + 1}${p.page_last !== p.page_first ? `–${p.page_last + 1}` : ''}` : '—');
    return `${fmt(change.a)} &rarr; ${fmt(change.b)}`;
  }

  render() {
    const frag = document.createDocumentFragment();
    for (const change of this.filtered) {
      const item = document.createElement('div');
      item.className = 'dash-item' + (change.id === this.activeId ? ' active' : '');
      item.dataset.changeId = change.id;
      item.innerHTML =
        `<div class="di-head"><span class="badge badge-${change.type}">${change.type}</span>` +
        `<span class="di-pages">${Dashboard.pagesLabel(change)}</span></div>` +
        `<div class="di-snippet"></div>`;
      item.querySelector('.di-snippet').textContent = change.snippet;
      item.addEventListener('click', () => this.select(change.id));
      frag.append(item);
    }
    this.listEl.replaceChildren(frag);
    this.#updatePos();
  }

  select(changeId, { scrollList = false, notify = true } = {}) {
    this.activeId = changeId;
    this.listEl.querySelector('.dash-item.active')?.classList.remove('active');
    const item = this.listEl.querySelector(`.dash-item[data-change-id="${changeId}"]`);
    if (item) {
      item.classList.add('active');
      if (scrollList) item.scrollIntoView({ block: 'nearest' });
    }
    this.#updatePos();
    if (notify) this.onSelect(changeId);
  }

  step(direction) {
    const list = this.filtered;
    if (!list.length) return;
    let idx = list.findIndex((c) => c.id === this.activeId);
    idx = idx === -1 ? (direction > 0 ? 0 : list.length - 1)
                     : Math.min(list.length - 1, Math.max(0, idx + direction));
    this.select(list[idx].id, { scrollList: true });
  }

  #updatePos() {
    const list = this.filtered;
    const idx = list.findIndex((c) => c.id === this.activeId);
    this.posEl.textContent = list.length
      ? `${idx === -1 ? '–' : idx + 1} / ${list.length}`
      : '0 / 0';
  }
}
