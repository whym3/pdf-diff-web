import { deleteJSON, deleteJobBeacon, getJSON, pollJob, postForm, postJSON } from './api.js';
import { initUpload, PHASE_LABELS } from './upload.js';
import { PdfPane } from './viewer.js';
import { OverlayManager } from './overlays.js';
import { Dashboard } from './dashboard.js';
import { SyncScroll } from './syncscroll.js';
import { SearchManager } from './search.js';
import { HighlightVisibility } from './highlight_visibility.js';
import { ManualReviewSelector } from './manual_review.js';
import { AppStore, toast } from './store.js';

const state = new AppStore({ jobId: null, suppressBeacon: false, review: null,
  selectedId: null, automatic: null, status: null });

initUpload(enterViewer);
initGlobalControls();

const hashJob = (location.hash.match(/^#job=([A-Za-z0-9_-]+)/) || [])[1];
if (hashJob) resumeJob(hashJob);

function enterViewer(jobId) {
  history.replaceState(null, '', `#job=${jobId}`);
  startViewer(jobId).catch((error) => {
    toast(error.message || 'Unable to open this comparison.', 'error');
  });
}

async function resumeJob(jobId) {
  const box = document.getElementById('upload-progress');
  const label = document.getElementById('progress-label');
  const fill = document.getElementById('progress-fill');
  try {
    box.hidden = false;
    label.textContent = 'Resuming comparison…';
    await pollJob(jobId, (status) => {
      label.textContent = PHASE_LABELS[status.phase] || status.phase || status.status;
      if (typeof status.progress === 'number') fill.style.width = `${status.progress * 100}%`;
    });
    box.hidden = true;
    enterViewer(jobId);
  } catch {
    history.replaceState(null, '', location.pathname);
    box.hidden = true;
    toast('This comparison is no longer available. Upload the documents again.', 'error');
  }
}

function initGlobalControls() {
  const applyTheme = (theme) => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('pdfdiff-theme', theme);
  };
  document.getElementById('btn-theme').addEventListener('click', () => {
    applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
  });
  document.getElementById('btn-help').addEventListener('click', () => document.getElementById('help-dialog').showModal());
  document.getElementById('help-close').addEventListener('click', () => document.getElementById('help-dialog').close());
  document.getElementById('btn-saved-upload').addEventListener('click', showSavedReviews);
  document.getElementById('saved-close').addEventListener('click', () => document.getElementById('saved-dialog').close());
}

window.addEventListener('pagehide', () => {
  const current = state.get();
  if (current.jobId && !current.suppressBeacon) deleteJobBeacon(current.jobId);
});

function colorFor(type) {
  return { added: '#1b7a3d', deleted: '#b3261e', modified: '#b06000',
    moved: '#1b5fa8', formatting: '#7857b8' }[type] || '#1b5fa8';
}

async function startViewer(jobId) {
  state.set({ jobId });
  const [manifest, automatic, reviewed, anchorsA, anchorsB, status] = await Promise.all([
    getJSON(`/api/jobs/${jobId}/manifest`), getJSON(`/api/jobs/${jobId}/changes`),
    getJSON(`/api/jobs/${jobId}/review`), getJSON(`/api/jobs/${jobId}/anchors/a`),
    getJSON(`/api/jobs/${jobId}/anchors/b`), getJSON(`/api/jobs/${jobId}`),
  ]);
  state.set({ automatic, review: reviewed, status });
  document.getElementById('upload-screen').hidden = true;
  document.getElementById('viewer-screen').hidden = false;
  document.getElementById('name-a').textContent = status.orig_name || 'Original PDF';
  document.getElementById('name-b').textContent = status.mod_name || 'Revised PDF';
  document.getElementById('session-title').textContent = reviewed.title ||
    `${status.orig_name || 'Original'} → ${status.mod_name || 'Revised'}`;

  const warning = document.getElementById('warning-banner');
  if (automatic.warning) { warning.textContent = automatic.warning; warning.hidden = false; }
  const tocA = automatic.detected_elements?.a?.toc_pages || [];
  const tocB = automatic.detected_elements?.b?.toc_pages || [];
  document.getElementById('detected-elements').textContent = tocA.length || tocB.length
    ? `Likely contents pages detected — Original: ${tocA.map((p) => p + 1).join(', ') || 'none'}; Revised: ${tocB.map((p) => p + 1).join(', ') || 'none'}. They remain included unless Ignore TOC is enabled.`
    : 'No high-confidence table-of-contents pages were detected.';

  const links = {
    'dl-x': `/api/jobs/${jobId}/export.xlsx`, 'dl-r': `/api/jobs/${jobId}/report.html`,
    'dl-package': `/api/jobs/${jobId}/review-package.zip`,
    'dl-auto-a': `/api/jobs/${jobId}/download/a?mode=automatic`,
    'dl-reviewed-b': `/api/jobs/${jobId}/download/b?mode=reviewed`,
  };
  for (const [id, href] of Object.entries(links)) document.getElementById(id).href = href;
  const popover = document.getElementById('export-popover');
  document.getElementById('btn-export').addEventListener('click', () => { popover.hidden = !popover.hidden; });

  const panes = {};
  let overlays, searchManager;
  for (const side of ['a', 'b']) {
    panes[side] = new PdfPane(document.getElementById(`pane-${side}`), side, jobId,
      manifest[side].pages, manifest.zoom_buckets, { onPageVisible: (pane, page) => {
        overlays?.ensurePage(pane.side, page);
        searchManager?.ensurePage(pane.side, page);
      } });
  }

  const visibility = new HighlightVisibility();
  let dashboard;
  overlays = new OverlayManager(reviewed.changes, panes, manifest, (side, id) => {
    dashboard.select(id, { scrollList: true, notify: false });
    selectChange(id);
    overlays.navigateTo(id, [side === 'a' ? 'b' : 'a']);
  }, automatic.emph, visibility);
  for (const side of ['a', 'b']) for (const page of panes[side].visible) overlays.ensurePage(side, page);

  dashboard = new Dashboard(reviewed.changes, reviewed.counts, (id) => {
    selectChange(id);
    overlays.navigateTo(id, ['a', 'b']);
  }, { suppressed: automatic.suppressed, highlightVisibility: visibility });
  visibility.subscribe(() => {
    const selected = findSelected();
    if (selected && !visibility.isVisible(selected.type)) clearInspector();
  }, { immediate: false });

  const selector = new ManualReviewSelector(panes, manifest, async (selection) => {
    try { await applyReview({ action: 'add_manual', ...selection }); toast('Manual change added.'); }
    catch (error) { toast(error.message, 'error'); throw error; }
  });

  function reviewList() {
    const current = state.get().review;
    return document.getElementById('show-ignored').checked
      ? [...current.changes, ...current.ignored_changes] : current.changes;
  }

  function refreshReview(payload, { preserveEmphasis = false } = {}) {
    state.set({ review: payload });
    const list = reviewList();
    dashboard.setChanges(list, payload.counts);
    overlays.setChanges(payload.changes, { preserveEmphasis });
    document.getElementById('ignored-count').textContent = `(${payload.ignored_changes.length})`;
    document.getElementById('btn-undo').disabled = !payload.can_undo;
    document.getElementById('btn-redo').disabled = !payload.can_redo;
    document.getElementById('save-state').textContent = payload.dirty ? 'Unsaved review changes' : payload.saved ? 'Saved' : 'Not saved';
    document.getElementById('session-title').textContent = payload.title ||
      `${status.orig_name || 'Original'} → ${status.mod_name || 'Revised'}`;
    const selected = findSelected();
    if (selected) renderInspector(selected); else clearInspector();
  }

  async function applyReview(command, endpoint = 'actions') {
    const current = state.get().review;
    try {
      const payload = await postJSON(`/api/jobs/${jobId}/review/${endpoint}`,
        { ...command, expected_revision: current.review_revision });
      refreshReview(payload);
      return payload;
    } catch (error) {
      if (error.message.includes('another tab')) {
        refreshReview(await getJSON(`/api/jobs/${jobId}/review`));
        toast('Review was updated elsewhere. The latest revision is now loaded.', 'error');
      }
      throw error;
    }
  }

  function findSelected() {
    const id = state.get().selectedId;
    if (!id) return null;
    const review = state.get().review;
    return [...review.changes, ...review.ignored_changes].find((change) => change.id === id) || null;
  }

  function selectChange(id) {
    state.set({ selectedId: id });
    document.getElementById('inspector').classList.remove('inspector-collapsed');
    if (matchMedia('(max-width: 900px)').matches) document.getElementById('viewer-body').classList.add('dash-hidden');
    const selected = findSelected();
    if (selected) renderInspector(selected);
  }

  function clearInspector() {
    state.set({ selectedId: null });
    dashboard.activeId = null;
    document.getElementById('inspector-empty').hidden = false;
    document.getElementById('inspector-content').hidden = true;
    if (matchMedia('(max-width: 1250px)').matches) document.getElementById('inspector').classList.add('inspector-collapsed');
  }

  function renderInspector(change) {
    document.getElementById('inspector-empty').hidden = true;
    document.getElementById('inspector-content').hidden = false;
    const badge = document.getElementById('inspector-badge');
    badge.className = `badge badge-${change.type}`;
    badge.textContent = Dashboard.TYPE_LABELS[change.type] || change.type;
    document.getElementById('inspector-source').textContent =
      `${change.source === 'manual' ? '✎ Manual' : '◉ Automatic'} · ${change.review_status || 'active'}`;
    document.getElementById('inspector-title').textContent = change.snippet || 'Change details';
    document.getElementById('inspector-confidence').textContent = `${Math.round((change.confidence ?? 1) * 100)}%`;
    document.getElementById('inspector-method').textContent = (change.match_method || 'deterministic').replaceAll('_', ' ');
    document.getElementById('inspector-before').textContent = change.text_a || 'No content on this side';
    document.getElementById('inspector-after').textContent = change.text_b || 'No content on this side';
    document.getElementById('review-type').value = change.type;
    document.getElementById('review-color').value = change.color || colorFor(change.type);
    document.getElementById('review-note').value = change.review_note || change.note || '';
    const deltas = change.formatting_deltas || [];
    const section = document.getElementById('formatting-section');
    section.hidden = !deltas.length;
    document.getElementById('formatting-deltas').innerHTML = deltas.map((delta) =>
      `<div class="format-row"><strong>${escapeHTML(delta.attribute)}</strong><span>${escapeHTML(String(delta.before))}</span><span>${escapeHTML(String(delta.after))}</span></div>`).join('');
    const ignored = change.review_status === 'ignored';
    document.getElementById('btn-ignore').hidden = ignored;
    document.getElementById('btn-restore').hidden = !ignored;
    document.getElementById('btn-reclassify').disabled = ignored;
  }

  document.getElementById('show-ignored').addEventListener('change', () => dashboard.setChanges(reviewList(), state.get().review.counts));
  document.getElementById('btn-ignore').addEventListener('click', async () => {
    const selected = findSelected(); if (!selected) return;
    await applyReview({ action: 'ignore', change_id: selected.id, note: document.getElementById('review-note').value });
    clearInspector(); toast('Change marked as noise.');
  });
  document.getElementById('btn-restore').addEventListener('click', async () => {
    const selected = findSelected(); if (!selected) return;
    await applyReview({ action: 'restore', change_id: selected.id, note: document.getElementById('review-note').value });
    toast('Change restored.');
  });
  document.getElementById('btn-reclassify').addEventListener('click', async () => {
    const selected = findSelected(); if (!selected) return;
    await applyReview({ action: 'reclassify', change_id: selected.id,
      type: document.getElementById('review-type').value,
      color: document.getElementById('review-color').value,
      note: document.getElementById('review-note').value });
    toast('Review classification updated.');
  });
  document.getElementById('btn-reset-review').addEventListener('click', async () => {
    if (!confirm('Discard all manual corrections and restore the automatic analysis?')) return;
    await applyReview({ action: 'reset', note: 'Restore automatic analysis' });
    toast('Original automatic analysis restored.');
  });
  document.getElementById('btn-undo').addEventListener('click', async () => { await applyReview({}, 'undo'); toast('Review action undone.'); });
  document.getElementById('btn-redo').addEventListener('click', async () => { await applyReview({}, 'redo'); toast('Review action redone.'); });

  const manualDialog = document.getElementById('manual-dialog');
  document.getElementById('btn-manual').addEventListener('click', () => manualDialog.showModal());
  document.getElementById('manual-start').addEventListener('click', (event) => {
    event.preventDefault(); manualDialog.close();
    selector.start(document.getElementById('manual-type').value, document.getElementById('manual-note').value);
  });

  const saveDialog = document.getElementById('save-dialog');
  document.getElementById('btn-save').addEventListener('click', () => {
    document.getElementById('save-title').value = state.get().review.title || '';
    saveDialog.showModal();
  });
  document.getElementById('save-confirm').addEventListener('click', async (event) => {
    event.preventDefault();
    const payload = await postJSON(`/api/jobs/${jobId}/review/save`, {
      title: document.getElementById('save-title').value,
      expected_revision: state.get().review.review_revision,
    });
    refreshReview(payload); saveDialog.close(); toast('Review saved and protected from automatic cleanup.');
  });

  document.getElementById('dash-collapse').addEventListener('click', () => {
    const body = document.getElementById('viewer-body');
    body.classList.toggle('dash-hidden');
    if (!body.classList.contains('dash-hidden') && matchMedia('(max-width: 1250px)').matches) {
      document.getElementById('inspector').classList.add('inspector-collapsed');
    }
  });
  searchManager = new SearchManager(jobId, panes, manifest);
  const sync = new SyncScroll(panes, anchorsA, anchorsB);
  overlays.beforeScroll = () => sync.pauseFor(600);
  const syncBox = document.getElementById('chk-sync');
  syncBox.addEventListener('change', () => sync.setEnabled(syncBox.checked));
  sync.setEnabled(syncBox.checked);
  initZoom(panes);
  initSettings(jobId, status, automatic, selector);
  initResponsiveTabs();
  initNewComparison();
  refreshReview(reviewed, { preserveEmphasis: true });
  requestAnimationFrame(() => { for (const side of ['a', 'b']) panes[side].fitWidth(); });
}

function initZoom(panes) {
  const label = document.getElementById('zoom-label');
  const refresh = () => { label.textContent = `${Math.round(panes.a.scale / 1.2 * 100)}%`; };
  const zoom = (factor) => { for (const side of ['a', 'b']) panes[side].setScale(panes[side].scale * factor); refresh(); };
  document.getElementById('btn-zoom-in').addEventListener('click', () => zoom(1.2));
  document.getElementById('btn-zoom-out').addEventListener('click', () => zoom(1 / 1.2));
  document.getElementById('btn-fit').addEventListener('click', () => { for (const side of ['a', 'b']) panes[side].fitWidth(); refresh(); });
  refresh();
}

function parsePageRanges(value) {
  const result = { a: { pages: [], regions: [] }, b: { pages: [], regions: [] } };
  for (const part of value.split(';')) {
    const match = part.trim().match(/^([AB]):\s*(.+)$/i); if (!match) continue;
    const side = match[1].toLowerCase();
    for (const token of match[2].split(',')) {
      const range = token.trim().match(/^(\d+)(?:-(\d+))?$/); if (!range) continue;
      const first = Number(range[1]), last = Number(range[2] || range[1]);
      for (let page = first; page <= last; page += 1) if (page > 0) result[side].pages.push(page - 1);
    }
  }
  return result;
}

function initSettings(jobId, status, automatic, selector) {
  const panel = document.getElementById('settings-panel');
  const manualRegions = { a: [], b: [] };
  const fields = {
    'set-case': 'case_insensitive', 'set-quotes': 'ignore_quotes', 'set-ligatures': 'ignore_ligatures',
    'set-hyphen': 'join_hyphenated', 'set-numbers': 'ignore_numbers', 'set-headers': 'ignore_headers',
    'set-footers': 'ignore_footers', 'set-page-numbers': 'ignore_page_numbers', 'set-toc': 'ignore_toc',
    'set-formatting': 'compare_formatting', 'set-semantic': 'semantic_matching',
  };
  document.getElementById('btn-settings').addEventListener('click', () => {
    const options = state.get().status.options || status.options || {};
    for (const [id, key] of Object.entries(fields)) document.getElementById(id).checked = !!options[key];
    panel.hidden = false;
  });
  document.getElementById('set-cancel').addEventListener('click', () => { panel.hidden = true; });
  const selectRegion = (side) => {
    panel.hidden = true;
    selector.start(`exclude-${side}`, '', async (selection) => {
      manualRegions[side].push(selection[side].rects[0]);
      const total = manualRegions.a.length + manualRegions.b.length;
      document.getElementById('set-region-count').textContent = `${total} manual region${total === 1 ? '' : 's'}`;
      panel.hidden = false;
      toast('Exclusion region added. Apply settings to create a new analysis revision.');
    });
  };
  document.getElementById('set-region-a').addEventListener('click', () => selectRegion('a'));
  document.getElementById('set-region-b').addEventListener('click', () => selectRegion('b'));
  document.getElementById('set-apply').addEventListener('click', async () => {
    const payload = {};
    for (const [id, key] of Object.entries(fields)) payload[key] = document.getElementById(id).checked;
    const exclusions = parsePageRanges(document.getElementById('set-pages').value);
    exclusions.a.regions.push(...manualRegions.a);
    exclusions.b.regions.push(...manualRegions.b);
    payload.exclusions = JSON.stringify(exclusions);
    const button = document.getElementById('set-apply'); button.disabled = true;
    try {
      if (state.get().review.dirty && !confirm('This creates a new analysis revision. Existing corrections will be archived but not transferred. Continue?')) return;
      await postForm(`/api/jobs/${jobId}/recompare`, payload);
      state.set({ suppressBeacon: true }); location.reload();
    } catch (error) {
      const note = document.getElementById('set-note'); note.textContent = error.message; note.hidden = false;
    } finally { button.disabled = false; }
  });
}

function initResponsiveTabs() {
  const workspace = document.getElementById('document-workspace');
  for (const button of document.querySelectorAll('[data-pane-tab]')) button.addEventListener('click', () => {
    const side = button.dataset.paneTab; workspace.classList.toggle('show-b', side === 'b');
    document.getElementById('inspector').classList.add('inspector-collapsed');
    document.querySelectorAll('[data-pane-tab]').forEach((item) => item.classList.toggle('active', item === button));
  });
}

function initNewComparison() {
  document.getElementById('btn-new').addEventListener('click', () => {
    if (state.get().review?.dirty && !confirm('You have unsaved review changes. Start a new comparison anyway?')) return;
    if (state.get().jobId) deleteJobBeacon(state.get().jobId);
    state.set({ jobId: null }); history.replaceState(null, '', location.pathname); location.reload();
  });
}

async function showSavedReviews() {
  const dialog = document.getElementById('saved-dialog');
  const list = document.getElementById('saved-list');
  list.innerHTML = '<div class="dash-empty">Loading saved reviews…</div>'; dialog.showModal();
  try {
    const { sessions } = await getJSON('/api/sessions');
    if (!sessions.length) { list.innerHTML = '<div class="dash-empty">No saved reviews yet.</div>'; return; }
    list.replaceChildren(...sessions.map((session) => {
      const row = document.createElement('div'); row.className = 'saved-row';
      const detail = document.createElement('div');
      detail.innerHTML = `<strong>${escapeHTML(session.title)}</strong><small>${escapeHTML(session.orig_name)} → ${escapeHTML(session.mod_name)}</small><small>${escapeHTML(session.updated_at || 'Saved')}</small>`;
      const actions = document.createElement('div'); actions.className = 'saved-actions';
      const open = document.createElement('button'); open.textContent = 'Open'; open.addEventListener('click', () => { location.href = `/#job=${session.job_id}`; location.reload(); });
      const exportLink = document.createElement('a'); exportLink.className = 'button'; exportLink.textContent = 'Export'; exportLink.href = `/api/jobs/${session.job_id}/review-package.zip`;
      const remove = document.createElement('button'); remove.textContent = 'Delete'; remove.className = 'danger-ghost'; remove.addEventListener('click', async () => {
        if (!confirm(`Delete saved review “${session.title}”?`)) return;
        await deleteJSON(`/api/sessions/${session.job_id}`); row.remove(); toast('Saved review deleted.');
      });
      actions.append(open, exportLink, remove); row.append(detail, actions); return row;
    }));
  } catch (error) { list.innerHTML = `<div class="alert error">${escapeHTML(error.message)}</div>`; }
}

function escapeHTML(value) {
  const span = document.createElement('span'); span.textContent = value ?? ''; return span.innerHTML;
}
