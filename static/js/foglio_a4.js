/* Giulbe Galenica — foglio A4 a griglia: disegno del foglio, caselle usate e scelta della posizione.
 *
 * GiulbeFoglio.disegna(el, formato, {occupate, selezionate, assegnate, larghezza, onClick})
 * GiulbeFoglio.prossime(stato, n, da)  → n caselle libere a partire da «da» (o dalla prima libera)
 * GiulbeFoglio.picker(el, {formati, formatoId, items:[{id, numero, nome, copie}], onChange}) → selettore completo
 */
(function () {
  const F = window.Forma || {};
  const esc = F.esc || ((s) => String(s ?? ''));
  const num = (v) => String(Math.round(v * 10) / 10).replace('.', ',');
  const COLORI = ['var(--blue)', 'var(--green)', 'var(--amber)', 'var(--red)', 'var(--ink-2, var(--ink))'];

  function css() {
    if (document.getElementById('fa4-css')) return;
    const s = document.createElement('style'); s.id = 'fa4-css';
    s.textContent = `
      .fa4-wrap{display:flex;justify-content:center;padding:6px 0}
      .fa4-sheet{position:relative;background:#fbfaf7;border-radius:3px;box-shadow:0 1px 2px rgba(0,0,0,.25),0 18px 40px -20px rgba(0,0,0,.6);flex:none}
      .fa4-cell{position:absolute;border:1px dashed rgba(20,20,30,.28);border-radius:2px;display:flex;align-items:center;justify-content:center;flex-direction:column;
        font:600 11px/1.15 var(--sans, system-ui);color:#4a4658;cursor:pointer;transition:background .12s,border-color .12s;user-select:none;overflow:hidden;text-align:center}
      .fa4-cell:hover{background:rgba(124,77,255,.10);border-color:rgba(124,77,255,.6)}
      .fa4-cell .n{font-size:10px;opacity:.55;position:absolute;top:2px;left:4px}
      .fa4-cell.occ{background:repeating-linear-gradient(135deg,#e4e1ea 0 6px,#d9d5e0 6px 12px);border-style:solid;border-color:#bdb8c8;color:#6d6880;cursor:not-allowed}
      .fa4-cell.occ .who{font-size:10.5px;text-decoration:line-through;text-decoration-color:rgba(80,70,100,.55)}
      .fa4-cell.occ .sub{font-size:9px;font-weight:500;opacity:.8}
      .fa4-cell.sel{background:color-mix(in srgb,var(--c,var(--blue)) 22%,#fff);border:2px solid var(--c,var(--blue));color:#241d3a}
      .fa4-cell.sel .who{font-size:11px}
      .fa4-cell.first{box-shadow:inset 0 0 0 2px rgba(255,255,255,.7)}
      .fa4-sheet.gestisci .fa4-cell{cursor:pointer}
      .fa4-sheet.gestisci .fa4-cell.occ:hover{background:#f3d9dd;border-color:var(--red)}
      .fa4-legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--muted);margin-top:8px;justify-content:center}
      .fa4-legend i{display:inline-block;width:14px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px;border:1px dashed #9a95a8}
      .fa4-legend i.occ{background:repeating-linear-gradient(135deg,#e4e1ea 0 3px,#cfcad8 3px 6px);border-style:solid}
      .fa4-legend i.sel{background:color-mix(in srgb,var(--blue) 30%,#fff);border:2px solid var(--blue)}
      .fa4-bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:10px 0 4px}
      .fa4-bar .grow{flex:1}
      .fa4-info{font-size:12.5px;color:var(--muted)}
      .fa4-warn{font-size:12.5px;color:var(--amber);margin-top:6px}`;
    document.head.appendChild(s);
  }

  function disegna(el, f, o = {}) {
    css();
    const W = o.larghezza || 300;
    const k = W / f.pagina_l;
    const occ = new Map((o.occupate || []).map((x) => [x.posizione, x]));
    const sel = o.selezionate || [];
    const ass = o.assegnate || {};
    const cells = (f.celle || []).map((c) => {
      const x = occ.get(c.n);
      const a = ass[c.n];
      const si = sel.indexOf(c.n);
      let cls = 'fa4-cell', inner = `<span class="n">${c.n}</span>`, title = `Casella ${c.n}`;
      let style = `left:${c.x * k}px;top:${c.y * k}px;width:${f.larghezza * k}px;height:${f.altezza * k}px`;
      if (x) {
        cls += ' occ';
        const who = x.manuale ? (x.nota || 'Usata') : (x.numero ? 'N. ' + x.numero : 'Usata');
        inner += `<span class="who">${esc(who)}</span>${x.revisione ? `<span class="sub">rev. ${x.revisione}</span>` : ''}`;
        title = `Casella ${c.n} già usata${x.numero ? ' da n. ' + x.numero + (x.nome ? ' · ' + x.nome : '') : ''}${x.operatore ? ' · ' + x.operatore : ''}${x.data ? ' · ' + String(x.data).slice(0, 16) : ''}`;
      } else if (a) {
        cls += ' sel'; style += `;--c:${a.colore || 'var(--blue)'}`;
        inner += `<span class="who">${esc(a.label || '')}</span>`;
        title = `Casella ${c.n}: ${a.title || a.label || ''}`;
      } else if (si >= 0) {
        cls += ' sel' + (si === 0 ? ' first' : '');
        inner += `<span class="who">${sel.length > 1 ? 'copia ' + (si + 1) : 'qui'}</span>`;
        title = `Casella ${c.n}: copia ${si + 1}`;
      }
      return `<div class="${cls}" data-n="${c.n}" style="${style}" title="${esc(title)}" role="button" tabindex="0" aria-label="${esc(title)}">${inner}</div>`;
    }).join('');
    el.innerHTML = `<div class="fa4-wrap"><div class="fa4-sheet${o.gestisci ? ' gestisci' : ''}" style="width:${W}px;height:${f.pagina_h * k}px" aria-label="Foglio A4 ${esc(f.nome)}">${cells}</div></div>`;
    if (o.onClick) {
      el.querySelectorAll('.fa4-cell').forEach((c) => {
        const fire = (e) => o.onClick(+c.dataset.n, occ.get(+c.dataset.n) || null, e);
        c.addEventListener('click', fire);
        c.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fire(e); } });
      });
    }
  }

  function prossime(stato, n, da) {
    const occ = new Set((stato.occupate || []).map((x) => x.posizione));
    const out = [];
    for (let p = da || 1; p <= stato.formato.totale && out.length < n; p++) if (!occ.has(p)) out.push(p);
    return out;
  }

  /* Selettore completo: formato + foglio + caselle. items = [{id, numero, nome, copie, revisione}] */
  function picker(root, opts) {
    css();
    const st = { formatoId: opts.formatoId || (opts.formati[0] || {}).id, stato: null, sel: [], start: null, libera: false, gestisci: false };
    const multi = (opts.items || []).length > 1 || opts.multi;
    root.innerHTML = `
      <div class="fields f2">
        <label class="f">Formato del foglio<select class="in" data-fa="formato">${opts.formati.map((f) => `<option value="${f.id}">${esc(f.nome)}${f.predefinito ? ' · predefinito' : ''}</option>`).join('')}</select></label>
        ${multi ? '' : '<label class="f">Copie<input class="in num" type="number" min="1" max="60" value="1" data-fa="copie"></label>'}
      </div>
      <div class="fa4-bar"><span class="fa4-info" data-fa="info"></span><span class="grow"></span>
        <button type="button" class="btn btn-sm" data-fa="prima">Dalla prima libera</button>
        ${multi ? '' : '<label class="fa4-info" style="display:flex;gap:6px;align-items:center"><input type="checkbox" data-fa="libera"> scelta libera</label>'}
      </div>
      <div data-fa="sheet"></div>
      <div class="fa4-legend"><span><i></i>libera</span><span><i class="occ"></i>già usata sul foglio in corso</span><span><i class="sel"></i>${multi ? 'assegnata' : 'scelta per questa stampa'}</span></div>
      <div class="fa4-warn" data-fa="warn" hidden></div>
      <div class="fa4-bar"><label class="fa4-info" style="display:flex;gap:6px;align-items:center"><input type="checkbox" data-fa="gestisci"> gestisci caselle (libera un'etichetta rovinata o segna una casella usata)</label><span class="grow"></span>
        <button type="button" class="btn btn-sm btn-ghost" data-fa="nuovo">Nuovo foglio</button></div>`;
    const $ = (k) => root.querySelector(`[data-fa="${k}"]`);
    $('formato').value = st.formatoId;
    const copie = () => multi ? (opts.items || []).reduce((a, i) => a + (+i.copie || 0), 0) : Math.max(1, Math.min(60, +($('copie').value || 1)));

    function assegna() {
      // multi: assegna in ordine le copie di ogni preparazione alle caselle libere dalla partenza
      const pos = prossime(st.stato, copie(), st.start || st.stato.prima_libera || 1);
      const out = {}; const perItem = []; let k = 0;
      (opts.items || []).forEach((it, i) => {
        const mine = [];
        for (let c = 0; c < (+it.copie || 0); c++) { const p = pos[k++]; if (!p) break; mine.push(p); out[p] = { colore: COLORI[i % COLORI.length], label: 'N. ' + it.numero, title: `${it.numero} · ${it.nome} · copia ${c + 1}` }; }
        perItem.push(mine);
      });
      st.sel = pos; st.perItem = perItem; return out;
    }

    function draw() {
      if (!st.stato) return;
      const f = st.stato.formato;
      const W = Math.min(opts.larghezza || 300, root.clientWidth ? root.clientWidth - 10 : 300);
      let ass = null;
      if (multi) ass = assegna();
      disegna($('sheet'), f, { occupate: st.stato.occupate, selezionate: multi ? [] : st.sel, assegnate: ass || {}, larghezza: W, gestisci: st.gestisci, onClick: click });
      $('info').textContent = `Casella ${num(f.larghezza)}×${num(f.altezza)} mm · ${st.stato.libere} libere su ${f.totale}` + (st.sel.length ? ` · posizion${st.sel.length > 1 ? 'i' : 'e'} ${st.sel.join(', ')}` : '');
      const serve = copie();
      const w = $('warn');
      if (st.sel.length < serve) { w.hidden = false; w.textContent = `Servono ${serve} caselle ma ne restano ${st.sel.length} libere da qui in poi: scegli una partenza più in alto o inizia un nuovo foglio.`; }
      else w.hidden = true;
      opts.onChange && opts.onChange(api());
    }

    async function load() {
      st.stato = await F.api(`/api/fogli/${st.formatoId}/stato`);
      st.start = null;
      if (!multi) st.sel = prossime(st.stato, copie(), st.stato.prima_libera || 1);
      draw();
    }

    async function click(n, occ, e) {
      if (st.gestisci) {
        if (occ) {
          if (!confirm(`Liberare la casella ${n}${occ.numero ? ' (usata da n. ' + occ.numero + ')' : ''}? Usalo se l'etichetta non è stata stampata o è da rifare.`)) return;
          st.stato = await F.api(`/api/fogli/${st.formatoId}/casella`, { method: 'POST', json: { posizione: n, azione: 'libera' } });
        } else {
          const nota = prompt(`Segnare la casella ${n} come già usata? Nota (es. «etichetta rovinata»):`, 'Etichetta rovinata');
          if (nota === null) return;
          st.stato = await F.api(`/api/fogli/${st.formatoId}/casella`, { method: 'POST', json: { posizione: n, azione: 'occupa', nota } });
        }
        st.sel = st.sel.filter((p) => !(st.stato.occupate || []).some((o) => o.posizione === p));
        draw(); return;
      }
      if (occ) { F.toast && F.toast(`Casella ${n} già usata${occ.numero ? ' da n. ' + occ.numero : ''}: scegline un'altra (o liberala con «gestisci caselle»).`, 'err'); return; }
      if (multi) { st.start = n; draw(); return; }
      if (st.libera || (e && (e.ctrlKey || e.metaKey || e.shiftKey))) {
        st.sel = st.sel.includes(n) ? st.sel.filter((p) => p !== n) : [...st.sel, n].sort((a, b) => a - b);
        $('copie').value = Math.max(st.sel.length, 1);
      } else st.sel = prossime(st.stato, copie(), n);
      draw();
    }

    $('formato').addEventListener('change', () => { st.formatoId = +$('formato').value; opts.onFormato && opts.onFormato(st.formatoId); load().catch((e) => F.toast(e.message, 'err')); });
    $('prima').addEventListener('click', () => { st.start = 1; if (!multi) st.sel = prossime(st.stato, copie(), 1); draw(); });
    if (!multi) {
      $('copie').addEventListener('input', () => { const s = st.libera ? st.sel[0] : (st.sel[0] || st.stato.prima_libera); if (!st.libera) st.sel = prossime(st.stato, copie(), s || 1); draw(); });
      $('libera').addEventListener('change', (e) => { st.libera = e.target.checked; });
    }
    $('gestisci').addEventListener('change', (e) => { st.gestisci = e.target.checked; draw(); });
    $('nuovo').addEventListener('click', async () => {
      const usate = (st.stato.occupate || []).length;
      if (usate && !confirm(`Iniziare un nuovo foglio? Le ${usate} caselle segnate come usate torneranno libere (l'operazione resta nel registro attività).`)) return;
      st.stato = await F.api(`/api/fogli/${st.formatoId}/nuovo`, { method: 'POST', json: {} });
      st.start = null; if (!multi) st.sel = prossime(st.stato, copie(), 1); draw();
      F.toast && F.toast('Nuovo foglio: tutte le caselle sono libere.');
    });

    function api() {
      return {
        formatoId: st.formatoId, stato: st.stato, selezione: st.sel.slice(), perItem: st.perItem, copie: copie(),
        completo: st.sel.length >= copie() && copie() > 0,
        ricarica: load, ridisegna: draw,
      };
    }
    const ready = load().catch((e) => F.toast && F.toast(e.message, 'err'));
    const out = api(); out.ready = ready; out.get = api; out.ricarica = load; out.ridisegna = draw;
    return out;
  }

  window.GiulbeFoglio = { disegna, prossime, picker };
})();
