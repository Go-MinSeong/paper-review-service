// "추천 논문" screen: weekly picks, their reasons, and what to do with them.
(() => {
  const box = document.getElementById('recommend');
  const nav = document.getElementById('nav-recommend');
  const content = document.querySelector('.content');
  let data = null;
  let loadError = '';
  let timer = null;
  let requestId = 0;
  const saving = new Set();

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
    const out = [`트렌딩 ${i.rank}위`];
    if (i.conference) out.push(esc(i.conference));
    if (i.published) out.push(esc(i.published));
    if (i.stars) out.push(`★ ${i.stars.toLocaleString()}`);
    const link = (url, label) => `<a href="${esc(url)}" target="_blank" rel="noopener">${label}</a>`;
    out.push(link(`https://arxiv.org/abs/${i.arxiv_id}`, 'arXiv'));
    if (i.code_url) out.push(link(i.code_url, i.code_official ? '공식 코드' : '코드'));
    if (i.model_url) out.push(link(i.model_url, '모델 가중치'));
    return out.join('<span class="sep">·</span>');
  }

  function card(i) {
    const id = esc(i.arxiv_id);
    if (i.dismissed) {
      return `<article class="rec-card off"><span class="rec-title">${esc(i.title)}</span>
        <button class="btn-mini ghost" data-undo="${id}">되돌리기</button></article>`;
    }
    const action = i.in_library
      ? `<a class="btn-mini ghost" href="/paper/${id}">추가됨 · 열기</a>`
      : `<button class="btn-mini" data-add="${id}" ${saving.has(i.arxiv_id) ? 'disabled' : ''}>${
        saving.has(i.arxiv_id) ? '추가 중…' : '읽을 목록에 추가'}</button>
         <button class="btn-mini ghost" data-dismiss="${id}">관심 없음</button>`;
    return `<article class="rec-card">
      <h3 class="rec-title">${esc(i.title)}</h3>
      <div class="rec-signals">${signals(i)}</div>
      <p class="rec-reason">${esc(i.reason)}</p>
      <dl class="rec-notes">
        <dt>적용 업무</dt><dd>${esc(i.applies_to)}</dd>
        <dt>한계</dt><dd>${esc(i.limitation)}</dd>
      </dl>
      <div class="rec-actions">${action}</div>
    </article>`;
  }

  function lastRun(run) {
    if (!run) return '아직 실행한 기록이 없습니다.';
    const at = run.at.slice(5, 16).replace('-', '/').replace('T', ' ');
    if (run.error) return `마지막 실행 ${at} · 실패`;
    return `마지막 실행 ${at} · 후보 ${run.candidates}편 중 ${run.picked}편 추천`;
  }

  function render() {
    const items = data?.items || [];
    document.getElementById('recommend-n').textContent = items.filter(undecided).length;
    if (!data) {
      box.innerHTML = loadError ? `<p class="rec-error">추천 목록을 읽지 못했습니다: ${esc(loadError)}</p>` : '';
      return;
    }
    const days = [...new Set(items.map(i => i.recommended_at))];
    const error = loadError || data.last_run?.error;
    box.innerHTML = `
      <header class="rec-head">
        <h2>추천 논문</h2>
        <span class="rec-status">${data.running
          ? '논문을 고르는 중입니다. 몇 분 걸립니다.' : esc(lastRun(data.last_run))}</span>
        <label class="rec-auto"><input type="checkbox" id="rec-auto" ${data.scheduled ? 'checked' : ''}>
          매주 월요일 08:30 자동 실행</label>
        <button class="btn-mini ghost" id="rec-run" ${data.running ? 'disabled' : ''}
          title="최근 2주 Papers with Code 목록을 최근 작업 기록과 비교해 최대 5편을 고릅니다">${
          data.running ? '실행 중…' : '지금 추천받기'}</button>
      </header>
      ${error && !data.running ? `<p class="rec-error">${esc(error)}</p>` : ''}
      ${days.map(d => `<h4 class="rec-day">${esc(d)}</h4>`
        + items.filter(i => i.recommended_at === d).map(card).join('')).join('')
        || (data.running ? '' : '<p class="rec-empty">추천한 논문이 없습니다.</p>')}`;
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
    if (b.id === 'rec-run') {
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
  load();
})();
