/* Giulbe — import guidato (file singolo + pacchetto migrazione) */
(function () {
  const { api, toast, esc, num } = window.Forma;
  const $ = (id) => document.getElementById(id);
  const IMP = window.__IMP;
  let st = { token: null, kind: 'preparazioni', headers: [], mapping: {}, sorgente: 'generico' };
  const SRC = { magistra: 'Magistra', h2o: 'H2O Professional', generico: 'formato generico' };
  const LBL = { preparazioni: 'preparazioni', sostanze: 'materie prime', onorari: 'onorari', contenitori: 'contenitori', pazienti: 'pazienti', medici: 'medici', lotti: 'lotti' };
  const APRI = { preparazioni: ['/app/preparazioni', 'Apri il registro'], sostanze: ['/app/sostanze', 'Apri le materie prime'], lotti: ['/app/sostanze', 'Apri le materie prime'], onorari: ['/app/tariffa', 'Apri la tariffa'], contenitori: ['/app/prezzi', 'Apri la configurazione prezzi'], pazienti: ['/app/aggiornamenti', 'Vai agli aggiornamenti'], medici: ['/app/aggiornamenti', 'Vai agli aggiornamenti'] };

  // ---- scelta della via (file / pacchetto / richiedi)
  document.querySelectorAll('input[name=via]').forEach((r) => r.addEventListener('change', () => {
    const v = document.querySelector('input[name=via]:checked').value;
    $('via-file').hidden = v !== 'file';
    $('via-pacchetto').hidden = v !== 'pacchetto';
    $('via-richiedi').hidden = v !== 'richiedi';
  }));

  function kind() { return document.querySelector('input[name=kind]:checked').value; }
  document.querySelectorAll('input[name=kind]').forEach((r) => r.addEventListener('change', () => { $('modalita-box').hidden = kind() !== 'sostanze'; }));

  function step(n) {
    [1, 2, 3, 4].forEach((i) => { $('s' + i).hidden = i !== n; });
    [...$('steps').children].forEach((el, i) => { el.className = i + 1 === n ? 'on' : (i + 1 < n ? 'done' : ''); });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function dropzone(el, onFile) {
    ['dragenter', 'dragover'].forEach((ev) => el.addEventListener(ev, (e) => { e.preventDefault(); el.classList.add('over'); }));
    ['dragleave', 'drop'].forEach((ev) => el.addEventListener(ev, (e) => { e.preventDefault(); el.classList.remove('over'); }));
    el.addEventListener('drop', (e) => { if (e.dataTransfer.files[0]) onFile(e.dataTransfer.files[0]); });
  }

  // ======================================================= via 1 · file singolo
  const drop = $('drop');
  dropzone(drop, upload);
  $('file').addEventListener('change', (e) => { if (e.target.files[0]) upload(e.target.files[0]); });

  async function upload(file) {
    const fd = new FormData(); fd.append('file', file); fd.append('kind', kind());
    drop.querySelector('.serif').textContent = 'Leggo ' + file.name + '…';
    try {
      const res = await fetch('/api/import/analizza', { method: 'POST', body: fd, headers: { 'X-CSRF-Token': Forma.csrf } });
      const r = await res.json();
      if (!res.ok) throw new Error(r.errore || 'File non leggibile');
      st = { token: r.token, kind: r.kind, headers: r.headers, mapping: r.mapping, sorgente: r.sorgente.source, totale: r.totale, anteprima: r.anteprima };
      const conf = Math.round((r.sorgente.confidence || 0) * 100);
      $('src').innerHTML = `<span class="tag ${r.sorgente.source === 'generico' ? '' : 'tag-green'}"><span class="dot"></span>${r.sorgente.source === 'generico' ? 'Formato generico' : 'Sembra ' + SRC[r.sorgente.source] + ' · ' + conf + '%'}</span> <span class="muted" style="font-size:13px">${num(r.totale)} righe · ${esc(r.filename)}</span>`;
      drawMap();
      step(2);
    } catch (e) { toast(e.message, 'err'); drop.querySelector('.serif').textContent = 'Trascina qui il file'; }
  }

  function sample(h) {
    const vals = (st.anteprima || []).map((r) => r[h]).filter((v) => v !== null && v !== undefined && v !== '').slice(0, 2);
    return vals.length ? vals.map((v) => esc(String(v).slice(0, 40))).join(' · ') : '<span class="faint">vuota</span>';
  }

  function drawMap() {
    const req = IMP.required[st.kind];
    const used = new Set(Object.values(st.mapping).filter(Boolean));
    $('map').innerHTML = IMP.campi[st.kind].map(([k, label]) => {
      const v = st.mapping[k];
      return `<div class="map-row ${req.includes(k) ? 'req' : ''} ${v ? 'matched' : ''}">
        <span class="tname"><b style="font-weight:600">${esc(label)}</b></span><span class="arrow">${v ? '●' : '→'}</span>
        <span><select class="in" data-k="${k}"><option value="">— non importare —</option>${st.headers.map((h) => `<option ${h === v ? 'selected' : ''} ${used.has(h) && h !== v ? 'data-used="1"' : ''}>${esc(h)}</option>`).join('')}</select>
        ${v ? `<div class="faint" style="font-size:12px;margin-top:3px">es. ${sample(v)}</div>` : ''}</span></div>`;
    }).join('');
    $('map').querySelectorAll('select').forEach((s) => s.addEventListener('change', () => {
      const k = s.dataset.k; const val = s.value || null;
      Object.keys(st.mapping).forEach((x) => { if (val && st.mapping[x] === val && x !== k) st.mapping[x] = null; });
      st.mapping[k] = val; drawMap();
    }));
  }

  $('back1').addEventListener('click', () => step(1));
  $('back2').addEventListener('click', () => step(2));

  $('go-preview').addEventListener('click', async () => {
    const miss = IMP.required[st.kind].filter((k) => !st.mapping[k]);
    if (miss.length) { toast('Abbina il campo obbligatorio: ' + miss.join(', '), 'err'); return; }
    try {
      const r = await api('/api/import/anteprima', { method: 'POST', json: { token: st.token, kind: st.kind, mapping: st.mapping } });
      $('n-ok').textContent = num(r.valide - r.duplicati); $('n-dup').textContent = num(r.duplicati); $('n-skip').textContent = num(r.scartate); $('n-err').textContent = num(r.n_errori);
      const cols = IMP.campi[st.kind].filter(([k]) => st.mapping[k]);
      const fmt = (v) => v === null || v === undefined ? '<span class="faint">—</span>' : (typeof v === 'boolean' ? (v ? 'sì' : 'no') : esc(String(v)));
      $('prev').innerHTML = `<table class="t"><thead><tr>${cols.map(([, l]) => `<th>${esc(l)}</th>`).join('')}${st.kind === 'preparazioni' ? '<th>Componenti letti</th>' : ''}</tr></thead><tbody>${r.righe.map((row) => `<tr>${cols.map(([k]) => `<td>${fmt(row[k])}</td>`).join('')}${st.kind === 'preparazioni' ? `<td style="font-size:12.5px">${(row.componenti || []).map((c) => esc(c.sostanza) + ' <span class="mono faint">' + (c.qb ? 'q.b.' : (c.quantita ?? '') + ' ' + (c.unita || '')) + '</span>').join('<br>') || '<span class="faint">—</span>'}</td>` : ''}</tr>`).join('')}</tbody></table>`;
      $('err-card').hidden = !r.errori.length;
      $('errs').innerHTML = r.errori.map((e) => `<div class="li"><span class="mono faint" style="font-size:12px;width:70px">riga ${e.row}</span><span>${esc(e.field || '')}</span><span class="r muted" style="font-size:13px">${esc(e.message)}</span></div>`).join('');
      $('go-import').disabled = r.valide - r.duplicati <= 0 && st.kind === 'preparazioni';
      step(3);
    } catch (e) { toast(e.message, 'err'); }
  });

  $('go-import').addEventListener('click', async () => {
    $('go-import').disabled = true;
    try {
      const r = await api('/api/import/esegui', { method: 'POST', json: { token: st.token, kind: st.kind, mapping: st.mapping, sorgente: st.sorgente, modalita: $('magazzino').checked ? 'magazzino' : 'listino' } });
      if (st.kind === 'preparazioni') {
        $('done-txt').textContent = `${r.importate} preparazioni importate, ${r.duplicati} doppioni saltati, ${r.scartate} righe scartate.` + (r.rinumerate ? ` ${r.rinumerate} senza numero valido o in conflitto: hanno ricevuto un nuovo numero, quello originale è nelle note.` : '');
      } else if (st.kind === 'sostanze') {
        $('done-txt').textContent = `${r.nuove} materie prime nuove, ${r.aggiornate} aggiornate, ${r.duplicati} invariate${r.lotti ? `, ${r.lotti} lotti caricati` : ''}. I prezzi importati sono ora i prezzi reali della farmacia.`;
      } else {
        let t = `${r.nuove} ${LBL[st.kind]} nuovi, ${r.aggiornate || 0} aggiornati, ${r.duplicati} già presenti.`;
        if (st.kind === 'lotti' && r.senza_sostanza) t += ` ${r.senza_sostanza} saltati: materia prima non trovata (${(r.mancanti || []).slice(0, 5).join(', ')}).`;
        if (st.kind === 'onorari' || st.kind === 'contenitori') t += ' I prezzi importati sono ora i prezzi reali della farmacia.';
        $('done-txt').textContent = t;
      }
      const a = APRI[st.kind] || ['/app/aggiornamenti', 'Vai agli aggiornamenti'];
      $('done-link').href = a[0]; $('done-link').textContent = a[1];
      step(4);
    } catch (e) { toast(e.message, 'err'); $('go-import').disabled = false; }
  });

  // ======================================================= via 2 · pacchetto zip
  let bundleToken = null;
  const dropZip = $('drop-zip');
  if (dropZip) {
    dropzone(dropZip, uploadZip);
    $('file-zip').addEventListener('change', (e) => { if (e.target.files[0]) uploadZip(e.target.files[0]); });
  }

  async function uploadZip(file) {
    const fd = new FormData(); fd.append('file', file);
    dropZip.querySelector('.serif').textContent = 'Leggo ' + file.name + '…';
    try {
      const res = await fetch('/api/import/bundle/analizza', { method: 'POST', body: fd, headers: { 'X-CSRF-Token': Forma.csrf } });
      const r = await res.json();
      if (!res.ok) throw new Error(r.errore || 'Pacchetto non leggibile');
      bundleToken = r.token;
      $('bundle-file').textContent = r.filename;
      $('bundle-rows').innerHTML = r.files.map((f) => `<tr>
        <td>${esc(f.filename)}</td>
        <td>${f.kind ? esc(LBL[f.kind] || f.kind) : '<span class="tag"><span class="dot"></span>non riconosciuto</span>'}</td>
        <td class="r num">${num(f.totale)}</td>
        <td class="r num">${f.kind ? num(f.nuove) : '—'}</td>
        <td class="r num">${f.kind ? num(f.duplicati) : '—'}</td>
        <td class="muted" style="font-size:12.5px">${f.errore ? esc(f.errore) : ''}</td></tr>`).join('');
      $('bundle-res').hidden = false; $('bundle-done').hidden = true;
      dropZip.querySelector('.serif').textContent = 'Trascina qui migrazione-giulbe.zip';
      $('bundle-res').scrollIntoView({ behavior: 'smooth' });
    } catch (e) { toast(e.message, 'err'); dropZip.querySelector('.serif').textContent = 'Trascina qui migrazione-giulbe.zip'; }
  }

  if ($('go-bundle')) $('go-bundle').addEventListener('click', async () => {
    $('go-bundle').disabled = true;
    try {
      const r = await api('/api/import/bundle/esegui', { method: 'POST', json: { token: bundleToken } });
      const parti = Object.entries(r.riepilogo).map(([k, v]) => `${v.nuove} ${LBL[k] || k}`).filter((s) => !s.startsWith('0 '));
      let t = parti.length ? 'Importati: ' + parti.join(', ') + '.' : 'Nessun dato nuovo da importare (già tutto presente).';
      if (r.non_riconosciuti && r.non_riconosciuti.length) t += ` File non riconosciuti e saltati: ${r.non_riconosciuti.join(', ')}.`;
      t += ' Puoi annullare questa migrazione dagli Aggiornamenti.';
      $('bundle-done-txt').textContent = t;
      $('bundle-res').hidden = true; $('bundle-done').hidden = false;
      window.scrollTo({ top: 0, behavior: 'smooth' });
    } catch (e) { toast(e.message, 'err'); $('go-bundle').disabled = false; }
  });
})();
