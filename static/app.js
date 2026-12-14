// Объём: вход, список, новый объект, страница объекта.
const V = new URL(import.meta.url).searchParams.get('v') || '';
const $ = (s, r = document) => r.querySelector(s);
const app = $('#app');
let me = null, photoMode = false, printers = {}, cleanup = null;

// «ещё ~4 мин» по оценке сервера в секундах
const etaText = sec => !sec ? 'дольше обычного' : sec <= 90 ? 'ещё около минуты' : `ещё ~${Math.round(sec / 60)} мин`;
const STEPS = ['В очереди', 'Придумываю форму', 'Собираю модель', 'Смотрю со всех сторон и поправляю', 'Готово'];
const PHOTO_STEPS = ['Строю модель по фото', 'Снимаю со всех сторон'];
const JOINT_NAME = { swivel: 'Поворот', bend: 'Сгиб' }, JOINT_ICON = { swivel: '⟳', bend: '↶' };

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (r.status === 401 && path !== '/api/login') { me = null; go('/'); throw new Error('нужно войти'); }
  if (!r.ok) throw new Error(j.error || 'Что-то пошло не так');
  return j;
}

function toast(text) {
  const t = $('#toast'); t.textContent = text; t.hidden = false;
  t.style.animation = 'none'; t.offsetHeight; t.style.animation = '';
  clearTimeout(toast.h); toast.h = setTimeout(() => t.hidden = true, 2600);
}

const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const when = ts => new Date(ts * 1000).toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
const tpl = id => document.importNode($(id).content, true).firstElementChild;

function go(path, replace) {
  if (location.pathname !== path) history[replace ? 'replaceState' : 'pushState']({}, '', path);
  route();
}
document.addEventListener('click', e => {
  const a = e.target.closest('a[data-link]');
  if (a && !e.metaKey && !e.ctrlKey) { e.preventDefault(); go(a.getAttribute('href')); }
});
addEventListener('popstate', route);

function mount(el) {
  cleanup && cleanup(); cleanup = null;
  const swap = () => { app.replaceChildren(el); el.classList.add('enter'); scrollTo(0, 0); };
  document.startViewTransition && !matchMedia('(prefers-reduced-motion: reduce)').matches ? document.startViewTransition(swap) : swap();
}

async function route() {
  if (!me) {
    try { const r = await api('/api/me'); me = r.user; photoMode = !!r.photo_mode; printers = r.printers || {}; } catch { me = null; }
  }
  $('#who-name').textContent = me ? me.name : '';
  $('#logout').hidden = !me;
  if (!me) return showLogin();
  const p = location.pathname;
  if (p === '/new') return showNew();
  const m = p.match(/^\/o\/([a-z0-9]{10})$/);
  if (m) return showObject(m[1]);
  return showList();
}

$('#logout').onclick = async () => { await api('/api/logout', {}); me = null; go('/'); };

// --- вход
function showLogin() {
  const el = tpl('#t-login'); mount(el);
  const f = $('#login-form', el), err = $('.form-error', f);
  f.onsubmit = async e => {
    e.preventDefault(); err.hidden = true;
    const btn = $('button', f); btn.disabled = true;
    try {
      await api('/api/login', { login: f.login.value, password: f.password.value });
      me = null; await route();
    } catch (x) { err.textContent = x.message; err.hidden = false; f.animate([{ transform: 'translateX(0)' }, { transform: 'translateX(-8px)' }, { transform: 'translateX(8px)' }, { transform: 'translateX(0)' }], { duration: 260 }); }
    btn.disabled = false;
  };
}

// --- список
async function showList() {
  const el = tpl('#t-list'); mount(el);
  let timer;
  const draw = async () => {
    const { objects } = await api('/api/objects');
    $('.empty', el).hidden = objects.length > 0;
    const grid = $('.grid', el);
    const first = !grid.children.length;
    grid.innerHTML = objects.map((o, i) => {
      const ready = o.versions > 0;
      const status = o.status === 'error' ? '<span class="badge err">не получилось</span>'
        : (o.status === 'queued' || o.status === 'working') ? `<span class="badge">${esc(o.step || 'строится')}…</span>` : '';
      return `<a class="tile ${first ? 'enter' : ''}" style="--i:${i}" href="/o/${o.id}" data-link>
        <div class="thumb ${ready ? '' : 'wait'}" style="${ready ? `background-image:url(/files/${o.id}/v${o.versions}/view-0.jpg)` : ''}"></div>
        <div class="meta"><b>${esc(o.title)}</b><span class="muted small">${ready ? `версий: ${o.versions} · комментариев: ${o.comments}` : ''} ${status}</span>
        <span class="muted small">${esc(o.by_name)} · ${when(o.updated || o.created)}</span></div></a>`;
    }).join('');
    clearTimeout(timer);
    if (objects.some(o => o.status === 'queued' || o.status === 'working')) timer = setTimeout(draw, 5000);
  };
  cleanup = () => clearTimeout(timer);
  await draw();
}

// --- фото: несколько штук, каждое сжать на телефоне до 1600 px
const MAX_PHOTOS = 8;
function photoPicker(root) {
  const input = $('input[type=file]', root), list = $('.photo-previews', root), label = input.parentElement;
  const words = [label.firstChild.textContent, '📷 Ещё фото'];  // подпись кнопки: пока пусто / когда уже есть
  let data = [], max = MAX_PHOTOS;
  const draw = () => {
    list.innerHTML = data.map((src, i) => `<div class="photo-preview"><img alt="" src="${src}"><button type="button" class="x" data-i="${i}" aria-label="Убрать фото">×</button></div>`).join('');
    label.hidden = data.length >= max;
    label.firstChild.textContent = words[data.length ? 1 : 0];
  };
  list.onclick = e => { const x = e.target.closest('.x'); if (x) { data.splice(+x.dataset.i, 1); draw(); } };
  input.multiple = true;
  input.onchange = async () => {
    const files = [...input.files]; input.value = '';
    if (data.length + files.length > max) toast(max === 1 ? 'Здесь нужно одно фото' : `Не больше ${max} фото`);
    for (const f of files.slice(0, max - data.length)) {
      try {
        const bmp = await createImageBitmap(f, { imageOrientation: 'from-image' });
        const k = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
        const c = document.createElement('canvas'); c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
        c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
        data.push(c.toDataURL('image/jpeg', 0.88)); draw();
      } catch { toast('Это фото не открылось, попробуйте другое'); }
    }
  };
  return {
    get: () => data.slice(), clear: () => { data = []; draw(); },
    label: t => { words[0] = t; draw(); },
    limit: n => { max = n; input.multiple = n > 1; data = data.slice(0, n); draw(); },
  };
}

// --- новый объект
function showNew() {
  const el = tpl('#t-new'); mount(el);
  const f = $('#new-form', el), err = $('.form-error', f), photo = photoPicker(f);
  const textHint = f.text.placeholder;
  const setMode = () => {
    const m = f.mode.value;
    f.querySelectorAll('[data-mode]').forEach(x => x.hidden = x.dataset.mode !== m);
    $('.text-field', f).firstChild.textContent = m === 'photo' ? 'Что на фото (для себя, можно пропустить)' : 'Опишите объект словами';
    photo.label(m === 'photo' ? '📷 Фото объекта' : '📷 Приложить фото');
    photo.limit(m === 'code' ? MAX_PHOTOS : 1);  // нейросеть и мастерская — по одной картинке
    if (m === 'forge') { $('.text-field', f).firstChild.textContent = 'Что это (для себя, можно пропустить)'; photo.label('📷 Картинка объекта'); }
    f.text.placeholder = m === 'photo' ? 'Например: почка свиньи, препарат на подносе' : textHint;
  };
  f.querySelectorAll('input[name=mode]').forEach(r => r.onchange = setMode);
  const canForge = !!(me && (me.admin || me.print));
  $('.forge-mode', f).hidden = !canForge;
  $('.modes', f).hidden = !photoMode && !canForge;
  $('.modes', f).classList.toggle('three', canForge);
  $('input[value=photo]', f).parentElement.hidden = !photoMode;
  f.onsubmit = async e => {
    e.preventDefault(); err.hidden = true;
    const btn = $('button.primary', f); btn.disabled = true; btn.textContent = 'Отправляю…';
    try {
      const { id } = await api('/api/objects', { title: f.title.value, text: f.text.value, photos: photo.get(), photo: photo.get()[0], mode: f.mode.value });
      go(`/o/${id}`, true);
    } catch (x) { err.textContent = x.message; err.hidden = false; btn.disabled = false; btn.textContent = 'Создать 3D-модель'; }
  };
  setTimeout(() => f.text.focus(), 300);
}

// --- объект
async function showObject(id) {
  const el = tpl('#t-object'); mount(el);
  const { Viewer } = await import(`/static/viewer.js?v=${V}`);
  const viewer = new Viewer($('.viewer', el), $('.pins', el));
  const stage = $('.stage', el), pop = $('.comment-pop', el), hint = $('.pick-hint', el);
  const refinePhoto = photoPicker($('.refine', el));
  let o = null, shown = 0, timer, picking = false, draft = null, loadedKey = '', maxStep = 0;
  let pr = null, prTimer, printView = '';  // распил показанной версии; вид: '' | together | apart | plate
  let joints = [], jointsFor = 0;  // шарниры к распилу показанной версии
  let fp = null;  // панель «Мастерской» (объекты mode=forge)
  cleanup = () => { clearTimeout(timer); clearTimeout(prTimer); viewer.dispose(); };

  // выбор точки на модели: для комментария (по умолчанию) или для шарнира (jointKind)
  let jointKind = '';
  const setPicking = (on, kind = '') => {
    picking = on; jointKind = on ? kind : '';
    stage.classList.toggle('picking', on); hint.hidden = !on;
    $('.pick-text', hint).textContent = !kind ? 'Нажмите на место на модели'
      : kind === 'swivel' ? 'Ткните в шею: место, где часть будет крутиться' : 'Ткните с той стороны, куда сгибать';
    $('[data-act=point]', el).classList.toggle('on', on && !kind);
    el.querySelectorAll('[data-joint]').forEach(b => b.classList.toggle('on', on && b.dataset.joint === kind));
    viewer.onPick = on ? (kind ? jointPick : pick) : null;
    if (on) viewer.setAutoRotate(false), $('[data-act=spin]', el).classList.remove('on');
  };

  // Просмотр: модель на весь экран, без точек и комментариев.
  const setView = on => {
    if (stage.classList.contains('view') === on) return;
    if (on) { setPicking(false); closePop(); el.classList.remove('enter'); }  // анимация входа держит transform, и fixed не встаёт на весь экран
    stage.classList.toggle('view', on);
    const b = $('[data-act=view]', el); b.classList.toggle('on', on); b.textContent = on ? '✕ Закрыть' : '👁 Просмотр';
    requestAnimationFrame(() => viewer.refit());
  };

  function pick(hit) {
    setPicking(false);
    draft = hit;
    drawPins();
    const w = stage.clientWidth, h = stage.clientHeight;
    pop.style.left = Math.min(Math.max(hit.screen.x - 160, 12), w - 332) + 'px';
    pop.style.top = (hit.screen.y > h / 2 ? Math.max(hit.screen.y - 190, 12) : Math.min(hit.screen.y + 24, h - 180)) + 'px';
    $('.pop-part', pop).textContent = hit.part ? `Часть: ${hit.part}` : 'Точка на модели';
    pop.hidden = false; pop.style.animation = 'none'; pop.offsetHeight; pop.style.animation = '';
    $('textarea', pop).value = ''; $('textarea', pop).focus({ preventScroll: true });
  }
  const closePop = () => { pop.hidden = true; draft = null; drawPins(); };

  pop.onsubmit = async e => {
    e.preventDefault();
    const text = $('textarea', pop).value.trim(); if (!text || !draft) return;
    const c = await api(`/api/objects/${id}/comment`, { ...draft, text, version: shown });
    o.comments.push(c); closePop(); drawComments(); toast(`Комментарий №${c.num} сохранён`);
  };
  $('textarea', pop).addEventListener('keydown', e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) pop.requestSubmit(); });

  el.addEventListener('click', async e => {
    const b = e.target.closest('[data-act]'); if (!b) return;
    const act = b.dataset.act;
    if (act === 'view') setView(!stage.classList.contains('view'));
    if (act === 'point') { closePop(); setPicking(!picking && !jointKind); }
    if (act === 'cancel') closePop();
    if (act === 'spin') { const on = !b.classList.contains('on'); b.classList.toggle('on', on); viewer.setAutoRotate(on); }
    if (act === 'reset') viewer.reset();
    if (act === 'print') {
      if (printView) setPrintView('');
      else if (pr && pr.status === 'ready') setPrintView('apart');
      else { $('.print-h', el).scrollIntoView({ behavior: 'smooth', block: 'start' }); $('.print-form [name=size]', el).focus({ preventScroll: true }); }
    }
    if (act === 'print-off') setPrintView('');
    if (act === 'print-show') { setPrintView('apart'); if (stage.getBoundingClientRect().top < 0) stage.scrollIntoView({ behavior: 'smooth', block: 'start' }); }
    if (act === 'retry') { await api(`/api/objects/${id}/retry`, {}); refresh(); }
    if (act === 'delete' && confirm('Удалить объект со всеми версиями и комментариями?')) {
      await api(`/api/objects/${id}/delete`, {}); toast('Объект удалён'); go('/');
    }
  });

  const title = $('.title', el);
  title.onclick = async () => {
    const t = prompt('Новое название', o.title);
    if (t && t.trim()) { await api(`/api/objects/${id}/rename`, { title: t }); o.title = t.trim(); title.textContent = o.title; }
  };

  function drawPins() {
    if (!o) return;
    if (printView) return viewer.setPins([]);
    const list = o.comments.map(c => ({ id: c.id, num: c.num, point: c.point, done: !!c.done_in }));
    if (draft) list.push({ id: 'draft', draft: true, point: draft.point });
    joints.forEach((j, i) => list.push({ id: `j${i}`, num: `${JOINT_ICON[j.kind]}${i + 1}`, point: j.point, cls: 'joint' }));
    viewer.setPins(list);
  }
  viewer.onPin = cid => {
    const c = o.comments.find(x => x.id === cid); if (!c) return;
    selectComment(cid); viewer.focus(c.point, c.normal);
    if (stage.getBoundingClientRect().bottom < 80) stage.scrollIntoView({ behavior: 'smooth', block: 'start' });
    $(`.comments li[data-id="${cid}"]`, el)?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  };
  function selectComment(cid) {
    el.querySelectorAll('.comments li').forEach(li => li.classList.toggle('active', li.dataset.id === cid));
    viewer.activePin(cid);
  }

  function drawComments() {
    const list = $('.comments', el);
    $('.count', el).textContent = o.comments.length || '';
    $('.no-comments', el).hidden = o.comments.length > 0;
    list.innerHTML = o.comments.map((c, i) => `<li data-id="${c.id}" class="${c.done_in ? 'done' : ''}" style="animation-delay:${i * 30}ms">
      <span class="n">${c.num}</span><div class="t">${esc(c.text)}</div>
      <div class="m">${c.part ? esc(c.part) + ' · ' : ''}${esc(c.by_name)} · ${when(c.created)}${c.done_in ? ` · учтено в версии ${c.done_in}` : ''}
      <button class="del" data-del="${c.id}" title="Удалить">удалить</button></div></li>`).join('');
    list.querySelectorAll('li').forEach(li => li.onclick = e => {
      const del = e.target.closest('[data-del]');
      if (del) { e.stopPropagation(); return removeComment(del.dataset.del); }
      viewer.onPin(li.dataset.id);
    });
    const open = o.mode === 'photo' ? [] : o.comments.filter(c => !c.done_in);
    $('.refine-comments', el).innerHTML = open.length ? '<span class="muted">Учесть комментарии:</span>' + open.map(c =>
      `<label><input type="checkbox" value="${c.id}" checked> №${c.num}: ${esc(c.text.slice(0, 70))}${c.text.length > 70 ? '…' : ''}</label>`).join('') : '';
    drawPins();
  }
  async function removeComment(cid) {
    if (!confirm('Удалить комментарий?')) return;
    await api(`/api/objects/${id}/uncomment`, { id: cid });
    o.comments = o.comments.filter(c => c.id !== cid); drawComments();
  }

  async function showVersion(n) {
    if (shown !== n) { pr = null; joints = []; jointsFor = 0; drawJoints(); }
    shown = n;
    printOff();
    loadPrint();
    const vs = $('.stage-versions', el);
    const v = o.versions[n - 1];
    vs.innerHTML = o.versions.length > 1 ? o.versions.map(x => `<button class="${x.n === n ? 'on' : ''}" data-v="${x.n}">v${x.n}</button>`).join('') : '';
    vs.querySelectorAll('[data-v]').forEach(b => b.onclick = () => showVersion(+b.dataset.v));
    const note = $('.vnote', el);
    note.innerHTML = v ? `<b>Версия ${v.n}.</b> ${v.n > 1 && v.request ? `Просьба: «${esc(v.request)}». ` : ''}${esc(v.changes || '')}` : '';
    note.hidden = !v; note.style.animation = 'none'; note.offsetHeight; note.style.animation = '';
    $('.summary', el).textContent = v ? v.summary : '';
    const dl = $('.download', el); dl.href = `/files/${id}/v${n}/model.glb`; dl.download = `${o.title}-v${n}.glb`;
    const key = `${id}/v${n}`;
    if (loadedKey !== key) {
      loadedKey = key; stage.classList.add('loading');
      await viewer.load(`/files/${key}/model.glb`);
      stage.classList.remove('loading'); stage.dataset.ready = '1'; drawPins();
    }
  }

  function drawBuilding() {
    const busy = o.status === 'queued' || o.status === 'working';
    $('.building', el).hidden = !busy;
    $('.building', el).classList.toggle('compact', o.versions.length > 0);
    viewer.showBlob(busy && !o.versions.length);
    $('.refine', el).hidden = !o.versions.length;
    $('.refine button.primary', el).disabled = busy;
    $('.download', el).hidden = !o.versions.length;
    $('[data-act=point]', el).disabled = !o.versions.length;
    $('[data-act=print]', el).disabled = !o.versions.length;
    $('[data-act=print]', el).hidden = !(me && (me.admin || me.print));
    $('.print-h', el).hidden = $('.print', el).hidden = !o.versions.length || !(me && (me.admin || me.print));
    const eb = $('.error-box', el); eb.hidden = o.status !== 'error';
    $('p', eb).textContent = `Не получилось: ${o.error || 'ошибка'}`;
    if (!busy) return;
    const st = o.step || '', photoMode = o.mode === 'photo';
    const idx = photoMode ? (/Снимаю/.test(st) ? 2 : 1) : /Смотрю|поправленную/.test(st) ? 3 : /Собираю|Чиню/.test(st) ? 2 : 1;
    maxStep = o.status === 'queued' ? 0 : Math.max(maxStep, idx);
    $('.steps', el).innerHTML = (photoMode ? PHOTO_STEPS : STEPS.slice(1, 4)).map((s, i) => {
      const k = i + 1, now = k === maxStep && o.status !== 'queued';
      const eta = now && o.eta != null ? `<span class="eta"> · ${etaText(o.eta)}</span>` : '';
      return `<div class="step ${k < maxStep ? 'ok' : now ? 'now' : ''}"><span>${now && st !== s && /^(Чиню|Смотрю|Жду)/.test(st) ? esc(st) : s}${eta}</span></div>`;
    }).join('');
    const since = o.started || o.updated || o.created;
    $('.elapsed', el).textContent = o.status === 'queued' ? 'Ждёт своей очереди' : `Идёт ${Math.max(0, Math.round((Date.now() / 1000 - since) / 60))} мин. Можно закрыть страницу.`;
  }

  async function refresh() {
    clearTimeout(timer);
    const prevVersions = o ? o.versions.length : -1;
    o = await api(`/api/objects/${id}`);
    title.textContent = o.title;
    if (o.mode === 'photo') {
      const rf = $('.refine', el);
      $('textarea', rf).hidden = true;
      refinePhoto.label('📷 Другое фото'); refinePhoto.limit(1);
      $('button.primary', rf).textContent = 'Ещё вариант (можно с другим фото)';
      rf.previousElementSibling.textContent = 'Другой вариант';
    }
    $('.src-text', el).textContent = o.prompt || '—';
    const srcPhotos = o.photos || (o.photo ? [o.photo] : []);
    $('.src-photos', el).innerHTML = srcPhotos.map(p => `<img alt="" src="/files/${id}/${p}">`).join('');
    drawBuilding(); drawComments();
    if (o.mode === 'forge') {
      if (!fp) {
        const { forgePanel } = await import(`/static/forge.js?v=${V}`);
        fp = forgePanel({ el, id, api, esc, toast, viewer, stage, refresh });
        $('.forge', el).hidden = false;
      }
      $('.building', el).hidden = true; $('.error-box', el).hidden = true;
      $('.refine', el).hidden = $('.refine', el).previousElementSibling.hidden = true;
      if (!o.versions.length) el.querySelectorAll('.comments, .no-comments').forEach(x => x.hidden = true);
      else $('.comments', el).hidden = false;
      $('.count', el).parentElement.hidden = !o.versions.length;
      if (!o.versions.length) $('.summary', el).textContent = 'Мастерская: по картинке, этап за этапом.';
    }
    if (o.status !== 'working') maxStep = 0;
    if (fp) fp.draw(o);
    if (o.versions.length && o.versions.length !== prevVersions && !(fp && fp.showing())) {
      await showVersion(o.versions.length);
      if (prevVersions >= 0) toast(prevVersions ? `Готова версия ${o.versions.length}` : 'Модель готова');
    }
    if (o.status === 'queued' || o.status === 'working') timer = setTimeout(refresh, 3000);
  }

  $('.refine', el).onsubmit = async e => {
    e.preventDefault();
    const f = e.target, err = $('.form-error', f); err.hidden = true;
    const comments = [...f.querySelectorAll('.refine-comments input:checked')].map(i => i.value);
    try {
      await api(`/api/objects/${id}/refine`, { text: $('textarea', f).value, comments, photos: refinePhoto.get(), photo: refinePhoto.get()[0] });
      $('textarea', f).value = ''; refinePhoto.clear();
      toast('Строю новую версию'); refresh();
    } catch (x) { err.textContent = x.message; err.hidden = false; }
  };

  // --- распил для печати
  const pf = $('.print-form', el), pBtn = $('button.primary', pf), pErr = $('.form-error', pf);

  // шарниры: точки на показанной версии, уходят в распил
  function jointPick(hit) {
    const kind = jointKind;
    setPicking(false);
    joints.push({ kind, point: hit.point, normal: hit.normal });
    drawJoints(); drawPins();
    toast(`Шарнир ${joints.length}: ${JOINT_NAME[kind].toLowerCase()}`);
  }
  function drawJoints() {
    const list = $('.joints-list', pf);
    list.innerHTML = joints.map((j, i) => `<li><span class="n">${i + 1}</span>${JOINT_ICON[j.kind]} ${JOINT_NAME[j.kind]}
      <button type="button" class="del" data-jdel="${i}">убрать</button></li>`).join('');
  }
  pf.addEventListener('click', async e => {
    const del = e.target.closest('[data-jdel]');
    if (del) { joints.splice(+del.dataset.jdel, 1); drawJoints(); drawPins(); return; }
    const b = e.target.closest('[data-joint]'); if (!b) return;
    if (jointKind === b.dataset.joint) return setPicking(false);
    if (printView) await setPrintView('');  // точку ставят на модель, а не на распил
    closePop(); setPicking(true, b.dataset.joint);
    if (stage.getBoundingClientRect().top < 0 || stage.getBoundingClientRect().bottom > innerHeight) stage.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
  const plural = (n, a, b, c) => `${n} ${n % 10 === 1 && n % 100 !== 11 ? a : n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 10 || n % 100 >= 20) ? b : c}`;
  pf.printer.onchange = () => { $('.bed-own', pf).hidden = pf.printer.value !== 'own'; };
  // целиком с суставами модели — не режу, свои шарниры не нужны
  const goalChange = () => { $('.joints', pf).hidden = $('.smooth', pf).hidden = pf.goal.value === 'inplace'; };
  pf.querySelectorAll('[name=goal]').forEach(r => r.onchange = goalChange);

  function printOff() {
    printView = ''; stage.classList.remove('printing');
    $('.print-views', el).hidden = true;
    const t = $('[data-act=print]', el); t.classList.remove('on'); t.textContent = '🖨 Распил';
  }

  async function setPrintView(mode) {
    if (!mode) { printOff(); loadedKey = ''; return showVersion(shown); }
    if (!pr || pr.status !== 'ready') return;
    setPicking(false); closePop();
    printView = mode; stage.classList.add('printing');
    $('.print-views', el).hidden = false;
    const t = $('[data-act=print]', el); t.classList.add('on'); t.textContent = '✕ Распил';
    el.querySelectorAll('.print-views [data-pv]').forEach(b => b.classList.toggle('on', b.dataset.pv === mode));
    viewer.setPins([]);
    const key = `${id}/v${shown}/print/${mode === 'plate' ? 'plate' : 'parts'}.glb?t=${pr.updated}`;
    if (loadedKey !== key) {
      loadedKey = key; stage.classList.add('loading');
      await viewer.load(`/files/${key}`);
      stage.classList.remove('loading');
      if (printView !== mode) return;
    }
    viewer.explode(mode === 'apart' ? 1 : 0);
  }
  el.querySelectorAll('.print-views [data-pv]').forEach(b => b.onclick = () => setPrintView(b.dataset.pv));

  async function loadPrint() {
    clearTimeout(prTimer);
    const n = shown, was = pr && pr.status;
    try { pr = await api(`/api/objects/${id}/print/${n}`); } catch { return; }
    if (canPrint && pr.status === 'ready') a1 = await api('/api/printer').catch(x => ({ down: x.message }));
    if (n !== shown || !document.contains(el)) return;
    drawPrint();
    const busy = pr.status === 'queued' || pr.status === 'working';
    if (busy) prTimer = setTimeout(loadPrint, 2500);
    else if (jobActive()) prTimer = setTimeout(loadPrint, 6000);
    else if (pr.status === 'ready' && (was === 'queued' || was === 'working')) {
      toast('Распил готов'); setPrintView('apart');
      if (stage.getBoundingClientRect().top < 0) stage.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  function drawPrint() {
    const busy = pr.status === 'queued' || pr.status === 'working', ready = pr.status === 'ready';
    const st = pr.settings;
    if (st && !pf.dataset.filled) {
      pf.dataset.filled = '1';
      pf.size.value = Math.round(st.size);
      pf.printer.value = st.printer in (printers || {}) ? st.printer : 'own';
      [pf.bw.value, pf.bd.value, pf.bh.value] = st.bed.map(Math.round);
      pf.goal.value = st.goal; pf.smooth.checked = !!st.smooth; pf.printer.onchange(); goalChange();
    }
    if (st && jointsFor !== shown) {
      jointsFor = shown; joints = (st.joints || []).map(j => ({ ...j })); drawJoints(); drawPins();
    }
    pBtn.disabled = busy;
    pBtn.textContent = ready ? '🖨 Нарисовать заново' : '🖨 Нарисовать распил';
    pErr.hidden = pr.status !== 'error'; pErr.textContent = `Не получилось: ${pr.error || 'ошибка'}`;
    const b = $('.print-busy', el); b.hidden = !busy;
    if (busy) {
      $('.step', b).textContent = pr.step || 'В очереди';
      const since = pr.started || pr.created;
      $('.elapsed', b).textContent = pr.status === 'queued' ? 'Ждёт своей очереди' : `Идёт ${Math.max(0, Math.round((Date.now() / 1000 - since) / 60))} мин. Обычно 1–4 минуты.`;
    }
    const r = $('.print-result', el); r.hidden = !ready;
    if (!ready) return;
    const parts = pr.parts || [], pins = pr.pins || [];
    $('.print-sum', r).textContent = `${parts.length === 1 ? 'Целиком, без распила' : plural(parts.length, 'часть', 'части', 'частей')} · ~${pr.grams} г пластика` +
      (pr.plates > 1 ? ` · ${pr.plates} стола печати` : '') + (pr.settings && pr.settings.smooth ? ' · поверхность сглажена' : '');
    $('.print-parts', r).innerHTML = parts.map(p => `<li><span class="dot" style="background:${esc(p.color)}"></span>
      <b>${esc(p.name)}</b><span class="m">${p.size.join('×')} мм · поддержки: ${esc(p.support)} · ~${p.grams} г${p.fits ? '' : ' · <span class="warn">не влезает в стол, уменьшите размер</span>'}</span></li>`).join('');
    const d = [...new Set(pins.map(x => x.d))].sort((a, b) => a - b).join(', ');
    $('.print-pins', r).textContent = pr.inplace
      ? `Печатать одним куском как лежит, ничего не собирать: ${plural(pr.bones, 'кость', 'кости', 'костей')}, ${plural(pr.moving, 'сустав', 'сустава', 'суставов')}, зазор от ${pr.gap} мм. Поддержки только от стола. После печати разработать каждый сустав пальцами.`
      : parts.length < 2 ? 'Печатать одним куском, лёжа как на «На столе».'
      : pins.length ? `${plural(pins.length, 'штифт', 'штифта', 'штифтов')} Ø ${d} мм в комплекте: отверстия уже в частях, штифты входят туго — собрать вдавливанием, без клея.`
      : pr.cuts === 0 ? '' : 'Стыки узкие, штифты не влезли: части склеить по срезу.';
    const jl = $('.print-joints', r), js = pr.joints || [];
    jl.hidden = !js.length;
    jl.innerHTML = js.map(j => `<li><span class="n">${j.n}</span><span>${JOINT_ICON[j.kind]} ${JOINT_NAME[j.kind]}: ` + (j.error
      ? `<span class="warn">не встал — ${esc(j.error)}</span>`
      : `${j.kind === 'swivel' ? `часть ${j.parts[1]} крутится на части ${j.parts[0]}` : `часть ${j.parts[1]} гнётся на части ${j.parts[0]}`} · ${esc(j.size)}`) + '</span></li>').join('');
    const zip = $('.print-zip', r);
    zip.href = `/files/${id}/v${shown}/print/raspil.zip?t=${pr.updated}`;
    zip.download = `${o.title}-v${shown}-распил.zip`;
    drawSend();
  }

  // --- отправка на принтер хозяина (Bambu A1 через ~/a1)
  const canPrint = !!(me && (me.admin || me.print));
  const sf = $('.send-form', el), sBtn = $('button.primary', sf), sErr = $('.form-error', sf);
  let a1 = null;
  const ACTIVE = ['queued', 'slicing', 'uploading', 'sent', 'printing'];
  const jobActive = () => !!(pr && pr.job_state && ACTIVE.includes(pr.job_state.status));
  const hm = m => m >= 60 ? `${Math.floor(m / 60)} ч ${m % 60} мин` : `${m} мин`;
  const slotName = t => `${t.slot === 254 ? 'Сзади' : `AMS, слот ${t.slot % 4 + 1}`} · ${t.sub || t.type}`;

  function a1Line() {
    if (!a1 || a1.down) return 'Сервис принтера не отвечает.';
    if (!a1.configured) return 'Принтер ещё не подключён: нарежу файл, а на печать отправлю, когда подключим.';
    if (!a1.online) return 'A1 не на связи: включён ли он и в домашней ли сети.';
    if (['PREPARE', 'RUNNING', 'PAUSE'].includes(a1.state)) return `A1 сейчас печатает «${a1.job}» · ${a1.percent ?? 0}%`;
    return 'A1 свободен.';
  }

  function jobLine(j) {
    const plate = pr.plates > 1 ? ` (стол ${j.plate})` : '';
    const sum = j.minutes ? ` · ${hm(j.minutes)}, ~${j.grams} г` : '';
    return {
      queued: 'В очереди на нарезку…', slicing: 'Нарезаю под A1…', uploading: 'Передаю файл на принтер…',
      sent: `Отправлено${plate}, принтер готовится${sum}`, done: `Напечатано${plate} ✓`,
      printing: `${j.paused ? 'На паузе' : 'Печатается'}${plate}: ${j.percent ?? 0}% · осталось ${hm(j.remaining_min || 0)}`,
      sliced: `Нарезано${plate}${sum}.` + (a1 && a1.configured ? ' Можно отправлять.' : ''),
    }[j.status] || `Не получилось: ${j.error || 'ошибка'}`;
  }

  function drawSend() {
    sf.hidden = !canPrint || !pr || pr.status !== 'ready';
    if (sf.hidden) return;
    const bambu = (pr.settings || {}).printer === 'bambu';
    $('.send-printer', sf).textContent = bambu ? a1Line() : 'Чтобы напечатать на A1, нарисуйте распил под «Bambu Lab A1» (256 мм).';
    const trays = (a1 && a1.trays) || [], keep = sf.slot.value;
    sf.slot.innerHTML = trays.length ? trays.map(t => `<option value="s:${t.slot}">${esc(slotName(t))}</option>`).join('')
      : ['PLA', 'PETG', 'TPU'].map(m => `<option value="m:${m}">${m}${m === 'TPU' ? ' (сзади, не через AMS)' : ''}</option>`).join('');
    if ([...sf.slot.options].some(x => x.value === keep)) sf.slot.value = keep;
    $('.send-plate', sf).hidden = !(pr.plates > 1);
    if (pr.plates > 1 && sf.plate.options.length !== pr.plates)
      sf.plate.innerHTML = Array.from({ length: pr.plates }, (_, i) => `<option value="${i + 1}">${i + 1} из ${pr.plates}</option>`).join('');
    const j = pr.job_state, st = $('.send-state', sf);
    st.hidden = !j; if (j) st.textContent = jobLine(j);
    const again = j && j.status === 'sliced' && a1 && a1.configured;
    sBtn.textContent = again ? '🖨 Отправить на A1' : '🖨 Напечатать на A1';
    sBtn.disabled = !bambu || jobActive() || !a1 || !!a1.down;
  }

  sf.onsubmit = async e => {
    e.preventDefault(); sErr.hidden = true;
    const j = pr.job_state, again = !!(j && j.status === 'sliced' && a1 && a1.configured);
    const v = sf.slot.value, body = { version: shown, plate: +(sf.plate.value || 1), again };
    if (v.startsWith('s:')) body.slot = +v.slice(2); else body.material = v.slice(2);
    if (a1.configured && !confirm(again ? 'Отправить на принтер?' : 'Нарезать и сразу запустить печать на A1?')) return;
    sBtn.disabled = true;
    try {
      await api(`/api/objects/${id}/send`, body);
      toast(a1.configured ? 'Отправил на A1' : 'Нарезаю'); loadPrint();
    } catch (x) { sErr.textContent = x.message; sErr.hidden = false; sBtn.disabled = false; }
  };

  pf.onsubmit = async e => {
    e.preventDefault(); pErr.hidden = true;
    const body = { version: shown, size: +pf.size.value, printer: pf.printer.value, goal: pf.goal.value,
                   joints: pf.goal.value === 'inplace' ? [] : joints, smooth: pf.goal.value !== 'inplace' && pf.smooth.checked };
    if (body.printer === 'own') body.bed = [+pf.bw.value, +pf.bd.value, +pf.bh.value];
    pBtn.disabled = true;
    try {
      await api(`/api/objects/${id}/print`, body);
      pr = { status: 'queued', step: 'В очереди', settings: pr && pr.settings }; drawPrint();
      if (printView) setPrintView(''); else loadPrint();
    } catch (x) { pErr.textContent = x.message; pErr.hidden = false; pBtn.disabled = false; }
  };

  addEventListener('keydown', function esc(e) { if (e.key === 'Escape') { setPicking(false); closePop(); setView(false); } if (!document.contains(el)) removeEventListener('keydown', esc); });
  try { await refresh(); } catch (x) { toast(x.message); go('/'); }
}

route();
