# Giulbe v5 — Importa archivio completo + pacchetto migrazione Magistra

Obiettivo: nella sezione **Importa archivio** il cliente, in autonomia, porta TUTTO il suo
storico da Magistra (o altro software) dentro Giulbe e continua a lavorare da dove era: prezzi
materie prime, onorari/tariffa, contenitori, pazienti, medici, lotti, preparazioni.

Vincolo chiave: il file `.fdb` di Magistra è **cifrato** (DBCRYPT) → non leggibile dal cloud.
Quindi i dati escono dal PC del cliente dove Magistra è installato (lì sono in chiaro), tramite
uno **strumento di migrazione** che produce un `migrazione-giulbe.zip` di CSV, poi caricato qui.
Lo strumento va validato UNA volta su un Magistra reale prima di attivare il download pubblico.

NON toccare la webapp di produzione: si lavora su branch `anteprima`. Deploy in produzione delle
parti verificate solo dopo i test; pulsante download strumento = BETA finché non validato.

---

## Parte A — importer.py (estensione, NON riscrivere)

Base attuale: kinds `preparazioni`, `sostanze`; legge CSV/XLSX; detect_source; suggest_mapping;
normalize; dedupe_key; PRESETS (alias plausibili, non ufficiali).

1. Aggiungere kinds a `TARGET_FIELDS` + `REQUIRED`:
   - `onorari` (→ tabella `forme`): campi codice, nome, unita, quantita_base, onorario_base,
     quantita_incremento, incremento, recipiente, validita_giorni, uso. REQUIRED: nome.
   - `contenitori` (→ `contenitori`): nome, tipo, capienza, unita, prezzo, fornitore. REQUIRED: nome.
   - `pazienti` (→ `pazienti`): nome, codice_fiscale, telefono, email, note. REQUIRED: nome.
   - `medici` (→ `medici`): nome, specializzazione, albo, telefono, email. REQUIRED: nome.
   - `lotti` (→ `lotti`): sostanza (nome/cas), lotto, scadenza, quantita, fornitore. REQUIRED: sostanza, lotto.
   Nota: `sostanze` già copre prezzo_grammo (prezzo materia prima) + densità → aggiungere campo `densita`.
2. PRESETS: aggiungere alias plausibili Magistra per i nuovi kinds (restano NON ufficiali, commento).
3. `normalize` per i nuovi kinds (riuso parse_number/parse_date/_text/_parse_bool).
4. `dedupe_key` per i nuovi kinds (pazienti: cf o nome; medici: albo o nome; contenitori: nome+capienza;
   lotti: sostanza+lotto; onorari: codice o nome).
5. **Bundle**: nuova funzione `read_bundle(zip_bytes) -> list[{filename, kind, headers, rows, mapping, sorgente}]`:
   apre lo zip, per ogni CSV/XLSX rileva il kind dagli header (nuova `detect_kind(headers)`), propone mapping.
   Supportare anche un `manifest.json` nello zip (prodotto dallo strumento) che dichiara già kind per file.
6. MAX dimensioni e messaggi errore in italiano. Solo stdlib + openpyxl + zipfile.

## Parte B — app.py (executors, idempotenti, farmacia_id, ruoli, CSRF)

1. Executor per ogni nuovo kind (sul modello di `importa_sostanze`):
   - `importa_onorari`: upsert su `forme` per codice/nome; imposta `prezzo_stato='confermato'`.
   - `importa_contenitori`, `importa_pazienti`, `importa_medici`, `importa_lotti` (lotti su sostanza esistente, salta se sostanza assente e lo segnala).
   - prezzi importati (sostanze, forme, contenitori) → reali → `prezzo_stato='confermato'`, `fonte='import:<sorgente>'`.
     Impostare anche `parametri` `dati_demo=0` se si importano onorari reali (il titolare ha i suoi valori).
2. Ruoli: prezzi/onorari/contenitori = solo titolare; pazienti/medici/lotti/preparazioni = titolare o farmacista.
3. Endpoint pacchetto:
   - `POST /api/import/bundle/analizza` (zip) → anteprima per file con conteggi e duplicati.
   - `POST /api/import/bundle/esegui` → importa tutti i file nell'ordine giusto
     (sostanze→lotti, onorari, contenitori, pazienti, medici, preparazioni) in UNA transazione per file,
     con riepilogo totale. Snapshot in `versioni_dati` per poter annullare.
4. Riusare token upload esistente (`_carica_import`) per i singoli file.

## Parte C — templates/app/import.html (UI a tre vie, tema Officina)

Tre schede/scelte, nessun gergo tecnico:
1. **«Ho un Excel/CSV»** — flusso attuale (per tipo), con mappatura colonne e anteprima. Esteso ai nuovi kinds.
2. **«Vengo da Magistra (o altro gestionale)»** — pannello che spiega in 3 passi: scarica lo strumento
   Giulbe → doppio clic sul PC dove c'è il gestionale → carica qui `migrazione-giulbe.zip`.
   Dropzone per lo zip → anteprima complessiva (quante preparazioni, sostanze, prezzi, pazienti…) → conferma.
   Pulsante download strumento con stato **BETA** (attributo `data-beta`), testo: "in validazione".
3. **«Richiedi i tuoi dati»** — nota breve: diritto di portabilità, i dati sono della farmacia; come chiederli.
Avviso chiaro che i prezzi importati diventano i prezzi reali della farmacia (niente più «esempio»).

## Parte D — tests/

- `tests/test_import_v5.py`: ogni nuovo kind (normalize+executor+dedupe), bundle zip multi-file,
  prezzi importati → prezzo_stato confermato, ruoli, CSRF, isolamento farmacia, idempotenza (re-import = 0 nuovi).
- Non toccare tests/e2e_browser.py.
- Obiettivo: suite verde (attuale 237 + nuovi).

## Parte E — Strumento di migrazione (fatto dal coordinatore, non dall'agente)

`strumento-migrazione/` : dumper generico Firebird→zip di CSV + manifest.json. Schema-agnostico
(enumera RDB$RELATIONS, scarica ogni tabella utente). Istruzioni per il cliente. BETA fino a prova reale.
