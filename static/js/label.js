/* Forma — rendering etichetta galenica (anteprima, editor e stampa usano lo stesso codice) */
(function () {
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function field(path, value, cls = '') {
    return `<span data-edit="${path}" class="${cls}">${esc(value)}</span>`;
  }

  function render(el, dati, tpl, opts = {}) {
    const cfg = tpl.config || {};
    const c = Object.assign({}, cfg.campi || {});
    const w = Number(tpl.larghezza_mm || 90), h = Number(tpl.altezza_mm || 60);
    const font = Number(cfg.font_pt || 7.5), titolo = Number(cfg.titolo_pt || 11), m = Number(cfg.margine_mm ?? 3);
    const d = dati || {};
    const f = d.farmacia || {};
    const p = d.prezzo || {};
    const parts = [];

    if (c.intestazione || c.numero || c.data) {
      parts.push(`<div class="lb-head">
        <div class="lb-farm">${c.intestazione ? `<b>${field('farmacia.nome', f.nome)}</b><span>${field('farmacia.indirizzo', f.indirizzo)}</span>${f.telefono ? `<span>Tel. ${field('farmacia.telefono', f.telefono)}</span>` : ''}` : ''}</div>
        <div class="lb-num">${c.numero ? `<b>N. ${field('numero', d.numero)}</b>` : ''}${c.data ? `<span>${field('data', d.data)}</span>` : ''}</div>
      </div>`);
    }
    if (c.nome) {
      parts.push(`<div><div class="lb-title" style="font-size:${titolo}pt">${field('nome', d.nome)}</div>
        <div class="lb-sub">${field('tipo', d.tipo)}${d.forma ? ' · ' + field('forma', d.forma) : ''}${c.quantita && d.quantita ? ' · ' + field('quantita', d.quantita) : ''}</div></div>`);
    }
    const body = [];
    if (c.composizione && (d.composizione || []).length) {
      const righe = (d.composizione || []).map((r, i) =>
        `<span data-edit="composizione.${i}.nome">${esc(r.nome)}</span><span class="q" data-edit="composizione.${i}.quantita">${esc(r.quantita)}</span>`).join('');
      body.push(`<div><span class="lb-k">Composizione</span><div class="lb-comp">${righe}</div></div>`);
    }
    const kv = (key, label, path, val) => { if (c[key] && val) body.push(`<div><span class="lb-k">${label}</span>${field(path, val)}</div>`); };
    kv('uso', 'Via', 'uso', d.uso);
    kv('posologia', 'Posologia', 'posologia', d.posologia);
    kv('modo_uso', 'Modo d\'uso', 'modo_uso', d.modo_uso);
    kv('avvertenze', 'Avvertenze', 'avvertenze', d.avvertenze);
    kv('conservazione', 'Conservazione', 'conservazione', d.conservazione);
    if (c.scadenza && d.scadenza) body.push(`<div class="lb-warn"><span class="lb-k">Da usare entro il</span>${field('scadenza', d.scadenza)}</div>`);
    const chi = [];
    if (c.paziente && d.paziente) chi.push(`Paz. ${field('paziente', d.paziente)}`);
    if (c.medico && d.medico) chi.push(`Prescr. ${field('medico', d.medico)}`);
    if (chi.length) body.push(`<div>${chi.join(' · ')}</div>`);
    parts.push(`<div class="lb-body">${body.join('')}</div>`);

    const foot = [];
    const left = [];
    if (c.farmacista && d.farmacista) left.push(`Farmacista: ${field('farmacista', d.farmacista)}`);
    if (c.bambini) left.push(`<b>${esc(cfg.testo_bambini || 'Tenere fuori dalla portata dei bambini')}</b>`);
    if (c.qr) left.push(`<span class="mono">Cod. ${esc(opts.codice || ('FRM-' + String(d.numero || '').replace('/', '-')))}</span>`);
    foot.push(`<div>${left.join('<br>')}</div>`);
    if (c.prezzo) {
      const det = c.prezzo_dettaglio ? `<div style="opacity:.85">Mat. ${field('prezzo.materie', p.materie)} · Onor. ${field('prezzo.onorario', p.onorario)}${p.supplementi && p.supplementi !== '€ 0,00' ? ' · Suppl. ' + field('prezzo.supplementi', p.supplementi) : ''}${p.recipiente && p.recipiente !== '€ 0,00' ? ' · Rec. ' + field('prezzo.recipiente', p.recipiente) : ''}</div>` : '';
      foot.push(`<div class="lb-price">${det}<b>${field('prezzo.totale', p.totale)}</b></div>`);
    }
    parts.push(`<div class="lb-foot">${foot.join('')}</div>`);

    el.className = 'lbl' + (cfg.bordo ? ' bordo' : '') + (Number(cfg.colonne) === 2 ? ' cols2' : '') + (opts.editable ? ' editable' : '');
    el.style.width = w + 'mm';
    el.style.height = h + 'mm';
    el.style.fontSize = font + 'pt';
    el.style.color = cfg.accento || '#15171C';
    el.innerHTML = `<div class="lb-in" style="padding:${m}mm">${parts.join('')}</div>`;
    if (opts.scale) { el.style.transform = `scale(${opts.scale})`; el.style.transformOrigin = 'center'; }
    // adatta il testo al formato: riduce il corpo fino a 5,5 pt, poi segnala
    const inner = el.querySelector('.lb-in');
    const bodyEl = inner.querySelector('.lb-body');
    const fits = () => inner.scrollHeight <= inner.clientHeight + 1 && (!bodyEl || bodyEl.scrollHeight <= bodyEl.clientHeight + 1) && ![...inner.children].some((ch) => ch.scrollWidth > inner.clientWidth + 2);
    let size = font;
    const prevT = el.style.transform; el.style.transform = 'none';
    if (cfg.auto_fit !== false) { while (!fits() && size > 5.5) { size = Math.round((size - 0.25) * 100) / 100; el.style.fontSize = size + 'pt'; const t = el.querySelector('.lb-title'); if (t) t.style.fontSize = Math.max(size + 1.5, titolo * size / font) + 'pt'; } }
    const over = !fits();
    el.style.transform = prevT;
    el.dataset.overflow = over ? '1' : '';
    el.dataset.fontEffettivo = size;
    if (over && !opts.print) el.insertAdjacentHTML('beforeend', '<span class="lb-overflow">Il testo non entra: usa un formato più grande</span>');
    if (opts.onOverflow) opts.onOverflow(over, size);
    if (opts.editable) {
      el.querySelectorAll('[data-edit]').forEach((s) => {
        s.contentEditable = 'true';
        s.spellcheck = false;
        s.addEventListener('input', () => opts.onEdit && opts.onEdit(s.dataset.edit, s.textContent));
        s.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); s.blur(); } });
      });
    }
  }

  function setPath(obj, path, value) {
    const keys = path.split('.');
    let o = obj;
    keys.slice(0, -1).forEach((k, i) => {
      const next = keys[i + 1];
      if (o[k] === undefined) o[k] = /^\d+$/.test(next) ? [] : {};
      o = o[k];
    });
    o[keys[keys.length - 1]] = value;
  }

  function getPath(obj, path) {
    return path.split('.').reduce((o, k) => (o == null ? undefined : o[k]), obj);
  }

  function flatten(obj, pre = '', out = {}) {
    Object.entries(obj || {}).forEach(([k, v]) => {
      const p = pre ? pre + '.' + k : k;
      if (v && typeof v === 'object') flatten(v, p, out); else out[p] = v;
    });
    return out;
  }

  window.FormaLabel = { render, setPath, getPath, flatten };
})();
