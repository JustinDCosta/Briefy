// Watch list and read-later page.
import { get, post, del } from './api.js';

const $ = (id) => document.getElementById(id);
let kinds = {};

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

const button = (label, action) => el('button', { className: 'btn', type: 'button', textContent: label,
  onclick: () => run(action) });

function row(title, detail, ...actions) {
  return el('div', { className: 'row' },
    el('div', { className: 'body' }, el('div', { className: 't1' }, title), el('div', { className: 't2', textContent: detail })),
    ...actions);
}

const link = (url, text) => (/^https?:\/\//.test(url)
  ? el('a', { href: url, textContent: text, target: '_blank', rel: 'noreferrer' }) : text);

async function run(action) {
  try {
    await action();
    $('note').textContent = '';
    await render();
  } catch (err) {
    $('note').textContent = err.status === 401 ? 'Log in on the main page first.' : err.message;
  }
}

async function render() {
  const data = await get('/api/watches');
  kinds = data.kinds;
  const select = $('add').kind;
  if (!select.options.length) {
    select.append(...Object.keys(kinds).map((k) => new Option(k, k)));
    $('help').textContent = kinds[select.value];
  }
  $('watches').replaceChildren(...data.watches.map((w) => row(link(w.target, w.name), `${w.kind} · ${w.error || w.value}`,
    button('Check', () => post(`/api/watches/${w.id}/check`)), button('Remove', () => del(`/api/watches/${w.id}`)))));
  $('later').replaceChildren(...data.later.map((l) => row(link(l.url, l.title), l.summary || 'Summarising…',
    button('Done', () => del(`/api/later/${l.id}`)))));
  $('alerts').replaceChildren(...data.alerts.map((a) => row(a.title, `${new Date(a.at * 1000).toLocaleString()} · ${a.body}`)));
}

$('add').kind.onchange = (e) => { $('help').textContent = kinds[e.target.value]; };
for (const [id, path] of [['add', '/api/watches'], ['save', '/api/later']]) {
  $(id).onsubmit = (e) => {
    e.preventDefault();
    const form = e.target;
    run(async () => { await post(path, Object.fromEntries(new FormData(form))); form.reset(); });
  };
}
run(async () => {});
