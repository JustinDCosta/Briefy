// Shared UI helpers. Everything dynamic goes through textContent (never innerHTML) to stay XSS-safe.

export function h(tag, props = {}, ...children) {
  const el = document.createElementNS(tag === 'svg' || tag === 'use' ? 'http://www.w3.org/2000/svg' : 'http://www.w3.org/1999/xhtml', tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') el.setAttribute('class', value);
    else if (key === 'text') el.textContent = value;
    else if (key === 'dataset') Object.assign(el.dataset, value);
    else if (key === 'style' && typeof value === 'object') {
      for (const [prop, val] of Object.entries(value)) {
        if (prop.startsWith('--')) el.style.setProperty(prop, val); else el.style[prop] = val;
      }
    }
    else if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2).toLowerCase(), value);
    else if (value === true) el.setAttribute(key, '');
    else el.setAttribute(key, value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

// Like el.replaceChildren(), but flattens arrays and skips null/false (replaceChildren would print "null").
export function setChildren(el, ...children) {
  el.replaceChildren(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

export function icon(name, cls = '') {
  const svg = h('svg', { class: `i ${cls}`.trim(), 'aria-hidden': 'true', viewBox: '0 0 24 24' });
  svg.append(h('use', { href: `#i-${name}` }));
  return svg;
}

export const CATS = {
  github: { label: 'GitHub', title: 'GitHub Trending', emoji: '⭐' },
  ai: { label: 'AI', title: 'AI World', emoji: '🤖' },
  models: { label: 'Models', title: 'Model Lab', emoji: '🧪' },
  dev: { label: 'Dev', title: 'Tech & Dev', emoji: '💻' },
  hacks: { label: 'Hacks', title: 'Hacks & Security', emoji: '🛡️' },
  freebies: { label: 'Freebies', title: 'Freebies & Perks', emoji: '🎁' },
  world: { label: 'World', title: 'World Digest', emoji: '🌍' },
};
export const CAT_ORDER = ['ai', 'github', 'models', 'dev', 'hacks', 'freebies', 'world'];
export const POOL_LABELS = { github: 'GitHub', dev: 'Tech & Dev', ai: 'AI', models: 'Models', security: 'Hacks & Security', freebies: 'Freebies', world: 'France' };

// ---------- time ----------
export function fmtTime(iso) {
  const d = iso instanceof Date ? iso : new Date(iso);
  return d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
}
export function fmtDay(iso, opts = { weekday: 'short', day: 'numeric', month: 'short' }) {
  const d = iso instanceof Date ? iso : new Date(iso);
  return d.toLocaleDateString('en-GB', opts);
}
export function relTime(iso) {
  const diff = (Date.now() - new Date(iso).getTime()) / 1000;
  if (diff < 60) return 'now';
  if (diff < 3600) return `${Math.floor(diff / 60)}m`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h`;
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)}d`;
  return fmtDay(iso, { day: 'numeric', month: 'short' });
}
export function longAgo(iso) {
  const diff = (Date.now() - new Date(iso).getTime()) / 1000;
  if (diff < 60) return 'just now';
  if (diff < 3600) { const m = Math.floor(diff / 60); return `${m} minute${m > 1 ? 's' : ''} ago`; }
  if (diff < 86400) { const hr = Math.floor(diff / 3600); return `${hr} hour${hr > 1 ? 's' : ''} ago`; }
  const d = Math.floor(diff / 86400);
  return d < 7 ? `${d} day${d > 1 ? 's' : ''} ago` : fmtDay(iso, { day: 'numeric', month: 'long' });
}
const pad = (n) => String(n).padStart(2, '0');
export function countdownText(dueIso) {
  let ms = new Date(dueIso).getTime() - Date.now();
  const overdue = ms < 0;
  ms = Math.abs(ms);
  const days = Math.floor(ms / 86400000);
  const hrs = Math.floor((ms % 86400000) / 3600000);
  const mins = Math.floor((ms % 3600000) / 60000);
  const secs = Math.floor((ms % 60000) / 1000);
  const clock = `${pad(hrs)}:${pad(mins)}:${pad(secs)}`;
  const text = days ? `${days}d ${clock}` : clock;
  return { text: overdue ? `overdue ${days ? `${days}d ${pad(hrs)}h` : `${pad(hrs)}:${pad(mins)}`}` : text, soon: overdue || ms < 86400000, overdue };
}
export function countdownEl(dueIso, cls = '') {
  const el = h('span', { class: `countdown ${cls}`.trim(), dataset: { due: dueIso } });
  paintCountdown(el);
  return el;
}
function paintCountdown(el) {
  const c = countdownText(el.dataset.due);
  el.textContent = c.text;
  el.classList.toggle('soon', c.soon);
}
let tickerStarted = false;
export function startTicker() {
  if (tickerStarted) return;
  tickerStarted = true;
  setInterval(() => {
    document.querySelectorAll('[data-due]').forEach(paintCountdown);
  }, 1000);
  setInterval(() => {
    document.querySelectorAll('[data-rel]').forEach((el) => { el.textContent = relTime(el.dataset.rel); });
    document.querySelectorAll('[data-ago]').forEach((el) => { el.textContent = longAgo(el.dataset.ago); });
  }, 30000);
}

// ---------- toast ----------
let toastWrap;
export function toast(message, kind = '') {
  if (!toastWrap) { toastWrap = h('div', { class: 'toast-wrap', role: 'status' }); document.body.append(toastWrap); }
  const el = h('div', { class: `toast ${kind}`.trim(), text: message });
  toastWrap.append(el);
  setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 260); }, kind === 'err' ? 4200 : 2600);
}
export function errToast(err) { toast(err?.message || String(err), 'err'); }

// ---------- sheets ----------
const openSheets = [];
export function sheet({ title = '', body, foot = null, onClose = null, back = null, wide = false }) {
  const backdrop = h('div', { class: 'backdrop' });
  const head = h('div', { class: 'sheet-head' },
    back ? h('button', { class: 'icon-btn', 'aria-label': 'Back', onClick: () => { close(); back(); } }, icon('back')) : h('span', { class: 'spacer' }),
    h('h3', { text: title }),
    h('button', { class: 'icon-btn', 'aria-label': 'Close', onClick: () => close() }, icon('close')));
  const bodyEl = h('div', { class: 'sheet-body' }, body);
  const el = h('div', { class: `sheet ${wide ? 'wide' : ''}`.trim(), role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
    h('div', { class: 'sheet-grab' }), head, bodyEl, foot ? h('div', { class: 'sheet-foot' }, foot) : null);
  let closed = false;
  function close() {
    if (closed) return;
    closed = true;
    el.classList.add('closing');
    backdrop.classList.add('closing');
    setTimeout(() => { el.remove(); backdrop.remove(); }, 220);
    const i = openSheets.indexOf(api);
    if (i >= 0) openSheets.splice(i, 1);
    if (!openSheets.length) document.body.style.overflow = '';
    onClose && onClose();
  }
  backdrop.addEventListener('click', close);
  // drag the grab handle down to dismiss
  let startY = null;
  el.querySelector('.sheet-grab').addEventListener('pointerdown', (e) => { startY = e.clientY; el.setPointerCapture(e.pointerId); });
  el.addEventListener('pointermove', (e) => { if (startY !== null) { const dy = Math.max(0, e.clientY - startY); el.style.transform = `translateY(${dy}px)`; } });
  el.addEventListener('pointerup', (e) => {
    if (startY === null) return;
    const dy = e.clientY - startY; startY = null; el.style.transform = '';
    if (dy > 90) close();
  });
  document.body.append(backdrop, el);
  document.body.style.overflow = 'hidden';
  const api = { el, body: bodyEl, close, setTitle: (t) => { head.querySelector('h3').textContent = t; } };
  openSheets.push(api);
  setTimeout(() => el.querySelector('input, textarea, select')?.focus?.({ preventScroll: true }), 320);
  return api;
}
export function closeAllSheets() { [...openSheets].forEach((s) => s.close()); }
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && openSheets.length) openSheets[openSheets.length - 1].close(); });

export function actionSheet(actions, title = '') {
  const s = sheet({ title, body: h('div', { class: 'action-list' },
    actions.map((a) => h('button', { class: a.danger ? 'danger' : a.bold ? 'bold' : '', onClick: () => { s.close(); a.run(); } }, a.label))) });
  return s;
}

export function confirmSheet(message, label = 'Delete') {
  return new Promise((resolve) => {
    let answered = false;
    const s = sheet({ title: message, onClose: () => { if (!answered) resolve(false); }, body: h('div', { class: 'action-list' },
      h('button', { class: 'danger', onClick: () => { answered = true; s.close(); resolve(true); } }, label),
      h('button', { onClick: () => { answered = true; s.close(); resolve(false); } }, 'Cancel')) });
  });
}

// ---------- form helpers ----------
export function field(label, input) { return h('label', { class: 'field' }, h('span', { text: label }), input); }
export function input(name, value = '', attrs = {}) { return h('input', { name, value: value ?? '', ...attrs }); }
export function select(name, options, value) {
  const el = h('select', { name });
  for (const [v, label] of options) el.append(h('option', { value: v, selected: String(v) === String(value) ? true : null }, label));
  return el;
}
export function toggleRow(title, sub, checked, onChange) {
  const box = h('input', { type: 'checkbox', checked: checked ? true : null, 'aria-label': title });
  box.addEventListener('change', () => onChange(box.checked, box));
  return h('div', { class: 'toggle-row' }, h('div', { class: 'grow' }, h('div', { text: title }), sub ? h('div', { class: 't2', text: sub }) : null),
    h('label', { class: 'switch' }, box, h('span')));
}
export function formData(form) {
  const data = {};
  for (const el of form.querySelectorAll('input[name], select[name], textarea[name]')) {
    data[el.name] = el.type === 'checkbox' ? el.checked : el.value;
  }
  return data;
}
// datetime-local helpers (device local time)
export function toLocalInput(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
export function fromLocalInput(value) {
  if (!value) return '';
  const d = new Date(value);
  const off = -d.getTimezoneOffset();
  const sign = off >= 0 ? '+' : '-';
  return `${value.length === 16 ? `${value}:00` : value}${sign}${pad(Math.floor(Math.abs(off) / 60))}:${pad(Math.abs(off) % 60)}`;
}

export function openLink(url) { if (url) window.open(url, '_blank', 'noopener,noreferrer'); }
export function avatarFor(cat) { return CATS[cat]?.emoji || '📰'; }
