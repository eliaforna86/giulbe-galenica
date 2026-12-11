/* Forma — ricerca e aggiunta dal catalogo nazionale delle sostanze (pagina Materie prime) */
(function () {
  const { api, toast, euro, esc, debounce } = window.Forma;
  const box = document.getElementById('catalogo-box');
  if (!box) return;
  const input = document.getElementById('cat-q');
  const out = document.getElementById('cat-ris');
  const canAdd = box.dataset.canAdd === '1';

  function badge(fonte) {
    const uff = fonte === 'ufficiale';
    return `<span class="tag ${uff ? 'tag-amber' : ''}">${uff ? 'ufficiale' : 'community'}</span>`;
  }

  function riga(v) {
    const prezzo = (v.prezzo_ufficiale !== null && v.prezzo_ufficiale !== undefined)
      ? `<span class="num">${euro(v.prezzo_ufficiale)}/g</span> <span class="faint" style="font-size:11.5px">riferimento</span>`
      : '<span class="faint">prezzo da inserire</span>';
    let azione;
    if (v.gia_presente) {
      azione = '<span class="tag">già in archivio</span>';
    } else if (canAdd) {
      azione = `<button type="button" class="btn btn-blue cat-add" data-id="${v.id}" data-nome="${esc(v.nome)}">Aggiungi</button>`;
    } else {
      azione = '';
    }
    return `<div class="cat-row" data-norm="${esc(v.nome).toLowerCase()}" style="display:flex;align-items:center;gap:10px;padding:8px 2px;border-top:1px solid var(--line)">
      <div style="flex:1;min-width:0"><b style="font-weight:600">${esc(v.nome)}</b> ${badge(v.fonte)}<div class="faint" style="font-size:12.5px;margin-top:2px">${prezzo}</div></div>
      <div>${azione}</div></div>`;
  }

  async function cerca() {
    const q = input.value.trim();
    if (q.length < 2) { out.hidden = true; out.innerHTML = ''; return; }
    try {
      const data = await api('/api/catalogo?q=' + encodeURIComponent(q));
      const ris = data.risultati || [];
      out.hidden = false;
      out.innerHTML = ris.length
        ? ris.map(riga).join('')
        : '<div class="empty" style="padding:10px">Nessuna voce nel catalogo per questa ricerca.</div>';
    } catch (e) {
      toast(e.message || 'Errore nella ricerca', 'err');
    }
  }

  input.addEventListener('input', debounce(cerca, 250));

  out.addEventListener('click', async (e) => {
    const b = e.target.closest('.cat-add');
    if (!b) return;
    b.disabled = true;
    try {
      const data = await api('/api/catalogo/aggiungi', { method: 'POST', json: { catalogo_id: Number(b.dataset.id) } });
      if (data.gia_presente) {
        toast(data.messaggio || 'Già in archivio');
      } else {
        toast(data.messaggio || 'Sostanza aggiunta');
      }
      // segna la riga come già presente senza rifare la ricerca
      const row = b.closest('.cat-row');
      if (row) row.querySelector('div:last-child').innerHTML = '<span class="tag">già in archivio</span>';
    } catch (e2) {
      b.disabled = false;
      toast(e2.message || "Errore nell'aggiunta", 'err');
    }
  });
})();
