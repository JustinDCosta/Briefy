// Briefy app shell: login, top bar, bottom nav, routing between views.
import { get, post } from './api.js';
import { h, icon, toast, startTicker, closeAllSheets } from './ui.js';
import { FeedView, ExploreView, ReelsView, getMore } from './feed.js';
import { TodayStore, storiesBar, upNextCard } from './today.js';
import { ProfileView, openCreate, openSettings } from './me.js';

const app = document.getElementById('app');
let booted = false;

function loginScreen(message = '') {
  booted = false;
  closeAllSheets();
  const pwd = h('input', { type: 'password', placeholder: 'Password', autocomplete: 'current-password', 'aria-label': 'Password' });
  const err = h('div', { class: 'login-err', text: message });
  const btn = h('button', { class: 'btn primary block', type: 'submit' }, 'Log in');
  const form = h('form', { class: 'login-card' },
    h('div', { class: 'logo' }, h('img', { src: '/static/icon.svg', alt: '' })),
    h('span', { class: 'wordmark grad-text', text: 'Briefy' }),
    h('p', { text: 'Your feed, to-dos and watch list — in one place.' }),
    pwd, btn, err);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    btn.disabled = true; err.textContent = '';
    try { await post('/api/login', { password: pwd.value }); boot(); } catch (ex) { err.textContent = ex.message; btn.disabled = false; pwd.select(); }
  });
  app.replaceChildren(h('main', { class: 'login' }, form));
  setTimeout(() => pwd.focus(), 50);
}

function shell() {
  const store = new TodayStore();
  const views = {};
  const homeRoot = h('section', { class: 'view', id: 'view-home' });
  const exploreRoot = h('section', { class: 'view', id: 'view-explore', hidden: true });
  const reelsRoot = h('section', { class: 'view', id: 'view-reels', hidden: true });
  const meRoot = h('section', { class: 'view', id: 'view-me', hidden: true });

  const refreshBtn = h('button', { class: 'top-btn', 'aria-label': 'Get more stories', title: 'Get more', onClick: () => getMore() }, icon('refresh'));
  const savedBtn = h('button', { class: 'top-btn', 'aria-label': 'Saved posts', onClick: () => { go('me'); views.me.setTab('saved'); } }, icon('heart'));
  const menuBtn = h('button', { class: 'top-btn', 'aria-label': 'Settings', onClick: () => openSettings() }, icon('menu'));
  const watchBtn = h('a', { class: 'top-btn', 'aria-label': 'Watch list', href: '/static/watch.html' }, icon('bell'));
  const topbar = h('header', { class: 'topbar' }, h('span', { class: 'wordmark grad-text', text: 'Briefy' }), refreshBtn, watchBtn, savedBtn, menuBtn);

  const navBtn = (key, ic, label, extra = null) => h('button', { class: 'nav-btn', 'aria-label': label, dataset: { view: key }, onClick: () => go(key) }, ic, extra);
  const meAvatar = h('span', { class: 'avatar-mini', text: '🙂' });
  const reelsDot = h('span', { class: 'dot hidden' });
  const nav = h('nav', { class: 'bottomnav', 'aria-label': 'Main' }, h('div', { class: 'bottomnav-inner' },
    navBtn('home', icon('home'), 'Home'),
    navBtn('explore', icon('search'), 'Explore & sections'),
    h('button', { class: 'nav-btn', 'aria-label': 'Create', onClick: () => openCreate() }, icon('plus')),
    navBtn('reels', icon('reels'), 'Reels', reelsDot),
    navBtn('me', meAvatar, 'Profile')));

  const shellEl = h('div', { class: 'shell' }, topbar, homeRoot, exploreRoot, meRoot);
  app.replaceChildren(shellEl, reelsRoot, nav);

  // home = stories + up next + feed
  const header = h('div', {}, storiesBar(store, { openReels: (cat) => go('reels', cat) }), upNextCard(store));
  views.home = new FeedView(homeRoot, { header });
  views.explore = new ExploreView(exploreRoot);
  views.reels = new ReelsView(reelsRoot);
  views.me = new ProfileView(meRoot);

  let current = null;
  const scrolls = {};
  function go(key, arg) {
    closeAllSheets();
    if (key === current && key === 'home') { window.scrollTo({ top: 0, behavior: 'smooth' }); return; }
    if (current && current !== 'reels') scrolls[current] = window.scrollY;
    current = key;
    homeRoot.hidden = key !== 'home';
    exploreRoot.hidden = key !== 'explore';
    meRoot.hidden = key !== 'me';
    reelsRoot.hidden = key !== 'reels';
    topbar.classList.toggle('hidden', key === 'reels');
    nav.querySelectorAll('.nav-btn[data-view]').forEach((b) => {
      const on = b.dataset.view === key;
      b.setAttribute('aria-current', on ? 'page' : 'false');
      if (b.dataset.view === 'home') b.replaceChildren(icon(on ? 'home-fill' : 'home'));
    });
    nav.style.background = key === 'reels' ? '#000' : '';
    nav.style.color = key === 'reels' ? '#fff' : '';
    nav.style.borderTopColor = key === 'reels' ? '#262626' : '';
    if (key === 'explore') views.explore.show();
    if (key === 'reels') views.reels.show(arg);
    if (key === 'me') views.me.show();
    if (key !== 'reels') window.scrollTo({ top: scrolls[key] || 0 });
    history.replaceState(null, '', `#${key}`);
  }

  window.addEventListener('briefy:refreshing', (e) => refreshBtn.classList.toggle('spin', !!e.detail));
  window.addEventListener('briefy:getmore', () => getMore());
  window.addEventListener('briefy:fresh', () => store.loadToday());
  window.addEventListener('briefy:watchjob', async () => {
    refreshBtn.classList.add('spin');
    for (let i = 0; i < 150; i++) {
      await new Promise((r) => setTimeout(r, 2500));
      const job = await get('/api/jobs').catch(() => null);
      if (job && !job.running) {
        refreshBtn.classList.remove('spin');
        if (job.error) toast(`Brief failed: ${job.error}`, 'err');
        else { toast(`☕ Brief ready — ${job.result?.message || 'done'}`); window.dispatchEvent(new CustomEvent('briefy:fresh', { detail: job.result?.new_posts || 0 })); }
        return;
      }
    }
  });
  store.on((s) => reelsDot.classList.toggle('hidden', !(s.today?.counts?.unseen > 0)));

  // hide the top bar while scrolling down, like the app
  let lastY = 0;
  window.addEventListener('scroll', () => {
    const y = window.scrollY;
    const tucked = y > 120 && y > lastY;
    topbar.classList.toggle('tucked', tucked);
    document.documentElement.classList.toggle('top-tucked', tucked);
    lastY = y;
  }, { passive: true });

  store.start();
  views.home.reload();
  const start = (location.hash || '#home').slice(1);
  if (['home', 'explore', 'reels', 'me'].includes(start)) go(start); else go('home');
}

async function boot() {
  startTicker();
  try {
    const me = await get('/api/me');
    if (!me.authenticated) { loginScreen(); return; }
  } catch (err) {
    app.replaceChildren(h('div', { class: 'empty' }, h('div', { class: 'big', text: '📡' }), `Briefy is unreachable: ${err.message}`,
      h('div', { style: { marginTop: '14px' } }, h('button', { class: 'btn primary', onClick: boot }, 'Retry'))));
    return;
  }
  if (!booted) { booted = true; shell(); }
}

window.addEventListener('briefy:auth', () => { if (booted) loginScreen('Your session expired — log in again.'); });
if ('serviceWorker' in navigator && window.isSecureContext) navigator.serviceWorker.register('/sw.js').catch(() => {});
boot();
