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
  const saving = new Set();
  const paths = {
    refresh: 'M20 11a8 8 0 0 0-14-5L3 9m0-5v5h5 M4 13a8 8 0 0 0 14 5l3-3m0 5v-5h-5',
    external: 'M6 18 18 6M7 6h11v11',
    bookmark: 'M6 4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v17l-6-4-6 4z',
    undo: 'M8 4 3 9l5 5M3 9h12a6 6 0 0 1 0 12h-2',
    trend: 'm3 17 6-6 4 4 8-9m-7 0h7v7',
    arrow: 'M4 12h16m-7-7 7 7-7 7',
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
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || 'HTTP ' + r.status);
    return j;
  }

  async function load() {
    clearTimeout(timer);
    const id = ++requestId;
    let next = data, error = '';
    try {
      next = await api('/recommend.json', 'GET');
    } catch (e) { error = e.message; }
    if (id !== requestId) return;
    // Keep focus and text selections intact when polling an unchanged list.
    if (error !== loadError || JSON.stringify(next) !== JSON.stringify(data)) {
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

  function card(i) {
    const id = esc(i.arxiv_id);
    if (i.dismissed) {
      return `<article class="rec-card off"><span class="rec-title">${esc(i.title)}</span>
        <button class="rec-btn" data-undo="${id}">${icon('undo')}되돌리기</button></article>`;
    }
    const action = i.in_library
      ? `<a class="rec-btn" href="/paper/${id}">라이브러리에서 열기 ${icon('arrow')}</a>`
      : `<button class="rec-btn rec-quiet" data-dismiss="${id}" ${saving.has(i.arxiv_id) ? 'disabled' : ''}>관심 없음</button>
         <button class="rec-btn rec-primary" data-add="${id}" ${saving.has(i.arxiv_id) ? 'disabled' : ''}>
         ${icon('bookmark')}${saving.has(i.arxiv_id) ? '추가 중…' : '읽을 목록에 추가'}</button>`;
    return `<article class="rec-card">
      <h3 class="rec-title">${esc(i.title)}</h3>
      ${signals(i)}
      <p class="rec-reason">${esc(i.reason)}</p>
      <dl class="rec-notes">
        <dt>적용 업무</dt><dd>${esc(i.applies_to)}</dd>
        <dt>한계</dt><dd>${esc(i.limitation)}</dd>
      </dl>
      <footer class="rec-foot">${links(i)}<div class="rec-actions">${action}</div></footer>
    </article>`;
  }

  function lastRun(run) {
    if (!run) return '최근 2주간 발표된 논문에서 최대 5편을 고릅니다.';
    const at = run.at.slice(5, 16).replace('-', '월 ').replace('T', '일 ');
    if (run.error) return `${at} 실행 실패`;
    return `${at} 업데이트 · 후보 ${run.candidates?.toLocaleString()}편 중 ${run.picked}편 추천`;
  }

  function render() {
    const items = data?.items || [];
    document.getElementById('recommend-n').textContent = items.filter(undecided).length;
    if (!data) {
      box.innerHTML = loadError ? `<div class="rec-error" role="alert">추천 목록을 불러오지 못했습니다. ${esc(loadError)}
        <button class="rec-btn" data-retry>다시 불러오기</button></div>` : '<p class="rec-empty">추천 목록을 불러오는 중…</p>';
      return;
    }
    const days = [...new Set(items.map(i => i.recommended_at))];
    const error = loadError || data.last_run?.error;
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
      ${error && (loadError || !data.running) ? `<div class="rec-error" role="alert">${esc(error)}
        ${loadError ? '<button class="rec-btn" data-retry>다시 불러오기</button>' : ''}</div>` : ''}
      ${days.map(d => `<h4 class="rec-day">${esc(d)}</h4>`
        + items.filter(i => i.recommended_at === d).map(card).join('')).join('')
        || (error ? '' : `<p class="rec-empty">${data.running ? '선정이 끝나면 여기에 표시됩니다.' :
          data.last_run ? '이번에 새로 추천할 논문이 없습니다.' : '지금 추천받기를 눌러 첫 논문을 찾아보세요.'}</p>`)}`;
  }

  async function act(fn) {
    try { await fn(); } catch (e) {
      UIDialog.alert(e.message, { title: '오류' });
    }
    await load();
  }

  box.addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    const { add, dismiss, undo } = b.dataset;
    if (b.hasAttribute('data-retry')) {
      load();
    } else if (b.id === 'rec-run') {
      b.disabled = true;
      act(() => api('/recommend/run', 'POST')).finally(() => { b.disabled = !!data?.running; });
    } else if (add) {
      saving.add(add);
      render();
      act(async () => {
        try { await api('/papers/save', 'POST', { source: add }); }
        finally { saving.delete(add); render(); }
        window.dispatchEvent(new Event('focus'));   // gallery.js re-reads the library
      });
    } else if (dismiss || undo) {
      act(() => api(`/recommend/${dismiss || undo}`, 'PATCH', { dismissed: !!dismiss }));
    }
  });
  box.addEventListener('change', e => {
    if (e.target.id !== 'rec-auto') return;
    const toggle = e.target;
    toggle.disabled = true;
    act(() => api('/recommend/schedule', 'PUT', { on: toggle.checked })).finally(() => {
      toggle.checked = !!data?.scheduled;
      toggle.disabled = false;
    });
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
