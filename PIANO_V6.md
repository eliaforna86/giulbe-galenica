# Giulbe v6 — Catalogo nazionale delle sostanze

Obiettivo: ogni farmacia che entra in Giulbe parte da un **catalogo ufficiale** di sostanze
(Allegato A della Tariffa Nazionale DM 22/9/2017, 180 voci con prezzo ufficiale al grammo) e può
**cercare e aggiungere** sostanze da questo catalogo con un clic. Il catalogo è **condiviso tra
tutti gli account** e **cresce da solo**: quando una farmacia importa o aggiunge una sostanza non
presente, il suo NOME entra nel catalogo comune (come fonte 'community') e diventa suggeribile a
tutte. NON si condividono i prezzi privati né altri dati della farmacia: solo il nome.

Dati ufficiali già pronti: `dati_catalogo_ufficiale.json` (lista di {nome, prezzo} — prezzo €/g).

NON toccare la produzione: lavorare su branch `anteprima`, poi deploy dopo i test.

## Parte A — schema (nuovo modulo `schema_catalogo.py`, GLOBALE, non per farmacia)
Tabella `catalogo_sostanze`:
- id INTEGER PK
- nome TEXT NOT NULL
- nome_norm TEXT NOT NULL UNIQUE  (lower + trim, per dedup e ricerca)
- prezzo_ufficiale REAL NULL      (solo per le voci ufficiali)
- fonte TEXT NOT NULL DEFAULT 'community'  ('ufficiale' | 'community')
- created_at TEXT
Indice su nome_norm. `backfill(conn)` idempotente.
Seed (in `seed()` del modulo, eseguito una volta a livello globale, non per farmacia):
leggere `dati_catalogo_ufficiale.json` dalla root del progetto e inserire le 180 voci con
fonte='ufficiale' e prezzo_ufficiale; idempotente (INSERT OR IGNORE su nome_norm). Se il file non
c'è, non fallire.
Registrare il modulo in `db.SCHEMA_MODULES`. NB: le tabelle finora sono per-farmacia; questa è
globale (nessuna colonna farmacia_id) — assicurarsi che init_db/seed la gestiscano una sola volta.

## Parte B — crescita del catalogo (app.py)
Helper `catalogo_upsert(nome, prezzo_ufficiale=None, fonte='community')`:
- normalizza nome; INSERT OR IGNORE in catalogo_sostanze. Mai sovrascrivere una voce 'ufficiale'
  con una 'community'. Mai salvare prezzi privati delle farmacie.
Chiamarlo:
- in `importa_sostanze` per ogni sostanza importata (fonte 'community', senza prezzo);
- in `salva_sostanza_form` nel ramo creazione (INSERT) per ogni nuova sostanza manuale.
Non bloccare mai il flusso se l'upsert fallisce (try/except, log soft).

## Parte C — API + aggiunta dal catalogo (app.py)
- `GET /api/catalogo?q=<testo>` → JSON lista (max 30) di voci che contengono q (per nome_norm),
  ordinate: prima 'ufficiale', poi alfabetico. Ogni voce: {id, nome, prezzo_ufficiale, fonte,
  gia_presente} dove gia_presente = esiste già una sostanza con lo stesso nome_norm nella farmacia
  corrente. Filtra per sessione/login; q>=2 caratteri.
- `POST /api/catalogo/aggiungi` {catalogo_id} (CSRF) → crea nella farmacia corrente una sostanza
  dal catalogo: nome dal catalogo, prezzo_grammo = prezzo_ufficiale (se presente, altrimenti 0,
  da confermare), unita 'g', fonte='catalogo', prezzo_stato='esempio' se prezzo da catalogo
  ufficiale (è un prezzo di riferimento, non quello reale della farmacia) oppure gestire come
  preferisci ma marcare che il prezzo va verificato. Dedup: se esiste già nella farmacia, non
  duplicare, ritorna messaggio. Ruoli: titolare o farmacista. Audit.

## Parte D — UI (templates/app/sostanze.html + eventuale static/js)
Nella pagina Materie prime (`/app/sostanze`), in cima, un riquadro **"Aggiungi dal catalogo
nazionale"**: una casella di ricerca che chiama `/api/catalogo?q=`, mostra i risultati (nome +
prezzo ufficiale + badge "ufficiale"/"community" + "già in archivio" se presente), e un pulsante
"Aggiungi" per ciascuno che chiama `/api/catalogo/aggiungi` e aggiorna la lista. Tema Officina,
coerente col resto. Spiegare in una riga che il prezzo ufficiale è un riferimento da verificare.
Mantenere il pulsante esistente "Nuova sostanza" per le personalizzate.

## Parte E — test (tests/test_catalogo.py)
- seed: 180 voci ufficiali presenti, idempotente (doppio init non duplica).
- catalogo_upsert: nuova community aggiunta; non sovrascrive ufficiale; import e creazione manuale
  popolano il catalogo.
- /api/catalogo: ricerca per testo, flag gia_presente corretto, isolamento per farmacia del flag.
- /api/catalogo/aggiungi: crea la sostanza nella farmacia, prezzo dal catalogo, no duplicati,
  ruoli, CSRF.
- globalità: una sostanza community aggiunta dalla farmacia A è suggerita anche alla farmacia B.
Suite verde (attuale ~264 + nuovi). Non toccare tests/e2e_browser.py.
