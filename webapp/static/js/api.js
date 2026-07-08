export async function getJSON(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`${url} -> ${res.status}`);
  return res.json();
}

export function uploadJob(formData, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/jobs');
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      let body = {};
      try { body = JSON.parse(xhr.responseText); } catch { /* ignore */ }
      if (xhr.status === 201) resolve(body.job_id);
      else reject(new Error(body.detail || `Upload failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error('Network error during upload'));
    xhr.send(formData);
  });
}

export function pollJob(jobId, onStatus) {
  return new Promise((resolve, reject) => {
    const tick = async () => {
      let st;
      try {
        st = await getJSON(`/api/jobs/${jobId}`);
      } catch (e) { reject(e); return; }
      if (onStatus) onStatus(st);
      if (st.status === 'done') resolve(st);
      else if (st.status === 'error') {
        reject(new Error(st.user_message || st.error || 'The comparison failed. Please try again.'));
      } else setTimeout(tick, 1500);
    };
    tick();
  });
}

export async function postForm(url, fields) {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.append(k, v);
  const res = await fetch(url, { method: 'POST', body: fd });
  if (!res.ok) {
    let body = {};
    try { body = await res.json(); } catch { /* ignore */ }
    throw new Error(body.detail || `Request failed (${res.status})`);
  }
  return res;
}

export function pageURL(jobId, side, page, zoomBucket) {
  return `/api/jobs/${jobId}/page/${side}/${page}?zoom=${zoomBucket}`;
}

export function deleteJobBeacon(jobId) {
  try { navigator.sendBeacon(`/api/jobs/${jobId}/delete`); } catch { /* ignore */ }
}
