// Feed, posts, comments, explore grid and reels.
import { get, post, del } from './api.js';
import {
  h, icon, setChildren, CATS, CAT_ORDER, relTime, longAgo, toast, errToast, sheet, actionSheet, confirmSheet, openLink,
  avatarFor,
} from './ui.js';

// ---------------------------------------------------------------- shared post state
const listeners = new Set();
export function onPostChange(fn) { listeners.add(fn); return () => listeners.delete(fn); }
function emit(postId, patch) { listeners.forEach((fn) => fn(postId, patch)); }

export async function setLiked(p, liked) {
  const before = p.liked;
  p.liked = liked;
  emit(p.id, { liked });
  try {
    await post(`/api/posts/${p.id}/like`, { liked });
    if (liked) toast('Saved to your collection');
  } catch (err) {
    p.liked = before;
    emit(p.id, { liked: before });
    errToast(err);
  }
}

function burst(container) {
  const b = container.querySelector('.heart-burst') || container.appendChild(h('div', { class: 'heart-burst' }, icon('heart-fill')));
  b.classList.remove('go');
  void b.offsetWidth;
  b.classList.add('go');
}

// double-tap (touch) / double-click (mouse) to like
function onDoubleTap(el, fn) {
  let last = 0; let lastX = 0; let lastY = 0;
  el.addEventListener('pointerup', (e) => {
    const now = Date.now();
    if (now - last < 300 && Math.abs(e.clientX - lastX) < 40 && Math.abs(e.clientY - lastY) < 40) {
      last = 0;
      fn(e);
    } else {
      last = now; lastX = e.clientX; lastY = e.clientY;
    }
  });
  el.addEventListener('dblclick', (e) => e.preventDefault());
}

function metaBits(p) {
  const x = p.extra || {};
  const bits = [];
  if (x.stars_today) bits.push(`★ ${x.stars_today} today`);
  if (x.language) bits.push(x.language);
  if (x.size) bits.push(x.size);
  if (x.quant) bits.push(x.quant);
  if (x.downloads) bits.push(`⤓ ${x.downloads}`);
  if (x.low_spec) bits.push('💻 low-spec');
  return bits;
}

function postMenu(p) {
  const actions = [{ label: 'Open source', bold: true, run: () => openLink(p.source_url) }];
  if (p.github_url && p.github_url !== p.source_url) actions.push({ label: 'Open GitHub repo', run: () => openLink(p.github_url) });
  if (p.discussion_url) actions.push({ label: `Open discussion (${p.discussion_label || 'thread'})`, run: () => openLink(p.discussion_url) });
  actions.push({ label: 'Copy link', run: () => navigator.clipboard?.writeText(p.source_url).then(() => toast('Link copied'), () => toast('Could not copy', 'err')) });
  actions.push({ label: p.liked ? 'Remove from saved' : 'Save', run: () => setLiked(p, !p.liked) });
  actions.push({ label: 'Cancel', run: () => {} });
  actionSheet(actions);
}

// ---------------------------------------------------------------- post card
export function postCard(p, { onComments } = {}) {
  const cat = CATS[p.category] || { label: p.category, emoji: '📰' };
  const likeBtn = h('button', { class: `act ${p.liked ? 'liked' : ''}`, 'aria-label': 'Save', 'aria-pressed': String(!!p.liked) },
    icon(p.liked ? 'heart-fill' : 'heart'));
  const savedNote = h('div', { class: 'saved-note', text: p.liked ? '♥ Saved' : '' });
  const commentsLink = h('button', { class: 'link-btn' });
  const paintComments = () => {
    commentsLink.textContent = p.comment_count ? `View ${p.comment_count === 1 ? '1 comment' : `all ${p.comment_count} comments`}` : 'Add a comment…';
  };
  paintComments();

  const cover = h('div', { class: 'cover', dataset: { cat: p.category } },
    h('span', { class: 'wm', 'aria-hidden': 'true', text: cat.emoji }),
    h('div', { class: 'chip-row' }, h('span', { class: 'chip', text: `${cat.emoji} ${cat.label}` }), p.tag ? h('span', { class: 'chip', text: p.tag }) : null),
    h('h3', { text: p.title }),
    metaBits(p).length ? h('div', { class: 'cover-meta' }, metaBits(p).map((b) => h('span', { text: b }))) : null);
  onDoubleTap(cover, () => { burst(cover); if (!p.liked) setLiked(p, true); });

  const openComments = () => commentsSheet(p, (count) => { p.comment_count = count; paintComments(); onComments && onComments(count); });
  commentsLink.addEventListener('click', openComments);
  likeBtn.addEventListener('click', () => setLiked(p, !p.liked));

  const sideBtn = p.github_url
    ? h('button', { class: 'act-label', onClick: () => openLink(p.github_url), 'aria-label': 'Open GitHub repo' }, icon('github', 'sm'), 'Repo')
    : p.discussion_url
      ? h('button', { class: 'act-label', onClick: () => openLink(p.discussion_url) }, icon('comment', 'sm'), p.discussion_label || 'Thread')
      : null;

  const caption = h('div', { class: 'caption' }, h('b', { text: p.source_name || cat.label }), p.summary);
  const el = h('article', { class: 'post', dataset: { id: p.id, sort: p.sort_key } },
    h('div', { class: 'post-head' },
      h('div', { class: 'avatar ring' }, h('span', { text: avatarFor(p.category) })),
      h('div', { class: 'post-who' },
        h('div', {}, h('b', { text: p.source_name || cat.label }), h('span', { class: 'muted' }, ' • ', h('span', { dataset: { rel: p.created_at }, text: relTime(p.created_at) }))),
        h('div', { class: 'sub', text: `${cat.title}${p.tag ? ` · ${p.tag}` : ''}` })),
      h('button', { class: 'icon-btn', 'aria-label': 'More options', onClick: () => postMenu(p) }, icon('more'))),
    cover,
    h('div', { class: 'actions' },
      likeBtn,
      h('button', { class: 'act', 'aria-label': 'Comments', onClick: openComments }, icon('comment')),
      h('button', { class: 'act', 'aria-label': 'Open the source link', onClick: () => openLink(p.source_url) }, icon('send')),
      h('span', { class: 'grow' }),
      sideBtn),
    savedNote,
    caption,
    h('div', { class: 'post-foot' }, commentsLink, h('div', { class: 'when', dataset: { ago: p.created_at }, text: longAgo(p.created_at) })));

  const off = onPostChange((id, patch) => {
    if (id !== p.id || !('liked' in patch)) return;
    likeBtn.classList.toggle('liked', patch.liked);
    likeBtn.setAttribute('aria-pressed', String(patch.liked));
    likeBtn.replaceChildren(icon(patch.liked ? 'heart-fill' : 'heart'));
    savedNote.textContent = patch.liked ? '♥ Saved' : '';
  });
  el._cleanup = off;
  return el;
}

// ---------------------------------------------------------------- comments
export function commentsSheet(p, onCount) {
  const list = h('div', {}, h('div', { class: 'loader' }));
  const field = h('input', { class: 'comment-input', placeholder: `Add a comment for ${p.source_name || 'this post'}…`, maxlength: '2000', enterkeyhint: 'send' });
  const send = h('button', { class: 'post-link', disabled: true }, 'Post');
  let comments = [];
  const render = () => {
    setChildren(list,
      h('div', { class: 'comment' },
        h('div', { class: 'avatar ring' }, h('span', { text: avatarFor(p.category) })),
        h('div', { class: 'body' }, h('b', { text: p.source_name || 'Post' }), p.title, h('div', { class: 'meta', text: relTime(p.created_at) }))),
      comments.length ? null : h('div', { class: 'empty' }, h('div', { class: 'big', text: '💬' }), 'No comments yet. Notes you add are saved with this post.'),
      comments.map((c) => h('div', { class: 'comment' },
        h('div', { class: 'avatar', text: 'Me' }),
        h('div', { class: 'body' }, h('b', { text: 'you' }), c.body, h('div', { class: 'meta', text: relTime(c.created_at) })),
        h('button', { class: 'icon-btn', 'aria-label': 'Delete comment', onClick: async () => {
          if (!(await confirmSheet('Delete this comment?'))) return;
          try { await del(`/api/comments/${c.id}`); comments = comments.filter((x) => x.id !== c.id); render(); onCount(comments.length); } catch (err) { errToast(err); }
        } }, icon('trash', 'sm')))));
  };
  const submit = async () => {
    const body = field.value.trim();
    if (!body) return;
    send.disabled = true;
    try {
      const c = await post(`/api/posts/${p.id}/comments`, { body });
      comments.push(c);
      field.value = '';
      render();
      onCount(comments.length);
      list.parentElement?.scrollTo({ top: 1e6, behavior: 'smooth' });
    } catch (err) { errToast(err); } finally { send.disabled = !field.value.trim(); }
  };
  field.addEventListener('input', () => { send.disabled = !field.value.trim(); });
  field.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); submit(); } });
  send.addEventListener('click', submit);
  sheet({ title: 'Comments', body: list, foot: [h('div', { class: 'avatar', style: { background: 'var(--brand)', color: '#fff', fontSize: '12px', fontWeight: '700' }, text: 'Me' }), field, send] });
  get(`/api/posts/${p.id}/comments`).then((rows) => {
    // merge, in case a comment was posted before the initial load returned
    comments = [...rows, ...comments.filter((c) => !rows.some((r) => r.id === c.id))];
    render();
  }, (err) => { list.replaceChildren(h('div', { class: 'empty', text: err.message })); });
}

export function openPost(p) {
  const s = sheet({ title: CATS[p.category]?.title || 'Post', body: postCard(p) });
  s.body.style.padding = '0';
  return s;
}

// ---------------------------------------------------------------- refresh ("get more")
let refreshing = null;
export async function getMore() {
  if (refreshing) return refreshing;
  window.dispatchEvent(new CustomEvent('briefy:refreshing', { detail: true }));
  refreshing = (async () => {
    try {
      await post('/api/refresh');
    } catch (err) {
      if (err.status !== 409) { errToast(err); return 0; }
      toast(err.message);  // cooldown, or a run is already going
      const job = await get('/api/jobs').catch(() => null);
      if (!job || !job.running) return 0;
    }
    for (let i = 0; i < 150; i++) {
      await new Promise((r) => setTimeout(r, 2000));
      let job;
      try { job = await get('/api/jobs'); } catch { continue; }
      if (!job.running) {
        if (job.error) { toast(`Refresh failed: ${job.error}`, 'err'); return 0; }
        const n = job.result?.new_posts || 0;
        toast(n ? `✨ ${n} new post${n > 1 ? 's' : ''}` : (job.result?.message || "You're all caught up"));
        window.dispatchEvent(new CustomEvent('briefy:fresh', { detail: n }));
        return n;
      }
    }
    return 0;
  })();
  try { return await refreshing; } finally {
    refreshing = null;
    window.dispatchEvent(new CustomEvent('briefy:refreshing', { detail: false }));
  }
}

function caughtUp(onMore, text = "You've seen all new posts.") {
  const btn = h('button', { class: 'btn primary' }, icon('refresh', 'sm'), 'Get more');
  btn.addEventListener('click', async () => { btn.disabled = true; btn.classList.add('spin'); await onMore(); btn.disabled = false; btn.classList.remove('spin'); });
  return h('div', { class: 'caught-up' }, h('div', { class: 'ring' }, h('span', {}, icon('check'))),
    h('h4', { text: "You're all caught up" }), h('p', { text }), btn);
}

// ---------------------------------------------------------------- home feed
export class FeedView {
  constructor(root, { header }) {
    this.root = root;
    this.mode = 'feed';
    this.category = null;
    this.posts = [];
    this.next = undefined;
    this.loading = false;
    this.seenQueue = new Set();
    this.header = header;
    this.list = h('div', { class: 'post-list' });
    this.sentinel = h('div', { class: 'loader hidden' });
    this.ptr = h('div', { class: 'ptr' }, icon('refresh'));

    const seg = (key, label, ic) => h('button', { 'aria-pressed': String(this.mode === key), dataset: { mode: key }, onClick: () => this.setMode(key) }, icon(ic, 'sm'), label);
    this.segmented = h('div', { class: 'segmented' }, seg('feed', 'Feed', 'home'), seg('sections', 'Sections', 'grid'));
    this.pills = h('div', { class: 'pills hidden' },
      CAT_ORDER.map((key) => h('button', { class: 'pill', 'aria-pressed': 'false', dataset: { cat: key }, onClick: () => this.setCategory(key) }, `${CATS[key].emoji} ${CATS[key].label}`)));
    this.root.append(this.ptr, header, h('div', { class: 'feed-head' }, this.segmented, this.pills), this.list, this.sentinel);

    this.io = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) this.loadMore(); }, { rootMargin: '900px' });
    this.io.observe(this.sentinel);
    this.seenIO = new IntersectionObserver((entries) => {
      for (const e of entries) {
        if (e.isIntersecting && e.intersectionRatio > 0.5) {
          const id = Number(e.target.dataset.id);
          const p = this.posts.find((x) => x.id === id);
          if (p && !p.seen) { p.seen = true; this.seenQueue.add(id); }
        }
      }
    }, { threshold: [0.5] });
    setInterval(() => this.flushSeen(), 4000);
    window.addEventListener('pagehide', () => this.flushSeen());
    window.addEventListener('briefy:fresh', () => this.reload());
    this.setupPullToRefresh();
  }

  flushSeen() {
    if (!this.seenQueue.size) return;
    const ids = [...this.seenQueue];
    this.seenQueue.clear();
    post('/api/seen', { ids }).catch(() => ids.forEach((id) => this.seenQueue.add(id)));
  }

  setMode(mode) {
    this.mode = mode;
    this.segmented.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === mode)));
    this.pills.classList.toggle('hidden', mode !== 'sections');
    if (mode === 'sections' && !this.category) this.category = CAT_ORDER[0];
    if (mode === 'feed') this.category = null;
    this.paintPills();
    this.reload();
  }

  setCategory(cat) {
    this.category = cat;
    this.paintPills();
    this.reload();
  }

  paintPills() {
    this.pills.querySelectorAll('.pill').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.cat === this.category)));
  }

  async reload() {
    this.posts = [];
    this.next = undefined;
    this.list.querySelectorAll('.post').forEach((el) => el._cleanup && el._cleanup());
    this.list.replaceChildren(h('div', { class: 'loader' }));
    await this.loadMore(true);
  }

  async loadMore(first = false) {
    if (this.loading || this.next === null) return;
    this.loading = true;
    this.sentinel.classList.remove('hidden');
    try {
      const params = new URLSearchParams({ limit: '15' });
      if (this.next) params.set('before', this.next);
      if (this.category) params.set('category', this.category);
      const data = await get(`/api/feed?${params}`);
      if (first) this.list.replaceChildren();
      this.append(data.posts);
      this.next = data.next;
      if (this.next === null) this.list.append(this.endBlock());
    } catch (err) {
      if (first) this.list.replaceChildren(h('div', { class: 'empty', text: err.message }));
      this.next = null;
    } finally {
      this.loading = false;
      this.sentinel.classList.add('hidden');
    }
  }

  append(posts) {
    for (const p of posts) {
      const prevUnseen = this.posts.length && !this.posts[this.posts.length - 1].seen;
      if (this.mode === 'feed' && p.seen && (prevUnseen || !this.posts.length) && !this.list.querySelector('.caught-up')) {
        this.list.append(caughtUp(() => getMore(), this.posts.length ? "You've seen all new posts. Older posts are below." : 'Pull down or tap below to fetch fresh stories.'));
      }
      this.posts.push(p);
      const card = postCard(p);
      this.list.append(card);
      if (!p.seen) this.seenIO.observe(card);
    }
  }

  endBlock() {
    if (!this.posts.length) {
      return h('div', { class: 'empty' }, h('div', { class: 'big', text: this.category ? CATS[this.category].emoji : '🗞️' }),
        this.category ? `No ${CATS[this.category].label} posts yet.` : 'Your feed is empty. The daily brief fills it every morning — or get some now.',
        h('div', { style: { marginTop: '14px' } }, h('button', { class: 'btn primary', onClick: () => getMore() }, icon('refresh', 'sm'), 'Get stories now')));
    }
    return this.list.querySelector('.caught-up') ? h('div', { class: 'empty faint', text: "That's everything for now." }) : caughtUp(() => getMore());
  }

  setupPullToRefresh() {
    let startY = null; let pulled = 0;
    const arrow = this.ptr.querySelector('svg');
    window.addEventListener('touchstart', (e) => {
      if (this.root.hidden || window.scrollY > 0 || document.querySelector('.sheet, .viewer')) return;
      startY = e.touches[0].clientY; pulled = 0;
    }, { passive: true });
    window.addEventListener('touchmove', (e) => {
      if (startY === null) return;
      pulled = Math.max(0, Math.min(110, (e.touches[0].clientY - startY) * 0.5));
      this.ptr.style.transition = 'none';
      this.ptr.style.height = `${pulled}px`;
      arrow.style.transform = `rotate(${pulled * 3}deg)`;
    }, { passive: true });
    window.addEventListener('touchend', () => {
      if (startY === null) return;
      startY = null;
      this.ptr.style.transition = '';
      if (pulled > 70) {
        this.ptr.style.height = '48px';
        this.ptr.classList.add('spin');
        getMore().finally(() => { this.ptr.classList.remove('spin'); this.ptr.style.height = '0'; });
      } else {
        this.ptr.style.height = '0';
      }
    });
  }
}

// ---------------------------------------------------------------- explore (search + sections grid)
export class ExploreView {
  constructor(root) {
    this.root = root;
    this.category = null;
    this.query = '';
    this.next = undefined;
    this.loading = false;
    this.input = h('input', { type: 'search', placeholder: 'Search your feed', 'aria-label': 'Search', enterkeyhint: 'search' });
    let timer;
    this.input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => { this.query = this.input.value.trim(); this.reload(); }, 300); });
    this.pills = h('div', { class: 'pills' },
      [h('button', { class: 'pill', 'aria-pressed': 'true', dataset: { cat: '' }, onClick: () => this.setCategory(null) }, 'All'),
        ...CAT_ORDER.map((key) => h('button', { class: 'pill', 'aria-pressed': 'false', dataset: { cat: key }, onClick: () => this.setCategory(key) }, `${CATS[key].emoji} ${CATS[key].label}`))]);
    this.grid = h('div', { class: 'grid' });
    this.sentinel = h('div', { class: 'loader hidden' });
    root.append(h('div', { class: 'feed-head' }, h('div', { class: 'searchbar' }, icon('search', 'sm'), this.input), this.pills), this.grid, this.sentinel);
    this.io = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) this.loadMore(); }, { rootMargin: '600px' });
    this.io.observe(this.sentinel);
    window.addEventListener('briefy:fresh', () => { if (this.loaded) this.reload(); });
  }

  setCategory(cat) {
    this.category = cat;
    this.pills.querySelectorAll('.pill').forEach((b) => b.setAttribute('aria-pressed', String((b.dataset.cat || null) === cat)));
    this.reload();
  }

  show() { if (!this.loaded) { this.loaded = true; this.reload(); } }

  async reload() {
    this.next = undefined;
    this.grid.replaceChildren();
    await this.loadMore();
  }

  async loadMore() {
    if (this.loading || this.next === null) return;
    this.loading = true;
    this.sentinel.classList.remove('hidden');
    try {
      const params = new URLSearchParams({ limit: '30' });
      if (this.next) params.set('before', this.next);
      if (this.category) params.set('category', this.category);
      if (this.query) params.set('q', this.query);
      const data = await get(`/api/feed?${params}`);
      for (const p of data.posts) this.grid.append(tile(p));
      this.next = data.next;
      if (!this.grid.children.length) this.grid.append(h('div', { class: 'empty', style: { gridColumn: '1 / -1' }, text: this.query ? `Nothing matches "${this.query}".` : 'Nothing here yet.' }));
    } catch (err) {
      errToast(err);
      this.next = null;
    } finally {
      this.loading = false;
      this.sentinel.classList.add('hidden');
    }
  }
}

export function tile(p) {
  const mark = h('span', { class: 'liked-mark' }, p.liked ? icon('heart-fill', 'sm') : null);
  onPostChange((id, patch) => { if (id === p.id && 'liked' in patch) mark.replaceChildren(patch.liked ? icon('heart-fill', 'sm') : ''); });
  return h('button', { class: 'tile', dataset: { cat: p.category }, onClick: () => openPost(p), 'aria-label': p.title },
    h('span', { class: 'wm', 'aria-hidden': 'true', text: CATS[p.category]?.emoji || '📰' }), mark, h('span', { text: p.title }));
}

// ---------------------------------------------------------------- reels
export class ReelsView {
  constructor(root) {
    this.root = root;
    this.category = null;
    this.next = undefined;
    this.loading = false;
    this.wrap = h('div', { class: 'reels', tabindex: '-1' });
    this.cats = h('div', { class: 'reels-cats' },
      [h('button', { class: 'pill', 'aria-pressed': 'true', dataset: { cat: '' }, onClick: () => this.setCategory(null) }, 'All'),
        ...CAT_ORDER.map((key) => h('button', { class: 'pill', 'aria-pressed': 'false', dataset: { cat: key }, onClick: () => this.setCategory(key) }, CATS[key].emoji))]);
    this.top = h('div', { class: 'reels-top' }, h('h2', { text: 'Reels' }), this.cats);
    root.append(this.wrap, this.top);
    this.io = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) this.loadMore(); }, { root: this.wrap, rootMargin: '200% 0px' });
    this.wrap.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown' || e.key === 'j') { e.preventDefault(); this.wrap.scrollBy({ top: this.wrap.clientHeight, behavior: 'smooth' }); }
      if (e.key === 'ArrowUp' || e.key === 'k') { e.preventDefault(); this.wrap.scrollBy({ top: -this.wrap.clientHeight, behavior: 'smooth' }); }
    });
    window.addEventListener('briefy:fresh', () => { if (this.loaded) this.reload(); });
  }

  show(category) {
    if (category !== undefined && category !== this.category) { this.loaded = true; this.setCategory(category); return; }
    if (!this.loaded) { this.loaded = true; this.reload(); }
    this.wrap.focus({ preventScroll: true });
  }

  setCategory(cat) {
    this.category = cat;
    this.cats.querySelectorAll('.pill').forEach((b) => b.setAttribute('aria-pressed', String((b.dataset.cat || null) === cat)));
    this.reload();
  }

  async reload() {
    this.next = undefined;
    this.wrap.replaceChildren();
    this.wrap.scrollTop = 0;
    await this.loadMore();
  }

  async loadMore() {
    if (this.loading || this.next === null) return;
    this.loading = true;
    try {
      const params = new URLSearchParams({ limit: '10' });
      if (this.next) params.set('before', this.next);
      if (this.category) params.set('category', this.category);
      const data = await get(`/api/feed?${params}`);
      data.posts.forEach((p) => this.wrap.append(reel(p)));
      this.next = data.next;
      const last = this.wrap.lastElementChild;
      if (last && this.next !== null) this.io.observe(last);
      if (this.next === null) this.wrap.append(this.endReel());
    } catch (err) {
      errToast(err);
    } finally {
      this.loading = false;
    }
  }

  endReel() {
    const btn = h('button', { class: 'btn primary' }, icon('refresh', 'sm'), 'Get more');
    btn.addEventListener('click', async () => { btn.disabled = true; btn.classList.add('spin'); await getMore(); btn.disabled = false; btn.classList.remove('spin'); });
    return h('section', { class: 'reel end' }, h('div', {},
      h('div', { class: 'caught-up', style: { border: '0' } }, h('div', { class: 'ring' }, h('span', { style: { background: '#000', color: '#fff' } }, icon('check'))),
        h('h4', { text: "You're all caught up" }), h('p', { style: { color: 'rgba(255,255,255,.7)' }, text: 'Fetch fresh stories from all your sources.' }), btn)));
  }
}

function reel(p) {
  const cat = CATS[p.category] || { label: p.category, emoji: '📰' };
  const likeBtn = h('button', { class: `act ${p.liked ? 'liked' : ''}`, 'aria-label': 'Save' }, icon(p.liked ? 'heart-fill' : 'heart'));
  const count = h('small', { text: p.comment_count ? String(p.comment_count) : '' });
  likeBtn.addEventListener('click', () => setLiked(p, !p.liked));
  onPostChange((id, patch) => {
    if (id !== p.id || !('liked' in patch)) return;
    likeBtn.classList.toggle('liked', patch.liked);
    likeBtn.replaceChildren(icon(patch.liked ? 'heart-fill' : 'heart'));
  });
  const el = h('section', { class: 'reel', dataset: { cat: p.category, id: p.id } },
    h('span', { class: 'wm', 'aria-hidden': 'true', text: cat.emoji }),
    h('div', { class: 'reel-body' },
      h('div', { class: 'chip-row', style: { display: 'flex', gap: '6px', flexWrap: 'wrap' } },
        h('span', { class: 'chip', text: `${cat.emoji} ${cat.label}` }), p.tag ? h('span', { class: 'chip', text: p.tag }) : null,
        ...metaBits(p).slice(0, 2).map((b) => h('span', { class: 'chip', text: b }))),
      h('h3', { text: p.title }),
      h('p', { text: p.summary }),
      h('div', { class: 'reel-who' },
        h('div', { class: 'avatar ring' }, h('span', { style: { background: 'rgba(0,0,0,.3)' }, text: cat.emoji })),
        h('span', { text: p.source_name || cat.label }),
        h('button', { class: 'reel-open', onClick: () => openLink(p.source_url) }, 'Read source', icon('external', 'xs')))),
    h('div', { class: 'reel-rail' },
      h('div', {}, likeBtn),
      h('div', {}, h('button', { class: 'act', 'aria-label': 'Comments', onClick: () => commentsSheet(p, (n) => { p.comment_count = n; count.textContent = n ? String(n) : ''; }) }, icon('comment')), count),
      h('div', {}, h('button', { class: 'act', 'aria-label': 'Open the source link', onClick: () => openLink(p.source_url) }, icon('send'))),
      p.github_url ? h('div', {}, h('button', { class: 'act', 'aria-label': 'Open GitHub repo', onClick: () => openLink(p.github_url) }, icon('github'))) : null,
      h('div', {}, h('button', { class: 'act', 'aria-label': 'More options', onClick: () => postMenu(p) }, icon('more')))));
  onDoubleTap(el, (e) => {
    if (e.target.closest('button')) return;
    burst(el);
    if (!p.liked) setLiked(p, true);
  });
  return el;
}
