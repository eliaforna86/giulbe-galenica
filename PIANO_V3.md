# Giulbe Galenica v3 — piano di lavoro condiviso tra agenti

Tre agenti lavorano IN PARALLELO sullo stesso repository (/home/claude/forma). Rispetta la proprietà dei file:
modifica solo i tuoi; per i file condivisi usa piccole modifiche puntuali (Edit) rileggendo il file subito prima,
MAI riscritture complete. Non fare commit git (lo fa il coordinatore). Lascia verdi i test: `python3 -m pytest tests -q`.

## Architettura per i nuovi moduli (già pronta)
- **Schema DB**: crea `schema_<area>.py` con `SCHEMA_SQL` (solo CREATE TABLE/INDEX IF NOT EXISTS), `COLUMNS`
  [(tabella, colonna, "TIPO DEFAULT ...")] per aggiungere colonne a tabelle esistenti, `seed_farmacia(conn, farmacia_id)`
  per dati iniziali di una farmacia nuova e `backfill(conn)` idempotente per le farmacie GIÀ esistenti in produzione.
  `db.init_db` li applica in automatico (vedi `db.SCHEMA_MODULES`). Il database di produzione contiene già dati:
  le migrazioni devono essere additive e sicure.
- **Rotte**: crea `<area>.py` con `def register(app, h)`; `h` contiene gli helper (db, login_required, role_required,
  fid, parametri, get_prep, comps_of, farmacia_row, calcola_prezzo, build_label_data, template_per_utente, numero_txt,
  fmt_euro, fmt_num, fmt_data, parse_float, sostanze_index, tariffa, ext, importer, USO_TXT). Registrato da
  `app.FEATURE_MODULES`. Ogni query DEVE filtrare per farmacia_id. POST/PUT con CSRF (form: campo `csrf`; fetch:
  header `X-CSRF-Token`, già gestito da `Forma.api` in static/js/common.js). Ruoli: titolare/farmacista/collaboratore.
- **Template**: estendi `base.html`, usa le classi esistenti (page-head con `<h1>… <em>parola</em></h1>`, card, card-h,
  card-b, fields f2/f3/f4, label.f, in, btn, btn-blue = primario, btn-ink = secondario, tag tag-green/amber/red/blue,
  t (tabelle), dlg (dialog), chips/chip, empty, kv, list). Il tema grafico lo sta rifacendo il designer: non scrivere
  CSS di pagina con colori fissi, usa le variabili (--ink, --muted, --line, --card, --blue, --green, --amber, --red).
- Testi in italiano, da farmacista. Valori normativi che non puoi garantire: segnali «da verificare».

## Proprietà dei file
| Agente | Possiede (può creare/riscrivere) | Può toccare con Edit puntuali |
|---|---|---|
| A — Avvisi + stampa A4 | avvisi_stampa.py, schema_avvisi_stampa.py, static/js/avvisi.js, static/js/foglio_a4.js, templates/app/avvisi*.html, templates/app/fogli*.html, templates/app/stampa_a4.html, templates/app/dettaglio.html, templates/app/stampa.html, templates/app/etichetta.html, tests/test_avvisi_stampa.py | app.py (solo api_crea / api_modifica / api_stampa per i blocchi gravi), static/js/label.js (solo aggiunte retrocompatibili) |
| B — Magazzino, anagrafiche, tariffazione avanzata | magazzino.py, schema_magazzino.py, templates/app/sostanza.html, templates/app/sostanze.html, templates/app/anagrafiche*.html, templates/app/contenitori*.html, templates/app/tracciabilita*.html, templates/app/resoconto*.html, templates/app/editor.html, static/js/editor.js, templates/app/formulario.html, tests/test_magazzino.py | app.py (crea_preparazione, salva_componenti, calcola_prezzo, preparazioni), tariffa.py (aggiunte retrocompatibili), db.py (solo seed) |
| C — Designer | static/css/app.css, templates/base.html, templates/_macros.html, templates/auth/*, templates/app/dashboard.html, templates/landing.html, templates/errore.html, templates/legale.html, static/img/* | nessun altro file |

Hook già presenti: `static/js/editor.js` chiama `window.GiulbeAvvisi.aggiorna(payload, prezzo)` a ogni ricalcolo e
`await window.GiulbeAvvisi.conferma(payload, {fase, prep_id})` prima di salvare (false = annulla). Nell'editor c'è
`<section class="card" id="avvisi-live" hidden>` per il pannello avvisi live, e `avvisi.js` è già incluso.

## Rotte nuove previste (il designer le mette nel menu con percorsi fissi)
- A: `/app/avvisi` (regole avvisi), `/app/fogli` (formati fogli A4)
- B: `/app/anagrafiche` (pazienti e medici), `/app/contenitori`, `/app/tracciabilita` (ricerca per lotto), `/app/resoconto`

Riferimento concorrente (Magistra, screenshot reali): /mnt/user-data/uploads/d1e712c7-image.jpg (lista lotti),
d6274570-image.jpg (modifica lotto), 8c64e7b9-image.jpg (lista lotti completa), 4ee7335d-image.jpg (registro preparazioni),
0445d600-image.jpg (home), 515cf42d-image.jpg (nuova formula). Mockup grafica desiderata: 9b587c79-image.png.
