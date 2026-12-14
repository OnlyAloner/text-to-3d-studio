// «Мастерская»: объект по картинке поэтапно — Предмет → Ракурсы → Форма → Доводка → Печать.
// Каждый этап ждёт «Ок»; «Переделать» с просьбой — заново только этот этап, следующие сбрасываются.
const STAGES = [['cutout', 'Предмет'], ['views', 'Ракурсы'], ['shape', 'Форма'], ['refine', 'Доводка']];
const VIEWS = [['front', 'Спереди'], ['right', 'Справа'], ['back', 'Сзади'], ['left', 'Слева']];
const HINT = {
  cutout: 'Предмет без фона — с ним работают следующие этапы. Если вырезано не то, напишите, что оставить или убрать.',
  views: 'Тот же предмет с четырёх сторон: по ним строится форма. Плохой ракурс — ↻ (другой вариант) или просьба к нему.',
  shape: 'Несколько вариантов формы по ракурсам. Процент — насколько силуэты совпали с ракурсами. Выберите лучший.',
  refine: 'Круг за кругом: смотрю модель против картинки, выписываю, что не так, и правлю каждое место отдельно, проверяя результат. Круг хуже прошлого — откатываю. Выберите удачный шаг, попросите поправить или остановите.',
};
const OK_TEXT = { cutout: '✓ Ок, рисовать ракурсы', views: '✓ Ок, строить форму', shape: '✓ Ок, доводить', refine: '✓ Ок, в печать' };

export function forgePanel({ el, id, api, esc, toast, viewer, stage, refresh }) {
  const root = el.querySelector('.forge');
  const gallery = stage.querySelector('.forge-gallery');
  let o = null, sel = '', shownGlb = '', compare = false, viewTarget = '';
  const file = p => `/files/${id}/${p}`;
  const pct = x => x == null ? '' : `${Math.round(x * 100)}%`;
  const JUDGED = { better: 'лучше прошлого', same: 'не лучше', worse: 'хуже, откатил' };
  const FIXED = { fixed: '✓', rejected: '✗', failed: '✗' };
  const fixes = it => (it.issues || []).length ? `<small class="f-fixes">${it.issues.map(x =>
    `${FIXED[x.status] || '·'} ${esc(x.part ? `${x.part}: ` : '')}${esc(x.title)}`).join('<br>')}</small>` : '';
  const ago = ts => `${Math.max(0, Math.round((Date.now() / 1000 - ts) / 60))} мин`;

  function stageState(name) {
    const F = o.forge, st = F.stages[name] || {};
    if (F.stage === 'done' || st.status === 'ok') return 'ok';
    if (o.status === 'error' && F.stage === name) return 'error';
    return st.status || '';
  }
  const busy = () => o.status === 'queued' || o.status === 'working';

  function pickedOf(name) {
    const st = o.forge.stages[name] || {}, items = st.items || [];
    return items.find(x => x.n === st.pick) || items[items.length - 1];
  }

  // большая сцена слева: картинки этапа или модель выбранного варианта
  async function drawStage() {
    const st = o.forge.stages[sel] || {};
    let html = '';
    if (sel === 'cutout') {
      const it = pickedOf('cutout'), photo = (o.photos || [o.photo])[0];
      html = `<figure><img src="${file(photo)}" alt=""><figcaption>Картинка</figcaption></figure>` +
        (it ? `<figure class="cut"><img src="${file(it.file)}" alt=""><figcaption>Предмет, вариант ${it.n}</figcaption></figure>` : '');
    } else if (sel === 'views') {
      html = VIEWS.map(([v, name]) => {
        const items = (st.items || {})[v] || [], n = (st.pick || {})[v];
        const it = items.find(x => x.n === n) || items[items.length - 1];
        return `<figure class="cut ${viewTarget === v ? 'on' : ''}" data-view="${v}">${it ? `<img src="${file(it.file)}" alt="">` : '<div class="ph"></div>'}
          <figcaption>${name}${it && items.length > 1 ? ` · ${items.indexOf(it) + 1}/${items.length}` : ''}</figcaption></figure>`;
      }).join('');
    } else if ((sel === 'shape' || sel === 'refine') && compare) {
      const it = pickedOf(sel);
      html = it ? `<figure class="sheet"><img src="${file(it.shots + '/sheet.jpg')}" alt="">
        <figcaption>${it.iou ? 'Сверху — ракурсы, посередине — модель, снизу — разница: <b class="red">красное</b> добавить, <b class="blue">синее</b> убрать'
          : 'Слева — ракурс, справа — модель; <b class="red">кружки</b> — места, поправленные на этом шаге'}</figcaption></figure>` : '';
    }
    const image = sel === 'cutout' || sel === 'views' || ((sel === 'shape' || sel === 'refine') && compare);
    gallery.hidden = !image || !html;
    gallery.className = `forge-gallery g-${sel}`;
    if (image) gallery.innerHTML = html;
    stage.querySelector('[data-act=compare]').hidden = !(sel === 'shape' || sel === 'refine') || !pickedOf(sel);
    stage.querySelector('[data-act=compare]').classList.toggle('on', compare);
    if ((sel === 'shape' || sel === 'refine') && !compare) {
      const it = pickedOf(sel);
      if (it && it.file && shownGlb !== it.file) {
        shownGlb = it.file; stage.classList.add('loading');
        viewer.showBlob(false);
        await viewer.load(file(it.file));
        stage.classList.remove('loading');
      }
    } else if (!o.versions.length) {
      viewer.showBlob(busy() && !gallery.innerHTML);
    }
  }

  function itemsHtml() {
    const st = o.forge.stages[sel] || {};
    if (sel === 'cutout') return (st.items || []).length > 1 ? `<div class="f-items">${st.items.map(it =>
      `<button class="f-thumb ${it.n === st.pick ? 'on' : ''}" data-pick="${it.n}" title="${esc(it.note || '')}"><img src="${file(it.file)}" alt=""><span>${it.n}</span></button>`).join('')}</div>` : '';
    if (sel === 'views') return `<div class="f-views">${VIEWS.map(([v, name]) => {
      const items = (st.items || {})[v] || [], n = (st.pick || {})[v];
      return `<div class="f-view ${viewTarget === v ? 'on' : ''}"><b data-target="${v}" title="Просьба — только к этому ракурсу">${name}</b>
        <div class="f-items">${items.map(it => `<button class="f-thumb ${it.n === n ? 'on' : ''}" data-view="${v}" data-pick="${it.n}" title="${esc(it.text || '')}"><img src="${file(it.file)}" alt=""></button>`).join('')}
        <button class="f-thumb more" data-reroll="${v}" title="Другой вариант этого ракурса" ${busy() ? 'disabled' : ''}>↻</button></div></div>`;
    }).join('')}</div>`;
    const items = (st.items || []).slice().reverse();
    if (sel === 'shape') return `<ol class="f-list">${items.map(it => `<li class="${it.n === st.pick ? 'on' : ''}" data-pick="${it.n}">
      <img src="${file(it.shots + '/persp.jpg')}" alt=""><span><b>Вариант ${it.n}</b> · совпадение ${pct(it.iou.mean)}
      <small>${VIEWS.map(([v, nm]) => `${nm.toLowerCase()} ${pct(it.iou[v])}`).join(', ')}</small></span></li>`).join('')}</ol>`;
    if (sel === 'refine') return (st.verdict ? `<p class="f-verdict">Модель считает, что дальше править нечего: ${esc(st.verdict)}</p>` : '') +
      `<ol class="f-list">${items.map(it => it.failed
        ? `<li class="failed"><span><b>Шаг ${it.n}</b> · не получился<small>${esc(it.notes || '')}${it.error ? ` — ${esc(it.error)}` : ''}</small>${fixes(it)}</span></li>`
        : `<li class="${it.n === st.pick ? 'on' : ''} ${it.rejected ? 'worse' : ''}" data-pick="${it.n}"><img src="${file(it.shots + '/persp.jpg')}" alt="">
        <span><b>Шаг ${it.n}</b>${it.iou ? ` · ${pct(it.iou.mean)}` : ''}${JUDGED[it.judged] ? ` · ${JUDGED[it.judged]}` : ''}<small>${esc(it.notes || '')}</small>${fixes(it)}</span></li>`).join('')}</ol>`;
    return '';
  }

  function draw(obj) {
    o = obj;
    const F = o.forge;
    if (!sel || (F.stage !== 'done' && STAGES.findIndex(s => s[0] === sel) > STAGES.findIndex(s => s[0] === F.stage))) sel = F.stage === 'done' ? 'refine' : F.stage;
    if (o.status === 'working' && F.stage !== 'done' && root.dataset.followed !== F.stage) { sel = F.stage; root.dataset.followed = F.stage; }
    const cur = F.stage, st = F.stages[sel] || {}, state = stageState(sel);
    const isCur = sel === cur && F.stage !== 'done';
    const working = busy() && sel === cur;
    root.querySelector('.f-steps').innerHTML = STAGES.map(([k, name], i) => {
      const s = stageState(k), reach = F.stage === 'done' || i <= STAGES.findIndex(x => x[0] === cur);
      return `<button class="f-step ${s} ${k === sel ? 'sel' : ''}" data-stage="${k}" ${reach ? '' : 'disabled'}><i>${s === 'ok' ? '✓' : s === 'error' ? '!' : i + 1}</i>${name}</button>`;
    }).join('') + `<button class="f-step ${F.stage === 'done' ? 'ok' : ''}" data-print ${F.stage === 'done' ? '' : 'disabled'}><i>${F.stage === 'done' ? '✓' : 5}</i>Печать</button>`;
    const box = root.querySelector('.f-stage');
    const err = state === 'error' ? (st.error || o.error || 'ошибка') : '';
    box.querySelector('.f-hint').textContent = HINT[sel];
    box.querySelector('.f-status').innerHTML = working
      ? `<div class="step now">${esc(st.step || o.step || 'В очереди')}</div><span class="muted f-note">${o.status === 'queued' ? 'Ждёт очереди' : `Идёт ${ago(o.started || o.updated)}. Можно закрыть страницу.`}</span>`
        + (sel === 'refine' ? ` <button class="ghost small" data-stop ${st.stop ? 'disabled' : ''}>${st.stop ? 'Останавливаю…' : '■ Остановить'}</button>` : '')
      : err ? `<div class="error-box"><p>Не получилось: ${esc(err)}</p><button class="primary small" data-retry>Попробовать ещё раз</button></div>`
      : state === 'ok' && !isCur ? '<span class="muted f-note">Этап принят. Можно выбрать другой вариант или переделать — следующие этапы тогда начнутся заново.</span>' : '';
    box.querySelector('.f-items-box').innerHTML = itemsHtml();
    const form = box.querySelector('.f-form');
    const hasResult = sel === 'views' ? Object.keys(st.items || {}).length : (st.items || []).length;
    form.hidden = !hasResult || working;
    form.querySelector('.f-target').hidden = sel !== 'views';
    form.querySelector('.f-target').innerHTML = sel === 'views'
      ? `Просьба к: ${[['', 'всем'], ...VIEWS].map(([v, nm]) => `<button type="button" class="chip ${viewTarget === v ? 'on' : ''}" data-target="${v}">${nm.toLowerCase()}</button>`).join('')}` : '';
    form.querySelector('textarea').placeholder = {
      cutout: 'Например: оставь и бутылку, и штопор; убери подставку',
      views: 'Например: сзади у панды короткий чёрный хвост, спина без пятен',
      shape: 'Форму словами не направить: «Переделать» построит ещё варианты',
      refine: 'Например: уши крупнее, бутылка толще и лежит ниже, дно плоское',
    }[sel];
    form.querySelector('textarea').hidden = sel === 'shape';
    form.querySelector('.f-iters').hidden = sel !== 'refine';
    form.querySelector('[data-redo]').textContent = sel === 'shape' ? 'Ещё варианты' : sel === 'refine' ? 'Ещё шаги доводки' : 'Переделать';
    const okb = form.querySelector('[data-ok]');
    okb.textContent = OK_TEXT[sel];
    okb.hidden = !(state === 'review' || (state === 'ok' && sel === 'refine' && F.stage !== 'done'));
    if (F.stage === 'done' && sel === 'refine') okb.hidden = true;
    drawStage();
  }

  async function op(body) {
    try {
      await api(`/api/objects/${id}/forge`, body);
      await refresh();
    } catch (x) { toast(x.message); }
  }

  root.addEventListener('click', async e => {
    const t = e.target;
    const step = t.closest('[data-stage]');
    if (step) { sel = step.dataset.stage; compare = false; shownGlb = ''; viewTarget = ''; return draw(o); }
    if (t.closest('[data-print]')) return el.querySelector('.print-h')?.scrollIntoView({ behavior: 'smooth' });
    const tg = t.closest('[data-target]');
    if (tg) { viewTarget = viewTarget === tg.dataset.target ? '' : tg.dataset.target; return draw(o); }
    const rr = t.closest('[data-reroll]');
    if (rr) return op({ op: 'redo', stage: 'views', view: rr.dataset.reroll, text: '' });
    const pk = t.closest('[data-pick]');
    if (pk && !busy()) {
      const n = +pk.dataset.pick, cur = o.forge.stages[sel] || {};
      const same = sel === 'views' ? (cur.pick || {})[pk.dataset.view] === n : cur.pick === n;
      if (same) return;
      const later = o.forge.stage === 'done' || STAGES.findIndex(s => s[0] === sel) < STAGES.findIndex(s => s[0] === o.forge.stage);
      if (later && !confirm('Выбрать другой вариант? Следующие этапы начнутся заново.')) return;
      return op({ op: 'pick', stage: sel, n, view: pk.dataset.view });
    }
    if (t.closest('[data-stop]')) return op({ op: 'stop', stage: 'refine' });
    if (t.closest('[data-retry]')) { await api(`/api/objects/${id}/retry`, {}).catch(x => toast(x.message)); return refresh(); }
  });

  const form = root.querySelector('.f-form');
  form.addEventListener('click', async e => {
    const b = e.target.closest('[data-ok], [data-redo]'); if (!b) return;
    e.preventDefault();
    const text = form.querySelector('textarea').value.trim();
    const later = o.forge.stage === 'done' || STAGES.findIndex(s => s[0] === sel) < STAGES.findIndex(s => s[0] === o.forge.stage);
    if (b.dataset.ok !== undefined) {
      if (text && !confirm('В поле есть просьба. Принять этап без неё?')) return;
      return op({ op: 'ok', stage: sel });
    }
    if (sel !== 'shape' && sel !== 'refine' && !text && !(sel === 'views' && viewTarget) && !confirm('Без просьбы: просто другой вариант?')) return;
    if (later && !confirm('Переделать этот этап? Следующие этапы начнутся заново.')) return;
    await op({ op: 'redo', stage: sel, text, view: sel === 'views' ? viewTarget : undefined, iters: +form.querySelector('.f-iters input').value || undefined });
    form.querySelector('textarea').value = '';
  });

  gallery.addEventListener('click', e => {
    const f = e.target.closest('[data-view]');
    if (f && sel === 'views') { viewTarget = viewTarget === f.dataset.view ? '' : f.dataset.view; draw(o); }
  });
  stage.querySelector('[data-act=compare]').addEventListener('click', () => { compare = !compare; shownGlb = compare ? shownGlb : ''; draw(o); });

  return { draw, showing: () => !!o && (sel === 'shape' || sel === 'refine') && !compare && !!pickedOf(sel) };
}
