// Galène · сервер-плеєр: сторінка лише керує. Файли зберігаються та грають на сервері (galene-player.service),
// стан надходить через SSE (api/events), команди йдуть звичайними запитами.
import { SonogramView, formatTime, parseTime } from './sonogram-view.js';

const $ = (id) => document.getElementById(id);
const S = {
  info: {}, channels: {}, library: [], lib: new Map(), schedules: [], rooms: [], roomsError: '', roomsAdmin: false, pendingRoom: '',
  cur: localStorage.getItem('gp.room') || '', recvAt: 0, online: false,
};
const WEEKDAYS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Нд'];

// ---------------------------------------------------------------- допоміжне
function toast(text, err = false) {
  const t = $('toast'); t.textContent = text; t.className = 'toast' + (err ? ' err' : ''); t.hidden = false;
  clearTimeout(toast.tm); toast.tm = setTimeout(() => { t.hidden = true; }, err ? 6000 : 2500);
}
async function api(method, path, body, { raw = false } = {}) {
  const opt = { method, headers: { 'X-Requested-With': 'player-ui' }, credentials: 'same-origin' };
  if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  if (raw) return r;
  let data = null; try { data = await r.json(); } catch (e) { /* порожньо */ }
  if (!r.ok) throw new Error((data && (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail))) || `HTTP ${r.status}`);
  return data;
}
const guard = (fn) => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message, true); return undefined; } };
const fmtBytes = (n) => (n >= 1 << 30 ? `${(n / (1 << 30)).toFixed(1)} ГБ` : n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} МБ` : `${Math.max(1, Math.round(n / 1024))} КБ`);
const fmtDur = (s) => formatTime(s, false);
const el = (tag, props = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) { if (k === 'class') e.className = v; else if (k === 'text') e.textContent = v; else if (k.startsWith('on')) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v); }
  e.append(...kids.filter((x) => x != null));
  return e;
};
const btn = (text, title, onclick, cls = '') => el('button', { type: 'button', title, class: cls, onclick, text });
const cur = () => S.channels[S.cur];
const nameOf = (fid) => (S.lib.get(fid) || {}).name || '(файл видалено)';
const durOf = (fid) => (S.lib.get(fid) || {}).duration || 0;

function log(entry) {
  const box = $('log');
  const row = el('div', { class: entry.level === 'error' ? 'err' : entry.level === 'warn' ? 'warn' : '' },
    el('span', { class: 't', text: new Date(entry.t * 1000).toLocaleTimeString() }), entry.text);
  box.append(row);
  while (box.childElementCount > 200) box.firstChild.remove();
  box.scrollTop = box.scrollHeight;
}

// ---------------------------------------------------------------- події сервера
function connect() {
  const es = new EventSource('api/events');
  es.onopen = () => { S.online = true; $('svc-badge').textContent = 'сервіс на зв\'язку'; $('svc-badge').className = 'badge on'; };
  es.onerror = () => {
    S.online = false; $('svc-badge').className = 'badge err';
    $('svc-badge').textContent = es.readyState === EventSource.CLOSED ? 'немає доступу — оновіть сторінку' : 'немає зв\'язку, перепідключаюся…';
  };
  const on = (name, fn) => es.addEventListener(name, (e) => { try { fn(JSON.parse(e.data)); } catch (err) { console.error(name, err); } });
  on('info', (d) => { S.info = d; renderInfo(); });
  on('state', (d) => { S.channels = d.channels; S.recvAt = performance.now(); renderChannels(); });
  on('library', (d) => { S.library = d; S.lib = new Map(d.map((m) => [m.id, m])); renderLibrary(); renderChannels(true); renderSchedules(); });
  on('schedules', (d) => { S.schedules = d; renderSchedules(); });
  on('logs', (d) => { $('log').replaceChildren(); d.forEach(log); });
  on('log', log);
}

// ---------------------------------------------------------------- шапка
function renderInfo() {
  const n = S.library.length;
  $('disk').textContent = n ? `${n} файл(ів) · ${fmtBytes(S.info.library_bytes || 0)}` : '';
  $('sch-tz').textContent = `Час завдань — ${S.info.tz || 'за сервером'}. Сервіс має працювати в цей час: пропущені запуски (простій довше 2 хвилин) не виконуються заднім числом.`;
  document.querySelectorAll('.tzname').forEach((e) => { e.textContent = S.info.tz || ''; });
  $('add-rec').hidden = !S.info.recordings;
  const rp = S.info.recordings_path || '/recordings/';
  $('lnk-rec').href = rp;
  $('lnk-admin').href = rp.replace(/\/?$/, '/') + 'admin';
}

// ---------------------------------------------------------------- канали
let shownRoom = null;   // кімната, під яку вже перемальовано бібліотеку
function renderChannels(libOnly = false) {
  const rooms = Object.keys(S.channels);
  if (!libOnly) {
    const sel = $('ch-select');
    const free = (S.rooms || []).filter((r) => !S.channels[r]);
    const sig = rooms.join('|') + '>>' + free.join('|');
    if (sel.dataset.sig !== sig) {
      const kids = [];
      if (!rooms.length) kids.push(el('option', { value: '', text: '— виберіть кімнату —' }));
      if (rooms.length) {
        const g = el('optgroup', { label: 'Канали плеєра' });
        rooms.forEach((r) => g.appendChild(el('option', { value: r, text: r })));
        kids.push(g);
      }
      if (free.length) {
        const g = el('optgroup', { label: 'Кімнати Galène (додати)' });
        free.forEach((r) => g.appendChild(el('option', { value: '+' + r, text: r })));
        kids.push(g);
      }
      sel.replaceChildren(...kids);
      sel.dataset.sig = sig;
    }
    if (!S.channels[S.cur] && S.cur !== S.pendingRoom) S.cur = rooms[0] || '';
    if (S.channels[S.pendingRoom]) S.pendingRoom = '';
    sel.value = S.cur;
  }
  if (!libOnly && shownRoom !== S.cur) { shownRoom = S.cur; renderLibrary(); }
  const ch = cur();
  $('ch-empty').hidden = rooms.length > 0;
  // список видно й тоді, коли каналів ще немає: з нього створюється перший канал
  $('ch-select').hidden = rooms.length === 0 && !(S.rooms || []).some((r) => !S.channels[r]);
  $('ch-info').hidden = !ch; $('ch-settings').hidden = !ch;
  $('now-card').hidden = !ch; $('pl-card').hidden = !ch;
  if (!ch) { renderPlaylist(null); return; }
  renderChannelInfo(ch);
  renderNow(ch);
  renderPlaylist(ch);
}

const CONN = { disconnected: ['не в кімнаті', ''], connecting: ['підключаюся…', 'warn'], joined: ['у кімнаті (без звуку)', 'on'], publishing: ['у кімнаті, звук іде', 'on'], error: ['помилка входу', 'err'] };
function renderChannelInfo(ch) {
  const [text, cls] = CONN[ch.conn] || ['', ''];
  $('ch-badge').textContent = text; $('ch-badge').className = 'badge ' + cls;
  $('ch-users').textContent = ch.conn === 'publishing' || ch.conn === 'joined' ? `слухачів: ${ch.users}` : '';
  $('ch-quality').textContent = ch.rtt_ms != null ? `RTT ${ch.rtt_ms} мс · втрати ${ch.loss_pct ?? 0} %` : '';
  const err = $('ch-error'); err.hidden = !ch.error; err.textContent = ch.error || '';
  const form = $('ch-form');
  if (document.activeElement !== $('ch-user') && form.dataset.room !== ch.room) { $('ch-user').value = ch.username || ''; form.dataset.room = ch.room; $('ch-pass').value = ''; }
  $('ch-pass-hint').textContent = ch.has_password ? '(задано)' : '(не задано)';
  $('ch-auth-note').textContent = ch.has_password ? 'Сервер входить у кімнату з цим іменем і паролем.'
    : S.info.galene_admin ? 'Пароль не потрібен: сервер входить за токеном, який сам створює через адмін-доступ Galène.'
      : 'Вкажіть пароль користувача кімнати з правом «Учасник» (або задайте GALENE_ADMIN_PASSWORD у /etc/galene-player.env, тоді пароль не потрібен).';
  if (ch.error && !$('ch-settings').open && /парол|адмін/i.test(ch.error)) $('ch-settings').open = true;
}

// ---------------------------------------------------------------- «в ефірі»
const sono = new SonogramView($('sono'), {
  onSeek: guard((t) => cmd('seek', { position: t })),
  onRange: guard((a, b) => setItemRange(a, b)),
});
const images = new Map();           // id файла → ImageBitmap
let sonoKey = '';

async function specImage(fid) {
  if (images.has(fid)) return images.get(fid);
  const r = await fetch(`api/library/${fid}/spec.png`, { credentials: 'same-origin' });
  if (!r.ok) return null;
  const bmp = await createImageBitmap(await r.blob());
  images.set(fid, bmp);
  return bmp;
}

function curItem(ch = cur()) { return ch && ch.playlist[ch.index] ? ch.playlist[ch.index] : null; }

async function updateSono(ch) {
  const it = curItem(ch); const m = it && S.lib.get(it.file);
  const key = it && m ? `${ch.room}|${it.uid}|${it.start}|${it.end}|${m.spec}|${m.duration}` : '';
  if (key === sonoKey) return;
  sonoKey = key;
  if (!it || !m) { sono.setItem({ duration: 0, image: null, status: it ? 'файл видалено з бібліотеки' : 'плейлист порожній' }); return; }
  const status = m.spec === 'ready' ? '' : m.spec === 'failed' ? 'сонограму побудувати не вдалося' : 'сонограма будується на сервері…';
  sono.setItem({ duration: m.duration, image: images.get(m.id) || null, start: it.start || 0, end: it.end ?? m.duration, status });
  if (m.spec === 'ready' && !images.has(m.id)) {
    const bmp = await specImage(m.id).catch(() => null);
    if (bmp && sonoKey === key) sono.setImage(bmp, '');
  }
}

function posNow(ch) {
  let p = ch.position + (ch.status === 'playing' ? (performance.now() - S.recvAt) / 1000 : 0);
  const it = curItem(ch); const d = it ? durOf(it.file) : 0;
  if (it && it.end) p = Math.min(p, it.end);
  return Math.max(0, d ? Math.min(p, d) : p);
}

function renderNow(ch) {
  const it = curItem(ch); const m = it && S.lib.get(it.file);
  $('now-title').textContent = it ? `${nameOf(it.file)}  ·  ${ch.index + 1} з ${ch.playlist.length}` : 'плейлист порожній';
  const b = $('now-badge');
  b.textContent = ch.status === 'playing' ? 'грає' : ch.status === 'paused' ? 'пауза' : ch.finished ? 'плейлист завершився' : 'зупинено';
  b.className = 'badge ' + (ch.status === 'playing' ? 'on' : ch.status === 'paused' ? 'warn' : '');
  $('b-play').textContent = ch.status === 'playing' ? '⏸' : '▶';
  for (const id of ['b-play', 'b-stop', 'b-prev', 'b-next']) $(id).disabled = !it || !m;
  if (document.activeElement !== $('loop-item')) $('loop-item').checked = ch.loop_item;
  if (document.activeElement !== $('loop-list')) $('loop-list').checked = ch.loop_playlist;
  if (!volDrag) { $('vol').value = Math.round(ch.volume * 100); $('vol-text').textContent = `${Math.round(ch.volume * 100)} %`; }
  if (it && !['r-start', 'r-end'].includes(document.activeElement.id)) {
    const k = `${it.uid}|${it.start}|${it.end}`;
    if ($('r-start').dataset.k !== k) { $('r-start').value = it.start ? formatTime(it.start) : ''; $('r-end').value = it.end ? formatTime(it.end) : ''; $('r-start').dataset.k = k; $('r-start').classList.remove('bad'); $('r-end').classList.remove('bad'); }
  }
  updateSono(ch);
}

setInterval(() => {
  const ch = cur(); if (!ch) return;
  const it = curItem(ch); const m = it && S.lib.get(it.file);
  const p = posNow(ch);
  $('time').textContent = m ? `${formatTime(p)} / ${formatTime(m.duration)}` : '—';
  if (m && !sono._drag) sono.setPlayhead(p);
}, 100);

const cmd = (c, extra = {}) => api('POST', `api/cmd/${encodeURIComponent(S.cur).replace(/%2F/g, '/')}`, { cmd: c, ...extra });
$('b-play').addEventListener('click', guard(() => { const ch = cur(); return cmd(ch.status === 'playing' ? 'pause' : 'play'); }));
$('b-stop').addEventListener('click', guard(() => cmd('stop')));
$('b-next').addEventListener('click', guard(() => cmd('next')));
$('b-prev').addEventListener('click', guard(() => cmd('prev')));
const loops = guard(() => cmd('loop', { loop_item: $('loop-item').checked, loop_playlist: $('loop-list').checked }));
$('loop-item').addEventListener('change', loops); $('loop-list').addEventListener('change', loops);
let volDrag = false; let volTm = 0;
$('vol').addEventListener('input', () => {
  volDrag = true; $('vol-text').textContent = `${$('vol').value} %`;
  clearTimeout(volTm); volTm = setTimeout(guard(async () => { await cmd('volume', { value: $('vol').value / 100 }); volDrag = false; }), 150);
});
$('z-in').addEventListener('click', () => sono.zoom(0.5));
$('z-out').addEventListener('click', () => sono.zoom(2));
$('z-fit').addEventListener('click', () => sono.fit());
$('z-sel').addEventListener('click', () => sono.zoomToRange());

async function setItemRange(start, end) {
  const ch = cur(); const it = curItem(ch); if (!it) return;
  const d = durOf(it.file);
  const s = start > 0.05 ? start : 0; const e = end != null && end < d - 0.05 ? end : null;
  await putPlaylist(ch.playlist.map((x) => (x.uid === it.uid ? { ...x, start: s, end: e } : x)));
}
$('r-apply').addEventListener('click', guard(async () => {
  const a = parseTime($('r-start').value); const b = parseTime($('r-end').value);
  $('r-start').classList.toggle('bad', Number.isNaN(a)); $('r-end').classList.toggle('bad', Number.isNaN(b));
  if (Number.isNaN(a) || Number.isNaN(b)) return toast('Час у вигляді 90, 1:30 або 1:02:03.5', true);
  if (b != null && b <= (a || 0)) return toast('Кінець фрагмента має бути більшим за початок', true);
  await setItemRange(a || 0, b);
}));
$('r-reset').addEventListener('click', guard(() => setItemRange(0, null)));

// ---------------------------------------------------------------- плейлист
const putPlaylist = (items, index) => api('PUT', `api/playlist/${S.cur}`, { items, index });
function renderPlaylist(ch) {
  const ul = $('playlist');
  if (!ch) { ul.replaceChildren(); return; }
  const sig = JSON.stringify([ch.playlist, ch.index, ch.status, [...S.lib.keys()].length, ch.room]);
  $('pl-count').textContent = ch.playlist.length ? `(${ch.playlist.length}, ${fmtDur(ch.playlist.reduce((s, i) => s + (i.end || durOf(i.file)) - (i.start || 0), 0))})` : '';
  $('pl-empty').hidden = ch.playlist.length > 0;
  if (ul.dataset.sig === sig) return;
  ul.dataset.sig = sig;
  ul.replaceChildren(...ch.playlist.map((it, n) => {
    const m = S.lib.get(it.file);
    const range = it.start || it.end ? ` ${formatTime(it.start || 0, false)}–${it.end ? formatTime(it.end, false) : 'кінець'}` : '';
    const li = el('li', { class: n === ch.index ? `cur${ch.status === 'paused' ? ' paused' : ''}` : '', onclick: guard(() => cmd('play', { index: n })) },
      el('span', { class: 'num', 'data-n': String(n + 1) }),
      el('span', { class: 'name' }, nameOf(it.file), el('small', { text: range })),
      el('span', { class: 'dur', text: m ? fmtDur((it.end || m.duration) - (it.start || 0)) : '' }),
      el('span', { class: 'btns' },
        btn('▲', 'Вище', (e) => { e.stopPropagation(); move(n, -1); }),
        btn('▼', 'Нижче', (e) => { e.stopPropagation(); move(n, 1); }),
        btn('✕', 'Прибрати з плейлиста', (e) => { e.stopPropagation(); removeAt(n); })));
    return li;
  }));
}
const move = guard(async (n, d) => {
  const ch = cur(); const a = [...ch.playlist]; const k = n + d; if (k < 0 || k >= a.length) return;
  [a[n], a[k]] = [a[k], a[n]]; await putPlaylist(a);
});
const removeAt = guard(async (n) => { const ch = cur(); await putPlaylist(ch.playlist.filter((_, i) => i !== n)); });
$('pl-clear').addEventListener('click', guard(async () => { if (confirm('Очистити плейлист? Поточне відтворення зупиниться.')) { await cmd('stop'); await putPlaylist([]); } }));

const addToPlaylist = guard(async (fid, { play = false } = {}) => {
  if (!cur()) return toast('Спочатку додайте кімнату', true);
  await api('POST', `api/playlist/${S.cur}/append`, { items: [{ file: fid, start: 0, end: null }], play });
  if (!play) toast(`«${nameOf(fid)}» додано в плейлист`);
});

// ---------------------------------------------------------------- кімнати
async function loadRooms() {
  try {
    const d = await api('GET', 'api/rooms');
    S.rooms = d.rooms || []; S.roomsError = d.error || ''; S.roomsAdmin = !!d.admin;
  } catch (e) { S.rooms = []; S.roomsError = e.message; S.roomsAdmin = false; }
  const note = $('rooms-note');
  if (S.roomsError) note.textContent = `Список кімнат Galène недоступний: ${S.roomsError}`;
  else if (!S.roomsAdmin) note.textContent = 'Список кімнат недоступний: немає адмін-доступу Galène (GALENE_ADMIN_PASSWORD у /etc/galene-player.env). Кімнату можна додати вручну кнопкою «＋ Кімната».';
  else note.textContent = '';
  note.hidden = !note.textContent;
  renderChannels();
}
// у списку — і канали, і решта кімнат Galène: вибір кімнати без каналу одразу створює канал
$('ch-select').addEventListener('change', guard(async () => {
  const v = $('ch-select').value;
  if (v.startsWith('+')) {
    const room = v.slice(1);
    $('ch-select').value = S.cur;
    S.pendingRoom = room;
    try { await api('POST', 'api/channels', { room }); } catch (err) { S.pendingRoom = ''; throw err; }
    S.cur = room; localStorage.setItem('gp.room', room); sonoKey = ''; renderChannels(); loadQuality();
    return;
  }
  S.cur = v; localStorage.setItem('gp.room', S.cur); sonoKey = ''; renderChannels();
}));
$('ch-refresh').addEventListener('click', guard(loadRooms));
$('ch-add').addEventListener('click', guard(async () => {
  $('room-msg').textContent = ''; $('room-name').value = '';
  $('room-list').replaceChildren();
  $('dlg-room').showModal();
  await loadRooms();
  $('room-list').replaceChildren(...S.rooms.map((r) => el('option', { value: r })));
  $('room-note').textContent = S.rooms.length ? `Кімнати на сервері Galène: ${S.rooms.join(', ')}` : 'Список кімнат недоступний (немає адмін-доступу Galène): введіть назву кімнати.';
}));
$('room-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    const room = $('room-name').value.trim();
    await api('POST', 'api/channels', { room });
    S.cur = room; localStorage.setItem('gp.room', room); $('dlg-room').close();
  } catch (err) { $('room-msg').textContent = err.message; }
});
$('ch-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const body = { room: S.cur, username: $('ch-user').value.trim() || 'Плеєр' };
  if ($('ch-pass').value) body.password = $('ch-pass').value;
  try { await api('POST', 'api/channels', body); $('ch-pass').value = ''; $('ch-save-msg').textContent = 'збережено'; $('ch-save-msg').className = 'msg ok'; setTimeout(() => { $('ch-save-msg').textContent = ''; }, 2000); } catch (err) { $('ch-save-msg').textContent = err.message; $('ch-save-msg').className = 'msg err'; }
});
$('ch-leave').addEventListener('click', guard(() => cmd('leave')));
$('ch-del').addEventListener('click', guard(async () => {
  if (!confirm(`Видалити канал «${S.cur}»? Плейлист буде втрачено, відтворення зупиниться.`)) return;
  await api('DELETE', `api/channels/${S.cur}`);
}));

// ---------------------------------------------------------------- бібліотека
let previewAudio = null; let previewId = '';
function preview(fid) {
  if (previewAudio) { previewAudio.pause(); previewAudio = null; }
  if (previewId === fid) { previewId = ''; renderLibrary(); return; }
  previewId = fid;
  previewAudio = new Audio(`api/library/${fid}/audio`);
  previewAudio.addEventListener('ended', () => { previewId = ''; renderLibrary(); });
  previewAudio.addEventListener('error', () => { previewId = ''; renderLibrary(); toast('Браузер не зміг відтворити цей файл для прослуховування (на сервері він грає нормально)', true); });
  previewAudio.play().catch(() => {});
  renderLibrary();
}
function libOf(room) {
  // кімнаті належать її файли та спільні (завантажені без вибраної кімнати)
  if (!room) return S.library;
  return S.library.filter((m) => !m.room || m.room === room);
}
function renderLibrary() {
  const ul = $('library');
  const list = libOf(S.cur);
  const hidden = S.library.length - list.length;
  $('lib-count').textContent = list.length ? `(${list.length})` : '';
  $('lib-room').textContent = S.cur ? `кімната ${S.cur}` : 'усі кімнати';
  $('lib-other').textContent = hidden ? `· в інших кімнатах: ${hidden}` : '';
  $('lib-empty').hidden = list.length > 0 || $('uploads').childElementCount > 0;
  ul.replaceChildren(...list.map((m) => {
    const specTxt = { ready: 'сонограма готова', building: 'сонограма будується…', pending: 'сонограма в черзі', failed: 'сонограму побудувати не вдалося' }[m.spec] || '';
    return el('li', {},
      el('span', { class: 'name', title: m.name }, el('span', { class: `spec-dot ${m.spec}`, title: specTxt }), m.name,
        m.room ? '' : el('span', { class: 'shared', title: 'Видно в усіх кімнатах', text: 'спільний' })),
      el('span', { class: 'meta', text: `${fmtDur(m.duration)} · ${fmtBytes(m.size)}` }),
      el('span', { class: 'btns' },
        btn('▶', 'Грати зараз у вибраній кімнаті', () => addToPlaylist(m.id, { play: true })),
        btn('＋', 'Додати в плейлист', () => addToPlaylist(m.id)),
        btn(previewId === m.id ? '■' : '🎧', 'Прослухати в себе (не в кімнату)', () => preview(m.id)),
        btn('⏰', 'Запланувати', () => openSchedule(null, m.id)),
        btn('✎', 'Перейменувати', guard(async () => { const n = prompt('Нова назва', m.name); if (n && n.trim()) await api('PATCH', `api/library/${m.id}`, { name: n.trim() }); })),
        btn('⇄', m.room ? 'Зробити спільним для всіх кімнат' : `Закріпити за кімнатою ${S.cur || '—'}`, guard(async () => {
          if (!m.room && !S.cur) { toast('Спочатку виберіть кімнату', true); return; }
          const room = m.room ? '' : S.cur;
          await api('POST', `api/library/${m.id}/room`, { room });
          toast(room ? `«${m.name}» — тільки для кімнати ${room}` : `«${m.name}» тепер спільний`);
        })),
        btn('🗑', 'Видалити з сервера', guard(async () => { if (confirm(`Видалити «${m.name}» з сервера?`)) { await api('DELETE', `api/library/${m.id}`); images.delete(m.id); } }))));
  }));
}

const uploadQueue = [];
let uploading = false;
function enqueueUploads(files) {
  for (const f of files) {
    const bar = el('progress', { max: '100', value: '0' });
    const state = el('small', { text: 'у черзі' });
    const li = el('li', {}, el('span', { class: 'name' }, f.name, state), bar, btn('✕', 'Скасувати', () => { li.cancel && li.cancel(); li.remove(); renderLibrary(); }));
    $('uploads').append(li); uploadQueue.push({ f, li, bar, state });
  }
  renderLibrary(); pumpUploads();
}
function pumpUploads() {
  if (uploading) return;
  const job = uploadQueue.shift();
  if (!job) return;
  if (!job.li.isConnected) { pumpUploads(); return; }
  uploading = true;
  const { f, li, bar, state } = job;
  const xhr = new XMLHttpRequest();
  li.cancel = () => xhr.abort();
  xhr.open('POST', `api/library?name=${encodeURIComponent(f.name)}&room=${encodeURIComponent(S.cur || '')}`);
  xhr.setRequestHeader('X-Requested-With', 'player-ui');
  xhr.upload.onprogress = (e) => { if (e.lengthComputable) { bar.value = (e.loaded / e.total) * 100; state.textContent = `${Math.round((e.loaded / e.total) * 100)} %`; } };
  xhr.upload.onload = () => { state.textContent = 'сервер перевіряє файл…'; };
  xhr.onload = () => {
    uploading = false;
    if (xhr.status === 200) { li.remove(); toast(`«${f.name}» завантажено`); }
    else {
      let msg = `HTTP ${xhr.status}`; try { msg = JSON.parse(xhr.responseText).detail || msg; } catch (e) { /* немає */ }
      if (xhr.status === 413) msg = 'файл завеликий (ліміт nginx client_max_body_size або MAX_UPLOAD_MB)';
      state.textContent = `помилка: ${msg}`; state.style.color = 'var(--err)'; bar.remove();
    }
    renderLibrary(); pumpUploads();
  };
  xhr.onerror = () => { uploading = false; state.textContent = 'помилка мережі'; state.style.color = 'var(--err)'; bar.remove(); pumpUploads(); };
  xhr.onabort = () => { uploading = false; pumpUploads(); };
  xhr.send(f);
}
$('file-input').addEventListener('change', (e) => { enqueueUploads([...e.target.files]); e.target.value = ''; });
for (const ev of ['dragover', 'drop']) window.addEventListener(ev, (e) => e.preventDefault());
$('drop').addEventListener('dragover', () => $('drop').classList.add('over'));
$('drop').addEventListener('dragleave', () => $('drop').classList.remove('over'));
$('drop').addEventListener('drop', (e) => { $('drop').classList.remove('over'); enqueueUploads([...e.dataTransfer.files]); });

$('add-url').addEventListener('click', () => { $('url-msg').textContent = ''; $('url-val').value = ''; $('dlg-url').showModal(); });
$('url-form').addEventListener('submit', async (e) => {
  e.preventDefault(); $('url-msg').textContent = 'завантажую…'; $('url-msg').className = 'msg';
  try { await api('POST', 'api/library/import', { url: $('url-val').value.trim(), room: S.cur || '' }); $('dlg-url').close(); toast('Файл додано до бібліотеки'); } catch (err) { $('url-msg').textContent = err.message; $('url-msg').className = 'msg err'; }
});
$('add-rec').addEventListener('click', guard(async () => {
  $('rec-list').replaceChildren(el('span', { class: 'muted', text: 'завантажую…' })); $('dlg-rec').showModal();
  const d = await api('GET', 'api/recordings');
  if (!d.sessions.length) { $('rec-list').replaceChildren(el('span', { class: 'muted', text: 'Готових записів поки немає.' })); return; }
  const imp = guard(async (t, s, b) => {
    b.disabled = true; b.textContent = '…';
    try { await api('POST', 'api/library/import', { recording: t.url, name: `${s.title} · ${t.mixed ? 'Загальний запис' : t.name}.ogg`, room: S.cur || '' }); b.textContent = '✓'; } catch (e) { b.disabled = false; b.textContent = '＋'; throw e; }
  });
  $('rec-list').replaceChildren(...d.sessions.map((s) => {
    const ul = el('ul', {});
    const rows = s.tracks.map((t) => { const b = el('button', { type: 'button', text: '＋' }); b.addEventListener('click', () => imp(t, s, b)); ul.append(el('li', {}, el('span', {}, t.mixed ? 'Загальний запис' : t.name, el('small', { text: fmtDur(t.duration) })), b)); return b; });
    const all = el('button', { type: 'button', text: 'Додати все' }); all.addEventListener('click', () => rows.forEach((b) => b.click()));
    return el('div', { class: 'srv-sess' }, el('header', {}, el('span', { text: `${s.title} · ${s.group}` }), all), ul);
  }));
}));

// ---------------------------------------------------------------- розклад
function recText(s) {
  if (s.recurrence === 'once') return `${s.date.split('-').reverse().join('.')} о ${s.time}`;
  if (s.recurrence === 'daily') return `щодня о ${s.time}`;
  return `${s.weekdays.map((d) => WEEKDAYS[d]).join(', ')} о ${s.time}`;
}
function nextText(s) {
  if (!s.enabled) return 'вимкнено';
  if (!s.next_run) return s.recurrence === 'once' ? 'виконано' : '—';
  const m = s.next_run.match(/^(\d{4})-(\d\d)-(\d\d)T(\d\d:\d\d)/);
  return m ? `${m[3]}.${m[2]} ${m[4]}` : s.next_run;
}
function renderSchedules() {
  $('sch-count').textContent = S.schedules.length ? `(${S.schedules.length})` : '';
  $('sch-table').hidden = !S.schedules.length; $('sch-empty').hidden = S.schedules.length > 0;
  $('sch-body').replaceChildren(...S.schedules.map((s) => {
    const en = el('input', { type: 'checkbox', title: 'Увімкнути / вимкнути' }); en.checked = s.enabled;
    en.addEventListener('change', guard(async () => { await api('PUT', `api/schedules/${s.id}`, { ...s, enabled: en.checked }); }));
    const res = s.last_result ? `${s.last_run ? new Date(s.last_run).toLocaleString([], { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) + ': ' : ''}${s.last_result}` : '—';
    return el('tr', {},
      el('td', {}, en), el('td', { text: s.name }), el('td', { text: s.room }),
      el('td', { text: s.items.map((i) => nameOf(i.file)).join(' → ') }),
      el('td', { text: recText(s) }), el('td', { text: nextText(s) }),
      el('td', { class: 'res' + (/^(пропущено|помилка)/.test(s.last_result) ? ' bad' : ''), text: res }),
      el('td', { class: 'act' },
        btn('▶', 'Запустити зараз', guard(async () => { const r = await api('POST', `api/schedules/${s.id}/run`); toast(`Завдання: ${r.result}`); })),
        btn('✎', 'Змінити', () => openSchedule(s)),
        btn('🗑', 'Видалити', guard(async () => { if (confirm(`Видалити завдання «${s.name}»?`)) await api('DELETE', `api/schedules/${s.id}`); }))));
  }));
}

let schEdit = null; let schItems = [];
function fillWeekdays(sel = []) {
  $('s-days-l').replaceChildren(...WEEKDAYS.map((d, i) => { const cb = el('input', { type: 'checkbox', value: String(i) }); cb.checked = sel.includes(i); return el('label', {}, cb, d); }));
}
function renderSchItems() {
  $('s-items').replaceChildren(...schItems.map((it, n) => {
    const a = el('input', { type: 'text', placeholder: 'з 0:00', value: it.start ? formatTime(it.start) : '', 'aria-label': 'Початок' });
    const b = el('input', { type: 'text', placeholder: 'до кінця', value: it.end ? formatTime(it.end) : '', 'aria-label': 'Кінець' });
    a.addEventListener('change', () => { const v = parseTime(a.value); it.start = Number.isNaN(v) ? 0 : v || 0; });
    b.addEventListener('change', () => { const v = parseTime(b.value); it.end = Number.isNaN(v) ? null : v; });
    return el('li', {}, el('span', { class: 'nm', title: nameOf(it.file), text: `${n + 1}. ${nameOf(it.file)}` }), a, b,
      el('span', {}, btn('▲', 'Вище', () => { if (n) { [schItems[n - 1], schItems[n]] = [schItems[n], schItems[n - 1]]; renderSchItems(); } }),
        btn('✕', 'Прибрати', () => { schItems.splice(n, 1); renderSchItems(); })));
  }));
}
function syncRecurrence() {
  const r = $('s-rec').value;
  $('s-date-l').hidden = r !== 'once'; $('s-days-l').hidden = r !== 'weekly';
}
function openSchedule(s, fid) {
  schEdit = s; $('s-msg').textContent = '';
  $('sch-title').textContent = s ? 'Змінити завдання' : 'Нове завдання';
  const rooms = [...new Set([...Object.keys(S.channels), ...S.rooms])];
  if (!rooms.length) return toast('Спочатку додайте кімнату', true);
  $('s-room').replaceChildren(...rooms.map((r) => el('option', { value: r, text: r })));
  $('s-pick').replaceChildren(...S.library.map((m) => el('option', { value: m.id, text: `${m.name} (${fmtDur(m.duration)})` })));
  const soon = new Date(Date.now() + 10 * 60000);
  const pad = (n) => String(n).padStart(2, '0');
  $('s-name').value = s ? s.name : (fid ? nameOf(fid) : '');
  $('s-room').value = s ? s.room : (S.cur || rooms[0]);
  $('s-busy').value = s ? s.when_busy : 'skip';
  $('s-rec').value = s ? s.recurrence : 'once';
  $('s-date').value = s && s.date ? s.date : `${soon.getFullYear()}-${pad(soon.getMonth() + 1)}-${pad(soon.getDate())}`;
  $('s-time').value = s ? s.time : `${pad(soon.getHours())}:${pad(Math.ceil(soon.getMinutes() / 5) * 5 % 60)}`;
  $('s-vol').value = s ? Math.round(s.volume * 100) : 100; $('s-vol-text').textContent = `${$('s-vol').value} %`;
  $('s-loop').checked = s ? s.loop_playlist : false; $('s-en').checked = s ? s.enabled : true;
  fillWeekdays(s ? s.weekdays : [0, 1, 2, 3, 4]);
  schItems = s ? s.items.map((i) => ({ ...i })) : (fid ? [{ file: fid, start: 0, end: null }] : []);
  renderSchItems(); syncRecurrence();
  $('dlg-sch').showModal();
}
$('sch-add').addEventListener('click', () => openSchedule(null));
$('s-rec').addEventListener('change', syncRecurrence);
$('s-vol').addEventListener('input', () => { $('s-vol-text').textContent = `${$('s-vol').value} %`; });
$('s-addfile').addEventListener('click', () => { if ($('s-pick').value) { schItems.push({ file: $('s-pick').value, start: 0, end: null }); renderSchItems(); } });
$('sch-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const body = {
    name: $('s-name').value.trim(), room: $('s-room').value, items: schItems, recurrence: $('s-rec').value,
    date: $('s-date').value, time: $('s-time').value, weekdays: [...$('s-days-l').querySelectorAll('input:checked')].map((c) => +c.value),
    when_busy: $('s-busy').value, loop_playlist: $('s-loop').checked, volume: $('s-vol').value / 100, enabled: $('s-en').checked,
  };
  try {
    if (schEdit) await api('PUT', `api/schedules/${schEdit.id}`, body); else await api('POST', 'api/schedules', body);
    $('dlg-sch').close(); toast('Завдання збережено');
  } catch (err) { $('s-msg').textContent = err.message; }
});

// ---------------------------------------------------------------- журнал
$('log-clear').addEventListener('click', () => $('log').replaceChildren());
$('log-copy').addEventListener('click', () => {
  const txt = [...$('log').children].map((r) => r.textContent).join('\n');
  navigator.clipboard && navigator.clipboard.writeText(txt).then(() => toast('Журнал скопійовано'));
});

// ---------------------------------------------------------------- якість зв'язку
function qCell(d, withRtt) {
  if (!d) return el('td', { class: 'good', text: '—' });
  const slow = withRtt && d.rtt_ms != null && d.rtt_ms >= 400;
  const cls = d.loss_pct >= 5 || slow ? 'poor' : d.loss_pct >= 1 || (withRtt && d.rtt_ms >= 200) ? 'fair' : 'good';
  const parts = [];
  if (withRtt && d.rtt_ms != null) parts.push(`RTT ${d.rtt_ms} мс`);
  parts.push(`втрати ${d.loss_pct} %`);
  parts.push(`${d.kbps} кбіт/с`);
  return el('td', { class: cls }, el('span', { class: 'dot ' + cls }), parts.join(' · '));
}
async function loadQuality() {
  const ch = cur();
  const card = $('q-card');
  if (!ch) { card.hidden = true; return; }
  let d;
  try { d = await api('GET', `api/quality/${encodeURIComponent(ch.room)}`); } catch (e) { return; }
  const list = d.participants || [];
  card.hidden = !list.length && !d.error;
  $('q-note').textContent = d.error || '';
  $('q-count').textContent = list.length ? `(${list.length})` : '';
  if (!list.length) {
    $('q-body').replaceChildren(el('tr', {}, el('td', { colspan: 3, class: 'ok', text: 'У кімнаті поки нікого' })));
    return;
  }
  $('q-body').replaceChildren(...list.map((p) => el('tr', {},
    el('td', { class: 'nm' }, p.name || p.id.slice(0, 8), p.self ? el('span', { class: 'me', text: ' — це плеєр' }) : ''),
    qCell(p.down, true), qCell(p.up, false))));
}
setInterval(() => { if (!document.hidden && $('q-auto').checked) loadQuality(); }, 5000);

for (const d of document.querySelectorAll('dialog')) d.addEventListener('click', (e) => { if (e.target.closest('[data-close]')) d.close(); });
renderInfo();
connect();
loadRooms();
setInterval(loadRooms, 60000);
setTimeout(loadQuality, 1500);
window.__gp = { S, cmd, api, sono, loadQuality, loadRooms };      // для тестів і налагодження
