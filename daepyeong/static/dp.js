// 대중품평: 화면(index.html)과 서버(daepyeong/__init__.py)를 잇는 부분.
// 화면은 db/user/assets 세 가지 모양으로 데이터를 다루므로, 서버 API를 그 모양으로 감싸서 넘긴다.
// 서버 쪽 /api/state 를 20초마다 다시 받아 다른 사람이 쓴 리뷰도 보이게 한다.
(function () {
  const B = window.DP_BASE || '';
  const CSRF = window.DP_CSRF || '';
  const here = () => location.pathname.slice(B.length) || '/';
  const acc = {
    user: window.DP_USER || null,
    login() { location.href = B + '/login?next=' + encodeURIComponent(here()); },
    join() { location.href = B + '/join?next=' + encodeURIComponent(here()); },
    logout() {
      fetch(B + '/logout', { method: 'POST', headers: { 'X-CSRF': CSRF }, credentials: 'same-origin' })
        .finally(() => location.reload());
    },
  };
  window.DP_ACC = acc;

  let st = null;
  const subs = { shops: [], reviews: [] };
  const meSubs = [];
  const qsnap = docs => ({ docs: docs.map(d => ({ id: d.id, data: () => d.data })) });
  const msnap = () => ({ exists: !!st.me, data: () => st.me || {}, metadata: { fromCache: false } });

  function emit() {
    for (const c of Object.keys(subs)) subs[c].forEach(([ok]) => ok(qsnap(st[c] || [])));
    meSubs.forEach(f => f(msnap()));
  }
  async function pull() {
    const r = await fetch(B + '/api/state', { credentials: 'same-origin', cache: 'no-store' });
    if (!r.ok) throw new Error('불러오기 실패 ' + r.status);
    st = await r.json();
    emit();
  }
  async function write(op, col, id, data) {
    const r = await fetch(B + '/api/doc', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF': CSRF },
      body: JSON.stringify({ op, col, id, data }),
    });
    if (!r.ok) {
      let m = '';
      try { m = (await r.json()).error; } catch (e) { /* 본문 없음 */ }
      throw new Error(m || '저장하지 못했어요 (' + r.status + ')');
    }
    pull().catch(() => {});
  }
  // 화면은 내 정보를 data/users/<uid>/profile 에 둔다. 서버에서는 profiles/<uid>.
  const split = p => {
    const m = /^data\/users\/([^/]+)\/profile$/.exec(p);
    return m ? ['profiles', m[1]] : p.split('/');
  };

  const db = {
    collection: c => ({
      onSnapshot(ok, no) {
        (subs[c] = subs[c] || []).push([ok, no]);
        if (st) ok(qsnap(st[c] || []));
      },
    }),
    doc: p => {
      const [col, id] = split(p);
      return {
        onSnapshot(f) { if (col === 'profiles') { meSubs.push(f); if (st) f(msnap()); } },
        set: d => write('set', col, id, d),
        update: d => write('update', col, id, d),
      };
    },
  };
  const user = {
    id: async () => (acc.user ? acc.user.uid : null),
    profiles: async ids => {
      const r = await fetch(B + '/api/names?ids=' + ids.map(encodeURIComponent).join(','), { credentials: 'same-origin' });
      return r.ok ? r.json() : {};
    },
  };
  const assets = {
    upload: async blob => {
      const f = new FormData();
      f.append('f', blob, 'photo.jpg');
      const r = await fetch(B + '/api/upload', { method: 'POST', headers: { 'X-CSRF': CSRF }, body: f, credentials: 'same-origin' });
      if (!r.ok) throw new Error('사진을 올리지 못했어요');
      return r.json();
    },
  };
  const api = { db, user, assets };

  window.DP_READY = (async () => {
    try { await pull(); } catch (e) { console.warn(e); }
    setInterval(() => { if (!document.hidden) pull().catch(() => {}); }, 20000);
    return { use: async k => api[k] || null };
  })();
})();
