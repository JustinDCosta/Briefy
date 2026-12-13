// Profile (to-do / saved), create sheet, and the settings & admin area.
import { get, post, patch, del } from './api.js';
import {
  h, icon, setChildren, POOL_LABELS, fmtTime, fmtDay, countdownEl, toast, errToast, sheet, confirmSheet, field, input, select,
  toggleRow, formData, toLocalInput, fromLocalInput, relTime, longAgo,
} from './ui.js';
import { tile } from './feed.js';

const KINDS = { task: { emoji: '📝', label: 'Task' }, deadline: { emoji: '⏳', label: 'Deadline' } };
const bus = new EventTarget();
const changed = (what) => bus.dispatchEvent(new CustomEvent('changed', { detail: what }));
export const onDataChanged = (fn) => bus.addEventListener('changed', (e) => fn(e.detail));

// ---------------------------------------------------------------- profile
export class ProfileView {
  constructor(root) {
    this.root = root;
    this.tab = 'todo';
    this.head = h('div', { class: 'profile-head' });
    this.tabs = h('div', { class: 'tabs', role: 'tablist' },
      [['todo', 'todo', 'To-do'], ['saved', 'heart', 'Saved']].map(([key, ic, label]) =>
        h('button', { role: 'tab', 'aria-label': label, 'aria-selected': String(key === this.tab), dataset: { tab: key }, onClick: () => this.setTab(key) }, icon(ic))));
    this.body = h('div');
    root.append(this.head, this.tabs, this.body);
    onDataChanged(() => { if (this.loaded) this.refresh(); });
    window.addEventListener('briefy:fresh', () => { if (this.loaded && this.tab === 'saved') this.renderTab(); });
  }

  show() { if (!this.loaded) { this.loaded = true; this.refresh(); } }

  async refresh() { await Promise.all([this.renderHead(), this.renderTab()]); }

  setTab(tab) {
    this.tab = tab;
    this.tabs.querySelectorAll('button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === tab)));
    this.renderTab();
  }

  async renderHead() {
    const me = await get('/api/status').then((s) => s.counts, () => ({}));
    this.head.replaceChildren(
      h('div', { class: 'profile-top' }, h('div', { class: 'profile-avatar' }, h('span', { text: '🙂' })),
        h('div', { class: 'stats' },
          h('button', { onClick: () => this.setTab('todo') }, h('b', { text: String(me.todo ?? 0) }), h('span', { text: 'to-dos' })),
          h('button', { onClick: () => this.setTab('saved') }, h('b', { text: String(me.saved ?? 0) }), h('span', { text: 'saved' })))),
      h('div', { class: 'profile-name', text: 'My Briefy' }),
      h('div', { class: 'profile-btns' },
        h('button', { class: 'btn', onClick: () => openCreate() }, icon('plus', 'sm'), 'Add'),
        h('button', { class: 'btn', onClick: () => openSettings() }, icon('menu', 'sm'), 'Settings')));
  }

  async renderTab() {
    this.body.replaceChildren(h('div', { class: 'loader' }));
    try {
      if (this.tab === 'todo') await this.renderTodo();
      else await this.renderSaved();
    } catch (err) {
      this.body.replaceChildren(h('div', { class: 'empty', text: err.message }));
    }
  }

  async renderTodo() {
    const data = await get('/api/tasks');
    const open = data.tasks.filter((t) => !t.done_at).sort((a, b) => new Date(a.due_at) - new Date(b.due_at));
    const done = data.tasks.filter((t) => t.done_at).sort((a, b) => new Date(b.done_at) - new Date(a.done_at));
    const doneList = h('div', { class: 'list hidden' }, done.map((t) => taskRow(t)));
    const doneToggle = h('button', { class: 'section-label', style: { width: '100%' }, onClick: () => doneList.classList.toggle('hidden') },
      `Done (${done.length})`, icon('chevron', 'sm'));
    setChildren(this.body,
      h('div', { class: 'section-label' }, 'Upcoming', h('button', { class: 'btn', style: { height: '30px', fontSize: '12.5px' }, onClick: () => taskSheet() }, icon('plus', 'xs'), 'New')),
      h('div', { class: 'list' }, open.length ? open.map((t) => taskRow(t)) : h('div', { class: 'empty' }, h('div', { class: 'big', text: '🎉' }), 'Nothing due. Add tasks or deadlines with +.')),
      done.length ? doneToggle : null, done.length ? doneList : null);
  }

  async renderSaved() {
    const data = await get('/api/saved?limit=60');
    this.body.replaceChildren(data.posts.length ? h('div', { class: 'grid' }, data.posts.map(tile))
      : h('div', { class: 'empty' }, h('div', { class: 'big', text: '♡' }), 'Double-tap a post or tap the heart to save it here.'));
  }
}

function taskRow(t) {
  const kind = KINDS[t.kind] || KINDS.deadline;
  const check = h('button', { class: `check ${t.done_at ? 'on' : ''}`, 'aria-label': t.done_at ? 'Mark as not done' : 'Mark as done' }, icon('check'));
  check.addEventListener('click', async (ev) => {
    ev.stopPropagation();
    const done = !t.done_at;
    check.classList.toggle('on', done);
    try { await post(`/api/tasks/${t.id}/done`, { done }); toast(done ? '✅ Done — nice!' : 'Moved back to upcoming'); changed('tasks'); } catch (err) { check.classList.toggle('on', !done); errToast(err); }
  });
  return h('div', { class: `row ${t.done_at ? 'task-done' : ''}`, role: 'button', tabindex: '0', onClick: () => taskSheet(t) },
    check, h('span', { class: 'ico', text: kind.emoji }),
    h('div', { class: 'body' }, h('div', { class: 't1', text: t.title }),
      h('div', { class: 't2', text: `${fmtDay(t.due_at)} ${fmtTime(t.due_at)}` })),
    t.done_at ? h('div', { class: 'side', text: relTime(t.done_at) }) : h('div', { class: 'side' }, countdownEl(t.due_at)));
}

// ---------------------------------------------------------------- forms
function kindPicker(value, onPick) {
  const wrap = h('div', { class: 'kind-picker' });
  for (const [key, k] of Object.entries(KINDS)) {
    wrap.append(h('button', { type: 'button', 'aria-pressed': String(key === value), dataset: { kind: key }, onClick: () => {
      wrap.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.kind === key)));
      onPick(key);
    } }, h('span', { text: k.emoji }), k.label));
  }
  return wrap;
}

export async function taskSheet(task = null, presetKind = 'task') {
  let kind = task?.kind || presetKind;
  const due = task ? toLocalInput(task.due_at) : (() => { const d = new Date(); d.setDate(d.getDate() + 7); d.setHours(23, 59, 0, 0); return toLocalInput(d); })();
  const form = h('form', { class: 'form' },
    kindPicker(kind, (k) => { kind = k; }),
    field('Title', input('title', task?.title || '', { required: true, maxlength: '200', placeholder: 'What needs to be done?' })),
    field('Due', input('due_at', due, { type: 'datetime-local', required: true })),
    field('Notes', h('textarea', { name: 'notes', maxlength: '2000', placeholder: 'Details, links…', text: task?.notes || '' })),
    h('button', { class: 'btn primary block', type: 'submit' }, task ? 'Save changes' : 'Add'),
    task ? h('button', { class: 'btn danger block', type: 'button', onClick: async () => {
      if (!(await confirmSheet('Delete this to-do?'))) return;
      try { await del(`/api/tasks/${task.id}`); s.close(); toast('Deleted'); changed('tasks'); } catch (err) { errToast(err); }
    } }, 'Delete') : null);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const data = formData(form);
    const body = { kind, title: data.title.trim(), due_at: fromLocalInput(data.due_at), notes: data.notes };
    try {
      if (task) await patch(`/api/tasks/${task.id}`, body); else await post('/api/tasks', body);
      s.close(); toast(task ? 'Saved' : `${KINDS[kind].emoji} Added — countdown started`); changed('tasks');
    } catch (err) { errToast(err); }
  });
  const s = sheet({ title: task ? 'Edit to-do' : 'New to-do', body: form });
}

export function feedSheet(onDone) {
  const urlEl = input('url', '', { type: 'url', required: true, placeholder: 'https://example.com/feed.xml', inputmode: 'url' });
  const preview = h('div');
  const form = h('form', { class: 'form' },
    field('Feed URL (RSS or Atom)', urlEl),
    field('Name (optional)', input('name', '', { maxlength: '80', placeholder: 'Shown on posts' })),
    field('Category', select('pool', Object.entries(POOL_LABELS), 'ai')),
    h('button', { class: 'btn block', type: 'button', onClick: async () => {
      preview.replaceChildren(h('div', { class: 'loader' }));
      try {
        const r = await post('/api/feeds/test', { url: urlEl.value.trim() });
        preview.replaceChildren(r.ok ? h('div', { class: 'feed-preview' }, h('b', { text: `✅ ${r.title || 'Feed found'} · ${r.count} entries` }), h('ul', {}, r.items.map((t) => h('li', { text: t }))))
          : h('div', { class: 'feed-preview', text: `❌ ${r.error}` }));
      } catch (err) { preview.replaceChildren(h('div', { class: 'feed-preview', text: `❌ ${err.message}` })); }
    } }, icon('rss', 'sm'), 'Test feed'),
    preview,
    h('p', { class: 'help', text: 'New items from this feed are curated into your feed with the next brief or refresh.' }),
    h('button', { class: 'btn primary block', type: 'submit' }, 'Add feed'));
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const d = formData(form);
    try { await post('/api/feeds', { url: d.url.trim(), name: d.name.trim(), pool: d.pool }); s.close(); toast('📡 Feed added'); onDone && onDone(); } catch (err) { errToast(err); }
  });
  const s = sheet({ title: 'Add RSS feed', body: form });
}

// ---------------------------------------------------------------- create (+)
export function openCreate() {
  const opt = (emoji, label, run) => h('button', { onClick: () => { s.close(); run(); } }, h('span', { text: emoji }), label);
  const s = sheet({ title: 'Create', body: h('div', {},
    h('div', { class: 'create-grid' },
      opt('📝', 'Task', () => taskSheet(null, 'task')),
      opt('⏳', 'Deadline', () => taskSheet(null, 'deadline')),
      opt('📡', 'RSS feed', () => feedSheet()),
      opt('↻', 'Get more', () => window.dispatchEvent(new CustomEvent('briefy:getmore')))),
    h('p', { class: 'help', style: { textAlign: 'center' }, text: 'Deadlines get a live countdown everywhere in Briefy.' })) });
}

// ---------------------------------------------------------------- settings & admin
export function openSettings() {
  const item = (emoji, label, note, run, cls = '') => h('button', { class: `menu-item ${cls}`, onClick: run },
    h('span', { text: emoji, style: { fontSize: '20px', width: '26px', textAlign: 'center' } }), h('span', { class: 'grow' }, label, note ? h('div', { class: 'note', text: note }) : null), icon('chevron', 'sm'));
  const theme = document.documentElement.getAttribute('data-theme');
  const s = sheet({ title: 'Settings', body: h('div', {},
    item('📡', 'Feeds & sources', 'Add RSS feeds, switch sources on/off', () => { s.close(); feedsAdmin(); }),
    item('☕', 'Daily brief', 'Time, run it now', () => { s.close(); briefAdmin(); }),
    item('📊', 'Status', 'LLMs, sources, last runs', () => { s.close(); statusAdmin(); }),
    toggleRow('Dark mode', 'Default', theme === 'dark', (on) => setTheme(on ? 'dark' : 'light')),
    h('button', { class: 'menu-item danger', onClick: async () => { await post('/api/logout').catch(() => {}); location.reload(); } }, icon('logout'), h('span', { class: 'grow', text: 'Log out' })),
    h('p', { class: 'help', style: { textAlign: 'center', marginTop: '14px' }, text: 'Briefy 2.0 · self-hosted' })) });
}

export function setTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme);
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'dark' ? '#000000' : '#ffffff');
  try { localStorage.setItem('briefy-theme', theme); } catch { /* ignore */ }
}

async function savePref(patchBody, note = 'Saved') {
  try { await patch('/api/settings', patchBody); toast(note); } catch (err) { errToast(err); }
}

async function feedsAdmin() {
  const body = h('div', {}, h('div', { class: 'loader' }));
  const s = sheet({ title: 'Feeds & sources', body, back: openSettings });
  const render = async () => {
    const data = await get('/api/sources');
    const custom = data.custom.length ? data.custom.map((f) => {
      const box = h('input', { type: 'checkbox', checked: f.enabled ? true : null, 'aria-label': `Enable ${f.name}` });
      box.addEventListener('change', async () => { try { await patch(`/api/feeds/${f.id}`, { enabled: box.checked }); } catch (err) { errToast(err); box.checked = !box.checked; } });
      return h('div', { class: 'toggle-row' },
        h('span', { class: `status-dot ${f.last_error ? 'ko' : f.last_ok_at ? '' : 'off'}` }),
        h('div', { class: 'grow' }, h('div', { text: f.name }), h('div', { class: 't2', text: `${POOL_LABELS[f.pool] || f.pool} · ${f.last_error ? `error: ${f.last_error}` : f.last_ok_at ? `${f.last_count ?? 0} new · ${relTime(f.last_ok_at)} ago` : 'not fetched yet'}` })),
        h('label', { class: 'switch' }, box, h('span')),
        h('button', { class: 'icon-btn', 'aria-label': `Delete ${f.name}`, onClick: async () => {
          if (!(await confirmSheet(`Remove ${f.name}?`, 'Remove'))) return;
          try { await del(`/api/feeds/${f.id}`); toast('Removed'); render(); } catch (err) { errToast(err); }
        } }, icon('trash', 'sm')));
    }) : [h('p', { class: 'help', text: 'No custom feeds yet — add any RSS or Atom link.' })];
    const builtin = data.builtin.map((b) => {
      const box = h('input', { type: 'checkbox', checked: b.enabled ? true : null, disabled: b.locked ? true : null, 'aria-label': `Enable ${b.name}` });
      box.addEventListener('change', async () => { try { await patch(`/api/sources/${b.key}`, { enabled: box.checked }); toast(box.checked ? `${b.name} on` : `${b.name} off`); } catch (err) { errToast(err); box.checked = !box.checked; } });
      const ok = b.health ? (b.health.ok ? '' : 'ko') : 'off';
      return h('div', { class: 'toggle-row' }, h('span', { class: `status-dot ${ok}` }),
        h('div', { class: 'grow' }, h('div', { text: b.name }), h('div', { class: 't2', text: `${POOL_LABELS[b.pool] || b.pool}${b.health ? ` · ${b.health.ok ? `${b.health.count} items last run` : b.health.error}` : ''}${b.locked ? ' · disabled in .env' : ''}` })),
        h('label', { class: 'switch' }, box, h('span')));
    });
    body.replaceChildren(
      h('div', { class: 'section-label', style: { padding: '12px 0 4px' } }, 'Your feeds', h('button', { class: 'btn primary', style: { height: '32px' }, onClick: () => feedSheet(render) }, icon('plus', 'xs'), 'Add RSS')),
      ...custom,
      h('div', { class: 'section-label', style: { padding: '18px 0 4px' }, text: 'Built-in sources' }),
      ...builtin);
  };
  render().catch((err) => body.replaceChildren(h('div', { class: 'empty', text: err.message })));
  return s;
}

async function briefAdmin() {
  const body = h('div', {}, h('div', { class: 'loader' }));
  sheet({ title: 'Daily brief', body, back: openSettings });
  const [prefs, status] = await Promise.all([get('/api/settings'), get('/api/status')]).catch((err) => { body.replaceChildren(h('div', { class: 'empty', text: err.message })); return [null, null]; });
  if (!prefs) return;
  const timeEl = input('brief_time', prefs.brief_time, { type: 'time' });
  timeEl.addEventListener('change', () => savePref({ brief_time: timeEl.value }, `Brief at ${timeEl.value}`));
  const run = (send) => async (ev) => {
    const btn = ev.currentTarget; btn.disabled = true;
    try {
      await post('/api/brief', { send });
      toast(send ? '☕ Brief started — Telegram in about a minute' : '☕ Building the brief…');
      window.dispatchEvent(new CustomEvent('briefy:watchjob'));
    } catch (err) { errToast(err); } finally { btn.disabled = false; }
  };
  const last = status.last_daily;
  body.replaceChildren(
    h('div', { class: 'form' },
      field('Brief time', timeEl),
      h('div', { class: 'kv' }, h('span', { text: "Today's brief" }), h('span', { text: status.brief_at ? `${fmtTime(status.brief_at)}${status.brief_done ? ' · sent' : ''}` : 'not planned yet' })),
      h('div', { class: 'kv' }, h('span', { text: 'Last brief' }), h('span', { text: last ? `${longAgo(last.created_at)} · ${last.provider}` : 'never' })),
      h('button', { class: 'btn primary block', onClick: run(true) }, icon('send', 'sm'), 'Run the brief now (+ Telegram)'),
      h('button', { class: 'btn block', onClick: run(false) }, 'Build it without Telegram')));
}

async function statusAdmin() {
  const body = h('div', {}, h('div', { class: 'loader' }));
  sheet({ title: 'Status', body, back: openSettings });
  try {
    const st = await get('/api/status');
    const kv = (k, v) => h('div', { class: 'kv' }, h('span', { text: k }), h('span', { text: v }));
    const batch = st.last_daily || st.last_refresh;
    const health = batch?.stats?.health || [];
    const attempts = batch?.stats?.attempts || [];
    setChildren(body,
      kv('Version', st.version), kv('Login password', st.password ? 'set' : 'not set ⚠️'), kv('Telegram', st.telegram ? 'connected' : 'not configured'),
      kv('Public URL', st.public_url || 'not set'),
      kv('Posts / saved / unseen', `${st.counts.posts} / ${st.counts.saved} / ${st.counts.unseen}`),
      h('div', { class: 'section-label', style: { padding: '16px 0 4px' }, text: 'LLM waterfall' }),
      ...st.providers.map((p, i) => {
        const a = attempts[i];
        return kv(`${i + 1}. ${p.label}`, `${p.configured ? p.model : 'no key'}${a ? ` · last: ${a.ok ? '✓' : a.skipped ? 'skipped' : `✗ ${a.error}`}` : ''}`);
      }),
      batch ? kv('Last curated by', `${batch.provider}${batch.model ? ` (${batch.model})` : ''} · ${longAgo(batch.created_at)}`) : null,
      h('div', { class: 'section-label', style: { padding: '16px 0 4px' }, text: `Sources (${health.filter((x) => x.ok).length}/${health.length} healthy)` }),
      ...health.map((x) => h('div', { class: 'toggle-row' }, h('span', { class: `status-dot ${x.ok ? '' : 'ko'}` }),
        h('div', { class: 'grow' }, h('div', { text: x.name }), h('div', { class: 't2', text: x.ok ? `${x.count} items${x.note ? ` · ${x.note}` : ''}` : x.error })))));
  } catch (err) { body.replaceChildren(h('div', { class: 'empty', text: err.message })); }
}
