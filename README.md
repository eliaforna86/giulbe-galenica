# Giulbe Galenica — il laboratorio galenico nel browser

Prototipo di SaaS per farmacie italiane: preparazioni magistrali e officinali, prezzo calcolato sulla struttura della Tariffa Nazionale (DM 22/9/2017), etichette modificabili e ristampabili con storico completo, registro, magazzino a lotti, import da Magistra / H2O / qualunque CSV o Excel.

> **Dati dimostrativi.** Onorari, supplementi e prezzi delle sostanze caricati di partenza sono valori di esempio, segnalati come tali nell'app. Vanno verificati sulla Tariffa Nazionale vigente, sulla FUI e sui listini prima di consegnare preparazioni reali. Anche i preset di import «Magistra» e «H2O» sono intestazioni plausibili, non formati ufficiali: la mappatura colonne copre qualsiasi file.

## Avvio rapido

```bash
pip install -r requirements.txt
python3 app.py                    # http://127.0.0.1:5050
```

- `/` landing page · `/registrati` crea una farmacia (prova 30 giorni) · `/demo` farmacia di esempio già popolata
- Il database è un file SQLite in `data/forma.sqlite3` (cartella cambiabile con `FORMA_DATA`).

## Funzioni

| Area | Cosa fa |
|---|---|
| **Preparazioni** | Editor unico: autocompletamento sostanze, q.b., %, mg/ml con conversione per densità; prezzo e anteprima etichetta in tempo reale; numero progressivo annuale; validità → data limite; supplementi automatici (pericolose, stupefacenti) e a scelta; duplica; formulario delle ricette ricorrenti; scorciatoie `N` (nuova), `/` (cerca), `⌘/Ctrl+Invio` (salva e stampa). |
| **Etichette** | Modelli in mm (farmacia o personali per operatore), campi FUI/NBP attivabili, adattamento automatico del testo al formato, modifica diretta cliccando sul testo, **revisioni con motivo obbligatorio** e confronto tra versioni, **ristampa di qualsiasi revisione con motivo registrato**, stampa multi-copia con `@page` della dimensione esatta. |
| **Correzioni** | «Correggi dati» ricalcola prezzo e giacenze (ripristina lo scarico precedente e riapplica il nuovo), crea una nuova revisione dell'etichetta e salva prima/dopo nello storico. Annullamento con motivo e rientro delle quantità nei lotti. |
| **Registro** | Ricerca per numero, nome, paziente, medico o sostanza; filtri per anno e stato; esportazione CSV; foglio di lavorazione A4 stampabile con pesate e firme. |
| **Magazzino** | Lotti con fornitore, scadenza, certificato; scarico FIFO dal lotto che scade prima; avvisi scorta minima e scadenze a 60 giorni; etichetta del lotto. |
| **Banca dati** | Tariffa e onorari modificabili con **versioni ripristinabili**; aggiornamento prezzi da listino fornitori (CSV/Excel) con snapshot; classificazioni pericolose / stupefacenti / dopanti. |
| **Import** | Wizard in 4 passi: file → abbinamento colonne (riconoscimento automatico della sorgente) → anteprima con doppioni ed errori → import. Reimportare lo stesso file non crea duplicati. Ogni preparazione importata ha subito un'etichetta ristampabile. |
| **Accesso** | Account per farmacia, operatori con ruoli (titolare / farmacista / collaboratore), sessioni sicure, CSRF, blocco dopo tentativi falliti, registro attività completo. |
| **Abbonamento** | Piani Solo / Laboratorio / Rete, checkout e portale Stripe, webhook firmato e idempotente. Senza chiavi: modalità demo. |
| **Assistente** | Suggerimento di avvertenze e conservazione, controllo formula, lettura ricetta da foto. Senza chiave AI usa regole interne deterministiche (la lettura foto resta disattivata). |

## Integrazioni (nessuna chiave inclusa)

Copia `.env.example`, compila solo ciò che ti serve ed esporta le variabili prima dell'avvio. Se una chiave manca, l'app continua a funzionare.

| Variabile | Uso |
|---|---|
| `FORMA_SECRET_KEY` | Firma delle sessioni (se assente ne genera una in `data/secret.key`) |
| `FORMA_HTTPS=1` | Cookie solo HTTPS in produzione |
| `STRIPE_SECRET_KEY` | Attiva checkout e portale clienti |
| `STRIPE_PRICE_SOLO`, `STRIPE_PRICE_LABORATORIO` | ID dei prezzi ricorrenti creati in Stripe |
| `STRIPE_WEBHOOK_SECRET` | Verifica degli eventi su `POST /stripe/webhook` (eventi: `checkout.session.completed`, `customer.subscription.*`, `invoice.payment_failed`) |
| `ANTHROPIC_API_KEY` | Attiva l'assistente AI |
| `FORMA_AI_MODEL` | Modello (default `claude-sonnet-5-5`) |

## Deploy su Railway

1. Collega il repository GitHub a un servizio Railway: `railway.json` avvia gunicorn e usa `/salute` come healthcheck.
2. Aggiungi un **volume** montato su `/data` e imposta `FORMA_DATA=/data`, così database e chiave delle sessioni restano tra un deploy e l'altro.
3. Imposta `FORMA_SECRET_KEY` (stringa casuale lunga) e `FORMA_HTTPS=1`.
4. Genera il dominio pubblico. Stripe e AI si attivano aggiungendo le loro variabili, quando vuoi.

## Test

```bash
python3 -m pytest tests -q            # unit + integrazione (client Flask)
python3 tests/e2e_browser.py           # percorso completo nel browser (server avviato su :5050)
```

## Struttura

```
app.py            rotte, API, auth, import, Stripe webhook
db.py             schema SQLite e dati demo
tariffa.py        motore di calcolo del prezzo (parametrico, nessun importo cablato)
importer.py       lettura CSV/XLSX, riconoscimento colonne, normalizzazione, composizioni
integrations.py   Stripe REST e assistente AI con fallback a regole
templates/        pagine (landing.html è autonoma)
static/js         editor, etichette, import
tests/            pytest, fixture fittizie, e2e Playwright
```

## Prima di andare in produzione

1. Verificare e caricare i valori ufficiali di tariffa, onorari e supplementi; spuntare «Ho verificato i valori».
2. Ottenere export reali da Magistra e H2O per affinare i preset di colonne.
3. Termini, informativa privacy e nomina a responsabile del trattamento (dati sanitari): la pagina `/termini` è un segnaposto.
4. Passare a PostgreSQL e a un server WSGI (gunicorn) dietro HTTPS; backup giornalieri.
5. Reset password via email (oggi la password temporanea la genera il titolare).

## Revisione e limiti noti

Una revisione indipendente ha trovato e corretto 15 bug (q.b. con %, mg e mcg, arrotondamento commerciale, integrità di numero e prezzo nelle etichette, validazione tra farmacie, import che scartava righe come doppioni, input sporchi). Ognuno ha un test in `tests/test_review.py`. Ancora da decidere o completare:

- **Numerazione:**
  - una correzione che sposta la data a un altro anno non rinumera la preparazione;
  - due salvataggi nello stesso istante possono collidere: serve un lock o una sequenza su PostgreSQL.
- **Correzioni:** cambiando la data di preparazione, la scadenza non viene ricalcolata in automatico.
- **Ruoli:** oggi il collaboratore può modificare sostanze, caricare lotti e listini, ma non tariffa, operatori o registro attività. Va confermato se è il comportamento voluto.
- **Prova scaduta:** blocca solo le nuove preparazioni. Consultazione, ristampe ed export restano disponibili.
- **Sessioni:** il cambio password non chiude le altre sessioni aperte.
