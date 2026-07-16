/** Shared, persistent visibility state for change highlights and list rows. */

export const HIGHLIGHT_TYPES = ['added', 'deleted', 'modified', 'moved', 'formatting'];
export const HIGHLIGHT_STORAGE_KEY = 'pdfdiff-highlight-types-v2';

function loadVisibleTypes() {
  try {
    const saved = JSON.parse(localStorage.getItem(HIGHLIGHT_STORAGE_KEY));
    if (!saved || saved.version !== 2 || !Array.isArray(saved.visible)) {
      return new Set(HIGHLIGHT_TYPES);
    }
    const visible = saved.visible.filter((type) => HIGHLIGHT_TYPES.includes(type));
    if (visible.length !== saved.visible.length) return new Set(HIGHLIGHT_TYPES);
    return new Set(visible);
  } catch {
    return new Set(HIGHLIGHT_TYPES);
  }
}

export class HighlightVisibility {
  constructor(root = document) {
    this.root = root;
    this.visible = loadVisibleTypes();
    this.listeners = new Set();
    this.allButton = root.querySelector('[data-highlight-all]');
    this.typeButtons = [...root.querySelectorAll('[data-highlight-type]')];

    this.allButton?.addEventListener('click', () => {
      this.setAll(this.visible.size !== HIGHLIGHT_TYPES.length);
    });
    for (const button of this.typeButtons) {
      button.addEventListener('click', () => this.toggle(button.dataset.highlightType));
    }
    this.#renderControls();
  }

  isVisible(type) {
    return this.visible.has(type);
  }

  subscribe(listener, { immediate = true } = {}) {
    this.listeners.add(listener);
    if (immediate) listener(this.visible);
    return () => this.listeners.delete(listener);
  }

  toggle(type) {
    if (!HIGHLIGHT_TYPES.includes(type)) return;
    if (this.visible.has(type)) this.visible.delete(type);
    else this.visible.add(type);
    this.#changed();
  }

  setAll(show) {
    this.visible = new Set(show ? HIGHLIGHT_TYPES : []);
    this.#changed();
  }

  #changed() {
    localStorage.setItem(HIGHLIGHT_STORAGE_KEY, JSON.stringify({
      version: 2,
      visible: HIGHLIGHT_TYPES.filter((type) => this.visible.has(type)),
    }));
    this.#renderControls();
    for (const listener of this.listeners) listener(this.visible);
  }

  #renderControls() {
    for (const button of this.typeButtons) {
      const active = this.visible.has(button.dataset.highlightType);
      button.classList.toggle('active', active);
      button.setAttribute('aria-pressed', String(active));
    }
    if (!this.allButton) return;
    const all = this.visible.size === HIGHLIGHT_TYPES.length;
    const partial = this.visible.size > 0 && !all;
    this.allButton.classList.toggle('active', all);
    this.allButton.classList.toggle('partial', partial);
    this.allButton.setAttribute('aria-pressed', all ? 'true' : partial ? 'mixed' : 'false');
  }
}
