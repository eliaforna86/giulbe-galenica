/* Forma — editor preparazione: composizione, prezzo live, anteprima etichetta */
(function () {
  const { api, toast, euro, num, esc, debounce } = window.Forma;
  const INIT = window.__INIT || {};
  const $ = (id) => document.getElementById(id);
  let B = null;            // bootstrap: sostanze, forme, ...
  let rows = [];           // componenti
  let suppManuali = [];
  let costiExtra = [];     // id dei costi extra «a scelta» (Configurazione prezzi)
  let CE = [];             // elenco costi extra attivi della farmacia
  let lastPrice = null;
  let tariffaModo = 'auto';   // 'auto' = tariffa calcolata · 'manuale' = cifre inserite dall'operatore
  let validitaTouched = false;
  let acquosaTouched = false;
  let scadenzaTouched = false;
  let dirty = false;
  // magazzino (contenitori, operazioni tecnologiche, anagrafiche): /api/magazzino/bootstrap
  let M = { contenitori: [], operazioni: [], pazienti: [], medici: [], giacenze: {}, quarantena: {}, pericolosita: {}, ghs: {} };
  let conts = [];          // [{contenitore_id, quantita}]
  let ops = [];            // id operazioni tecnologiche
  let pazienteId = null;
  let medicoId = null;

  const UNITS = ['g', 'mg', 'mcg', 'ml', '%', 'gtt', 'UI', 'pz'];

  function norm(s) { return String(s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, ''); }

  // ---------------------------------------------------------- componenti
  function addRow(c = {}, focus = false) {
    rows.push({ nome: c.nome || '', sostanza_id: c.sostanza_id || null, quantita: c.quantita ?? '', unita: c.unita || defaultUnit(), qb: !!c.qb, lotto: c.lotto || '', lotto_id: c.lotto_id || '', perdita: c.perdita ? String(c.perdita) : '' });
    drawRows();
    if (focus) document.querySelector(`#comps tr:last-child .c-nome`)?.focus();
  }
  function defaultUnit() { const u = $('unita').value; return (u === 'ml' || u === 'g') ? u : 'g'; }

  function lotSelect(r) {
    const lots = (B.lotti && r.sostanza_id) ? (B.lotti[r.sostanza_id] || []) : [];
    if (!lots.length) return '';
    const d = (s) => s ? String(s).split('-').reverse().join('/') : '—';
    const s = B.sostanze.find((x) => x.id === r.sostanza_id);
    const u = s ? (s.unita || 'g') : 'g';   // unità della materia prima: g per polveri, ml per liquidi
    const disp = lots.reduce((a, l) => a + (+l.quantita_residua || 0), 0);
    const opts = `<option value="">Lotto: automatico (FIFO) · disp. ${num(disp)} ${u}</option>` + lots.map((l) =>
      `<option value="${l.id}" ${String(r.lotto_id) === String(l.id) ? 'selected' : ''}>Lotto n.${l.numero_interno || '—'}/${l.anno || ''} · residuo ${num(l.quantita_residua)} ${u} · scad. ${d(l.scadenza)}</option>`).join('');
    return `<select class="in c-lot" aria-label="Lotto" style="margin-top:5px;font-size:12px;padding:4px 8px">${opts}</select>`;
  }
  function drawFrasi() {
    const box = $('frasi-chips'); if (!box) return;
    const list = (B.frasi_rapide || []).map((f) => (typeof f === 'string' ? { t: f, cat: 'avvertenza' } : f));
    const grp = (cat) => list.filter((f) => f.cat === cat)
      .map((f) => `<button type="button" class="chip frase" data-frase="${esc(f.t)}" data-cat="${esc(f.cat)}">${esc(f.t)}</button>`).join('');
    const avv = grp('avvertenza'); const cons = grp('conservazione');
    box.innerHTML =
      (avv ? `<span class="frasi-grp"><span class="frasi-lbl">↳ in Avvertenze</span>${avv}</span>` : '')
      + (cons ? `<span class="frasi-grp"><span class="frasi-lbl">↳ in Conservazione</span>${cons}</span>` : '');
  }
  async function salvaFrase() {
    const inp = $('frase-nuova'); const testo = (inp.value || '').trim();
    if (!testo) return;
    try {
      const r = await api('/api/frasi-rapide', { method: 'POST', json: { testo } });
      if (r && r.frasi) { B.frasi_rapide = r.frasi; drawFrasi(); inp.value = ''; toast('Frase salvata nella libreria'); }
    } catch (e) { toast(e.message || 'Errore', 'err'); }
  }
  function giacText(r) {
    // avviso "non in giacenza" dal vivo: confronto la quantità richiesta con il disponibile,
    // solo quando l'unità del componente coincide con quella della sostanza (confronto affidabile).
    if (!r.sostanza_id || r.qb) return '';
    const s = B.sostanze.find((x) => x.id === r.sostanza_id); if (!s) return '';
    const su = s.unita || 'g';
    if ((r.unita || 'g') !== su) return '';
    const q0 = +String(r.quantita).replace(',', '.'); if (!q0 || q0 <= 0) return '';
    const nc = +$('n_confezioni').value || 1;     // consumo reale = quantità per confezione × N confezioni
    const q = q0 * nc;
    const disp = +s.giacenza || 0;
    if (q > disp + 1e-9) return `Giacenza insufficiente: servono ${num(q)} ${su}${nc > 1 ? ` (${num(q0)} × ${nc} conf.)` : ''}, disponibili ${num(disp)} ${su}`;
    return '';
  }
  // Anteprima dal vivo dello scarico FIFO: se il lotto aperto non basta, mostra come la quantità
  // viene divisa tra i lotti (dal più vecchio) e quali si esauriscono (chiusura automatica).
  function splitText(r) {
    if (!r.sostanza_id || r.qb) return '';
    const s = B.sostanze.find((x) => x.id === r.sostanza_id); if (!s) return '';
    const su = s.unita || 'g';
    if ((r.unita || 'g') !== su) return '';            // mostro solo quando le unità coincidono (preview affidabile)
    const q0 = +String(r.quantita).replace(',', '.'); if (!q0 || q0 <= 0) return '';
    const perd = +String(r.perdita || '').replace(',', '.') || 0;
    const nc = +$('n_confezioni').value || 1;
    let need = q0 * (1 + perd / 100) * nc;             // quantità realmente scaricata dal magazzino
    const lots = (B.lotti[r.sostanza_id] || []);
    if (lots.length < 1) return '';
    // ordine di scelta: il lotto scelto a mano va per primo, poi gli altri in ordine FIFO (come da bootstrap)
    const ordered = r.lotto_id ? [...lots].sort((a, b) => (String(a.id) === String(r.lotto_id) ? -1 : String(b.id) === String(r.lotto_id) ? 1 : 0)) : lots;
    let rem = need; const used = [];
    for (const l of ordered) {
      if (rem <= 1e-9) break;
      const res = +l.quantita_residua || 0;
      const take = Math.min(res, rem);
      if (take > 1e-9) { used.push({ l, take, close: take >= res - 1e-9 }); rem -= take; }
    }
    // niente da segnalare se basta un solo lotto senza esaurirlo
    if (used.length <= 1 && (!used[0] || !used[0].close)) return '';
    const parti = used.map((x) => `${num(x.take)} ${su} dal lotto n.${x.l.numero_interno || '—'}/${x.l.anno || ''}${x.close ? ' (si esaurisce → chiuso)' : ''}`);
    let txt = 'Scarico: ' + parti.join(' + ');
    if (rem > 1e-9) txt += ` · mancano ${num(rem)} ${su}`;
    return txt;
  }
  function updateGiacAll() {
    [...document.querySelectorAll('#comps tr')].forEach((tr) => {
      const r = rows[+tr.dataset.i]; if (!r) return;
      const el = tr.querySelector('.giac-warn'); if (el) { const t = giacText(r); el.textContent = t; el.hidden = !t; }
      const sp = tr.querySelector('.lot-split'); if (sp) { const t = splitText(r); sp.textContent = t; sp.hidden = !t; }
      const cv = tr.querySelector('.conv-hint'); if (cv) { const c = convText(r); cv.textContent = c; cv.hidden = !c; }
    });
    if (typeof syncScadenza === 'function') syncScadenza();   // la scadenza più breve dei lotti può cambiare → ricalcola il limite NBP
  }
  // Conversione peso↔volume (via densità) e gocce, mostrata dal vivo per i liquidi.
  // Convenzione Farmacopea: 1 ml ≈ 20 gocce (gtt). La densità è quella registrata sulla sostanza.
  const GTT_PER_ML = 20;
  function convText(r) {
    if (!r.sostanza_id || r.qb) return '';
    const s = B.sostanze.find((x) => x.id === r.sostanza_id); if (!s) return '';
    const dens = +s.densita || 0; if (!dens || dens <= 0) return '';
    const q = +String(r.quantita).replace(',', '.'); if (!q || q <= 0) return '';
    const u = r.unita || 'g';
    const toG = { g: 1, mg: 0.001, mcg: 0.000001, kg: 1000 };
    let ml = null, g = null;
    if (u in toG) { g = q * toG[u]; ml = g / dens; }
    else if (u === 'ml') { ml = q; g = q * dens; }
    else if (u === 'l') { ml = q * 1000; g = ml * dens; }
    else return '';
    if (ml === null) return '';
    const gtt = ml * GTT_PER_ML;
    // Mostro l'equivalente nell'altra unità + le gocce (densità ≠ 1 è il caso utile).
    const alt = (u in toG) ? `≈ ${num(ml)} ml` : `≈ ${num(g)} g`;
    return `${alt} · ≈ ${Math.round(gtt)} gtt (dens. ${num(dens)})`;
  }
  function drawRows() {
    const tb = $('comps');
    tb.innerHTML = rows.map((r, i) => `
      <tr class="comp-row" data-i="${i}">
        <td class="ac"><input class="in c-nome" value="${esc(r.nome)}" placeholder="Sostanza" autocomplete="off" aria-label="Sostanza ${i + 1}"><div class="ac-list" hidden></div>${lotSelect(r)}<div class="giac-warn" hidden></div><div class="lot-split" hidden></div><div class="conv-hint" hidden></div></td>
        <td><input class="in num c-q" value="${r.qb ? '' : esc(r.quantita === null ? '' : String(r.quantita).replace('.', ','))}" ${r.qb ? 'disabled placeholder="q.b."' : 'placeholder="0"'} inputmode="decimal" aria-label="Quantità"></td>
        <td><select class="in c-u" aria-label="Unità">${UNITS.map((u) => `<option ${u === r.unita ? 'selected' : ''}>${u}</option>`).join('')}</select></td>
        <td><input class="in num c-p" value="${esc(String(r.perdita || '').replace('.', ','))}" placeholder="0" inputmode="decimal" aria-label="Perdita % ${i + 1}" title="Eccesso di lavorazione: si pesa teorica × (1 + perdita%)"></td>
        <td style="text-align:center"><input type="checkbox" class="c-qb" ${r.qb ? 'checked' : ''} aria-label="Quanto basta" style="width:17px;height:17px;accent-color:var(--blue)"></td>
        <td class="r num c-cost" style="font-size:13px;color:var(--muted)">—</td>
        <td><button class="icon-btn c-del" type="button" aria-label="Rimuovi"><svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg></button></td>
      </tr>`).join('');
    updateCosts();
    updateGiacAll();
  }

  function rowEvents() {
    const tb = $('comps');
    tb.addEventListener('input', (e) => {
      const tr = e.target.closest('tr'); if (!tr) return;
      const r = rows[+tr.dataset.i];
      if (e.target.classList.contains('c-nome')) { r.nome = e.target.value; r.sostanza_id = null; showAc(e.target, tr); }
      if (e.target.classList.contains('c-q')) { r.quantita = e.target.value.replace(',', '.'); updateGiacAll(); }
      if (e.target.classList.contains('c-p')) { r.perdita = e.target.value.replace(',', '.'); updateGiacAll(); }
      change();
    });
    tb.addEventListener('change', (e) => {
      const tr = e.target.closest('tr'); if (!tr) return;
      const r = rows[+tr.dataset.i];
      if (e.target.classList.contains('c-u')) { r.unita = e.target.value; updateGiacAll(); }
      if (e.target.classList.contains('c-lot')) { r.lotto_id = e.target.value; updateGiacAll(); }
      if (e.target.classList.contains('c-qb')) { r.qb = e.target.checked; if (r.qb) r.quantita = ''; drawRows(); }
      change();
    });
    tb.addEventListener('click', (e) => {
      const del = e.target.closest('.c-del');
      if (del) { rows.splice(+del.closest('tr').dataset.i, 1); if (!rows.length) addRow(); drawRows(); change(); }
      const item = e.target.closest('.ac-item');
      if (item) pick(item.closest('tr'), +item.dataset.id);
    });
    tb.addEventListener('keydown', (e) => {
      if (!e.target.classList.contains('c-nome')) {
        if (e.key === 'Enter' && e.target.classList.contains('c-q')) { e.preventDefault(); const tr = e.target.closest('tr'); if (+tr.dataset.i === rows.length - 1) addRow({}, true); else tb.querySelector(`tr[data-i="${+tr.dataset.i + 1}"] .c-nome`)?.focus(); }
        return;
      }
      const tr = e.target.closest('tr'); const list = tr.querySelector('.ac-list');
      const items = [...list.querySelectorAll('.ac-item')];
      let on = items.findIndex((x) => x.classList.contains('on'));
      if (e.key === 'ArrowDown' && items.length) { e.preventDefault(); items[on]?.classList.remove('on'); items[(on + 1) % items.length].classList.add('on'); }
      else if (e.key === 'ArrowUp' && items.length) { e.preventDefault(); items[on]?.classList.remove('on'); items[(on - 1 + items.length) % items.length].classList.add('on'); }
      else if (e.key === 'Enter') { e.preventDefault(); const sel = items[on >= 0 ? on : 0]; if (sel && !list.hidden) pick(tr, +sel.dataset.id); else tr.querySelector('.c-q')?.focus(); }
      else if (e.key === 'Escape') list.hidden = true;
    });
    tb.addEventListener('focusout', (e) => { if (e.target.classList.contains('c-nome')) setTimeout(() => { const l = e.target.parentElement.querySelector('.ac-list'); if (l) l.hidden = true; }, 160); });
  }

  // giacenza di una sostanza (somma lotti attivi non scaduti), come la calcola il server
  function giacOf(s) { return M.giacenze[s.id] !== undefined ? M.giacenze[s.id] : (Object.keys(M.giacenze).length ? 0 : (+s.giacenza || 0)); }
  function showAc(input, tr) {
    const list = tr.querySelector('.ac-list');
    const qv = norm(input.value.trim());
    if (qv.length < 1) { list.hidden = true; return; }
    const match = B.sostanze.filter((s) => norm(s.nome).includes(qv) || (s.cas || '').includes(qv));
    // Si possono scegliere SOLO materie prime in giacenza (dato veritiero): le altre non compaiono.
    const hits = match.filter((s) => giacOf(s) > 0)
      .sort((a, b) => norm(a.nome).indexOf(qv) - norm(b.nome).indexOf(qv)).slice(0, 8);
    if (!hits.length) {
      const senzaStock = match.length ? `«${esc(match[0].nome)}» non è in giacenza: caricala a magazzino per poterla usare.`
        : `Non in banca dati.`;
      list.innerHTML = `<div class="ac-item" style="cursor:default;color:var(--muted)">${senzaStock} · <a href="/app/sostanze" target="_blank">magazzino</a></div>`;
      list.hidden = false; return;
    }
    list.innerHTML = hits.map((s, k) => {
      const i = norm(s.nome).indexOf(qv);
      const name = i >= 0 ? esc(s.nome.slice(0, i)) + '<mark>' + esc(s.nome.slice(i, i + qv.length)) + '</mark>' + esc(s.nome.slice(i + qv.length)) : esc(s.nome);
      const flags = (s.pericolosa ? ' <span class="tag tag-amber" style="padding:0 5px">P</span>' : '') + (s.stupefacente ? ' <span class="tag tag-red" style="padding:0 5px">S</span>' : '');
      const giac = giacOf(s);
      const qn = M.quarantena[s.id] ? ` · ${num(M.quarantena[s.id])} in quarantena` : '';
      return `<div class="ac-item ${k === 0 ? 'on' : ''}" data-id="${s.id}">${name}${flags}<small>${euro(s.prezzo_grammo).replace('€ ', '€')}/${esc(s.unita)} · ${num(giac)} ${esc(s.unita)}${qn}</small></div>`;
    }).join('');
    list.hidden = false;
  }

  function pick(tr, id) {
    const s = B.sostanze.find((x) => x.id === id); if (!s) return;
    const r = rows[+tr.dataset.i];
    r.nome = s.nome; r.sostanza_id = s.id;
    if (s.unita === 'ml' && r.unita === 'g' && !r.quantita) r.unita = 'ml';
    tr.querySelector('.c-nome').value = s.nome;
    tr.querySelector('.c-u').value = r.unita;
    tr.querySelector('.ac-list').hidden = true;
    r.lotto_id = '';  // nuova sostanza: torna al lotto automatico
    if (s.ruolo_tipico === 'eccipiente' && !rows.some((x) => x.qb) && +tr.dataset.i === rows.length - 1 && $('quantita').value) {
      r.qb = true; drawRows();
    } else { const idx = +tr.dataset.i; drawRows(); document.querySelector(`#comps tr[data-i="${idx}"] .c-q`)?.focus(); }
    change();
  }

  function updateCosts() {
    if (!lastPrice) return;
    const trs = [...document.querySelectorAll('#comps tr')];
    trs.forEach((tr, i) => {
      const r = rows[i];
      const c = (lastPrice.componenti || []).find((x) => x.nome === r.nome.trim());
      const cell = tr.querySelector('.c-cost');
      if (cell) cell.textContent = c && r.nome ? euro(c.costo) : '—';
      if (cell) cell.title = c ? [r.qb ? `q.b. = ${num(c.quantita)} ${c.unita}` : '', c.quantita_pesata ? `da pesare ${num(c.quantita_pesata)} ${c.unita} (perdita ${num(c.perdita)}%)` : ''].filter(Boolean).join(' · ') : '';
    });
    const tot = +($('quantita').value || '0').replace(',', '.');
    const u = $('unita').value;
    // stessa conversione del server (tariffa.quantita_in_unita_totale): %, mg, mcg… nell'unità del totale
    const MASSA = { g: 1, mg: 0.001, mcg: 0.000001, kg: 1000 }, VOL = { ml: 1, l: 1000, gtt: 0.05 };
    const inTot = (q, un) => un === u ? q : un === '%' ? q * tot / 100 : (MASSA[un] && MASSA[u]) ? q * MASSA[un] / MASSA[u] : (VOL[un] && VOL[u]) ? q * VOL[un] / VOL[u] : 0;
    const somma = rows.filter((r) => !r.qb && r.nome.trim()).reduce((a, r) => a + inTot(+String(r.quantita).replace(',', '.') || 0, r.unita), 0);
    $('somma').textContent = tot ? `Somma componenti: ${num(somma)} ${u} su ${num(tot)} ${u}${rows.some((r) => r.qb) ? ` · q.b. ${num(Math.max(tot - somma, 0))} ${u}` : ''}` : '';
    $('somma').style.color = tot && somma > tot ? 'var(--red)' : '';
  }

  // ---------------------------------------------------------- payload & prezzo
  function payload() {
    const v = (id) => $(id).value;
    const forma = B.forme.find((f) => String(f.id) === v('forma'));
    return {
      tipo: document.querySelector('input[name=tipo]:checked').value,
      nome: v('nome').trim(), forma_id: v('forma') || null, forma_nome: forma ? forma.nome : null,
      quantita: v('quantita').replace(',', '.'), unita: v('unita'), uso: v('uso'),
      data_preparazione: v('data_preparazione'), scadenza: v('scadenza'), validita_giorni: v('validita_giorni'),
      posologia: v('posologia'), modo_uso: v('modo_uso'), avvertenze: v('avvertenze'), conservazione: v('conservazione'),
      doping_manuale: $('doping_manuale') && $('doping_manuale').checked ? 1 : 0,
      acquosa: $('acquosa') && $('acquosa').checked ? 1 : 0,
      paziente: v('paziente'), medico: v('medico'), ricetta: v('ricetta'), controllore: v('controllore'), note: v('note'),
      tariffa_modo: tariffaModo,
      tariffa_manuale: tariffaModo === 'manuale' ? manualDati() : null,
      componenti: rows.filter((r) => r.nome.trim()).map((r) => ({ ...r, nome: r.nome.trim() })),
      supplementi_manuali: suppManuali, costi_extra: costiExtra.slice(), template_id: v('tpl') || null,
      paziente_id: pazienteId, medico_id: medicoId, data_ricetta: v('data_ricetta'), data_consegna: v('data_consegna'),
      n_confezioni: v('n_confezioni') || 1,
      tn_operazioni: ($('tn_operazioni') ? $('tn_operazioni').value.trim() : ''),
      contenitori: conts.filter((c) => c.contenitore_id && +c.quantita > 0).map((c) => ({ contenitore_id: +c.contenitore_id, quantita: +c.quantita })),
      operazioni: ops.slice(),
      formula_id: (new URLSearchParams(location.search)).get('formula'),
      ...simFlags(),
    };
  }

  // ---------------------------------------------------------- simulazione lavorazione (come Magistra)
  function lavPayload() {
    const out = {};
    document.querySelectorAll('#sim-lav .lav-f').forEach((el) => { out[el.dataset.k] = el.value; });
    return out;
  }
  function simFlags() {
    if (!$('sim-lav')) return {};
    const out = { lavorazione: lavPayload() };
    const chk = (id) => { const el = $(id); return el ? el.checked : true; };
    if ($('sim-registra')) {
      out.scarica_magazzino = chk('sim-scarica-magazzino');
      out.scarica_contenitori = chk('sim-scarica-contenitori');
      out.registra = chk('sim-registra');
    }
    return out;
  }
  function simSync() {
    const reg = $('sim-registra'); if (!reg) return;
    $('sim-nota').hidden = reg.checked;
    $('sim-num').textContent = reg.checked ? INIT.prossimo : 'bozza';
    ['sim-scarica-magazzino', 'sim-scarica-contenitori'].forEach((id) => { const el = $(id); el.disabled = !reg.checked; el.closest('label').style.opacity = reg.checked ? '' : '.5'; });
  }
  async function caricaLavorazione() {
    if (!INIT.prep_id || !$('sim-lav')) return;
    try {
      const r = await api(`/api/preparazioni/${INIT.prep_id}/lavorazione`);
      if (!r || !r.lavorazione) return;
      document.querySelectorAll('#sim-lav .lav-f').forEach((el) => { const v = r.lavorazione[el.dataset.k]; if (v !== undefined && v !== null) el.value = v; });
      $('sim-proc-txt').textContent = $('sim-lav').querySelector('[data-k=procedura]').value;
    } catch (_) { /* preparazione senza controlli salvati: restano i predefiniti */ }
  }
  function esegui() {
    const st = (id) => !!($(id) && $(id).checked);
    return save(st('sim-stampa-etichetta'), { stampe: { foglio: st('sim-stampa-foglio'), scheda: st('sim-stampa-scheda') } });
  }

  const mnum = (id) => { const el = $(id); return el ? (parseFloat(String(el.value || '0').replace(',', '.')) || 0) : 0; };
  const mfmt = (x) => (Math.round((+x || 0) * 100) / 100).toFixed(2).replace('.', ',');
  function manualDati() {
    return { materie: mnum('m-materie'), onorario: mnum('m-onorario'), supplementi: mnum('m-supplementi'),
      recipiente: mnum('m-recipiente'), extra: mnum('m-extra'), totale: mnum('m-totale') };
  }
  function manualRes() {
    const d = manualDati();
    const iva = +(B.parametri.iva) || 10, incl = B.parametri.iva_inclusa === '1';
    let tot = d.totale, imp = incl ? tot / (1 + iva / 100) : tot;
    if (!incl) tot = imp * (1 + iva / 100);
    const r2 = (x) => Math.round(x * 100) / 100;
    const righe = [['Sostanze', d.materie, 'materia'], ['Onorario', d.onorario, 'onorario'], ['Supplementi', d.supplementi, 'supplemento'],
      ['Recipiente', d.recipiente, 'recipiente'], ['Altri costi', d.extra, 'extra']]
      .filter(([, v]) => v).map(([voce, v, tipo]) => ({ voce, dettaglio: 'inserito a mano', importo: r2(v), tipo }));
    return { materie: d.materie, onorario: d.onorario, operazioni: 0, supplementi: d.supplementi, recipiente: d.recipiente,
      extra: d.extra, totale: r2(tot), imponibile: r2(imp), iva: r2(tot - imp), righe,
      avvisi: ['Tariffa inserita manualmente.'], n_confezioni: +($('n_confezioni').value || 1), modo: 'manuale' };
  }
  function setTariffaModo(modo, prefill) {
    tariffaModo = modo === 'manuale' ? 'manuale' : 'auto';
    const man = tariffaModo === 'manuale';
    if ($('manual-box')) $('manual-box').hidden = !man;
    if ($('auto-box')) $('auto-box').hidden = man;
    const r = document.querySelector(`input[name=tariffa_modo][value=${tariffaModo}]`); if (r) r.checked = true;
    if (man && prefill && lastPrice) {
      $('m-materie').value = mfmt(lastPrice.materie); $('m-onorario').value = mfmt((lastPrice.onorario || 0) + (lastPrice.operazioni || 0));
      $('m-supplementi').value = mfmt(lastPrice.supplementi); $('m-recipiente').value = mfmt(lastPrice.recipiente);
      $('m-extra').value = mfmt(lastPrice.extra); $('m-totale').value = mfmt(lastPrice.totale);
    }
    refreshPrice();
  }

  const refreshPrice = debounce(async () => {
    try {
      const res = tariffaModo === 'manuale' ? manualRes() : await api('/api/prezzo', { method: 'POST', json: payload() });
      lastPrice = res;
      const tot = $('tot');
      const txt = euro(res.totale);
      if (tot.textContent !== txt) { tot.textContent = txt; tot.classList.remove('flashnum'); void tot.offsetWidth; tot.classList.add('flashnum'); }
      const onorTot = (res.onorario || 0) + (res.operazioni || 0);
      const parts = [res.materie, onorTot, res.supplementi, res.recipiente];
      const sum = parts.reduce((a, b) => a + b, 0) || 1;
      [...$('bar').children].forEach((el, i) => { el.style.width = (parts[i] / sum * 100) + '%'; });
      $('l-mat').textContent = euro(res.materie); $('l-on').textContent = euro(onorTot);
      drawRiepilogo(res);
      $('l-sup').textContent = euro(res.supplementi); $('l-rec').textContent = euro(res.recipiente);
      $('lines').innerHTML = res.righe.map((r) => `<div class="pl"><span>${esc(r.voce)}</span><small>${esc(r.dettaglio)}</small><span class="a">${euro(r.importo)}</span></div>`).join('')
        + `<div class="pl"><span><b>Totale</b></span><small>imponibile ${euro(res.imponibile)} · IVA ${euro(res.iva)}</small><span class="a"><b>${euro(res.totale)}</b></span></div>`;
      $('alerts').innerHTML = (res.avvisi || []).map((a) => `<div class="alert attenzione">${esc(a)}</div>`).join('');
      updateCosts();
      drawLabel();
      if (window.GiulbeAvvisi && typeof window.GiulbeAvvisi.aggiorna === 'function') window.GiulbeAvvisi.aggiorna(payload(), res);
    } catch (e) { $('alerts').innerHTML = `<div class="alert errore">${esc(e.message)}</div>`; }
  }, 180);

  function change() { dirty = true; refreshPrice(); drawLabel(); drawGhs(); }

  // ---------------------------------------------------------- riepilogo prezzo (come Magistra)
  // dettaglio "da cosa è composto" per una voce del riepilogo (hover): prende le righe del motore del/i tipo/i indicato/i
  function comp(res, tipi) {
    const righe = (res.righe || []).filter((x) => tipi.includes(x.tipo));
    if (!righe.length) return '';
    const n = res.n_confezioni > 1 ? ` (× ${res.n_confezioni} conf.)` : '';
    return righe.map((x) => `• ${x.voce}${x.dettaglio ? ' — ' + x.dettaglio : ''}: ${euro(x.importo)}`).join('\n') + n;
  }
  function drawRiepilogo(res) {
    const iva = B.parametri.iva_inclusa === '1' ? `IVA ${B.parametri.iva}% (inclusa)` : `IVA ${B.parametri.iva}%`;
    // ogni voce: [etichetta, importo, tipi-delle-righe-che-la-compongono]
    const r = [['Sostanze', res.materie, ['materia']], ['Contenitore', res.recipiente, ['recipiente']],
      [res.operazioni ? 'Onorario + operazioni' : 'Onorario', (res.onorario || 0) + (res.operazioni || 0), ['onorario', 'operazione']],
      ['Supplementi', res.supplementi, ['supplemento']], ...(res.extra ? [['Altri costi', res.extra, ['extra']]] : []), [iva, res.iva, []]];
    const cell = (k, v, tipi, bold) => {
      const t = comp(res, tipi || []);
      const tip = t ? ` title="${esc(k)}:\n${esc(t)}" style="cursor:help;letter-spacing:0;text-transform:none;font-size:13px${bold ? ';color:var(--ink);font-weight:700' : ''}"`
        : ` style="letter-spacing:0;text-transform:none;font-size:13px${bold ? ';color:var(--ink);font-weight:700' : ''}"`;
      return `<dt${tip}>${esc(k)}${t ? ' <span class="muted" style="font-weight:400">ⓘ</span>' : ''}</dt>`
        + `<dd class="num" style="text-align:right${bold ? ';font-weight:700' : ''}"${t ? ` title="${esc(k)}:\n${esc(t)}"` : ''}>${euro(v)}</dd>`;
    };
    $('riepilogo').innerHTML = r.map(([k, v, tipi]) => cell(k, v, tipi, false)).join('')
      + cell(`Totale${res.n_confezioni > 1 ? ` · ${res.n_confezioni} conf.` : ''}`, res.totale, [], true);
  }

  // ---------------------------------------------------------- pericolosità dei componenti (pittogrammi GHS)
  function drawGhs() {
    const box = $('ghs-comp'); if (!box) return;
    const codici = new Set(); const frasi = [];
    rows.forEach((r) => { const id = r.sostanza_id || (B.sostanze.find((x) => norm(x.nome) === norm(r.nome)) || {}).id; const p = id && M.pericolosita[id];
      if (p) { p.pittogrammi.forEach((c) => codici.add(c)); if (p.frasi_h) frasi.push(p.frasi_h); } });
    box.hidden = !codici.size && !frasi.length;
    box.innerHTML = `<span class="muted" style="font-size:12.5px">Pericolosità dei componenti</span>` + [...codici].sort().map((c) => `<img src="/app/ghs/${c}.svg" width="30" height="30" alt="${c}" title="${c} · ${esc(M.ghs[c] || '')}">`).join('')
      + (frasi.length ? `<span class="mono muted" style="font-size:12px">${esc([...new Set(frasi.join(' ').split(/\s+/))].join(' '))}</span>` : '');
  }

  // ---------------------------------------------------------- contenitori e operazioni
  function drawConts() {
    const opts = (sel) => '<option value="">— Scegli contenitore —</option>' + M.contenitori.map((c) => `<option value="${c.id}" ${String(c.id) === String(sel) ? 'selected' : ''}>${esc(c.nome)} · ${euro(c.prezzo)} · giac. ${num(c.giacenza)}</option>`).join('');
    $('conts').innerHTML = conts.map((c, i) => `<div class="row cont-row" data-i="${i}" style="gap:8px;flex-wrap:nowrap">
        <select class="in ct-id" aria-label="Contenitore ${i + 1}" style="flex:1">${opts(c.contenitore_id)}</select>
        <input class="in num ct-q" value="${esc(String(c.quantita).replace('.', ','))}" inputmode="decimal" aria-label="Quantità contenitore ${i + 1}" style="width:90px">
        <button class="icon-btn ct-del" type="button" aria-label="Rimuovi contenitore"><svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg></button></div>`).join('')
      || '<div class="muted" style="font-size:13px">Nessun contenitore scelto: si usa il recipiente fisso della forma farmaceutica.</div>';
  }
  function suggerisciContenitore() {
    // proposta in base a forma e quantità per confezione (vasetto/flacone della capacità giusta)
    const f = B.forme.find((x) => String(x.id) === $('forma').value);
    const q = +($('quantita').value || '0').replace(',', '.');
    const tipi = !f ? [] : /capsul/i.test(f.nome) ? ['barattolo'] : /lozione|soluzione|sospensione|sciroppo|colliro/i.test(f.nome) ? ['flacone'] : ['vasetto', 'tubetto'];
    const cand = M.contenitori.filter((c) => tipi.includes(c.tipo) && (!q || !c.capacita || c.capacita >= q)).sort((a, b) => (a.capacita || 0) - (b.capacita || 0));
    return cand[0] || M.contenitori[0];
  }
  function obbligCodes() {
    const f = B.forme.find((x) => String(x.id) === $('forma').value);
    return (f && f.operazioni_obblig ? String(f.operazioni_obblig).split(',') : []).map((s) => s.trim()).filter(Boolean);
  }
  function consigCodes() {
    const f = B.forme.find((x) => String(x.id) === $('forma').value);
    return (f && f.operazioni_consig ? String(f.operazioni_consig).split(',') : []).map((s) => s.trim()).filter(Boolean);
  }
  function drawOps() {
    // come Magistra: NON preseleziona nulla. Mette le obbligatorie (asterisco) per prime, poi le
    // consigliate, poi le altre; l'operatore resta libero di scegliere. Colore solo sul bordo.
    const req = obbligCodes(), cons = consigCodes();
    const rank = (o) => {
      if (o.codice && req.includes(o.codice)) return [0, req.indexOf(o.codice)];
      if (o.codice && cons.includes(o.codice)) return [1, cons.indexOf(o.codice)];
      return [2, 0];
    };
    const ordinate = M.operazioni.map((o, i) => ({ o, i })).sort((a, b) => {
      const ra = rank(a.o), rb = rank(b.o);
      return ra[0] - rb[0] || ra[1] - rb[1] || a.i - b.i;
    }).map((x) => x.o);
    $('ops').innerHTML = ordinate.map((o) => {
      const isReq = o.codice && req.includes(o.codice);
      const isCons = !isReq && o.codice && cons.includes(o.codice);
      const cls = isReq ? ' req' : isCons ? ' cons' : '';
      const tip = isReq ? ' title="Obbligatoria per questa forma"' : isCons ? ' title="Consigliata per questa forma"' : '';
      const mark = isReq ? ' *' : isCons ? ' ◦' : '';
      return `<button type="button" class="chip ${ops.includes(o.id) ? 'on' : ''}${cls}" data-op="${o.id}" aria-pressed="${ops.includes(o.id)}"${tip}>${esc(o.nome)}${mark}${o.onorario ? ` · +${euro(o.onorario)}` : ''}</button>`;
    }).join('')
      || '<span class="muted" style="font-size:13px">Nessuna operazione configurata (Contenitori e lavorazioni).</span>';
  }
  // ---------------------------------------------------------- paziente / medico da anagrafica
  function anagAc(inputId, listId, elenco, onPick, sub) {
    const inp = $(inputId), list = $(listId);
    const show = () => {
      const qv = norm(inp.value.trim());
      const hits = (qv ? elenco().filter((a) => norm(a.nome).includes(qv)) : elenco()).slice(0, 8);
      const nuovo = inp.value.trim() && !elenco().some((a) => norm(a.nome) === qv);
      list.innerHTML = hits.map((a, k) => `<div class="ac-item ${k === 0 ? 'on' : ''}" data-id="${a.id}">${esc(a.nome)}<small>${esc(sub(a))}</small></div>`).join('')
        + (nuovo ? `<div class="ac-item" style="cursor:default;color:var(--muted)">Nuovo: «${esc(inp.value.trim())}» sarà aggiunto all'anagrafica</div>` : '');
      list.hidden = !list.innerHTML || document.activeElement !== inp;
    };
    inp.addEventListener('input', () => { onPick(null, true); show(); });
    inp.addEventListener('focus', show);
    inp.addEventListener('blur', () => setTimeout(() => { list.hidden = true; }, 160));
    inp.addEventListener('keydown', (e) => {
      const items = [...list.querySelectorAll('.ac-item[data-id]')]; let on = items.findIndex((x) => x.classList.contains('on'));
      if (e.key === 'ArrowDown' && items.length) { e.preventDefault(); items[on]?.classList.remove('on'); items[(on + 1) % items.length].classList.add('on'); }
      else if (e.key === 'ArrowUp' && items.length) { e.preventDefault(); items[on]?.classList.remove('on'); items[(on - 1 + items.length) % items.length].classList.add('on'); }
      else if (e.key === 'Enter' && !list.hidden && items.length) { e.preventDefault(); const it = items[on >= 0 ? on : 0]; pickIt(+it.dataset.id); }
      else if (e.key === 'Escape') list.hidden = true;
    });
    const pickIt = (id) => { const a = elenco().find((x) => x.id === id); if (!a) return; inp.value = a.nome; onPick(a); list.hidden = true; change(); };
    list.addEventListener('mousedown', (e) => { const it = e.target.closest('.ac-item[data-id]'); if (it) { e.preventDefault(); pickIt(+it.dataset.id); } });
  }
  function avvisoPaziente(a) {
    const box = $('paz-alert');
    if (a && a.allergie) { box.hidden = false; box.innerHTML = `<div class="alert attenzione">Allergie / intolleranze di ${esc(a.nome)}: <b>${esc(a.allergie)}</b>. Verifica i componenti.</div>`; }
    else { box.hidden = true; box.innerHTML = ''; }
  }

  // ---------------------------------------------------------- etichetta (anteprima)
  function fmtDate(iso) { if (!iso) return ''; const [y, m, d] = iso.split('-'); return `${d}/${m}/${y}`; }
  const USO = { esterno: 'Uso esterno', interno: 'Uso interno (orale)', rettale: 'Uso rettale', vaginale: 'Uso vaginale', oftalmico: 'Uso oftalmico', veterinario: 'Uso veterinario' };

  function labelData() {
    const p = payload();
    const f = B.farmacia;
    const ind = [f.indirizzo, [f.cap, f.citta, f.provincia ? `(${String(f.provincia).toUpperCase()})` : ''].filter(Boolean).join(' ')].filter(Boolean).join(', ');
    return {
      farmacia: { nome: f.nome, indirizzo: ind || 'Indirizzo della farmacia', telefono: f.telefono || '' },
      numero: INIT.prossimo, data: fmtDate(p.data_preparazione), nome: p.nome || 'Nome preparazione',
      tipo: p.tipo === 'magistrale' ? 'Preparazione magistrale' : 'Preparazione officinale',
      forma: p.forma_nome || '', quantita: p.quantita ? `${num(p.quantita)} ${p.unita}` : '',
      composizione: p.componenti.map((c) => ({ nome: c.nome, quantita: c.qb ? `q.b. a ${num(p.quantita)} ${p.unita}` : `${num(c.quantita)} ${c.unita}` })),
      posologia: p.posologia, modo_uso: p.modo_uso, uso: USO[p.uso] || '', avvertenze: p.avvertenze, conservazione: p.conservazione,
      scadenza: fmtDate(p.scadenza), paziente: p.paziente, medico: p.medico, farmacista: B.operatore,
      prezzo: lastPrice ? { totale: euro(lastPrice.totale), materie: euro(lastPrice.materie), onorario: euro(lastPrice.onorario), supplementi: euro(lastPrice.supplementi), recipiente: euro(lastPrice.recipiente) } : {},
    };
  }

  function drawLabel() {
    if (!B) return;
    const t = B.templates.find((x) => String(x.id) === $('tpl').value) || B.templates[0];
    if (!t) return;
    const stage = $('lbl').parentElement;
    const mmToPx = 3.78;
    const scale = Math.min(1, (stage.clientWidth - 40) / (t.larghezza_mm * mmToPx));
    FormaLabel.render($('lbl'), labelData(), { ...t, config: JSON.parse(t.config_json) }, { scale });
    $('lbl').parentElement.style.minHeight = (t.altezza_mm * mmToPx * scale + 56) + 'px';
  }

  // ---------------------------------------------------------- scadenza / validità (regola NBP)
  function scadenzaMinimaComp() {
    // giorni mancanti alla scadenza più breve tra i lotti dei componenti usati (null se ignota)
    const d0 = $('data_preparazione').value; if (!d0) return null;
    const base = new Date(d0 + 'T12:00:00');
    let best = null;
    rows.forEach((r) => {
      if (!r.sostanza_id || r.qb) return;
      const lots = (B.lotti[r.sostanza_id] || []);
      let lot = r.lotto_id ? lots.find((l) => String(l.id) === String(r.lotto_id)) : null;
      if (!lot) lot = lots.find((l) => l.scadenza);   // FIFO: primo lotto con scadenza (già ordinati)
      if (lot && lot.scadenza) {
        const g = Math.round((new Date(lot.scadenza + 'T12:00:00') - base) / 86400000);
        if (g > 0 && (best === null || g < best)) best = g;
      }
    });
    return best;
  }
  function maxValiditaNBP() {
    // Manuale preparazioni galeniche cap.10: acquose 30 gg; solide/non acquose/alcol≥25% = 25% della
    // scadenza più breve dei componenti, comunque ≤ 6 mesi (180 gg).
    if ($('acquosa') && $('acquosa').checked) return 30;
    const gmin = scadenzaMinimaComp();
    if (gmin && gmin > 0) return Math.max(0, Math.min(Math.floor(gmin * 0.25), 180));
    return 180;
  }
  function syncScadenza() {
    const dIn = $('validita_giorni');
    const d = $('data_preparazione').value;
    const max = maxValiditaNBP();
    let g = +dIn.value;
    let limitata = false;
    if (g && g > max) { g = max; dIn.value = max; limitata = true; }
    if (!g && !dIn.value) g = max;                 // campo vuoto: propone il massimo consentito
    if (g && d && !scadenzaTouched) {
      const dt = new Date(d + 'T12:00:00'); dt.setDate(dt.getDate() + g);
      $('scadenza').value = dt.toISOString().slice(0, 10);
    }
    const w = $('validita-warn');
    if (w) {
      const acq = $('acquosa') && $('acquosa').checked;
      if (limitata) w.textContent = `⚠ Validità limitata a ${max} giorni (regola NBP) · data limite ${$('scadenza').value || '—'}`;
      else w.textContent = acq ? 'Formulazione acquosa: max 30 giorni (NBP)' : `Max ${max} giorni (NBP: 25% della scadenza più breve delle materie prime, ≤ 6 mesi)`;
      w.style.color = limitata ? '#c0392b' : 'var(--muted)';
      w.hidden = false;
    }
  }

  function onForma() {
    const f = B.forme.find((x) => String(x.id) === $('forma').value);
    if (!f) return;
    if (!$('quantita').value) $('quantita').value = num(f.quantita_base).replace('.', '');
    const u = f.unita === 'cps' || f.unita === 'n' ? f.unita : f.unita;
    $('unita').value = [...$('unita').options].some((o) => o.value === u) ? u : 'g';
    if (f.uso) $('uso').value = f.uso;
    // default formulazione acquosa: forme liquide acquose → acquosa (30 gg); l'operatore la cambia se alcolica/non acquosa
    if ($('acquosa') && !acquosaTouched) {
      $('acquosa').checked = /liquid|soluzion|sciropp|lozion|collir|gocce|sospension|oftalmica liquida|sciacqu/i.test(f.nome) && !/alcol|tintura|estratto|olio|olii|oleos/i.test(f.nome);
    }
    if (!validitaTouched && f.validita_giorni) { $('validita_giorni').value = f.validita_giorni; }
    syncScadenza();
    if (/colliro/i.test(f.nome)) toast('Le preparazioni oftalmiche richiedono allestimento sterile (NBP integrali).', 'err');
    drawOps();   // non preseleziona nulla: solo riordino (obbligatorie prima) e asterischi
    change();
  }

  // ---------------------------------------------------------- salvataggio
  async function save(print, opts) {
    const p = payload();
    // Avvisi di compilazione (modulo avvisi.js): chiede conferma o blocca gli errori gravi
    if (window.GiulbeAvvisi && typeof window.GiulbeAvvisi.conferma === 'function') {
      const ok = await window.GiulbeAvvisi.conferma(p, { fase: print ? 'stampa' : 'salvataggio', prep_id: INIT.prep_id || null });
      if (!ok) return;
    }
    if (INIT.prep_id) {
      const dlg = $('dlg-motivo');
      $('motivo').value = '';
      dlg.showModal();
      dlg.onclose = async () => {
        if (dlg.returnValue !== 'ok') return;
        const motivo = $('motivo').value.trim();
        if (!motivo) { toast('Serve il motivo della correzione', 'err'); return; }
        try {
          const r = await api(`/api/preparazioni/${INIT.prep_id}`, { method: 'PUT', json: { ...p, motivo } });
          dirty = false;
          (r.avvisi || []).forEach((a) => toast(a));
          location.href = r.url + '?salvato=correzione';
        } catch (e) { toast(e.message, 'err'); }
      };
      return;
    }
    const btns = [$('btn-save'), $('btn-save-print'), $('btn-esegui')].filter(Boolean);
    btns.forEach((b) => b.disabled = true);
    try {
      const r = await api('/api/preparazioni', { method: 'POST', json: p });
      dirty = false;
      sessionStorage.setItem('forma_avvisi', JSON.stringify(r.avvisi || []));
      let dest = r.url + (print ? '?stampa=1' : '?salvato=1');
      const stampe = opts && opts.stampe;
      if (stampe && (stampe.foglio || stampe.scheda)) {
        // foglio di lavorazione e/o scheda tecnica in un'unica finestra (un solo popup, stampa automatica)
        const u = `${r.url}/stampe?foglio=${stampe.foglio ? 1 : 0}&scheda=${stampe.scheda ? 1 : 0}&auto=1`;
        const w = window.open(u, '_blank');
        if (!w) dest = u + (print ? '&poi=etichetta' : '');  // popup bloccato: si apre qui, poi «Continua: stampa etichetta»
      }
      location.href = dest;
    } catch (e) {
      toast(e.message, 'err');
      btns.forEach((b) => b.disabled = false);
    }
  }

  // ---------------------------------------------------------- AI / regole
  async function suggest() {
    const btn = $('btn-suggest'); btn.disabled = true;
    try {
      const r = await api('/api/ai/suggerisci', { method: 'POST', json: payload() });
      let saltati = 0;
      const fill = (id, v) => { if (!v) return; if (!$(id).value.trim()) $(id).value = v; else if ($(id).value.trim() !== v) saltati++; };
      fill('avvertenze', r.avvertenze); fill('conservazione', r.conservazione);
      if (r.validita_giorni && !$('validita_giorni').value) { $('validita_giorni').value = r.validita_giorni; syncScadenza(); }
      toast((r.fonte === 'ai' ? 'Suggerimenti dell\'assistente AI' : 'Suggerimenti da regole interne') + ': verificali prima di stampare.' + (saltati ? ' I campi già compilati non sono stati toccati.' : ''));
      change();
    } catch (e) { toast(e.message, 'err'); } finally { btn.disabled = false; }
  }

  async function check() {
    try {
      const r = await api('/api/ai/controlla', { method: 'POST', json: payload() });
      $('check-out').innerHTML = r.avvisi.map((a) => `<div class="alert ${a.livello}">${esc(a.testo)}</div>`).join('');
      $('check-src').textContent = r.fonte === 'regole' ? 'Controlli formali automatici. Con la chiave AI si aggiungono controlli su compatibilità e stabilità.' : 'Controlli formali + assistente AI. La valutazione finale spetta al farmacista.';
      $('dlg-check').showModal();
    } catch (e) { toast(e.message, 'err'); }
  }


  async function toFormulario() {
    const p = payload();
    if (!p.nome || !p.componenti.length) { toast('Servono nome e componenti', 'err'); return; }
    try { await api('/api/formulario', { method: 'POST', json: p }); toast('Salvata nel formulario: la ritrovi in un clic.'); }
    catch (e) { toast(e.message, 'err'); }
  }

  // ---------------------------------------------------------- init
  async function init() {
    const [b, m] = await Promise.all([api('/api/bootstrap'), api('/api/magazzino/bootstrap').catch(() => null)]);
    B = b; if (m) M = m;
    $('forma').innerHTML = '<option value="">— Scegli —</option>' + B.forme.map((f) => `<option value="${f.id}">${esc(f.nome)}</option>`).join('');
    $('tpl').innerHTML = B.templates.map((t) => `<option value="${t.id}">${esc(t.nome)}${t.utente_id ? ' · mio' : ''}</option>`).join('');
    $('supp').innerHTML = B.supplementi.filter((s) => s.condizione === 'manuale').map((s) => `<button type="button" class="chip" data-c="${esc(s.codice)}">${esc(s.descrizione)} · ${euro(s.importo)}</button>`).join('')
      + B.supplementi.filter((s) => s.condizione !== 'manuale').map((s) => `<span class="chip" style="cursor:default;opacity:.7" title="Applicato in automatico">${esc(s.descrizione)} · auto</span>`).join('');
    $('iva-tag').textContent = B.parametri.iva_inclusa === '1' ? `IVA ${B.parametri.iva}% inclusa` : `+ IVA ${B.parametri.iva}%`;
    const I = INIT.iniziale || {};
    $('data_preparazione').value = (I.data_preparazione || INIT.oggi).slice(0, 10);
    ['nome', 'quantita', 'posologia', 'modo_uso', 'avvertenze', 'conservazione', 'paziente', 'medico', 'ricetta', 'controllore', 'note'].forEach((k) => { if (I[k] !== undefined && I[k] !== null) $(k).value = k === 'quantita' ? String(I[k]).replace('.', ',') : I[k]; });
    if (I.unita) $('unita').value = I.unita;
    if (I.uso) $('uso').value = I.uso;
    if (I.forma_id) $('forma').value = I.forma_id;
    if (I.tipo) document.querySelector(`input[name=tipo][value=${I.tipo}]`).checked = true;
    if (I.scadenza) { $('scadenza').value = I.scadenza.slice(0, 10); scadenzaTouched = true; }
    if ($('acquosa') && I.acquosa) { $('acquosa').checked = true; acquosaTouched = true; }
    if (I.validita_giorni) { $('validita_giorni').value = I.validita_giorni; validitaTouched = true; syncScadenza(); }
    suppManuali = I.supplementi_manuali || [];
    // costi extra «a scelta»: chip accanto ai supplementi, preselezionati quelli salvati nel prezzo
    try { CE = ((await api('/api/lavorazione/costi-extra')).costi_extra || []); } catch (_) { CE = []; }
    try { costiExtra = ((I.prezzo_json ? JSON.parse(I.prezzo_json) : {}).costi_extra_scelti || []).map(Number); } catch (_) { costiExtra = []; }
    costiExtra = costiExtra.filter((id) => CE.some((c) => c.id === id && c.modalita === 'scelta'));
    $('supp').insertAdjacentHTML('beforeend', CE.filter((c) => c.modalita === 'scelta').map((c) => `<button type="button" class="chip ${costiExtra.includes(c.id) ? 'on' : ''}" data-ce="${c.id}" aria-pressed="${costiExtra.includes(c.id)}" title="Altro costo (Configurazione prezzi)">${esc(c.descrizione)} · ${euro(c.importo)}</button>`).join('')
      + CE.filter((c) => c.modalita !== 'scelta').map((c) => `<span class="chip" style="cursor:default;opacity:.7" title="Altro costo applicato in automatico">${esc(c.descrizione)} · ${c.modalita === 'forme' ? 'secondo la forma' : 'auto'}</span>`).join(''));
    document.querySelectorAll('#supp .chip[data-c]').forEach((c) => c.classList.toggle('on', suppManuali.includes(c.dataset.c)));
    (I.componenti && I.componenti.length ? I.componenti : [{}]).forEach((c) => addRow(c));
    rowEvents();
    // confezionamento, contenitori, operazioni, anagrafiche
    const pj = (x, d) => { try { return x ? JSON.parse(x) : d; } catch (_) { return d; } };
    if (I.n_confezioni) $('n_confezioni').value = I.n_confezioni;
    if ($('tn_operazioni') && +I.tn_operazioni > 0) $('tn_operazioni').value = I.tn_operazioni;
    if ($('doping_manuale') && +I.doping_manuale) $('doping_manuale').checked = true;
    ['data_ricetta', 'data_consegna'].forEach((k) => { if (I[k]) $(k).value = String(I[k]).slice(0, 10); });
    conts = pj(I.contenitori_json, []).filter((c) => M.contenitori.some((x) => x.id === +c.contenitore_id));
    ops = pj(I.operazioni_json, []).map(Number).filter((id) => M.operazioni.some((o) => o.id === id));
    pazienteId = I.paziente_id || null; medicoId = I.medico_id || null;
    drawConts(); drawOps();
    anagAc('paziente', 'paziente-ac', () => M.pazienti, (a, typed) => { pazienteId = a ? a.id : null; avvisoPaziente(a || (typed ? M.pazienti.find((x) => norm(x.nome) === norm($('paziente').value.trim())) : null)); },
      (a) => [a.data_nascita ? fmtDate(a.data_nascita) : '', a.allergie ? 'allergie: ' + a.allergie : ''].filter(Boolean).join(' · '));
    anagAc('medico', 'medico-ac', () => M.medici, (a) => { medicoId = a ? a.id : null; }, (a) => a.specializzazione || '');
    if (pazienteId) avvisoPaziente(M.pazienti.find((x) => x.id === pazienteId));
    $('add-cont').addEventListener('click', () => {
      const sug = suggerisciContenitore();
      conts.push({ contenitore_id: sug ? sug.id : '', quantita: 1 }); drawConts(); change();
    });
    $('conts').addEventListener('change', (e) => { const row = e.target.closest('.cont-row'); if (!row) return; const c = conts[+row.dataset.i];
      if (e.target.classList.contains('ct-id')) c.contenitore_id = e.target.value; });
    $('conts').addEventListener('input', (e) => { const row = e.target.closest('.cont-row'); if (!row) return;
      if (e.target.classList.contains('ct-q')) conts[+row.dataset.i].quantita = e.target.value.replace(',', '.'); });
    $('conts').addEventListener('click', (e) => { const d = e.target.closest('.ct-del'); if (!d) return; conts.splice(+d.closest('.cont-row').dataset.i, 1); drawConts(); change(); });
    $('ops').addEventListener('click', (e) => { const c = e.target.closest('.chip[data-op]'); if (!c) return; const id = +c.dataset.op;
      ops = ops.includes(id) ? ops.filter((x) => x !== id) : [...ops, id]; c.classList.toggle('on'); c.setAttribute('aria-pressed', ops.includes(id)); change(); });
    // Multi-confezione: quantità e formula sono "per confezione"; N. confezioni moltiplica tutto ×N.
    $('n_confezioni').addEventListener('input', () => { updateGiacAll(); change(); });

    const ed = $('editor');
    ed.addEventListener('input', (e) => { if (!e.target.closest('#comps')) change(); });
    ed.addEventListener('change', (e) => { if (!e.target.closest('#comps')) change(); });

    // tariffa automatica / manuale
    document.querySelectorAll('input[name=tariffa_modo]').forEach((r) => r.addEventListener('change', () => setTariffaModo(r.value, true)));
    if ($('m-somma')) $('m-somma').addEventListener('click', () => {
      $('m-totale').value = mfmt(mnum('m-materie') + mnum('m-onorario') + mnum('m-supplementi') + mnum('m-recipiente') + mnum('m-extra'));
      change();
    });
    if (I.tariffa_manuale) {
      try { const pjm = I.prezzo_json ? JSON.parse(I.prezzo_json) : {};
        $('m-materie').value = mfmt(pjm.materie); $('m-onorario').value = mfmt(pjm.onorario);
        $('m-supplementi').value = mfmt(pjm.supplementi); $('m-recipiente').value = mfmt(pjm.recipiente);
        $('m-extra').value = mfmt(pjm.extra); $('m-totale').value = mfmt(pjm.totale);
      } catch (_) { /* prezzo_json assente */ }
      setTariffaModo('manuale', false);
    }
    $('forma').addEventListener('change', onForma);
    $('unita').addEventListener('change', () => { drawRows(); change(); });
    $('validita_giorni').addEventListener('input', () => { validitaTouched = true; scadenzaTouched = false; syncScadenza(); });
    if ($('acquosa')) $('acquosa').addEventListener('change', () => { acquosaTouched = true; scadenzaTouched = false; syncScadenza(); });
    $('data_preparazione').addEventListener('change', syncScadenza);
    $('scadenza').addEventListener('input', () => { scadenzaTouched = true; });
    $('tpl').addEventListener('change', drawLabel);
    drawFrasi();
    $('frasi-chips').addEventListener('click', (e) => {
      const b = e.target.closest('.frase'); if (!b) return;
      const fr = b.dataset.frase;
      const t = $(b.dataset.cat === 'conservazione' ? 'conservazione' : 'avvertenze'); if (!t) return;
      if (t.value.split('\n').map((x) => x.trim()).includes(fr)) return;
      t.value = t.value.trim() ? (t.value.trim() + '\n' + fr) : fr;
      t.dispatchEvent(new Event('input', { bubbles: true }));
    });
    if ($('frase-salva')) $('frase-salva').addEventListener('click', salvaFrase);
    if ($('frase-nuova')) $('frase-nuova').addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); salvaFrase(); } });
    $('add-comp').addEventListener('click', () => addRow({}, true));
    $('supp').addEventListener('click', (e) => {
      const ce = e.target.closest('.chip[data-ce]');
      if (ce) { const id = +ce.dataset.ce; costiExtra = costiExtra.includes(id) ? costiExtra.filter((x) => x !== id) : [...costiExtra, id];
        ce.classList.toggle('on'); ce.setAttribute('aria-pressed', costiExtra.includes(id)); change(); return; }
      const c = e.target.closest('.chip[data-c]'); if (!c) return;
      const k = c.dataset.c; suppManuali = suppManuali.includes(k) ? suppManuali.filter((x) => x !== k) : [...suppManuali, k];
      c.classList.toggle('on'); change();
    });
    $('btn-save').addEventListener('click', () => save(false));
    $('btn-save-print')?.addEventListener('click', () => save(true));
    $('btn-esegui')?.addEventListener('click', esegui);
    $('sim-registra')?.addEventListener('change', simSync);
    $('sim-lav')?.querySelector('[data-k=procedura]')?.addEventListener('input', (e) => { $('sim-proc-txt').textContent = e.target.value; });
    simSync();
    caricaLavorazione();
    $('btn-suggest').addEventListener('click', suggest);
    $('btn-check').addEventListener('click', check);
    $('btn-formula').addEventListener('click', toFormulario);
    document.querySelectorAll('#dlg-motivo .chip').forEach((c) => c.addEventListener('click', () => { $('motivo').value = c.dataset.m; $('motivo').focus(); }));
    document.addEventListener('keydown', (e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); save(!INIT.prep_id); } });
    window.addEventListener('beforeunload', (e) => { if (dirty) { e.preventDefault(); e.returnValue = ''; } });
    window.addEventListener('resize', debounce(drawLabel, 100));
    if (!I.nome) $('nome').focus();
    drawGhs();
    refreshPrice();
    dirty = false;
  }

  init().catch((e) => toast(e.message, 'err'));
})();
