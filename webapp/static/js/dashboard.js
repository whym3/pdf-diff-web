/** Change dashboard: summary, filter chips, clickable list, prev/next. */

export class Dashboard {
  static TYPE_LABELS = { added: 'added', deleted: 'deleted', modified: 'edited', moved: 'moved', formatting: 'formatting' };

  constructor(changes, counts, onSelect, meta = {}) {
    this.changes = changes;
    this.counts = counts;
    this.onSelect = onSelect;         // (changeId) => void
    this.highlightVisibility = meta.highlightVisibility;
    this.activeId = null;
    this.listEl = document.getElementById('dash-list');
    this.posEl = document.getElementById('change-pos');

    this.summaryEl = document.getElementById('dash-summary');
    this.#renderSummary();
    const nSuppressed = ((meta.suppressed || {}).a || 0) + ((meta.suppressed || {}).b || 0);
    if (nSuppressed) {
      const note = document.createElement('div');
      note.className = 'summary-note';
      note.title = 'Turn off "Ignore repeating headers & footers" in Settings to compare them too';
      note.textContent = `Repeating headers & footers ignored (${nSuppressed} lines)`;
      this.summaryEl.append(note);
    }

    this.highlightVisibility?.subscribe(() => {
      const active = this.changes.find((change) => change.id === this.activeId);
      if (active && !this.highlightVisibility.isVisible(active.type)) this.activeId = null;
      this.render();
    }, { immediate: false });

    document.getElementById('btn-prev').addEventListener('click', () => this.step(-1));
    document.getElementById('btn-next').addEventListener('click', () => this.step(1));
    document.addEventListener('keydown', (e) => {
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;
      if (e.key === 'n') this.step(1);
      if (e.key === 'p') this.step(-1);
    });

    this.render();
  }

  setChanges(changes, counts = {}) {
    this.changes = changes;
    this.counts = counts;
    if (!changes.some((change) => change.id === this.activeId)) this.activeId = null;
    this.render();
  }

  get filtered() {
    return this.highlightVisibility
      ? this.changes.filter((change) => this.highlightVisibility.isVisible(change.type))
      : this.changes;
  }

  static pagesLabel(change) {
    const fmt = (p) => (p ? `p.${p.page_first + 1}${p.page_last !== p.page_first ? `–${p.page_last + 1}` : ''}` : '—');
    return `${fmt(change.a)} &rarr; ${fmt(change.b)}`;
  }

  static #runsInto(el, runs, changedClass) {
    for (const [text, changed] of runs) {
      if (changed) {
        const span = document.createElement('span');
        span.className = changedClass;
        span.textContent = text;
        el.append(span);
      } else {
        el.append(document.createTextNode(text));
      }
    }
  }

  render() {
    const frag = document.createDocumentFragment();
    if (!this.filtered.length) {
      const empty = document.createElement('div');
      empty.className = 'dash-empty';
      empty.textContent = this.changes.length
        ? 'No changes of this type.'
        : 'Both documents contain the same text.';
      frag.append(empty);
    }
    for (const change of this.filtered) {
      const item = document.createElement('div');
      item.className = 'dash-item' + (change.id === this.activeId ? ' active' : '');
      item.dataset.changeId = change.id;
      item.dataset.changeType = change.type;
      const label = change.edited ? 'moved & edited' : Dashboard.TYPE_LABELS[change.type] || change.type;
      item.innerHTML =
        `<div class="di-head"><span class="badge badge-${change.type}">${label}</span>` +
        `<span class="di-pages">${Dashboard.pagesLabel(change)}</span>` +
        `<span class="di-status">${change.review_status === 'reclassified' ? '↻ Reclassified' : change.source === 'manual' ? '✎ Manual' : change.review_status === 'ignored' ? '⊘ Ignored' : '◉ Automatic'}</span></div>`;
      item.classList.toggle('ignored', change.review_status === 'ignored');
      if (change.inline) {
        // old→new preview with the exact changed parts marked
        const diffEl = document.createElement('div');
        diffEl.className = 'di-diff';
        const oldEl = document.createElement('div');
        oldEl.className = 'di-old';
        Dashboard.#runsInto(oldEl, change.inline.a, 'chg');
        const newEl = document.createElement('div');
        newEl.className = 'di-new';
        Dashboard.#runsInto(newEl, change.inline.b, 'chg');
        diffEl.append(oldEl, newEl);
        item.append(diffEl);
      } else {
        const snippet = document.createElement('div');
        snippet.className = 'di-snippet';
        snippet.textContent = change.snippet;
        item.append(snippet);
      }
      item.addEventListener('click', () => this.select(change.id));
      frag.append(item);
    }
    this.listEl.replaceChildren(frag);
    this.#renderSummary();
    this.#updatePos();
  }

  #renderSummary() {
    const total = this.changes.length;
    if (!total) {
      this.summaryEl.innerHTML = '<span class="all-same">✓ No active differences</span>';
      return;
    }
    const visible = this.filtered.length;
    const parts = [];
    for (const type of ['added', 'deleted', 'modified', 'moved', 'formatting']) {
      if (this.counts?.[type]) parts.push(`${this.counts[type]} ${Dashboard.TYPE_LABELS[type]}`);
    }
    this.summaryEl.innerHTML = `<strong>${visible}</strong> visible of <strong>${total}</strong> total` +
      (parts.length ? `<br><span class="summary-words">${parts.join(' · ')}</span>` : '');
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
