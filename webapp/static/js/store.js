/** Minimal central application store for review/workspace state. */
export class AppStore {
  constructor(initial = {}) {
    this.state = { ...initial };
    this.listeners = new Set();
  }

  get() { return this.state; }

  set(patch) {
    const next = typeof patch === 'function' ? patch(this.state) : patch;
    this.state = { ...this.state, ...next };
    for (const listener of this.listeners) listener(this.state);
  }

  subscribe(listener, immediate = true) {
    this.listeners.add(listener);
    if (immediate) listener(this.state);
    return () => this.listeners.delete(listener);
  }
}

export function toast(message, type = 'success') {
  const region = document.getElementById('toast-region');
  const element = document.createElement('div');
  element.className = `toast ${type}`;
  element.textContent = message;
  region.append(element);
  while (region.children.length > 3) region.firstElementChild.remove();
  setTimeout(() => element.remove(), 3600);
}
