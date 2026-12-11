# Giulbe v7 — Account Proprietario (super-admin / "padrone del palazzo")

Obiettivo: un account super-amministratore sopra le farmacie. Giulbe = il palazzo; ogni farmacia
= un appartamento; questo account = il proprietario. Governa il livello CONDIVISO (che per
costruzione raggiunge tutte le farmacie) e NON tocca mai i dati privati delle farmacie (prezzi,
sostanze, preparazioni, pazienti). Ha anche un suo workspace farmacia normale.

Lavorare su branch `anteprima`, poi deploy dopo test. NON toccare la produzione né `main`.

## Parte A — ruolo e provisioning
- Colonna globale `utenti.proprietario INTEGER DEFAULT 0` (via COLUMNS in uno schema module, es.
  nuovo `schema_proprietario.py`). Un utente con proprietario=1 vede la sezione Proprietario.
- Provisioning `ensure_proprietario(app)` in app.py sul modello di `ensure_admin`: legge
  FORMA_OWNER_EMAIL / FORMA_OWNER_PASSWORD / FORMA_OWNER_NOME (+ FORMA_OWNER_RESET=1 per reset
  password). Crea una farmacia dedicata (es. nome "Giulbe — Proprietario", piano 'illimitato',
  stato 'active') e un utente titolare con proprietario=1. Idempotente. Chiamarlo in create_app
  dopo ensure_admin. Se le env non ci sono, non fare nulla.
- Decorator `@proprietario_required` (403 se non proprietario).

## Parte B — tabelle globali (schema_proprietario.py, GLOBALI, no farmacia_id dove indicato)
- `comunicazioni`: id, titolo, testo, richiedi_conferma INTEGER DEFAULT 0, attiva INTEGER DEFAULT 1,
  created_at, autore_utente_id. GLOBALE (vale per tutte le farmacie).
- `comunicazioni_lette`: id, comunicazione_id, farmacia_id, utente_id, letta_at. Una riga per
  farmacia che conferma (UNIQUE su comunicazione_id+farmacia_id).
- `attivita_proprietario`: id, utente_id, azione, dettagli (TEXT/JSON), created_at. Log globale
  delle azioni da proprietario.
- backfill idempotente.

## Parte C — console proprietario (app.py, templates/app/proprietario*.html)
Tutte le rotte `@login_required @proprietario_required`, prefisso `/proprietario`:
1. `GET /proprietario` — **Palazzo**: elenco farmacie con: nome, città, piano, stato, n. utenti,
   n. sostanze, n. preparazioni, data creazione/ultimo accesso (query aggregate globali, sola
   lettura). Numeri generali in testa (tot farmacie, tot preparazioni…).
2. `GET/POST /proprietario/catalogo` — **Catalogo nazionale**: lista catalogo_sostanze con ricerca,
   aggiungi/modifica (nome, prezzo_ufficiale, fonte), elimina. Le modifiche sono globali → tutte le
   farmacie. Ogni modifica scrive in attivita_proprietario. (Riusa la tabella catalogo_sostanze v6.)
3. `GET/POST /proprietario/comunicazioni` — **Comunicazioni**: form nuova comunicazione (titolo,
   testo, casella "richiedi conferma di lettura"). Elenco comunicazioni inviate con, per ciascuna,
   il contatore "letta da X farmacie su N" e la possibilità di vedere l'elenco di chi ha
   confermato / chi manca (se richiedi_conferma). Poter disattivare una comunicazione.
   Scrive in attivita_proprietario.
4. `GET /proprietario/registro` — **Registro attività**: tutte le righe attivita_proprietario,
   più recenti prima, con data, azione, dettagli.
Menu: in base.html, voce "Proprietario" visibile solo se g.user.proprietario.

## Parte D — banner comunicazioni lato farmacia (base.html + rotta)
- In cima all'area farmacia (dentro base.html, area app), mostrare le comunicazioni `attiva=1` che
  questa farmacia non ha ancora letto/chiuso.
  - Se `richiedi_conferma=0`: banner con "Chiudi" (dismiss locale per utente/farmacia: registra una
    riga in comunicazioni_lette comunque, così sparisce e non riappare).
  - Se `richiedi_conferma=1`: banner con pulsante "Ho letto / Ricevuto". Al clic, `POST
    /api/comunicazioni/<id>/letta` (CSRF) registra in comunicazioni_lette (farmacia_id, utente_id,
    now) e il banner sparisce per quella farmacia.
- Una comunicazione sparisce per una farmacia quando esiste una riga in comunicazioni_lette per
  quella farmacia. Il proprietario NON vede banner per sé (o li vede come farmacia sua, va bene).
- Attenzione: queste query girano in base.html su ogni pagina → tenerle leggere (una query
  indicizzata), e NON mostrarle nelle pagine /proprietario.

## Parte E — test (tests/test_proprietario.py)
- provisioning ensure_proprietario idempotente; flag proprietario; @proprietario_required 403 per
  utente normale, 200 per proprietario.
- Palazzo mostra le farmacie esistenti.
- Catalogo: il proprietario aggiunge/modifica/elimina una voce → si riflette in catalogo_sostanze
  (quindi su /api/catalogo di una farmacia qualsiasi); scrive attivita_proprietario.
- Comunicazioni: crea con richiedi_conferma → appare come banner a una farmacia; la farmacia fa
  POST letta → registrata; il contatore del proprietario sale; farmacia che ha letto non vede più
  il banner; isolamento tra farmacie (A legge, B no).
- Registro attività elenca le azioni.
- CSRF sulle POST; ruoli; isolamento: un utente normale non raggiunge nessuna rotta /proprietario.
Suite verde (attuale 284 + nuovi). Non toccare tests/e2e_browser.py.

NB credenziali reali: verranno iniettate da env (FORMA_OWNER_*) in produzione dal coordinatore;
l'agente non le hardcoda.
