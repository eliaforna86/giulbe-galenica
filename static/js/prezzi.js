/* Giulbe Galenica — Configurazione prezzi
 * Modifica inline dei prezzi (materie prime, contenitori, onorari, supplementi, operazioni, altri costi),
 * salvataggio in blocco con un clic, conferma dei valori di esempio, gestione degli altri costi.
 */
(function () {
  const { api, toast, esc } = window.Forma;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const norm = (v) => String(v ?? '').trim().replace(/\s|€/g, '');
  const num = (v) => { let s = norm(v); if (!s) return NaN; if (s.includes(',') && s.includes('.')) s = s.replace(/\./g, ''); return Number(s.replace(',', '.')); };

  // ---------------------------------------------------------- schede
  const panels = $$('[data-panel]');
  let tab = (panels.find((p) => !p.hidden) || panels[0]).dataset.panel;
  function mostra(k) {
    tab = k;
    panels.forEach((p) => { p.hidden = p.dataset.panel !== k; });
    $$('[data-tab]').forEach((b) => { const on = b.dataset.tab === k; b.classList.toggle('on', on); b.setAttribute('aria-selected', on); });
    const u = new URL(location.href); u.searchParams.set('tab', k); history.replaceState(null, '', u);
    filtra();
  }
  $$('[data-tab]').forEach((b) => b.addEventListener('click', () => mostra(b.dataset.tab)));
  $$('[data-vai]').forEach((b) => b.addEventListener('click', () => { mostra(b.dataset.vai); $('.pz-bar').scrollIntoView({ behavior: 'smooth', block: 'start' }); }));

  // ---------------------------------------------------------- ricerca e filtri
  const filtroVal = () => ($('#pz-filtro input:checked') || {}).value || '';
  function filtra() {
    const q = $('#pz-q').value.trim().toLowerCase();
    const f = filtroVal();
    const panel = panels.find((p) => p.dataset.panel === tab);
    if (!panel) return;
    const cards = panel.classList.contains('card') ? [panel] : $$('.card', panel);
    cards.forEach((card) => {
      const rows = $$('tbody tr[data-stato]', card);
      let vis = 0;
      rows.forEach((tr) => {
        const inputs = $$('input[data-campo]', tr);
        const ok = (!q || (tr.dataset.q || '').includes(q))
          && (f !== 'esempio' || tr.dataset.stato === 'esempio')
          && (f !== 'zero' || inputs.some((i) => (num(i.value) || 0) === 0));
        tr.hidden = !ok; if (ok) vis++;
      });
      const vuoto = $('.pz-vuoto', card);
      if (vuoto) vuoto.hidden = vis > 0 || !rows.length;
    });
  }
  $('#pz-q').addEventListener('input', filtra);
  $$('#pz-filtro input').forEach((i) => i.addEventListener('change', filtra));
  $$('[data-solo-esempio]').forEach((b) => b.addEventListener('click', () => {
    const r = $('#pz-filtro input[value=esempio]'); r.checked = true; filtra();
    $('.pz-bar').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }));
  filtra();

  // ---------------------------------------------------------- modifiche inline
  const bar = $('#pz-save');
  const inputs = $$('input[data-campo]');
  function modificati() { return inputs.filter((i) => !i.disabled && norm(i.value) !== norm(i.dataset.orig)); }
  function aggiorna() {
    const mod = modificati();
    $$('tr.mod').forEach((tr) => tr.classList.remove('mod'));
    mod.forEach((i) => i.closest('tr').classList.add('mod'));
    inputs.forEach((i) => { const v = num(i.value); i.classList.toggle('err', i.value.trim() !== '' && !(v >= 0)); });
    if (!bar) return;
    const righe = new Set(mod.map((i) => i.dataset.tipo + i.dataset.id)).size;
    bar.hidden = !righe;
    $('#pz-nmod').textContent = righe;
    $('#pz-nmod-t').textContent = righe === 1 ? 'prezzo modificato, non ancora salvato' : 'prezzi modificati, non ancora salvati';
  }
  inputs.forEach((i) => i.addEventListener('input', aggiorna));
  inputs.forEach((i) => i.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); salva(); } }));
  $$('[data-usa]').forEach((b) => b.addEventListener('click', () => {
    const i = $('input[data-campo]', b.closest('tr')); i.value = b.dataset.usa; aggiorna(); i.focus();
  }));
  if (bar) {
    $('#pz-annulla').addEventListener('click', () => { inputs.forEach((i) => { i.value = i.dataset.orig; }); aggiorna(); });
    $('#pz-salva').addEventListener('click', salva);
  }
  window.addEventListener('beforeunload', (e) => { if (modificati().length) { e.preventDefault(); e.returnValue = ''; } });

  async function salva() {
    const mod = modificati();
    if (!mod.length) return;
    const bad = mod.find((i) => !(num(i.value) >= 0));
    if (bad) { bad.focus(); toast('Controlla i valori evidenziati: servono numeri maggiori o uguali a zero.', 'err'); return; }
    const voci = new Map();
    mod.forEach((i) => {
      const k = i.dataset.tipo + ':' + i.dataset.id;
      if (!voci.has(k)) voci.set(k, { tipo: i.dataset.tipo, id: +i.dataset.id, valori: {} });
      voci.get(k).valori[i.dataset.campo] = i.value.trim();
    });
    const btn = $('#pz-salva'); btn.disabled = true;
    try {
      const r = await api('/api/prezzi/salva', { method: 'POST', json: { voci: [...voci.values()], nota: $('#pz-nota').value } });
      inputs.forEach((i) => { i.dataset.orig = i.value; });
      toast(`Salvati ${r.salvate} prezzi: i nuovi calcoli useranno questi valori.`);
      setTimeout(() => location.reload(), 700);
    } catch (e) { toast(e.message, 'err'); btn.disabled = false; }
  }

  // ---------------------------------------------------------- conferma valori visibili
  const dlg = $('#dlg-conferma');
  const btnConf = $('#pz-conferma-vis');
  if (btnConf && dlg) {
    $('#dc-ok').addEventListener('change', (e) => { $('#dc-si').disabled = !e.target.checked; });
    btnConf.addEventListener('click', () => {
      const panel = panels.find((p) => p.dataset.panel === tab);
      const rows = $$('tbody tr[data-stato=esempio]', panel).filter((tr) => !tr.hidden);
      if (!rows.length) { toast('In questa scheda non ci sono valori di esempio visibili da confermare.'); return; }
      if (modificati().length) { toast('Prima salva o annulla le modifiche in corso.', 'err'); return; }
      $('#dc-n').textContent = rows.length; $('#dc-ok').checked = false; $('#dc-si').disabled = true;
      dlg.onclose = async () => {
        if (dlg.returnValue !== 'si') return;
        const voci = rows.map((tr) => { const i = $('input[data-campo]', tr); return { tipo: i.dataset.tipo, id: +i.dataset.id }; });
        try {
          const r = await api('/api/prezzi/conferma', { method: 'POST', json: { voci } });
          toast(`Confermati ${r.confermati} valori.`);
          setTimeout(() => location.reload(), 600);
        } catch (e) { toast(e.message, 'err'); }
      };
      dlg.showModal();
    });
  }

  // ---------------------------------------------------------- altri costi
  const form = $('#ce-form');
  if (form) {
    const syncForme = () => { $('#ce-forme').hidden = (form.querySelector('input[name=modalita]:checked') || {}).value !== 'forme'; };
    $$('input[name=modalita]', form).forEach((r) => r.addEventListener('change', syncForme));
    form.addEventListener('reset', () => setTimeout(() => {
      form.elements.id.value = ''; $('#ce-tit').textContent = 'Nuovo costo'; $('#ce-btn').textContent = 'Aggiungi costo'; $('#ce-reset').hidden = true; syncForme();
    }));
    $$('[data-ce-mod]').forEach((b) => b.addEventListener('click', () => {
      const d = JSON.parse(b.dataset.ceMod);
      form.elements.id.value = d.id; form.elements.descrizione.value = d.descrizione; form.elements.importo.value = d.importo;
      $$('input[name=modalita]', form).forEach((r) => { r.checked = r.value === d.modalita; });
      $$('input[name=forme]', form).forEach((c) => { c.checked = (d.forme || []).includes(+c.value); });
      form.elements.attivo.checked = !!d.attivo;
      $('#ce-tit').textContent = 'Modifica costo'; $('#ce-btn').textContent = 'Salva costo'; $('#ce-reset').hidden = false;
      syncForme(); form.scrollIntoView({ behavior: 'smooth', block: 'center' }); form.elements.importo.focus();
    }));
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const d = {
        id: form.elements.id.value || null, descrizione: form.elements.descrizione.value, importo: form.elements.importo.value,
        modalita: (form.querySelector('input[name=modalita]:checked') || {}).value,
        forme: $$('input[name=forme]:checked', form).map((c) => +c.value), attivo: form.elements.attivo.checked,
      };
      try {
        await api('/api/prezzi/extra', { method: 'POST', json: d });
        toast(d.id ? 'Costo aggiornato.' : 'Costo aggiunto: entra nei nuovi calcoli.');
        setTimeout(() => location.reload(), 600);
      } catch (err) { toast(err.message, 'err'); }
    });
    $$('[data-ce-del]').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm(`Eliminare il costo «${b.dataset.nome}»? Le preparazioni già registrate non cambiano.`)) return;
      try { await api(`/api/prezzi/extra/${b.dataset.ceDel}/elimina`, { method: 'POST', json: {} }); toast('Costo eliminato.'); setTimeout(() => location.reload(), 500); }
      catch (err) { toast(err.message, 'err'); }
    }));
    syncForme();
  }
  void esc;
})();
