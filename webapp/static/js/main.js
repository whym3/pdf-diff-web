import { getJSON, deleteJobBeacon } from './api.js';
import { initUpload } from './upload.js';
import { PdfPane } from './viewer.js';
import { OverlayManager } from './overlays.js';
import { Dashboard } from './dashboard.js';
import { SyncScroll } from './syncscroll.js';
import { SearchManager } from './search.js';

const state = { jobId: null };

initUpload(startViewer);

// --- theme toggle -----------------------------------------------------------
const themeBtn = document.getElementById('btn-theme');
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem('pdfdiff-theme', theme);
  themeBtn.textContent = theme === 'dark' ? '☀️' : '\u{1F319}';
}
applyTheme(document.documentElement.dataset.theme || 'light');
themeBtn.addEventListener('click', () => {
  applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
});

window.addEventListener('pagehide', () => {
  if (state.jobId) deleteJobBeacon(state.jobId);
});

async function startViewer(jobId) {
  state.jobId = jobId;

  const [manifest, changesPayload, anchorsA, anchorsB] = await Promise.all([
    getJSON(`/api/jobs/${jobId}/manifest`),
    getJSON(`/api/jobs/${jobId}/changes`),
    getJSON(`/api/jobs/${jobId}/anchors/a`),
    getJSON(`/api/jobs/${jobId}/anchors/b`),
  ]);
  const { changes, counts, warning } = changesPayload;

  document.getElementById('upload-screen').hidden = true;
  document.getElementById('viewer-screen').hidden = false;

  const banner = document.getElementById('warning-banner');
  if (warning) { banner.textContent = warning; banner.hidden = false; }

  document.getElementById('dl-a').href = `/api/jobs/${jobId}/download/a`;
  document.getElementById('dl-b').href = `/api/jobs/${jobId}/download/b`;
  document.getElementById('dl-x').href = `/api/jobs/${jobId}/export.xlsx`;

  // --- panes -------------------------------------------------------------
  const panes = {};
  let overlays;   // assigned below; hooks fire only after assignment
  let searchMgr;
  for (const side of ['a', 'b']) {
    panes[side] = new PdfPane(
      document.getElementById(`pane-${side}`),
      side, jobId, manifest[side].pages, manifest.zoom_buckets,
      { onPageVisible: (pane, page) => {
          if (overlays) overlays.ensurePage(pane.side, page);
          if (searchMgr) searchMgr.ensurePage(pane.side, page);
        } },
    );
  }

  // --- overlays + cross-navigation ---------------------------------------
  overlays = new OverlayManager(changes, panes, manifest, (clickedSide, changeId) => {
    // clicking a highlight shows the corresponding change in the other pane
    const other = clickedSide === 'a' ? 'b' : 'a';
    dashboard.select(changeId, { scrollList: true, notify: false });
    overlays.navigateTo(changeId, [other]);
  });
  // build overlays for pages that became visible before the manager existed
  for (const side of ['a', 'b']) {
    for (const page of panes[side].visible) overlays.ensurePage(side, page);
  }

  // --- dashboard ----------------------------------------------------------
  const dashboard = new Dashboard(changes, counts, (changeId) => {
    overlays.navigateTo(changeId, ['a', 'b']);
  });

  document.getElementById('dash-collapse').addEventListener('click', () => {
    document.getElementById('viewer-body').classList.toggle('dash-hidden');
  });

  // --- text search ---------------------------------------------------------
  searchMgr = new SearchManager(jobId, panes, manifest);

  // --- sync scroll ----------------------------------------------------------
  const sync = new SyncScroll(panes, anchorsA, anchorsB);
  // pause sync while dashboard/highlight clicks position both panes precisely
  overlays.beforeScroll = () => sync.pauseFor(600);
  const chkSync = document.getElementById('chk-sync');
  chkSync.addEventListener('change', () => sync.setEnabled(chkSync.checked));
  sync.setEnabled(chkSync.checked); // on by default

  // --- zoom (applies to both panes) ---------------------------------------
  const zoomLabel = document.getElementById('zoom-label');
  function refreshZoomLabel() {
    zoomLabel.textContent = `${Math.round(panes.a.scale / 1.2 * 100)}%`;
  }
  function zoomBy(factor) {
    for (const side of ['a', 'b']) panes[side].setScale(panes[side].scale * factor);
    refreshZoomLabel();
  }
  document.getElementById('btn-zoom-in').addEventListener('click', () => zoomBy(1.2));
  document.getElementById('btn-zoom-out').addEventListener('click', () => zoomBy(1 / 1.2));
  document.getElementById('btn-fit').addEventListener('click', () => {
    for (const side of ['a', 'b']) panes[side].fitWidth();
    refreshZoomLabel();
  });

  document.getElementById('btn-new').addEventListener('click', () => {
    if (state.jobId) deleteJobBeacon(state.jobId);
    location.reload();
  });

  // initial layout: fit width
  requestAnimationFrame(() => {
    for (const side of ['a', 'b']) panes[side].fitWidth();
    refreshZoomLabel();
  });
}
