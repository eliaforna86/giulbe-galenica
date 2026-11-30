/* Forma — utilità comuni */
(function () {
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';

  async function api(url, opts = {}) {
    const o = { method: 'GET', headers: { 'X-CSRF-Token': csrf }, ...opts };
    if (o.json !== undefined) {
      o.body = JSON.stringify(o.json);
      o.headers['Content-Type'] = 'application/json';
      delete o.json;
    }
    const res = await fetch(url, o);
    let data = null;
    try { data = await res.json(); } catch (_) { data = {}; }
    if (!res.ok) {
      const err = new Error((data && data.errore) || `Errore ${res.status}`);
      err.data = data; err.status = res.status;
      throw err;
    }
    return data;
  }

  function toast(msg, kind) {
    const box = document.getElementById('toasts');
    if (!box) return alert(msg);
    const t = document.createElement('div');
    t.className = 'toast' + (kind === 'err' ? ' err' : '');
    t.textContent = msg;
    box.appendChild(t);
    setTimeout(() => { t.style.opacity = '0'; t.style.transition = 'opacity .3s'; }, 3800);
    setTimeout(() => t.remove(), 4200);
  }

  const euro = (v) => (v === null || v === undefined || isNaN(v)) ? '—' :
    '€ ' + Number(v).toLocaleString('it-IT', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const num = (v) => (v === null || v === undefined || v === '') ? '' :
    Number(v).toLocaleString('it-IT', { maximumFractionDigits: 3 });
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

  // scorciatoie: N = nuova preparazione, / = cerca
  document.addEventListener('keydown', (e) => {
    const tag = (e.target.tagName || '').toLowerCase();
    if (['input', 'textarea', 'select'].includes(tag) || e.target.isContentEditable || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === '/') { const s = document.getElementById('gsearch'); if (s) { e.preventDefault(); s.focus(); } }
    if (e.key === 'n' || e.key === 'N') { if (!location.pathname.endsWith('/nuova')) location.href = '/app/preparazioni/nuova'; }
  });

  // righe di tabella cliccabili
  document.addEventListener('click', (e) => {
    const tr = e.target.closest('tr[data-href]');
    if (tr && !e.target.closest('a,button,input,form')) location.href = tr.dataset.href;
  });

  // conferma su form con data-confirm
  document.addEventListener('submit', (e) => {
    const f = e.target;
    if (f.dataset.confirm && !confirm(f.dataset.confirm)) e.preventDefault();
  });

  window.Forma = { api, toast, euro, num, esc, debounce, csrf };
})();
