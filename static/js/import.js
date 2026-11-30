/* Forma — import guidato */
(function () {
  const { api, toast, esc, num } = window.Forma;
  const $ = (id) => document.getElementById(id);
  const IMP = window.__IMP;
  let st = { token: null, kind: 'preparazioni', headers: [], mapping: {}, sorgente: 'generico' };
  const SRC = { magistra: 'Magistra', h2o: 'H2O Professional', generico: 'formato generico' };

  function kind() { return document.querySelector('input[name=kind]:checked').value; }
  document.querySelectorAll('input[name=kind]').forEach((r) => r.addEventListener('change', () => { $('modalita-box').hidden = kind() !== 'sostanze'; }));

  function step(n) {
    [1, 2, 3, 4].forEach((i) => { $('s' + i).hidden = i !== n; });
    [...$('steps').children].forEach((el, i) => { el.className = i + 1 === n ? 'on' : (i + 1 < n ? 'done' : ''); });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  const drop = $('drop');
  ['dragenter', 'dragover'].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove('over'); }));
  drop.addEventListener('drop', (e) => { if (e.dataTransfer.files[0]) upload(e.dataTransfer.files[0]); });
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
      } else {
        $('done-txt').textContent = `${r.nuove} sostanze nuove, ${r.aggiornate} aggiornate, ${r.duplicati} invariate${r.lotti ? `, ${r.lotti} lotti caricati` : ''}. La versione precedente dei prezzi è ripristinabile da Tariffa › Versioni.`;
        $('done-link').href = '/app/sostanze'; $('done-link').textContent = 'Apri le materie prime';
      }
      step(4);
    } catch (e) { toast(e.message, 'err'); $('go-import').disabled = false; }
  });
})();
