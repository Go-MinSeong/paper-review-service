// "추천 논문" screen: weekly picks, their reasons, and what to do with them.
(() => {
  const box = document.getElementById('recommend');
  const nav = document.getElementById('nav-recommend');
  const content = document.querySelector('.content');
  const heading = document.createElement('h2');
  heading.className = 'rec-heading';
  heading.id = 'rec-heading';
  heading.textContent = '추천 논문';
  document.getElementById('sidebar-toggle').after(heading);
  box.setAttribute('aria-labelledby', heading.id);
  box.removeAttribute('aria-live');
  let data = null;
  let loadError = '';
  let timer = null;
  let requestId = 0;
  let selected = null;
  let collapsed = false;
  let narrow = false;
  let illustrations = [];
  const saving = new Set();
  const paths = {
    refresh: 'M20 11a8 8 0 0 0-14-5L3 9m0-5v5h5 M4 13a8 8 0 0 0 14 5l3-3m0 5v-5h-5',
    external: 'M6 18 18 6M7 6h11v11',
    bookmark: 'M6 4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v17l-6-4-6 4z',
    undo: 'M8 4 3 9l5 5M3 9h12a6 6 0 0 1 0 12h-2',
    trend: 'm3 17 6-6 4 4 8-9m-7 0h7v7',
    arrow: 'M4 12h16m-7-7 7 7-7 7',
    chevron: 'm9 5 7 7-7 7',
    check: 'm4 12 5 5L20 6',
    focus: 'M9 4H5a1 1 0 0 0-1 1v4m11-5h4a1 1 0 0 1 1 1v4M4 15v4a1 1 0 0 0 1 1h4m11-5v4a1 1 0 0 1-1 1h-4M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0',
    info: 'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M12 11v5m0-9v.5',
    spark: 'M11 4c0 5-3 8-8 8 5 0 8 3 8 8 0-5 3-8 8-8-5 0-8-3-8-8ZM19 2v5m-2.5-2.5h5',
  };
  const icon = name => `<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"
    fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
    <path d="${paths[name]}"/></svg>`;

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const undecided = i => !i.in_library && !i.dismissed;

  async function api(path, method, body) {
    const r = await fetch(path, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body && JSON.stringify(body),
      signal: method === 'GET' ? AbortSignal.timeout(15000) : undefined,
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || 'HTTP ' + r.status);
    return j;
  }

  async function load(force = false) {
    clearTimeout(timer);
    const id = ++requestId;
    let next = data, error = '';
    try {
      const result = await api('/recommend.json', 'GET');
      if (!Array.isArray(result.items)) throw new Error('추천 목록을 읽지 못했습니다.');
      next = result;
    } catch (e) {
      error = e.name === 'TimeoutError' ? '앱의 응답이 늦어지고 있습니다.' : e.message;
    }
    if (id !== requestId) return;
    // Keep focus and text selections intact when polling an unchanged list.
    if (force || error !== loadError || JSON.stringify(next) !== JSON.stringify(data)) {
      data = next;
      loadError = error;
      render();
    }
    if (data?.running) timer = setTimeout(load, 3000);
  }

  function signals(i) {
    return `<div class="rec-signals">
      ${i.rank ? `<span>${icon('trend')}트렌딩 ${esc(i.rank)}위</span>` : ''}
      ${i.stars ? `<span aria-label="코드 저장소 별 ${esc(i.stars)}개">★ ${esc(i.stars.toLocaleString())}</span>` : ''}
      ${i.conference ? `<span>${esc(i.conference)}</span>` : ''}
      ${i.published ? `<time>${esc(i.published.slice(0, 10).replaceAll('-', '. '))} 발행</time>` : ''}
    </div>`;
  }

  function links(i) {
    const link = (url, label) => url?.startsWith('https://')
      ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${label}${icon('external')}</a>` : '';
    return `<div class="rec-links">
      ${link(`https://arxiv.org/abs/${i.arxiv_id}`, 'arXiv')}
      ${link(i.code_url, i.code_official ? '공식 코드' : '코드')}
      ${link(i.model_url, '모델 가중치')}
    </div>`;
  }

  function row(i) {
    const id = esc(i.arxiv_id);
    const current = selected === i.arxiv_id;
    let meta = i.rank ? '트렌딩 ' + esc(i.rank) + '위' : 'arXiv';
    if (i.stars) meta += `<span>★ ${esc(i.stars.toLocaleString())}</span>`;
    if (i.in_library) meta = icon('check') + '라이브러리에 추가됨';
    if (i.dismissed) meta = '관심 없음';
    return `<button class="rec-row" data-select="${id}" id="rec-item-${id}"
        aria-controls="rec-detail" aria-expanded="${current && !collapsed}">
      <span class="rec-label">${esc(i.title)}</span>
      <span class="rec-meta">${meta}</span>
      ${icon('chevron')}
    </button>`;
  }

  // Keep each illustration stable as new recommendations arrive at the top.
  function showCovers() {
    box.querySelectorAll('.rec-row').forEach(row => {
      if (!illustrations.length) {
        row.querySelector('img')?.remove();
        return;
      }
      const index = Number(row.dataset.select.split('.')[1]) % illustrations.length;
      const name = illustrations[index];
      if (!name) return;
      const src = '/static/characters/' + encodeURIComponent(name);
      const img = row.querySelector('img') || new Image();
      if (img.getAttribute('src') === src) return;
      img.alt = '';
      img.loading = 'lazy';
      img.onerror = () => img.remove();
      img.src = src;
      row.prepend(img);
    });
  }

  function detail(i) {
    const id = esc(i.arxiv_id);
    const busy = saving.has(i.arxiv_id);
    let action;
    if (i.dismissed) {
      action = `<span class="rec-muted">관심 없음</span>
        <button class="rec-btn" data-undo="${id}">${icon('undo')}되돌리기</button>`;
    } else if (i.in_library) {
      action = `<a class="rec-btn" href="/paper/${id}">라이브러리에서 열기 ${icon('arrow')}</a>`;
    } else {
      action = `<button class="rec-btn rec-quiet" data-dismiss="${id}" ${busy ? 'disabled' : ''}>관심 없음</button>
        <button class="rec-btn rec-primary" data-add="${id}" ${busy ? 'disabled' : ''}>
          ${icon('bookmark')}${busy ? '추가 중…' : '읽을 목록에 추가'}</button>`;
    }
    return `<article id="rec-detail" class="rec-card" aria-labelledby="rec-item-${id}">
      <h3 class="rec-title">${esc(i.title)}</h3>
      ${signals(i)}
      ${links(i)}
      <dl class="rec-notes">
        <dt>${icon('spark')}추천 이유</dt><dd class="rec-reason">${esc(i.reason)}</dd>
        <dt>${icon('focus')}적용 업무</dt><dd>${esc(i.applies_to)}</dd>
        <dt>${icon('info')}한계</dt><dd>${esc(i.limitation)}</dd>
      </dl>
      <footer class="rec-foot"><div class="rec-actions">${action}</div></footer>
    </article>`;
  }

  function papers(items) {
    const active = items.find(i => i.arxiv_id === selected) || items.find(undecided) || items[0];
    if (active.arxiv_id !== selected) collapsed = false;
    selected = active.arxiv_id;
    const groups = new Map();
    for (const item of items) {
      if (!groups.has(item.recommended_at)) groups.set(item.recommended_at, []);
      groups.get(item.recommended_at).push(item);
    }
    return `<div class="rec-workspace">
      <div class="rec-list" role="group" aria-label="추천일별 논문">
        ${[...groups].map(([day, group]) => `
          <h3 class="rec-day"><time>${esc(day.replaceAll('-', '. '))}</time><span>${group.length}편</span></h3>
          ${group.map(row).join('')}`).join('')}
      </div>
      ${detail(active)}
    </div>`;
  }

  // Move the single reader next to its trigger when the sidebar leaves little room.
  function placeReader() {
    const panel = document.getElementById('rec-detail');
    if (!panel) return;
    const row = document.getElementById('rec-item-' + selected);
    if (narrow) row.after(panel);
    else if (panel.closest('.rec-list')) box.querySelector('.rec-workspace').append(panel);
    panel.hidden = narrow && collapsed;
    row.setAttribute('aria-expanded', String(!panel.hidden));
  }
  new ResizeObserver(([entry]) => {
    const width = entry.contentRect.width;
    if (!width || narrow === (width < 760)) return;
    narrow = width < 760;
    collapsed = false;
    placeReader();
    if (content.classList.contains('show-recommend')) {
      document.getElementById('rec-item-' + selected)?.scrollIntoView({ block: 'nearest' });
    }
  }).observe(box);

  function lastRun(run) {
    if (!run) return '최근 2주간 발표된 논문에서 최대 5편을 고릅니다.';
    const at = run.at.slice(5, 16).replace('-', '월 ').replace('T', '일 ');
    if (run.error) return `${at} 실행 실패`;
    return `${at} 업데이트 · 후보 ${run.candidates?.toLocaleString()}편 중 ${run.picked}편 추천`;
  }

  function emptyState() {
    const { running, last_run } = data;
    const title = running ? '논문을 검토하고 있습니다'
      : last_run ? '이번에는 새 추천이 없습니다' : '아직 추천 논문이 없습니다';
    const message = running ? '선정이 끝나면 이곳에 표시됩니다.'
      : last_run ? '최근 논문 중 작업과 잘 맞는 논문을 찾지 못했습니다.'
      : '지금 추천받기를 눌러 최근 작업과 관련된 논문을 찾아보세요.';
    return `<div class="rec-empty">${icon(running ? 'refresh' : 'spark')}
      <strong>${title}</strong>${message}</div>`;
  }

  function render() {
    const items = data?.items || [];
    document.getElementById('recommend-n').textContent = items.filter(undecided).length;
    if (!data) {
      box.innerHTML = loadError ? `<div class="rec-error" role="alert">추천 목록을 불러오지 못했습니다. ${esc(loadError)}
        <button class="rec-btn" data-retry>다시 불러오기</button></div>` : '<p class="rec-empty">추천 목록을 불러오는 중…</p>';
      return;
    }
    const focus = box.contains(document.activeElement) && document.activeElement.id;
    const listTop = box.querySelector('.rec-list')?.scrollTop || 0;
    const current = document.getElementById('rec-detail');
    const detailTop = current?.getAttribute('aria-labelledby') === 'rec-item-' + selected
      ? current.scrollTop : 0;
    const error = loadError || (!data.running && data.last_run?.error);
    box.innerHTML = `
      <header class="rec-head">
        <div class="rec-status" role="status">${data.running
          ? '추천할 논문을 고르고 있습니다. 몇 분 걸릴 수 있습니다.' : esc(lastRun(data.last_run))}</div>
        <div class="rec-tools">
          <label class="rec-auto"><input type="checkbox" role="switch" id="rec-auto" ${data.scheduled ? 'checked' : ''}>
            매주 월요일 08:30 자동 추천</label>
          <button class="rec-btn" id="rec-run" ${data.running ? 'disabled' : ''}
            title="최근 2주 Papers with Code 목록을 최근 작업 기록과 비교해 최대 5편을 고릅니다">
            ${icon('refresh')}${data.running ? '선정 중…' : '지금 추천받기'}</button>
        </div>
      </header>
      ${error ? `<div class="rec-error" role="alert">${esc(error)}
        ${loadError ? '<button class="rec-btn" data-retry>다시 불러오기</button>' : ''}</div>` : ''}
      ${items.length ? papers(items) : error ? '' : emptyState()}`;
    showCovers();
    placeReader();
    if (listTop) box.querySelector('.rec-list')?.scrollTo(0, listTop);
    if (detailTop) document.getElementById('rec-detail')?.scrollTo(0, detailTop);
    if (focus) document.getElementById(focus)?.focus({ preventScroll: true });
  }

  function selectPaper(button) {
    const id = button.dataset.select;
    const same = selected === id;
    if (!narrow && same) return;
    collapsed = narrow && same && !collapsed;
    if (!same) {
      document.getElementById('rec-item-' + selected).setAttribute('aria-expanded', 'false');
      selected = id;
      document.getElementById('rec-detail').outerHTML = detail(data.items.find(i => i.arxiv_id === id));
    }
    placeReader();
    button.focus({ preventScroll: true });
    button.scrollIntoView({ block: narrow && !collapsed ? 'start' : 'nearest' });
  }

  box.addEventListener('keydown', e => {
    if (!e.target.matches('.rec-row') || !['ArrowDown', 'ArrowUp'].includes(e.key)) return;
    e.preventDefault();
    const rows = [...box.querySelectorAll('.rec-row')];
    const next = rows[rows.indexOf(e.target) + (e.key === 'ArrowDown' ? 1 : -1)];
    if (next) selectPaper(next);
  });

  async function act(control, fn) {
    const keyboard = control.matches(':focus-visible');
    const item = selected;
    const inReader = control.closest('.rec-card');
    control.disabled = true;
    try { await fn(); }
    catch (e) { await UIDialog.alert(e.message, { title: '오류' }); }
    await load(true);
    if (keyboard && document.activeElement === document.body) {
      const target = inReader && item === selected
        ? box.querySelector('.rec-actions :is(button,a)') : document.getElementById(control.id);
      target?.focus({ preventScroll: true });
    }
  }

  box.addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    const { add, dismiss, undo, select } = b.dataset;
    if (select) {
      selectPaper(b);
    } else if (b.hasAttribute('data-retry')) {
      load();
    } else if (b.id === 'rec-run') {
      act(b, () => api('/recommend/run', 'POST'));
    } else if (add) {
      act(b, async () => {
        saving.add(add);
        b.textContent = '추가 중…';
        b.parentElement.querySelector('[data-dismiss]').disabled = true;
        try {
          await api('/papers/save', 'POST', { source: add });
          window.dispatchEvent(new Event('focus'));   // gallery.js re-reads the library
        } finally { saving.delete(add); }
      });
    } else if (dismiss || undo) {
      if (dismiss) b.parentElement.querySelector('[data-add]').disabled = true;
      act(b, () => api(`/recommend/${dismiss || undo}`, 'PATCH', { dismissed: !!dismiss }));
    }
  });
  box.addEventListener('change', e => {
    if (e.target.id !== 'rec-auto') return;
    act(e.target, () => api('/recommend/schedule', 'PUT', { on: e.target.checked }));
  });

  function show(on) {
    content.classList.toggle('show-recommend', on);
    nav.classList.toggle('active', on);
    if (on) {
      nav.setAttribute('aria-current', 'page');
      const sidebar = document.getElementById('sidebar');
      if (sidebar.hasAttribute('data-open')) {
        sidebar.removeAttribute('data-open');
        document.getElementById('sidebar-toggle').focus({ preventScroll: true });
      }
      document.querySelectorAll('.side-nav [data-filter]').forEach(b => b.classList.remove('active'));
      content.scrollTop = 0;
      api('/illustrations', 'GET').then(names => {
        illustrations = Array.isArray(names) ? names : [];
        showCovers();
      }).catch(() => {});  // Artwork is optional.
      load();
    } else nav.removeAttribute('aria-current');
  }
  nav.addEventListener('click', () => show(true));
  // any library filter or tag goes back to the library
  document.getElementById('side-nav').addEventListener('click', e => {
    const item = e.target.closest('.nav-item');
    if (item && item !== nav) show(false);
  }, true);
  window.addEventListener('focus', () => { if (!saving.size) load(); });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !saving.size) load();
  });
  render();
  load();
})();
