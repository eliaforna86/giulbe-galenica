/* Giulbe Galenica — avvisi di compilazione (pannello live + conferma prima di salvare/stampare)
 *
 * window.GiulbeAvvisi = {
 *   aggiorna(payload, prezzo)            pannello live in #avvisi-live (debounce)
 *   conferma(payload, {fase, prep_id})   Promise<boolean>: false = annulla. Gravi bloccanti → impedisce.
 *   verifica(payload)                    Promise con la risposta dell'API
 *   azione                               funzione sovrascrivibile per le azioni rapide (es. «Aggiungi frase doping»)
 * }
 * payload: quello dell'editor (con componenti) oppure {prep_id, revisione, etichetta} per una preparazione salvata.
 */
(function () {
  const F = window.Forma || {};
  const esc = F.esc || ((s) => String(s ?? ''));
  const debounce = F.debounce || ((fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; });
  const LIV = { grave: 'Grave', attenzione: 'Attenzione', info: 'Promemoria' };
  const CAMPI = { nome: 'nome', forma: 'forma', paziente: 'paziente', medico: 'medico', posologia: 'posologia', scadenza: 'scadenza',
    quantita: 'quantita', avvertenze: 'avvertenze', ricetta: 'ricetta' };

  function css() {
    if (document.getElementById('avvisi-css')) return;
    const s = document.createElement('style'); s.id = 'avvisi-css';
    s.textContent = `
      .av-h{display:flex;align-items:center;gap:8px;padding:14px 18px 6px}
      .av-h h3{margin:0;font-size:15px}
      .av-h .av-c{margin-left:auto;display:flex;gap:6px}
      .av-list{display:flex;flex-direction:column;gap:8px;padding:8px 14px 14px}
      .av-it{display:grid;grid-template-columns:4px 1fr;gap:10px;padding:10px 12px 10px 0;border:1px solid var(--line);border-radius:12px;background:color-mix(in srgb,var(--card) 92%,transparent)}
      .av-it::before{content:"";border-radius:4px 0 0 4px;background:var(--av,var(--blue))}
      .av-it.grave{--av:var(--red)} .av-it.attenzione{--av:var(--amber)} .av-it.info{--av:var(--blue)}
      .av-it b{font-weight:600;font-size:13.5px;display:block}
      .av-it p{margin:2px 0 0;font-size:13px;color:var(--muted);line-height:1.4}
      .av-k{font-size:10.5px;letter-spacing:.06em;text-transform:uppercase;color:var(--av);font-weight:700;margin-right:6px}
      .av-act{display:flex;gap:6px;flex-wrap:wrap;margin-top:7px}
      .av-act .btn{padding:4px 10px;font-size:12.5px}
      .av-ok{padding:4px 18px 16px;color:var(--muted);font-size:13px}
      .av-cnt{font-size:11.5px;padding:2px 8px;border-radius:99px;border:1px solid var(--line);color:var(--muted)}
      .av-cnt.grave{color:var(--red);border-color:color-mix(in srgb,var(--red) 40%,transparent)}
      .av-cnt.attenzione{color:var(--amber);border-color:color-mix(in srgb,var(--amber) 40%,transparent)}
      .av-dlg{max-width:560px}
      .av-dlg .av-list{padding:6px 0 4px;max-height:52vh;overflow:auto}
      .av-note{font-size:12.5px;color:var(--muted);margin:8px 0 0}
      .av-flash{animation:avf 1.2s ease}
      @keyframes avf{0%{box-shadow:0 0 0 0 color-mix(in srgb,var(--amber) 70%,transparent)}100%{box-shadow:0 0 0 10px transparent}}`;
    document.head.appendChild(s);
  }

  async function verifica(payload) {
    return F.api('/api/avvisi/verifica', { method: 'POST', json: payload });
  }

  function campoEl(a) {
    if (a.campo === 'componenti') {
      const inputs = [...document.querySelectorAll('#comps .c-nome')];
      return inputs.find((i) => a.dettaglio && i.value.trim().toLowerCase() === String(a.dettaglio).toLowerCase()) || inputs[0] || null;
    }
    if (a.campo === 'scadenza' && document.getElementById('validita_giorni')) return document.getElementById('validita_giorni');
    const id = CAMPI[a.campo];
    return id ? document.getElementById(id) : null;
  }

  function vai(a) {
    const el = campoEl(a); if (!el) return false;
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    setTimeout(() => { el.focus({ preventScroll: true }); el.classList.remove('av-flash'); void el.offsetWidth; el.classList.add('av-flash'); }, 250);
    return true;
  }

  // azione rapida di default: aggiunge il testo al campo dell'editor (avvertenze) e fa ricalcolare
  async function azioneDefault(a, ctx) {
    const az = a.azione; if (!az) return;
    if (az.tipo === 'link' && az.url && String(az.url).startsWith('/')) {  // es. Configurazione prezzi: nuova scheda, l'editor resta com'è
      window.open(az.url, '_blank', 'noopener');
      return true;
    }
    if (az.tipo === 'aggiungi_testo') {
      const el = document.getElementById(az.campo);
      if (el) {
        const v = el.value.trim();
        if (!v.toLowerCase().includes(az.testo.toLowerCase())) el.value = v ? `${v} ${az.testo}` : az.testo;
        el.dispatchEvent(new Event('input', { bubbles: true }));
        F.toast && F.toast('Frase aggiunta alle avvertenze: controllala in anteprima.');
        return true;
      }
      if (ctx && ctx.prep_id && a.codice === 'doping_frase') {
        await F.api(`/api/avvisi/frase-doping/${ctx.prep_id}`, { method: 'POST', json: {} });
        F.toast && F.toast('Frase doping aggiunta: creata una nuova revisione dell\'etichetta.');
        setTimeout(() => location.reload(), 600);
        return true;
      }
    }
    return false;
  }

  function itemHtml(a, i, conAzioni) {
    const az = conAzioni && a.azione ? `<button type="button" class="btn btn-sm btn-blue" data-av-az="${i}">${esc(a.azione.label || 'Correggi')}</button>` : '';
    const go = conAzioni && campoEl(a) ? `<button type="button" class="btn btn-sm" data-av-go="${i}">Vai al campo</button>` : '';
    return `<div class="av-it ${esc(a.livello)}"><div><b><span class="av-k">${a.bloccante ? 'Blocca' : esc(LIV[a.livello] || a.livello)}</span>${esc(a.titolo || '')}</b>
      <p>${esc(a.testo)}</p>${az || go ? `<div class="av-act">${az}${go}</div>` : ''}</div></div>`;
  }

  function bind(root, avvisi, ctx) {
    root.querySelectorAll('[data-av-az]').forEach((b) => b.addEventListener('click', async () => {
      b.disabled = true;
      try { await GiulbeAvvisi.azione(avvisi[+b.dataset.avAz], ctx); } catch (e) { F.toast && F.toast(e.message, 'err'); }
      b.disabled = false;
      const d = b.closest('dialog'); if (d) d.close('fix');
    }));
    root.querySelectorAll('[data-av-go]').forEach((b) => b.addEventListener('click', () => {
      const d = b.closest('dialog'); if (d) d.close('fix');
      vai(avvisi[+b.dataset.avGo]);
    }));
  }

  function conteggi(res) {
    const c = res.conteggi || {};
    return ['grave', 'attenzione', 'info'].filter((k) => c[k]).map((k) => `<span class="av-cnt ${k}">${c[k]} ${k === 'info' ? 'promemoria' : k === 'grave' ? (c[k] > 1 ? 'gravi' : 'grave') : (c[k] > 1 ? 'attenzioni' : 'attenzione')}</span>`).join('');
  }

  function renderPanel(box, res, ctx) {
    css();
    const av = res.avvisi || [];
    if (!av.length) {
      box.innerHTML = `<div class="av-h"><h3>Controlli di compilazione</h3><span class="av-c"><span class="av-cnt">tutto in ordine</span></span></div><div class="av-ok">Nessun avviso: dati completi per etichetta e registro.</div>`;
      box.hidden = false;
      return;
    }
    box.innerHTML = `<div class="av-h"><h3>Controlli di compilazione</h3><span class="av-c">${conteggi(res)}</span></div>
      <div class="av-list">${av.map((a, i) => itemHtml(a, i, true)).join('')}</div>`;
    box.hidden = false;
    bind(box, av, ctx);
  }

  let seq = 0;
  const aggiornaD = debounce(async (payload, box, ctx) => {
    const my = ++seq;
    try {
      const res = await verifica(payload);
      if (my !== seq) return;
      GiulbeAvvisi.ultimo = res;
      renderPanel(box, res, ctx);
    } catch (e) { /* il pannello è un aiuto: se l'API non risponde l'editor continua a funzionare */ }
  }, 350);

  function aggiorna(payload, _prezzo, opts = {}) {
    const box = opts.box || document.getElementById('avvisi-live');
    if (!box || !payload) return;
    aggiornaD(payload, box, { prep_id: payload.prep_id || opts.prep_id || null });
  }

  function dialogo() {
    let d = document.getElementById('dlg-avvisi');
    if (d) return d;
    d = document.createElement('dialog'); d.className = 'dlg av-dlg'; d.id = 'dlg-avvisi';
    document.body.appendChild(d);
    return d;
  }

  const FASE = { salvataggio: 'salvare', stampa: 'stampare', etichetta: 'salvare l\'etichetta', correzione: 'salvare la correzione' };

  async function conferma(payload, opts = {}) {
    css();
    const fase = opts.fase || 'salvataggio';
    const ctx = { prep_id: opts.prep_id || payload.prep_id || null };
    let res;
    try { res = await verifica(payload); }
    catch (e) { return true; } // la verifica lato server (gravi bloccanti) resta comunque attiva
    GiulbeAvvisi.ultimo = res;
    const rilevanti = (res.avvisi || []).filter((a) => a.livello !== 'info' || a.bloccante);
    if (!rilevanti.length) return true;
    // in editor etichetta i gravi non impediscono il salvataggio (serve proprio a correggere): bloccheranno la stampa
    const blocca = res.bloccante && opts.bloccaGravi !== false;
    const d = dialogo();
    const verbo = FASE[fase] || 'procedere';
    d.innerHTML = `<form method="dialog">
      <h3>${blocca ? 'Non si può ' + esc(verbo) : 'Controlla prima di ' + esc(verbo)}</h3>
      <p class="muted" style="margin:0 0 6px">${blocca
        ? 'Ci sono avvisi gravi che il titolare ha impostato come bloccanti. Correggili e riprova.'
        : res.bloccante ? 'Ci sono avvisi gravi: puoi salvare, ma la stampa resterà bloccata finché non li correggi.'
          : 'Ci sono dati da verificare. Puoi correggerli o procedere: la conferma resta nel registro attività.'}</p>
      <div class="av-list">${rilevanti.map((a, i) => itemHtml(a, i, true)).join('')}</div>
      ${blocca ? '<p class="av-note">Le regole e i blocchi si gestiscono in <a href="/app/avvisi">Avvisi</a> (solo il titolare).</p>' : ''}
      <div class="actions"><button class="btn${blocca ? ' btn-blue' : ''}" value="fix" id="av-fix">Correggi</button>${blocca ? '' : `<button class="btn btn-blue" value="ok" id="av-ok">Procedi comunque</button>`}</div>
    </form>`;
    bind(d, rilevanti, ctx);
    return new Promise((resolve) => {
      d.addEventListener('close', async function h() {
        d.removeEventListener('close', h);
        if (blocca || d.returnValue !== 'ok') { resolve(false); return; }
        const ignorati = rilevanti.map((a) => ({ codice: a.codice, livello: a.livello, testo: a.testo }));
        if (payload.componenti) {
          payload.avvisi_confermati = ignorati; // l'editor invia il payload: il server lo registra dopo il salvataggio
        } else {
          try { await F.api('/api/avvisi/conferma', { method: 'POST', json: { prep_id: ctx.prep_id, fase, avvisi: ignorati } }); } catch (_) { }
        }
        resolve(true);
      });
      d.returnValue = '';
      d.showModal();
      setTimeout(() => (d.querySelector('#av-ok') || d.querySelector('#av-fix'))?.focus(), 30);
    });
  }

  window.GiulbeAvvisi = { aggiorna, conferma, verifica, azione: azioneDefault, renderPanel, vai, ultimo: null };
})();
