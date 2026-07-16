import { uploadJob, pollJob } from './api.js';

export const PHASE_LABELS = {
  queued: 'Waiting for a worker…',
  extracting_a: 'Reading original PDF…',
  extracting_b: 'Reading modified PDF…',
  aligning: 'Comparing documents (this can take a while for large PDFs)…',
  building_results: 'Building change list…',
  annotating: 'Creating annotated PDFs…',
  done: 'Done!',
};

export function initUpload(onJobDone) {
  const files = { a: null, b: null };
  const btn = document.getElementById('btn-compare');
  const progressBox = document.getElementById('upload-progress');
  const progressFill = document.getElementById('progress-fill');
  const progressLabel = document.getElementById('progress-label');
  const errorBox = document.getElementById('upload-error');

  function setError(msg) {
    errorBox.textContent = msg;
    errorBox.hidden = !msg;
  }

  function setup(zoneId, key) {
    const zone = document.getElementById(zoneId);
    const input = zone.querySelector('input[type=file]');
    const fileLabel = zone.querySelector('.dz-file');

    const accept = (file) => {
      if (!file) return;
      if (!/\.pdf$/i.test(file.name) && file.type !== 'application/pdf') {
        setError(`"${file.name}" is not a PDF file.`);
        return;
      }
      setError('');
      files[key] = file;
      zone.classList.add('has-file');
      fileLabel.textContent = file.name;
      fileLabel.hidden = false;
      btn.disabled = !(files.a && files.b);
    };

    zone.addEventListener('click', () => input.click());
    zone.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') input.click(); });
    input.addEventListener('change', () => accept(input.files[0]));
    zone.addEventListener('dragover', (e) => { e.preventDefault(); zone.classList.add('dragover'); });
    zone.addEventListener('dragleave', () => zone.classList.remove('dragover'));
    zone.addEventListener('drop', (e) => {
      e.preventDefault();
      zone.classList.remove('dragover');
      accept(e.dataTransfer.files[0]);
    });
  }

  setup('drop-a', 'a');
  setup('drop-b', 'b');

  btn.addEventListener('click', async () => {
    setError('');
    btn.disabled = true;
    progressBox.hidden = false;
    progressFill.classList.remove('indeterminate');
    progressFill.style.width = '0%';
    progressLabel.textContent = 'Uploading…';

    const form = new FormData();
    form.append('original', files.a);
    form.append('modified', files.b);
    form.append('case_insensitive', document.getElementById('opt-case').checked);
    form.append('ignore_quotes', document.getElementById('opt-quotes').checked);
    form.append('ignore_ligatures', document.getElementById('opt-ligatures').checked);
    form.append('join_hyphenated', document.getElementById('opt-hyphen').checked);
    form.append('ignore_headers', document.getElementById('opt-headers').checked);
    form.append('ignore_footers', document.getElementById('opt-footers').checked);
    form.append('ignore_page_numbers', document.getElementById('opt-page-numbers').checked);
    form.append('ignore_toc', document.getElementById('opt-toc').checked);
    form.append('compare_formatting', document.getElementById('opt-formatting').checked);
    form.append('semantic_matching', document.getElementById('opt-semantic').checked);
    form.append('ignore_numbers', document.getElementById('opt-numbers').checked);

    try {
      const jobId = await uploadJob(form, (frac) => {
        progressFill.style.width = `${Math.round(frac * 100)}%`;
        if (frac >= 1) progressLabel.textContent = 'Upload complete, starting comparison…';
      });
      await pollJob(jobId, (st) => {
        progressLabel.textContent = PHASE_LABELS[st.phase] || st.phase || st.status;
        if (st.phase === 'aligning') {
          progressFill.classList.add('indeterminate');
        } else if (typeof st.progress === 'number' && st.status !== 'queued') {
          progressFill.classList.remove('indeterminate');
          progressFill.style.width = `${Math.round(st.progress * 100)}%`;
        }
      });
      onJobDone(jobId);
    } catch (e) {
      setError(e.message);
      progressBox.hidden = true;
      btn.disabled = !(files.a && files.b);
    }
  });
}
