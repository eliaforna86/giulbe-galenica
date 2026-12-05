/* Forma — rendering etichetta galenica (anteprima, editor e stampa usano lo stesso codice) */
(function () {
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function field(path, value, cls = '') {
    return `<span data-edit="${path}" class="${cls}">${esc(value)}</span>`;
  }

  // ---- stili di layout (v4): classico (default, invariato), fascia, bicolore, cornice, minimal
  const STILI = ['classico', 'fascia', 'bicolore', 'cornice', 'minimal'];
  // colori: [principale (fascia), secondario (banda/colonna), testo su fascia, testo corpo, sfondo, avvertenze/scadenza]
  const PALETTE = {
    salvia: { nome: 'Salvia', c: ['#82B5A0', '#2A2F2D', '#FFFFFF', '#1F2422', '#FFFFFF', '#B4433A'] },
    bosco: { nome: 'Bosco', c: ['#1F4D3A', '#A8834A', '#FFFFFF', '#1B2420', '#FFFFFF', '#B4433A'] },
    ambra: { nome: 'Ambra', c: ['#C98A2E', '#3B2A1A', '#FFFFFF', '#2A2118', '#FFFDF8', '#A8321F'] },
    terracotta: { nome: 'Terracotta', c: ['#C0644A', '#3A2620', '#FFFFFF', '#2B201C', '#FFFCF8', '#9E2B25'] },
    ottanio: { nome: 'Ottanio', c: ['#1E6B73', '#0F3940', '#FFFFFF', '#142225', '#FFFFFF', '#C2412D'] },
    lavanda: { nome: 'Lavanda', c: ['#8A7BB8', '#3D3258', '#FFFFFF', '#231F2E', '#FFFFFF', '#B4433A'] },
    bn: { nome: 'Bianco e nero', c: ['#1A1A1A', '#1A1A1A', '#FFFFFF', '#111111', '#FFFFFF', '#111111'] },
  };
  const COLORI = ['colore_principale', 'colore_secondario', 'colore_testo_fascia', 'colore_testo', 'colore_sfondo', 'colore_avviso'];
  const PITTOGRAMMI = {
    mortaio: { nome: 'Mortaio', d: '<path d="M6.5 11.5h11"/><path d="M7.2 11.5a4.8 4.8 0 0 0 9.6 0"/><path d="M10 17.6h4"/><path d="M13.2 10.4l3.3-4.6"/><circle cx="16.9" cy="5.3" r=".9"/>' },
    foglia: { nome: 'Foglia', d: '<path d="M7 17c0-6 3.6-9.6 10-10 .2 6.6-3.6 10.2-10 10z"/><path d="M7 17l6-6"/>' },
    goccia: { nome: 'Goccia', d: '<path d="M12 5.5s4.6 5.1 4.6 8.2a4.6 4.6 0 0 1-9.2 0c0-3.1 4.6-8.2 4.6-8.2z"/><path d="M10.2 14.2a1.9 1.9 0 0 0 1.6 1.7"/>' },
    capsula: { nome: 'Capsula', d: '<g transform="rotate(-40 12 12)"><rect x="5.8" y="9.4" width="12.4" height="5.2" rx="2.6"/><path d="M12 9.4v5.2"/></g>' },
    crema: { nome: 'Crema', d: '<path d="M7.2 11h9.6v5.2a1.6 1.6 0 0 1-1.6 1.6H8.8a1.6 1.6 0 0 1-1.6-1.6z"/><path d="M8 8.2h8V11H8z"/><path d="M9.6 14.2c.8-.8 1.6.8 2.4 0s1.6.8 2.4 0"/>' },
  };
  const pitto = (k) => (PITTOGRAMMI[k] ? `<svg class="lb-picto" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.15" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10.6"/>${PITTOGRAMMI[k].d}</svg>` : '');
  const okColor = (v) => /^#[0-9a-fA-F]{6}$/.test(String(v || ''));
  const okLogo = (v) => /^data:image\/(png|jpeg|svg\+xml);base64,[A-Za-z0-9+/=]+$/.test(String(v || ''));
  function colori(cfg) {
    const pal = (PALETTE[cfg.palette] || PALETTE.salvia).c;
    const out = {};
    COLORI.forEach((k, i) => { out[k] = okColor(cfg[k]) ? cfg[k] : pal[i]; });
    return out;
  }
  const rgb = (hex) => { const n = parseInt(hex.slice(1), 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; };
  const lum = ([r, g, b]) => { const lin = (x) => { x /= 255; return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4); }; return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b); };
  const contrasto = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  // testo leggibile su un colore di fondo (bianco o quasi nero)
  function onColor(hex) { return lum(rgb(hex)) > 0.36 ? '#16181A' : '#FFFFFF'; }
  // variante del colore usabile come testo sullo sfondo (scurisce finché il contrasto è >= 3,6:1)
  function testoSu(hex, bg) {
    let c = rgb(hex); const b = rgb(bg);
    for (let i = 0; i < 20 && contrasto(c, b) < 3.6; i++) c = c.map((x) => Math.round(x * 0.9));
    return '#' + c.map((x) => x.toString(16).padStart(2, '0')).join('');
  }

  // corpo comune ai nuovi stili: composizione e campi FUI attivi (stesse data-edit del classico)
  function corpo(d, c, skip = {}) {
    const body = [];
    if (c.composizione && (d.composizione || []).length) {
      const righe = (d.composizione || []).map((r, i) =>
        `<span data-edit="composizione.${i}.nome">${esc(r.nome)}</span><span class="q" data-edit="composizione.${i}.quantita">${esc(r.quantita)}</span>`).join('');
      body.push(`<div class="lb-blk"><span class="lb-k">Composizione</span><div class="lb-comp">${righe}</div></div>`);
    }
    const kv = (key, label, path, val) => { if (c[key] && val && !skip[key]) body.push(`<div class="lb-blk"><span class="lb-k">${label}</span>${field(path, val)}</div>`); };
    kv('uso', 'Via', 'uso', d.uso);
    kv('posologia', 'Posologia', 'posologia', d.posologia);
    kv('modo_uso', 'Modo d\'uso', 'modo_uso', d.modo_uso);
    kv('avvertenze', 'Avvertenze', 'avvertenze', d.avvertenze);
    kv('conservazione', 'Conservazione', 'conservazione', d.conservazione);
    if (c.scadenza && d.scadenza && !skip.scadenza) body.push(`<div class="lb-blk lb-warn"><span class="lb-k">Da usare entro il</span>${field('scadenza', d.scadenza)}</div>`);
    const chi = [];
    if (c.paziente && d.paziente) chi.push(`Paz. ${field('paziente', d.paziente)}`);
    if (c.medico && d.medico) chi.push(`Prescr. ${field('medico', d.medico)}`);
    if (chi.length) body.push(`<div class="lb-blk lb-chi">${chi.join(' · ')}</div>`);
    return `<div class="lb-body">${body.join('')}</div>`;
  }

  function prezzoDet(c, p) {
    if (!c.prezzo_dettaglio) return '';
    const v = [`<span class="lb-pi">Mat. ${field('prezzo.materie', p.materie)}</span>`, `<span class="lb-pi">Onor. ${field('prezzo.onorario', p.onorario)}</span>`];
    if (p.supplementi && p.supplementi !== '€ 0,00') v.push(`<span class="lb-pi">Suppl. ${field('prezzo.supplementi', p.supplementi)}</span>`);
    if (p.recipiente && p.recipiente !== '€ 0,00') v.push(`<span class="lb-pi">Rec. ${field('prezzo.recipiente', p.recipiente)}</span>`);
    return `<div class="lb-pdet">${v.join(' · ')}</div>`;
  }

  function piede(d, c, cfg, opts, skip = {}) {
    const left = [];
    if (c.farmacista && d.farmacista) left.push(`<span>Farmacista: ${field('farmacista', d.farmacista)}</span>`);
    if (c.bambini) left.push(`<b>${esc(cfg.testo_bambini || 'Tenere fuori dalla portata dei bambini')}</b>`);
    if (c.qr) left.push(`<span class="mono">Cod. ${esc(opts.codice || ('FRM-' + String(d.numero || '').replace('/', '-')))}</span>`);
    const p = d.prezzo || {};
    const price = c.prezzo && !skip.prezzo ? `<div class="lb-price">${prezzoDet(c, p)}<b>${field('prezzo.totale', p.totale)}</b></div>` : '';
    return `<div class="lb-foot"><div class="lb-fl">${left.join('')}</div>${pitto(cfg.pittogramma)}${price}</div>`;
  }

  function sub(d, c, conForma = true) {
    return `${field('tipo', d.tipo)}${conForma && d.forma ? ' · ' + field('forma', d.forma) : ''}${c.quantita && d.quantita ? ' · ' + field('quantita', d.quantita) : ''}`;
  }

  function layoutStile(stile, d, c, cfg, opts, titolo) {
    const f = d.farmacia || {};
    const p = d.prezzo || {};
    const logo = okLogo(cfg.logo) ? `<img class="lb-logo" src="${cfg.logo}" alt="">` : '';
    const title = c.nome ? `<div class="lb-title" style="font-size:${titolo}pt">${field('nome', d.nome)}</div>` : '';
    const farm = c.intestazione ? `<b class="lb-fn">${field('farmacia.nome', f.nome)}</b><span class="lb-fa">${field('farmacia.indirizzo', f.indirizzo)}${f.telefono ? `<span class="lb-ft">Tel. ${field('farmacia.telefono', f.telefono)}</span>` : ''}</span>` : '';
    const banda = cfg.testo_banda ? esc(cfg.testo_banda) : (d.forma ? field('forma', d.forma) : field('tipo', d.tipo));
    const scad = c.scadenza && d.scadenza ? `<div class="lb-scad"><span>Da usare entro il</span><b>${field('scadenza', d.scadenza)}</b></div>` : '';
    if (stile === 'fascia') {
      const l = [], r = [];
      if (c.numero) l.push(`<span class="lb-mk">N.</span><b>${field('numero', d.numero)}</b>`);
      if (c.data) l.push(`<span class="lb-mk">Preparata il</span><b>${field('data', d.data)}</b>`);
      if (c.quantita && d.quantita) r.push(`<span class="lb-mk">Contenuto</span><b>${field('quantita', d.quantita)}</b>`);
      if (c.uso && d.uso) r.push(`<span class="lb-mk">Via</span><b>${field('uso', d.uso)}</b>`);
      return `<div class="lb-fx"><div class="lb-fx-l">${l.join('')}</div><div class="lb-fx-c">${logo}${farm}</div><div class="lb-fx-r">${r.join('')}</div></div>
        <div class="lb-rib"><span>${banda}</span></div>
        <div class="lb-hero"><div class="lb-sub">${field('tipo', d.tipo)}</div>${title}</div>
        ${corpo(d, c, { uso: true, scadenza: true })}
        <div class="lb-foot"><div class="lb-fl">${scad}${piedeSx(d, c, cfg, opts)}</div>${pitto(cfg.pittogramma)}${c.prezzo ? `<div class="lb-price">${prezzoDet(c, p)}<b>${field('prezzo.totale', p.totale)}</b></div>` : ''}</div>`;
    }
    if (stile === 'bicolore') {
      const dl = [];
      if (c.numero) dl.push(`<div><span class="lb-mk">N.</span><b class="mono">${field('numero', d.numero)}</b></div>`);
      if (c.data) dl.push(`<div><span class="lb-mk">Preparata il</span><b>${field('data', d.data)}</b></div>`);
      if (c.scadenza && d.scadenza) dl.push(`<div class="lb-sd"><span class="lb-mk">Da usare entro</span><b>${field('scadenza', d.scadenza)}</b></div>`);
      if (c.quantita && d.quantita) dl.push(`<div><span class="lb-mk">Contenuto</span><b>${field('quantita', d.quantita)}</b></div>`);
      const price = c.prezzo ? `<div class="lb-sp"><span class="lb-mk">Prezzo</span><b>${field('prezzo.totale', p.totale)}</b>${prezzoDet(c, p)}</div>` : '';
      return `<aside class="lb-side">${c.intestazione || logo ? `<div class="lb-sh">${logo}${farm}</div>` : ''}<div class="lb-dl">${dl.join('')}</div>${price}</aside>
        <div class="lb-main"><div class="lb-kick">${field('tipo', d.tipo)}${d.forma ? ' · ' + field('forma', d.forma) : ''}</div>${title}<i class="lb-rule"></i>
        ${corpo(d, c, { scadenza: true })}
        <div class="lb-foot"><div class="lb-fl">${piedeSx(d, c, cfg, opts)}</div>${pitto(cfg.pittogramma)}</div></div>`;
    }
    if (stile === 'cornice') {
      const num = `${c.numero ? `<b class="mono">N. ${field('numero', d.numero)}</b>` : ''}${c.data ? `<span>${field('data', d.data)}</span>` : ''}`;
      return `<div class="lb-head"><div class="lb-farm">${logo}<div>${farm}</div></div><div class="lb-num">${num}</div></div>
        <div class="lb-tband">${title}<div class="lb-sub">${sub(d, c)}</div></div>
        ${corpo(d, c, { scadenza: true })}
        <div class="lb-foot"><div class="lb-fl">${scad}${piedeSx(d, c, cfg, opts)}</div>${pitto(cfg.pittogramma)}${c.prezzo ? `<div class="lb-price">${prezzoDet(c, p)}<b>${field('prezzo.totale', p.totale)}</b></div>` : ''}</div>`;
    }
    // minimal
    const num = `${c.numero ? `<b>N. ${field('numero', d.numero)}</b>` : ''}${c.data ? `<span>${field('data', d.data)}</span>` : ''}`;
    return `<div class="lb-head"><div class="lb-farm">${logo}<div>${farm}</div></div><div class="lb-num">${num}</div></div>
      <div class="lb-hero"><div class="lb-kick">${sub(d, c)}</div>${title}</div>
      ${corpo(d, c, {})}
      ${piede(d, c, cfg, opts)}`;
  }

  function piedeSx(d, c, cfg, opts) {
    const left = [];
    const chi = [];
    if (c.farmacista && d.farmacista) chi.push(`Farmacista: ${field('farmacista', d.farmacista)}`);
    if (c.qr) chi.push(`<span class="mono">Cod. ${esc(opts.codice || ('FRM-' + String(d.numero || '').replace('/', '-')))}</span>`);
    if (chi.length) left.push(`<span>${chi.join(' · ')}</span>`);
    if (c.bambini) left.push(`<b>${esc(cfg.testo_bambini || 'Tenere fuori dalla portata dei bambini')}</b>`);
    return left.join('');
  }

  function render(el, dati, tpl, opts = {}) {
    const cfg = tpl.config || {};
    const stile = STILI.includes(cfg.stile) ? cfg.stile : 'classico';
    const c = Object.assign({}, cfg.campi || {});
    const w = Number(tpl.larghezza_mm || 90), h = Number(tpl.altezza_mm || 60);
    const font = Number(cfg.font_pt || 7.5), titolo = Number(cfg.titolo_pt || 11), m = Number(cfg.margine_mm ?? 3);
    const d = dati || {};
    const f = d.farmacia || {};
    const p = d.prezzo || {};
    const parts = [];

    if (c.intestazione || c.numero || c.data) {
      parts.push(`<div class="lb-head">${okLogo(cfg.logo) ? `<img class="lb-logo lb-logo-c" src="${cfg.logo}" alt="">` : ''}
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
    if (PITTOGRAMMI[cfg.pittogramma]) foot.push(pitto(cfg.pittogramma));
    if (c.prezzo) {
      const det = c.prezzo_dettaglio ? `<div style="opacity:.85">Mat. ${field('prezzo.materie', p.materie)} · Onor. ${field('prezzo.onorario', p.onorario)}${p.supplementi && p.supplementi !== '€ 0,00' ? ' · Suppl. ' + field('prezzo.supplementi', p.supplementi) : ''}${p.recipiente && p.recipiente !== '€ 0,00' ? ' · Rec. ' + field('prezzo.recipiente', p.recipiente) : ''}</div>` : '';
      foot.push(`<div class="lb-price">${det}<b>${field('prezzo.totale', p.totale)}</b></div>`);
    }
    parts.push(`<div class="lb-foot">${foot.join('')}</div>`);

    el.style.width = w + 'mm';
    el.style.height = h + 'mm';
    el.style.fontSize = font + 'pt';
    const VARS = ['--c1', '--c2', '--c1t', '--c2t', '--on1', '--on2', '--av', '--m'];
    if (stile === 'classico') {
      el.className = 'lbl' + (cfg.bordo ? ' bordo' : '') + (Number(cfg.colonne) === 2 ? ' cols2' : '') + (opts.editable ? ' editable' : '');
      el.style.color = cfg.accento || '#15171C';
      el.style.background = '';
      VARS.forEach((v) => el.style.removeProperty(v));
      el.innerHTML = `<div class="lb-in" style="padding:${m}mm">${parts.join('')}</div>`;
    } else {
      const k = colori(cfg);
      el.className = 'lbl lbx st-' + stile + (Number(cfg.colonne) === 2 ? ' cols2' : '') + (h > w * 1.05 ? ' alto' : '') + (opts.editable ? ' editable' : '');
      el.style.color = k.colore_testo;
      el.style.background = k.colore_sfondo;
      el.style.setProperty('--c1', k.colore_principale);
      el.style.setProperty('--c2', k.colore_secondario);
      el.style.setProperty('--c1t', testoSu(k.colore_principale, k.colore_sfondo));
      el.style.setProperty('--c2t', testoSu(k.colore_secondario, k.colore_sfondo));
      el.style.setProperty('--on1', k.colore_testo_fascia);
      el.style.setProperty('--on2', onColor(k.colore_secondario));
      el.style.setProperty('--av', k.colore_avviso);
      el.style.setProperty('--m', m + 'mm');
      el.innerHTML = `<div class="lb-in">${layoutStile(stile, d, c, cfg, opts, titolo)}</div>`;
    }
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

  window.FormaLabel = { render, setPath, getPath, flatten, STILI, PALETTE, PITTOGRAMMI, COLORI, pitto, onColor };
})();
