// Stories bar, "up next" card, and the full-screen story viewer (weather, to-dos, brief).
import { get } from './api.js';
import { h, icon, CATS, CAT_ORDER, fmtTime, fmtDay, countdownEl, longAgo } from './ui.js';

const todayKey = () => new Date().toISOString().slice(0, 10);
function seen(key) { try { return localStorage.getItem(`story:${todayKey()}:${key}`) === '1'; } catch { return false; } }
function markSeen(key) { try { localStorage.setItem(`story:${todayKey()}:${key}`, '1'); } catch { /* private mode */ } }

const slide = (bg, ...children) => h('div', { class: 'viewer-slide', style: bg ? { '--slide-bg': bg } : null }, ...children);
const KIND_EMOJI = { task: '📝', deadline: '⏳' };

// ---------------------------------------------------------------- data store with polling
export class TodayStore {
  constructor() {
    this.today = null; this.weather = null;
    this.subs = new Set();
  }
  on(fn) { this.subs.add(fn); }
  emit() { this.subs.forEach((fn) => fn(this)); }
  async loadToday() { try { this.today = await get('/api/today'); this.emit(); } catch { /* keep last */ } }
  async loadWeather() { try { this.weather = await get('/api/weather'); this.emit(); } catch { /* keep last */ } }
  start() {
    this.loadToday(); this.loadWeather();
    const every = (ms, fn) => setInterval(() => { if (!document.hidden) fn(); }, ms);
    every(120000, () => this.loadToday());
    every(600000, () => this.loadWeather());
    document.addEventListener('visibilitychange', () => { if (!document.hidden) this.loadToday(); });
  }
}

// ---------------------------------------------------------------- stories bar
export function storiesBar(store, { openReels }) {
  const bar = h('div', { class: 'stories', role: 'list' });
  const render = () => {
    const t = store.today; const w = store.weather;
    const home = w?.ok ? w.locations[0] : null;
    const soon = (t?.deadlines || []).filter((d) => new Date(d.due) - Date.now() < 7 * 86400000);
    const items = [
      { key: 'weather', label: home ? `${home.now_temp}° ${home.short}` : 'Weather', emoji: home?.now_emoji || '🌤️' },
      { key: 'todo', label: 'To-do', emoji: '⏰', count: soon.length },
      { key: 'brief', label: 'Brief', emoji: '⚡' },
    ];
    bar.replaceChildren(
      ...items.map((s) => h('button', { class: `story ${seen(s.key) ? 'seen' : ''}`, role: 'listitem', 'aria-label': s.label, onClick: () => openStory(store, s.key) },
        h('div', { class: 'story-ring' }, h('span', { text: s.emoji }),
          s.count ? h('b', { class: 'story-count', text: String(s.count) }) : null),
        h('span', { class: 'story-label', text: s.label }))),
      ...CAT_ORDER.map((key) => h('button', { class: 'story', role: 'listitem', 'aria-label': `${CATS[key].label} reels`, onClick: () => openReels(key) },
        h('div', { class: 'story-ring' }, h('span', { text: CATS[key].emoji })),
        h('span', { class: 'story-label', text: CATS[key].label }))));
  };
  store.on(render);
  render();
  return bar;
}

// ---------------------------------------------------------------- up-next card
export function upNextCard(store) {
  const card = h('button', { class: 'upnext', onClick: () => openStory(store, 'todo') });
  const render = () => {
    const t = store.today; const w = store.weather;
    if (!t) { card.replaceChildren(h('div', { class: 'loader', style: { gridColumn: '1 / -1', padding: '4px' } })); return; }
    const home = w?.ok ? w.locations[0] : null;
    const weatherSide = home ? h('div', { class: 'side' }, h('b', { text: `${home.now_emoji} ${home.now_temp}°` }), `☔ ${home.rain_max ?? 0}%`) : h('div', { class: 'side' });
    const next = t.deadlines?.[0];
    card.replaceChildren(h('span', { class: 'emoji', text: next ? '⏰' : '🎉' }),
      h('div', {}, h('div', { class: 't1', text: next ? next.title : 'Nothing due' }),
        h('div', { class: 't2', text: next ? `${fmtDay(next.due)} ${fmtTime(next.due)}` : 'Add a to-do from the + button' })),
      weatherSide);
  };
  store.on(render);
  render();
  return card;
}

// ---------------------------------------------------------------- slide builders
function wxBackground(loc) {
  const e = loc.now_emoji;
  if (['🌙', '☁️'].includes(e) && new Date().getHours() >= 18) return 'linear-gradient(170deg, #0b1026 0%, #1e293b 60%, #020617 100%)';
  if (['🌧️', '🌦️', '⛈️'].includes(e)) return 'linear-gradient(170deg, #334155 0%, #1e293b 55%, #0f172a 100%)';
  if (['❄️', '🌨️'].includes(e)) return 'linear-gradient(170deg, #64748b 0%, #334155 60%, #1e293b 100%)';
  if (['☀️', '🌤️'].includes(e)) return 'linear-gradient(170deg, #0ea5e9 0%, #2563eb 55%, #1e3a8a 100%)';
  return 'linear-gradient(170deg, #475569 0%, #1e3a5f 60%, #0f172a 100%)';
}

function weatherSlides(w) {
  if (!w?.ok) return [slide(null, h('p', { class: 'slide-title', text: 'Weather' }), h('div', { class: 'slide-big', text: 'Weather unavailable' }), h('p', { text: w?.error || 'Trying again soon.' }))];
  const nowHour = new Date().getHours();
  return w.locations.map((loc, i) => {
    const hours = h('div', { class: 'hours' }, loc.hours.map((hp) => h('div', { class: `hour ${hp.hour === nowHour ? 'now' : hp.hour < nowHour ? 'past' : ''}` },
      h('div', { class: 'h', text: hp.hour === nowHour ? 'Now' : `${String(hp.hour).padStart(2, '0')}h` }),
      h('div', { class: 'e', text: hp.emoji }), h('div', { class: 't', text: `${hp.temp ?? '–'}°` }),
      h('div', { class: 'r', text: hp.rain_prob ? `${hp.rain_prob}%` : '' }))));
    setTimeout(() => { const cur = hours.querySelector('.now'); if (cur) hours.scrollLeft = cur.offsetLeft - 60; }, 50);
    const rain = h('div', { class: 'rain-bars', 'aria-label': 'Rain probability by hour' },
      loc.hours.map((hp) => h('i', { class: hp.hour < nowHour ? 'past' : '', style: { height: `${Math.max(2, hp.rain_prob || 0)}%` }, title: `${hp.hour}h ${hp.rain_prob ?? 0}%` })));
    return slide(wxBackground(loc),
      h('p', { class: 'slide-title', text: `${loc.icon} ${loc.sublabel} · ${loc.label}` }),
      h('div', { class: 'wx-now' }, h('span', { class: 'emo', text: loc.now_emoji }),
        h('div', {}, h('div', { class: 'temp', text: `${loc.now_temp ?? '–'}°` }), h('div', { class: 'desc', text: `${loc.now_desc}${loc.now_feels != null ? ` · feels ${loc.now_feels}°` : ''}` }))),
      h('div', { class: 'glass' }, h('div', { class: 'slide-title', text: 'Today, hour by hour' }), hours, rain),
      h('div', { class: 'glass wx-stats' },
        h('div', {}, 'Low / High', h('b', { text: `${loc.t_min ?? '–'}° / ${loc.t_max ?? '–'}°` })),
        h('div', {}, 'Rain risk', h('b', { text: `${loc.rain_max ?? 0}%` })),
        h('div', {}, 'Sun', h('b', { text: `${loc.sunrise || '–'} · ${loc.sunset || '–'}` }))),
      h('div', { class: 'glass wx-stats' },
        h('div', {}, loc.morning.label, h('b', { text: `${loc.morning.emoji} ${loc.morning.temp ?? '–'}°` })),
        h('div', {}, loc.evening.label, h('b', { text: `${loc.evening.emoji} ${loc.evening.temp ?? '–'}°` })),
        h('div', {}, 'Wind', h('b', { text: `${loc.wind_kmh ?? '–'} km/h` }))),
      i === 0 && w.tip ? h('div', { class: 'glass', text: w.tip }) : null,
      h('p', { class: 'muted', style: { marginTop: '14px', fontSize: '12px', opacity: '.7' }, text: 'Live · updates every 10 minutes' }));
  });
}

function todoSlides(t) {
  const bg = 'linear-gradient(170deg, #7c2d12 0%, #431407 55%, #000 100%)';
  const items = t?.deadlines || [];
  return [slide(bg, h('p', { class: 'slide-title', text: '⏰ Coming up' }),
    h('div', { class: 'slide-big', text: items.length ? `${items.length} deadline${items.length > 1 ? 's' : ''}` : 'Nothing due 🎉' }),
    items.length ? h('div', { class: 'glass' }, items.map((d) => h('div', { class: 'cls' },
      h('div', { class: 'time', style: { fontSize: '24px' }, text: KIND_EMOJI[d.kind] || '📌' }),
      h('div', {}, h('div', { class: 'title', text: d.title }),
        h('div', { class: 'room', text: `${fmtDay(d.due)} ${fmtTime(d.due)}` }),
        h('div', { style: { marginTop: '4px' } }, countdownEl(d.due)))))) : null)];
}

function briefSlides(t) {
  const hl = t?.highlights || [];
  const grads = ['linear-gradient(160deg,#7c3aed,#db2777)', 'linear-gradient(160deg,#0f766e,#2563eb)', 'linear-gradient(160deg,#b45309,#be123c)', 'linear-gradient(160deg,#1d4ed8,#7c3aed)'];
  if (!hl.length) return [slide(grads[0], h('div', { class: 'hl-slide' }, h('div', { class: 't', text: 'No brief yet today — it arrives in the morning.' })))];
  return hl.map((text, i) => slide(grads[i % grads.length], h('div', { class: 'hl-slide' },
    h('div', { class: 'n', text: `${i + 1} / ${hl.length}${t.brief ? ` · ${longAgo(t.brief.at)}` : ''}` }), h('div', { class: 't', text }))));
}

// ---------------------------------------------------------------- viewer
const STORIES = {
  weather: { title: 'Weather', avatar: '🌤️', build: async (s) => { if (!s.weather) await s.loadWeather(); return weatherSlides(s.weather); }, refreshMs: 600000, duration: 0 },
  todo: { title: 'To-do', avatar: '⏰', build: async (s) => todoSlides(s.today), duration: 0 },
  brief: { title: 'Brief', avatar: '⚡', build: async (s) => briefSlides(s.today), duration: 6000 },
};
const ORDER = ['weather', 'todo', 'brief'];

export function openStory(store, key) {
  let index = ORDER.indexOf(key); let slides = []; let slideIndex = 0;
  let raf = null; let started = 0; let refreshTimer = null; let closed = false;
  const bars = h('div', { class: 'viewer-bars' });
  const titleEl = h('b'); const subEl = h('span', { class: 'muted' }); const avatar = h('span');
  const stage = h('div', { style: { position: 'absolute', inset: '0' } });
  const card = h('div', { class: 'viewer-card' }, stage, bars,
    h('div', { class: 'viewer-head' }, h('div', { class: 'avatar ring' }, avatar), h('div', { class: 'grow' }, titleEl, ' ', subEl),
      h('button', { class: 'viewer-close', 'aria-label': 'Close', onClick: () => close() }, icon('close'))),
    h('button', { class: 'viewer-tap l', 'aria-label': 'Previous', onClick: () => prev() }),
    h('button', { class: 'viewer-tap r', 'aria-label': 'Next', onClick: () => next() }));
  const root = h('div', { class: 'viewer', role: 'dialog', 'aria-modal': 'true' }, card);
  document.body.append(root);
  document.body.style.overflow = 'hidden';
  store.viewerOpen = true;

  function paintBars() {
    bars.replaceChildren(...slides.map((_, i) => h('i', {}, h('b', { style: { width: i < slideIndex ? '100%' : '0%' } }))));
  }
  function animate() {
    cancelAnimationFrame(raf);
    const story = STORIES[ORDER[index]];
    const fill = bars.children[slideIndex]?.firstChild;
    if (!fill) return;
    if (!story.duration) { fill.style.width = '100%'; return; }
    started = performance.now();
    const step = (t) => {
      const p = Math.min(1, (t - started) / story.duration);
      fill.style.width = `${p * 100}%`;
      if (p >= 1) next(); else raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
  }
  function show() {
    stage.replaceChildren(slides[slideIndex] || h('div', { class: 'viewer-slide' }, h('div', { class: 'loader' })));
    paintBars();
    animate();
  }
  async function loadStory(i, atEnd = false) {
    index = i;
    const key = ORDER[i]; const story = STORIES[key];
    markSeen(key);
    titleEl.textContent = story.title;
    avatar.textContent = story.avatar;
    subEl.textContent = '';
    slides = []; slideIndex = 0; show();
    clearInterval(refreshTimer);
    slides = await story.build(store);
    if (closed || index !== i) return;
    slideIndex = atEnd ? slides.length - 1 : 0;
    show();
    if (story.refreshMs) {
      refreshTimer = setInterval(async () => {
        const fresh = await story.build(store);
        if (closed || index !== i) return;
        slides = fresh;
        slideIndex = Math.min(slideIndex, slides.length - 1);
        stage.replaceChildren(slides[slideIndex]);
        paintBars();
      }, story.refreshMs);
    }
  }
  function next() {
    if (slideIndex < slides.length - 1) { slideIndex += 1; show(); } else if (index < ORDER.length - 1) loadStory(index + 1); else close();
  }
  function prev() {
    if (slideIndex > 0) { slideIndex -= 1; show(); } else if (index > 0) loadStory(index - 1, true);
  }
  function close() {
    if (closed) return;
    closed = true;
    cancelAnimationFrame(raf);
    clearInterval(refreshTimer);
    root.remove();
    document.body.style.overflow = '';
    store.viewerOpen = false;
    document.removeEventListener('keydown', onKey);
    store.emit();
  }
  const onKey = (e) => {
    if (e.key === 'Escape') close();
    if (e.key === 'ArrowRight') next();
    if (e.key === 'ArrowLeft') prev();
  };
  document.addEventListener('keydown', onKey);
  let y0 = null;
  card.addEventListener('pointerdown', (e) => { if (!e.target.closest('.hours')) y0 = e.clientY; });
  card.addEventListener('pointerup', (e) => { if (y0 !== null && e.clientY - y0 > 110) close(); y0 = null; });
  loadStory(index < 0 ? 0 : index);
}
