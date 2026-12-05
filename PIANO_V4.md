# Giulbe Galenica v4 — piano condiviso (ramo git `anteprima`)

Richiesta del farmacista titolare (cliente reale). Regola d'oro: NON rifare da zero ciò che esiste, NON cambiare
l'impostazione grafica (tema «Officina», classi CSS esistenti) né il funzionamento generale. Si AGGIUNGE.
Il calcolo del prezzo va mantenuto («la macchina va bene»): si sostituiscono i valori fittizi con valori configurabili.

Tre agenti lavorano IN PARALLELO. Architettura moduli: vedi PIANO_V3.md (schema_<area>.py con SCHEMA_SQL/COLUMNS/
seed_farmacia/backfill idempotente, <area>.py con register(app, h)). Già registrati: `prezzi`, `lavorazione`
(app.FEATURE_MODULES) e `schema_prezzi`, `schema_lavorazione` (db.SCHEMA_MODULES). Voci di menu già presenti in
base.html: «Configurazione prezzi» → /app/prezzi, «Foglio di lavorazione» → /app/lavorazione (impostazioni del foglio).
Database di produzione con dati: solo migrazioni additive e idempotenti. Niente commit git. Test verdi:
`python3 -m pytest tests -q` (oggi 180). Rileggi un file condiviso subito prima di ogni Edit puntuale, mai riscritture
complete di file condivisi.

## Proprietà dei file
| Agente | Possiede | Edit puntuali consentiti |
|---|---|---|
| P — Configurazione prezzi | prezzi.py, schema_prezzi.py, templates/app/prezzi*.html, static/js/prezzi.js, tests/test_prezzi.py | tariffa.py (aggiunte retrocompatibili), app.py (solo calcola_prezzo e tariffa_view), avvisi_stampa.py + schema_avvisi_stampa.py (solo per aggiungere UNA regola «prezzo di esempio non confermato»), templates/app/tariffa.html, templates/app/dettaglio.html (solo blocco prezzo) |
| F — Foglio di lavorazione + Simulazione lavorazione | lavorazione.py, schema_lavorazione.py, templates/app/foglio.html, templates/app/lavorazione*.html, templates/app/scheda_tecnica*.html, tests/test_lavorazione.py | templates/app/editor.html, static/js/editor.js, app.py (solo api_crea/crea_preparazione/salva_componenti per i flag di scarico e registrazione), templates/app/dettaglio.html (solo pulsanti di stampa) |
| E — Etichette personalizzate a colori | static/js/label.js (estensioni retrocompatibili), templates/app/templates.html, tests/test_etichette_stile.py | app.py (solo salva_template), static/css/app.css (solo regole nuove .lbl-* in fondo, senza cambiare quelle esistenti), db.py (solo DEFAULT_LABEL_CONFIG con chiavi nuove) |

Riferimenti (foto reali dal cliente): /mnt/user-data/uploads/e9481771-image.jpg (Magistra: pannello «Simulazione
lavorazione»), /mnt/user-data/uploads/b09aa08d-image.jpg (foglio di lavorazione stampato da Magistra),
/mnt/user-data/uploads/718a4f6a-image.jpg (etichetta a colori di riferimento, Centofiori).
