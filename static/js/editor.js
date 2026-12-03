/* Forma — editor preparazione: composizione, prezzo live, anteprima etichetta */
(function () {
  const { api, toast, euro, num, esc, debounce } = window.Forma;
  const INIT = window.__INIT || {};
  const $ = (id) => document.getElementById(id);
  let B = null;            // bootstrap: sostanze, forme, ...
  let rows = [];           // componenti
  let suppManuali = [];
  let lastPrice = null;
  let validitaTouched = false;
  let scadenzaTouched = false;
  let dirty = false;

  const UNITS = ['g', 'mg', 'mcg', 'ml', '%', 'gtt', 'UI'];

  function norm(s) { return String(s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, ''); }

  // ---------------------------------------------------------- componenti
  function addRow(c = {}, focus = false) {
    rows.push({ nome: c.nome || '', sostanza_id: c.sostanza_id || null, quantita: c.quantita ?? '', unita: c.unita || defaultUnit(), qb: !!c.qb, lotto: c.lotto || '' });
    drawRows();
    if (focus) document.querySelector(`#comps tr:last-child .c-nome`)?.focus();
  }
  function defaultUnit() { const u = $('unita').value; return (u === 'ml' || u === 'g') ? u : 'g'; }

  function drawRows() {
    const tb = $('comps');
    tb.innerHTML = rows.map((r, i) => `
      <tr class="comp-row" data-i="${i}">
        <td class="ac"><input class="in c-nome" value="${esc(r.nome)}" placeholder="Sostanza" autocomplete="off" aria-label="Sostanza ${i + 1}"><div class="ac-list" hidden></div></td>
        <td><input class="in num c-q" value="${r.qb ? '' : esc(r.quantita === null ? '' : String(r.quantita).replace('.', ','))}" ${r.qb ? 'disabled placeholder="q.b."' : 'placeholder="0"'} inputmode="decimal" aria-label="Quantità"></td>
        <td><select class="in c-u" aria-label="Unità">${UNITS.map((u) => `<option ${u === r.unita ? 'selected' : ''}>${u}</option>`).join('')}</select></td>
        <td style="text-align:center"><input type="checkbox" class="c-qb" ${r.qb ? 'checked' : ''} aria-label="Quanto basta" style="width:17px;height:17px;accent-color:var(--blue)"></td>
        <td class="r num c-cost" style="font-size:13px;color:var(--muted)">—</td>
        <td><button class="icon-btn c-del" type="button" aria-label="Rimuovi"><svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg></button></td>
      </tr>`).join('');
    updateCosts();
  }

  function rowEvents() {
    const tb = $('comps');
    tb.addEventListener('input', (e) => {
      const tr = e.target.closest('tr'); if (!tr) return;
      const r = rows[+tr.dataset.i];
      if (e.target.classList.contains('c-nome')) { r.nome = e.target.value; r.sostanza_id = null; showAc(e.target, tr); }
      if (e.target.classList.contains('c-q')) r.quantita = e.target.value.replace(',', '.');
      change();
    });
    tb.addEventListener('change', (e) => {
      const tr = e.target.closest('tr'); if (!tr) return;
      const r = rows[+tr.dataset.i];
      if (e.target.classList.contains('c-u')) r.unita = e.target.value;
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

  function showAc(input, tr) {
    const list = tr.querySelector('.ac-list');
    const qv = norm(input.value.trim());
    if (qv.length < 1) { list.hidden = true; return; }
    const hits = B.sostanze.filter((s) => norm(s.nome).includes(qv) || (s.cas || '').includes(qv))
      .sort((a, b) => norm(a.nome).indexOf(qv) - norm(b.nome).indexOf(qv)).slice(0, 8);
    if (!hits.length) { list.innerHTML = `<div class="ac-item" style="cursor:default;color:var(--muted)">Non in banca dati: verrà salvata con costo 0 · <a href="/app/sostanze/nuova" target="_blank">aggiungila</a></div>`; list.hidden = false; return; }
    list.innerHTML = hits.map((s, k) => {
      const i = norm(s.nome).indexOf(qv);
      const name = i >= 0 ? esc(s.nome.slice(0, i)) + '<mark>' + esc(s.nome.slice(i, i + qv.length)) + '</mark>' + esc(s.nome.slice(i + qv.length)) : esc(s.nome);
      const flags = (s.pericolosa ? ' <span class="tag tag-amber" style="padding:0 5px">P</span>' : '') + (s.stupefacente ? ' <span class="tag tag-red" style="padding:0 5px">S</span>' : '');
      return `<div class="ac-item ${k === 0 ? 'on' : ''}" data-id="${s.id}">${name}${flags}<small>${euro(s.prezzo_grammo).replace('€ ', '€')}/${s.unita} · ${num(s.giacenza)} ${s.unita}</small></div>`;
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
    if (s.ruolo_tipico === 'eccipiente' && !rows.some((x) => x.qb) && +tr.dataset.i === rows.length - 1 && $('quantita').value) {
      r.qb = true; drawRows();
    } else tr.querySelector('.c-q')?.focus();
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
      if (r.qb && c && cell) cell.title = `q.b. = ${num(c.quantita)} ${c.unita}`;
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
      paziente: v('paziente'), medico: v('medico'), ricetta: v('ricetta'), controllore: v('controllore'), note: v('note'),
      componenti: rows.filter((r) => r.nome.trim()).map((r) => ({ ...r, nome: r.nome.trim() })),
      supplementi_manuali: suppManuali, template_id: v('tpl') || null,
      formula_id: (new URLSearchParams(location.search)).get('formula'),
    };
  }

  const refreshPrice = debounce(async () => {
    try {
      const res = await api('/api/prezzo', { method: 'POST', json: payload() });
      lastPrice = res;
      const tot = $('tot');
      const txt = euro(res.totale);
      if (tot.textContent !== txt) { tot.textContent = txt; tot.classList.remove('flashnum'); void tot.offsetWidth; tot.classList.add('flashnum'); }
      const parts = [res.materie, res.onorario, res.supplementi, res.recipiente];
      const sum = parts.reduce((a, b) => a + b, 0) || 1;
      [...$('bar').children].forEach((el, i) => { el.style.width = (parts[i] / sum * 100) + '%'; });
      $('l-mat').textContent = euro(res.materie); $('l-on').textContent = euro(res.onorario);
      $('l-sup').textContent = euro(res.supplementi); $('l-rec').textContent = euro(res.recipiente);
      $('lines').innerHTML = res.righe.map((r) => `<div class="pl"><span>${esc(r.voce)}</span><small>${esc(r.dettaglio)}</small><span class="a">${euro(r.importo)}</span></div>`).join('')
        + `<div class="pl"><span><b>Totale</b></span><small>imponibile ${euro(res.imponibile)} · IVA ${euro(res.iva)}</small><span class="a"><b>${euro(res.totale)}</b></span></div>`;
      $('alerts').innerHTML = (res.avvisi || []).map((a) => `<div class="alert attenzione">${esc(a)}</div>`).join('');
      updateCosts();
      drawLabel();
      if (window.GiulbeAvvisi && typeof window.GiulbeAvvisi.aggiorna === 'function') window.GiulbeAvvisi.aggiorna(payload(), res);
    } catch (e) { $('alerts').innerHTML = `<div class="alert errore">${esc(e.message)}</div>`; }
  }, 180);

  function change() { dirty = true; refreshPrice(); drawLabel(); }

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

  // ---------------------------------------------------------- scadenza da validità
  function syncScadenza() {
    const g = +$('validita_giorni').value;
    const d = $('data_preparazione').value;
    if (g && d && !scadenzaTouched) {
      const dt = new Date(d + 'T12:00:00'); dt.setDate(dt.getDate() + g);
      $('scadenza').value = dt.toISOString().slice(0, 10);
    }
  }

  function onForma() {
    const f = B.forme.find((x) => String(x.id) === $('forma').value);
    if (!f) return;
    if (!$('quantita').value) $('quantita').value = num(f.quantita_base).replace('.', '');
    const u = f.unita === 'cps' || f.unita === 'n' ? f.unita : f.unita;
    $('unita').value = [...$('unita').options].some((o) => o.value === u) ? u : 'g';
    if (f.uso) $('uso').value = f.uso;
    if (!validitaTouched && f.validita_giorni) { $('validita_giorni').value = f.validita_giorni; syncScadenza(); }
    if (/colliro/i.test(f.nome)) toast('Le preparazioni oftalmiche richiedono allestimento sterile (NBP integrali).', 'err');
    change();
  }

  // ---------------------------------------------------------- salvataggio
  async function save(print) {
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
    const btns = [$('btn-save'), $('btn-save-print')].filter(Boolean);
    btns.forEach((b) => b.disabled = true);
    try {
      const r = await api('/api/preparazioni', { method: 'POST', json: p });
      dirty = false;
      sessionStorage.setItem('forma_avvisi', JSON.stringify(r.avvisi || []));
      location.href = r.url + (print ? '?stampa=1' : '?salvato=1');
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

  async function leggiFoto() {
    const f = $('foto')?.files?.[0];
    if (!f) { toast('Scegli una foto', 'err'); return; }
    const fd = new FormData(); fd.append('foto', f);
    $('foto-go').disabled = true;
    try {
      const res = await fetch('/api/ai/ricetta', { method: 'POST', body: fd, headers: { 'X-CSRF-Token': Forma.csrf } });
      const r = await res.json();
      if (!r.disponibile) { toast(r.messaggio, 'err'); return; }
      if (r.nome) $('nome').value = r.nome;
      if (r.quantita) $('quantita').value = r.quantita;
      if (r.unita) $('unita').value = r.unita;
      if (r.posologia) $('posologia').value = r.posologia;
      if (r.medico) $('medico').value = r.medico;
      if (r.paziente_iniziali) $('paziente').value = r.paziente_iniziali;
      if (r.forma) { const fm = B.forme.find((x) => norm(x.nome).includes(norm(r.forma)) || norm(r.forma).includes(norm(x.nome))); if (fm) $('forma').value = fm.id; }
      if (Array.isArray(r.componenti) && r.componenti.length) {
        rows = []; r.componenti.forEach((c) => {
          const s = B.sostanze.find((x) => norm(x.nome) === norm(c.nome));
          addRow({ nome: s ? s.nome : c.nome, sostanza_id: s ? s.id : null, quantita: c.quantita, unita: c.unita || 'g', qb: !!c.qb });
        });
      }
      $('dlg-foto').close(); change();
      toast('Campi compilati dalla ricetta: controlla tutto prima di salvare.');
    } catch (e) { toast('Lettura non riuscita', 'err'); } finally { $('foto-go').disabled = false; }
  }

  async function toFormulario() {
    const p = payload();
    if (!p.nome || !p.componenti.length) { toast('Servono nome e componenti', 'err'); return; }
    try { await api('/api/formulario', { method: 'POST', json: p }); toast('Salvata nel formulario: la ritrovi in un clic.'); }
    catch (e) { toast(e.message, 'err'); }
  }

  // ---------------------------------------------------------- init
  async function init() {
    B = await api('/api/bootstrap');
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
    if (I.validita_giorni) { $('validita_giorni').value = I.validita_giorni; validitaTouched = true; syncScadenza(); }
    suppManuali = I.supplementi_manuali || [];
    document.querySelectorAll('#supp .chip[data-c]').forEach((c) => c.classList.toggle('on', suppManuali.includes(c.dataset.c)));
    (I.componenti && I.componenti.length ? I.componenti : [{}]).forEach((c) => addRow(c));
    rowEvents();

    const ed = $('editor');
    ed.addEventListener('input', (e) => { if (!e.target.closest('#comps')) change(); });
    ed.addEventListener('change', (e) => { if (!e.target.closest('#comps')) change(); });
    $('forma').addEventListener('change', onForma);
    $('unita').addEventListener('change', () => { drawRows(); change(); });
    $('validita_giorni').addEventListener('input', () => { validitaTouched = true; scadenzaTouched = false; syncScadenza(); });
    $('data_preparazione').addEventListener('change', syncScadenza);
    $('scadenza').addEventListener('input', () => { scadenzaTouched = true; });
    $('tpl').addEventListener('change', drawLabel);
    $('add-comp').addEventListener('click', () => addRow({}, true));
    $('supp').addEventListener('click', (e) => {
      const c = e.target.closest('.chip[data-c]'); if (!c) return;
      const k = c.dataset.c; suppManuali = suppManuali.includes(k) ? suppManuali.filter((x) => x !== k) : [...suppManuali, k];
      c.classList.toggle('on'); change();
    });
    $('btn-save').addEventListener('click', () => save(false));
    $('btn-save-print')?.addEventListener('click', () => save(true));
    $('btn-suggest').addEventListener('click', suggest);
    $('btn-check').addEventListener('click', check);
    $('btn-formula').addEventListener('click', toFormulario);
    $('btn-foto').addEventListener('click', () => $('dlg-foto').showModal());
    $('foto-go')?.addEventListener('click', leggiFoto);
    document.querySelectorAll('#dlg-motivo .chip').forEach((c) => c.addEventListener('click', () => { $('motivo').value = c.dataset.m; $('motivo').focus(); }));
    document.addEventListener('keydown', (e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); save(!INIT.prep_id); } });
    window.addEventListener('beforeunload', (e) => { if (dirty) { e.preventDefault(); e.returnValue = ''; } });
    window.addEventListener('resize', debounce(drawLabel, 100));
    if (!I.nome) $('nome').focus();
    refreshPrice();
    dirty = false;
  }

  init().catch((e) => toast(e.message, 'err'));
})();
