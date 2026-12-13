// Tiny fetch wrapper: JSON in/out, CSRF header on writes, auth event on 401.
export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

function errorText(data, fallback) {
  if (!data) return fallback;
  const detail = data.detail ?? data.message;
  if (Array.isArray(detail)) return detail.map((d) => d.msg || String(d)).join(', ');
  return detail || fallback;
}

export async function api(path, { method = 'GET', body } = {}) {
  const opts = { method, credentials: 'same-origin', headers: { 'X-Briefy': '1' } };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch {
    throw new ApiError(0, 'You seem to be offline');
  }
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (res.status === 401 && !path.endsWith('/login')) {
    window.dispatchEvent(new CustomEvent('briefy:auth'));
  }
  if (!res.ok) throw new ApiError(res.status, errorText(data, res.statusText || 'Request failed'));
  return data;
}

export const get = (path) => api(path);
export const post = (path, body = {}) => api(path, { method: 'POST', body });
export const patch = (path, body = {}) => api(path, { method: 'PATCH', body });
export const del = (path) => api(path, { method: 'DELETE' });
