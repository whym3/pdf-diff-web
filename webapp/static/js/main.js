import { getJSON, deleteJobBeacon, pollJob, postForm } from './api.js';
import { initUpload, PHASE_LABELS } from './upload.js';
import { PdfPane } from './viewer.js';
import { OverlayManager } from './overlays.js';
import { Dashboard } from './dashboard.js';
import { SyncScroll } from './syncscroll.js';
import { SearchManager } from './search.js';

const state = { jobId: null, suppressBeacon: false };

initUpload(enterViewer);

function enterViewer(jobId) {
  // the hash keeps the job across reloads (used by re-compare)
  history.replaceState(null, '', `#job=${jobId}`);
  startViewer(jobId);
}

// resume a job from the URL hash (re-compare reload / page refresh)
const hashJob = (location.hash.match(/^#job=([A-Za-z0-9_-]+)/) || [])[1];
if (hashJob) resumeJob(hashJob);

async function resumeJob(jobId) {
  const progressBox = document.getElementById('upload-progress');
  const label = document.getElementById('progress-label');
  const fill = document.getElementById('progress-fill');
  try {
    progressBox.hidden = false;
    label.textContent = 'Resuming comparison…';
    await pollJob(jobId, (st) => {
      label.textContent = PHASE_LABELS[st.phase] || st.phase || st.status;
      if (typeof st.progress === 'number' && st.status !== 'queued') {
        fill.style.width = `${Math.round(st.progress * 100)}%`;
      }
    });
    progressBox.hidden = true;
    enterViewer(jobId);
  } catch {
    // job expired or failed: fall back to a fresh upload screen
    history.replaceState(null, '', location.pathname);
    progressBox.hidden = true;
  }
}

// --- theme toggle switch -----------------------------------------------------
const themeChk = document.getElementById('chk-theme');
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem('pdfdiff-theme', theme);
  themeChk.checked = theme === 'dark';
}
applyTheme(document.documentElement.dataset.theme || 'light');
themeChk.addEventListener('change', () => {
  applyTheme(themeChk.checked ? 'dark' : 'light');
});

window.addEventListener('pagehide', () => {
  if (state.jobId && !state.suppressBeacon) deleteJobBeacon(state.jobId);
});

async function startViewer(jobId) {
  state.jobId = jobId;

  const [manifest, changesPayload, anchorsA, anchorsB] = await Promise.all([
    getJSON(`/api/jobs/${jobId}/manifest`),
    getJSON(`/api/jobs/${jobId}/changes`),
    getJSON(`/api/jobs/${jobId}/anchors/a`),
    getJSON(`/api/jobs/${jobId}/anchors/b`),
  ]);
  const { changes, counts, warning, emph, suppressed } = changesPayload;

  document.getElementById('upload-screen').hidden = true;
  document.getElementById('viewer-screen').hidden = false;

  const banner = document.getElementById('warning-banner');
  if (warning) { banner.textContent = warning; banner.hidden = false; }

  document.getElementById('dl-x').href = `/api/jobs/${jobId}/export.xlsx`;
  document.getElementById('dl-r').href = `/api/jobs/${jobId}/report.html`;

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
  }, emph);
  // build overlays for pages that became visible before the manager existed
  for (const side of ['a', 'b']) {
    for (const page of panes[side].visible) overlays.ensurePage(side, page);
  }

  // --- dashboard ----------------------------------------------------------
  const dashboard = new Dashboard(changes, counts, (changeId) => {
    overlays.navigateTo(changeId, ['a', 'b']);
  }, { suppressed });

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
    state.jobId = null;
    history.replaceState(null, '', location.pathname);
    location.reload();
  });

  // --- comparison settings: re-compare without re-uploading ---------------
  const panel = document.getElementById('settings-panel');
  const OPTION_IDS = {
    'set-case': 'case_insensitive',
    'set-quotes': 'ignore_quotes',
    'set-ligatures': 'ignore_ligatures',
    'set-hyphen': 'join_hyphenated',
    'set-furniture': 'ignore_furniture',
    'set-semantic': 'semantic_matching',
    'set-numbers': 'ignore_numbers',
  };
  document.getElementById('btn-settings').addEventListener('click', async () => {
    if (panel.hidden) {
      try {
        const st = await getJSON(`/api/jobs/${jobId}`);
        const opts = st.options || {};
        for (const [id, key] of Object.entries(OPTION_IDS)) {
          document.getElementById(id).checked = !!opts[key];
        }
      } catch { /* leave whatever is shown */ }
    }
    panel.hidden = !panel.hidden;
  });
  document.getElementById('set-cancel').addEventListener('click', () => { panel.hidden = true; });
  document.getElementById('set-apply').addEventListener('click', async () => {
    const fields = {};
    for (const [id, key] of Object.entries(OPTION_IDS)) {
      fields[key] = document.getElementById(id).checked;
    }
    const apply = document.getElementById('set-apply');
    apply.disabled = true;
    try {
      await postForm(`/api/jobs/${jobId}/recompare`, fields);
      // reload with the job hash: the boot code resumes and polls the re-run
      state.suppressBeacon = true;
      location.reload();
    } catch (e) {
      apply.disabled = false;
      const note = document.getElementById('set-note');
      note.textContent = e.message;
      note.hidden = false;
    }
  });

  // initial layout: fit width
  requestAnimationFrame(() => {
    for (const side of ['a', 'b']) panes[side].fitWidth();
    refreshZoomLabel();
  });
}
