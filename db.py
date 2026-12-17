"""Database SQLite di Giulbe Galenica: schema, connessione e dati demo.

Tutti i valori di tariffa, onorari e prezzi sostanze caricati qui sono DEMO:
vanno verificati sul DM 22/9/2017 (Tariffa Nazionale), sulla FUI vigente e sui
listini dei fornitori prima dell'uso reale. L'app li segnala come tali.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, datetime, timedelta

from flask import g, current_app

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS farmacie (
  id INTEGER PRIMARY KEY,
  nome TEXT NOT NULL,
  ragione_sociale TEXT, indirizzo TEXT, cap TEXT, citta TEXT, provincia TEXT,
  telefono TEXT, email TEXT, piva TEXT, direttore TEXT, codice_asl TEXT,
  piano TEXT DEFAULT 'prova', stato_abbonamento TEXT DEFAULT 'trialing',
  prova_fino TEXT, stripe_customer_id TEXT, stripe_subscription_id TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS utenti (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  nome TEXT NOT NULL,
  email TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  ruolo TEXT NOT NULL DEFAULT 'farmacista' CHECK (ruolo IN ('titolare','farmacista','collaboratore')),
  iniziali TEXT,
  attivo INTEGER NOT NULL DEFAULT 1,
  last_login TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sostanze (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  nome TEXT NOT NULL,
  cas TEXT,
  prezzo_grammo REAL NOT NULL DEFAULT 0,
  unita TEXT NOT NULL DEFAULT 'g',
  densita REAL NOT NULL DEFAULT 1,
  pericolosa INTEGER NOT NULL DEFAULT 0,
  stupefacente TEXT,
  dopante INTEGER NOT NULL DEFAULT 0,
  scorta_minima REAL DEFAULT 0,
  ruolo_tipico TEXT DEFAULT 'attivo',
  fonte TEXT DEFAULT 'demo',
  note TEXT,
  attiva INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_sostanze_f ON sostanze(farmacia_id, nome);

CREATE TABLE IF NOT EXISTS lotti (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  sostanza_id INTEGER NOT NULL REFERENCES sostanze(id) ON DELETE CASCADE,
  lotto TEXT NOT NULL, fornitore TEXT, scadenza TEXT,
  quantita_iniziale REAL NOT NULL DEFAULT 0, quantita_residua REAL NOT NULL DEFAULT 0,
  prezzo_acquisto REAL, certificato TEXT,
  data_carico TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS forme (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  codice TEXT NOT NULL, nome TEXT NOT NULL,
  unita TEXT NOT NULL DEFAULT 'g',
  quantita_base REAL NOT NULL, onorario_base REAL NOT NULL,
  quantita_incremento REAL NOT NULL DEFAULT 0, incremento REAL NOT NULL DEFAULT 0,
  recipiente REAL NOT NULL DEFAULT 0,
  validita_giorni INTEGER DEFAULT 30,
  uso TEXT DEFAULT 'esterno',
  note TEXT
);

CREATE TABLE IF NOT EXISTS supplementi (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  codice TEXT NOT NULL, descrizione TEXT NOT NULL,
  importo REAL NOT NULL, condizione TEXT NOT NULL DEFAULT 'manuale'
);

CREATE TABLE IF NOT EXISTS parametri (
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  chiave TEXT NOT NULL, valore TEXT,
  PRIMARY KEY (farmacia_id, chiave)
);

CREATE TABLE IF NOT EXISTS preparazioni (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  numero INTEGER NOT NULL, anno INTEGER NOT NULL,
  tipo TEXT NOT NULL DEFAULT 'magistrale',
  nome TEXT NOT NULL,
  forma_id INTEGER REFERENCES forme(id),
  forma_nome TEXT,
  quantita REAL, unita TEXT,
  paziente TEXT, medico TEXT, ricetta TEXT,
  posologia TEXT, modo_uso TEXT, avvertenze TEXT, conservazione TEXT,
  uso TEXT DEFAULT 'esterno',
  data_preparazione TEXT NOT NULL, scadenza TEXT,
  stato TEXT NOT NULL DEFAULT 'allestita',
  prezzo_json TEXT, prezzo_totale REAL,
  supplementi_manuali TEXT,
  operatore_id INTEGER REFERENCES utenti(id),
  controllore TEXT,
  note TEXT,
  origine TEXT DEFAULT 'forma',
  chiave_import TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (farmacia_id, anno, numero)
);
CREATE INDEX IF NOT EXISTS ix_prep_f ON preparazioni(farmacia_id, anno, numero);

CREATE TABLE IF NOT EXISTS componenti (
  id INTEGER PRIMARY KEY,
  preparazione_id INTEGER NOT NULL REFERENCES preparazioni(id) ON DELETE CASCADE,
  sostanza_id INTEGER REFERENCES sostanze(id),
  nome TEXT NOT NULL,
  quantita REAL, unita TEXT DEFAULT 'g', qb INTEGER DEFAULT 0,
  lotto_id INTEGER REFERENCES lotti(id),
  lotto_txt TEXT,
  scarichi_json TEXT,
  ordine INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS template_etichette (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  utente_id INTEGER REFERENCES utenti(id) ON DELETE CASCADE,
  nome TEXT NOT NULL,
  larghezza_mm REAL NOT NULL DEFAULT 90, altezza_mm REAL NOT NULL DEFAULT 60,
  config_json TEXT NOT NULL,
  predefinito INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS etichette (
  id INTEGER PRIMARY KEY,
  preparazione_id INTEGER NOT NULL REFERENCES preparazioni(id) ON DELETE CASCADE,
  revisione INTEGER NOT NULL,
  template_id INTEGER REFERENCES template_etichette(id),
  dati_json TEXT NOT NULL,
  motivo TEXT,
  operatore_id INTEGER REFERENCES utenti(id),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (preparazione_id, revisione)
);

CREATE TABLE IF NOT EXISTS stampe (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  preparazione_id INTEGER NOT NULL REFERENCES preparazioni(id) ON DELETE CASCADE,
  etichetta_id INTEGER REFERENCES etichette(id),
  revisione INTEGER, copie INTEGER DEFAULT 1,
  tipo TEXT DEFAULT 'etichetta',
  motivo TEXT, operatore_id INTEGER REFERENCES utenti(id),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS formulario (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  nome TEXT NOT NULL, tipo TEXT DEFAULT 'magistrale',
  forma_id INTEGER REFERENCES forme(id),
  quantita REAL, unita TEXT,
  componenti_json TEXT NOT NULL DEFAULT '[]',
  posologia TEXT, modo_uso TEXT, avvertenze TEXT, conservazione TEXT,
  validita_giorni INTEGER, uso TEXT DEFAULT 'esterno', note TEXT,
  utilizzi INTEGER DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS versioni_dati (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  tipo TEXT NOT NULL, versione TEXT NOT NULL, fonte TEXT,
  righe INTEGER DEFAULT 0, nuove INTEGER DEFAULT 0, aggiornate INTEGER DEFAULT 0,
  note TEXT, snapshot_json TEXT,
  operatore_id INTEGER REFERENCES utenti(id),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS import_jobs (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  tipo TEXT, sorgente TEXT, filename TEXT,
  righe INTEGER, importate INTEGER, duplicati INTEGER, scartate INTEGER,
  operatore_id INTEGER REFERENCES utenti(id),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  utente_id INTEGER REFERENCES utenti(id),
  azione TEXT NOT NULL, entita TEXT, entita_id INTEGER, dettagli TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_audit_f ON audit(farmacia_id, created_at);

CREATE TABLE IF NOT EXISTS stripe_eventi (
  id TEXT PRIMARY KEY, tipo TEXT, ricevuto_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        path = current_app.config["DATABASE"]
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        conn = sqlite3.connect(path, detect_types=0)
        conn.row_factory = lambda cur, row: {d[0]: v for d, v in zip(cur.description, row)}
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


# Moduli che estendono lo schema. Ognuno espone:
#   SCHEMA_SQL: str con CREATE TABLE/INDEX IF NOT EXISTS
#   COLUMNS: lista di (tabella, colonna, dichiarazione SQL) da aggiungere se mancano
#   seed_farmacia(conn, farmacia_id) opzionale: dati iniziali per una nuova farmacia
#   backfill(conn) opzionale: completa i dati delle farmacie esistenti (deve essere idempotente)
SCHEMA_MODULES = ["schema_avvisi_stampa", "schema_magazzino", "schema_prezzi", "schema_lavorazione", "schema_catalogo", "schema_proprietario"]


def _extensions():
    import importlib
    mods = []
    for name in SCHEMA_MODULES:
        try:
            mods.append(importlib.import_module(name))
        except ModuleNotFoundError as e:
            if e.name != name:
                raise
    return mods


def add_column(conn, table: str, col: str, decl: str) -> None:
    """Aggiunge una colonna se non esiste (migrazione sicura su database già in uso)."""
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def init_db(app) -> None:
    with app.app_context():
        conn = get_db()
        conn.executescript(SCHEMA)
        for m in _extensions():
            if getattr(m, "SCHEMA_SQL", None):
                conn.executescript(m.SCHEMA_SQL)
            for table, col, decl in getattr(m, "COLUMNS", []):
                add_column(conn, table, col, decl)
            if hasattr(m, "backfill"):
                m.backfill(conn)
        conn.commit()


def q(sql: str, args: tuple | list = (), one: bool = False):
    cur = get_db().execute(sql, args)
    rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows


def ex(sql: str, args: tuple | list = ()) -> int:
    conn = get_db()
    cur = conn.execute(sql, args)
    conn.commit()
    return cur.lastrowid


def audit(farmacia_id: int, utente_id: int | None, azione: str, entita: str | None = None,
          entita_id: int | None = None, dettagli: dict | str | None = None) -> None:
    if isinstance(dettagli, dict):
        dettagli = json.dumps(dettagli, ensure_ascii=False)
    ex("INSERT INTO audit (farmacia_id, utente_id, azione, entita, entita_id, dettagli) VALUES (?,?,?,?,?,?)",
       (farmacia_id, utente_id, azione, entita, entita_id, dettagli))


# ---------------------------------------------------------------- dati demo

# (nome, cas, €/g DEMO, unità, densità, pericolosa, ruolo)
SOSTANZE_DEMO = [
    ("Acido salicilico", "69-72-7", 0.09, "g", 1, 0, "attivo"),
    ("Urea", "57-13-6", 0.03, "g", 1, 0, "attivo"),
    ("Idrocortisone acetato", "50-03-3", 1.85, "g", 1, 0, "attivo"),
    ("Betametasone valerato", "2152-44-5", 9.40, "g", 1, 1, "attivo"),
    ("Clobetasolo propionato", "25122-46-7", 14.20, "g", 1, 1, "attivo"),
    ("Minoxidil", "38304-91-5", 0.95, "g", 1, 1, "attivo"),
    ("Finasteride", "98319-26-7", 6.80, "g", 1, 1, "attivo"),
    ("Acido glicolico 70% soluzione", "79-14-1", 0.06, "g", 1.27, 1, "attivo"),
    ("Metronidazolo", "443-48-1", 0.42, "g", 1, 0, "attivo"),
    ("Ossido di zinco", "1314-13-2", 0.03, "g", 1, 0, "attivo"),
    ("Mentolo", "2216-51-5", 0.11, "g", 1, 0, "attivo"),
    ("Canfora", "76-22-2", 0.08, "g", 1, 1, "attivo"),
    ("Nifedipina", "21829-25-4", 3.10, "g", 1, 1, "attivo"),
    ("Lidocaina cloridrato", "73-78-9", 0.88, "g", 1, 1, "attivo"),
    ("Omeprazolo", "73590-58-6", 2.40, "g", 1, 0, "attivo"),
    ("Melatonina", "73-31-4", 1.60, "g", 1, 0, "attivo"),
    ("Furosemide", "54-31-9", 1.20, "g", 1, 0, "attivo"),
    ("Spironolattone", "52-01-7", 1.05, "g", 1, 0, "attivo"),
    ("Captopril", "62571-86-2", 0.90, "g", 1, 0, "attivo"),
    ("Sodio bicarbonato", "144-55-8", 0.01, "g", 1, 0, "attivo"),
    ("Acido ialuronico sale sodico", "9067-32-7", 4.50, "g", 1, 0, "attivo"),
    ("Pantenolo", "81-13-0", 0.12, "g", 1.2, 0, "attivo"),
    ("Tocoferolo acetato", "7695-91-2", 0.10, "g", 0.95, 0, "eccipiente"),
    ("Vaselina bianca", "8009-03-8", 0.012, "g", 0.85, 0, "eccipiente"),
    ("Paraffina liquida", "8012-95-1", 0.010, "g", 0.86, 0, "eccipiente"),
    ("Lanolina anidra", "8006-54-0", 0.025, "g", 0.94, 0, "eccipiente"),
    ("Crema base idrofila", None, 0.018, "g", 1, 0, "eccipiente"),
    ("Unguento idrofilo FU", None, 0.020, "g", 1, 0, "eccipiente"),
    ("Cetomacrogol emulsionante", None, 0.030, "g", 1, 0, "eccipiente"),
    ("Glicerolo", "56-81-5", 0.008, "g", 1.26, 0, "eccipiente"),
    ("Glicole propilenico", "57-55-6", 0.009, "g", 1.04, 0, "eccipiente"),
    ("Etanolo 96°", "64-17-5", 0.012, "ml", 0.81, 1, "eccipiente"),
    ("Acqua depurata", "7732-18-5", 0.001, "ml", 1, 0, "eccipiente"),
    ("Sciroppo semplice FU", None, 0.006, "ml", 1.32, 0, "eccipiente"),
    ("Sospendente orale (veicolo)", None, 0.035, "ml", 1, 0, "eccipiente"),
    ("Cellulosa microcristallina", "9004-34-6", 0.020, "g", 1, 0, "eccipiente"),
    ("Lattosio monoidrato", "64044-51-5", 0.015, "g", 1, 0, "eccipiente"),
    ("Magnesio stearato", "557-04-0", 0.040, "g", 1, 0, "eccipiente"),
    ("Burro di cacao (base supposte)", "8002-31-1", 0.030, "g", 1, 0, "eccipiente"),
    ("Carbomer 940", "9007-20-9", 0.090, "g", 1, 0, "eccipiente"),
    ("Trietanolammina", "102-71-6", 0.020, "g", 1.12, 1, "eccipiente"),
    ("Metile para-idrossibenzoato", "99-76-3", 0.060, "g", 1, 0, "eccipiente"),
]

# Onorari professionali DEMO per forma farmaceutica — struttura ispirata al
# DM 22/9/2017 (onorario per quantità base + incremento per quantità ulteriori).
# (codice, nome, unità, q.base, onorario base €, q.incremento, incremento €, recipiente €, validità gg, uso)
FORME_DEMO = [
    ("CPS", "Capsule", "cps", 30, 14.00, 10, 1.20, 0.90, 90, "interno"),
    ("CRT", "Cartine / polveri dosate", "n", 10, 9.50, 10, 1.50, 0.50, 90, "interno"),
    ("CRM", "Crema", "g", 100, 9.00, 50, 1.50, 1.10, 30, "esterno"),
    ("UNG", "Unguento / pomata", "g", 100, 9.00, 50, 1.50, 1.10, 90, "esterno"),
    ("GEL", "Gel", "g", 100, 9.00, 50, 1.50, 1.10, 30, "esterno"),
    ("PST", "Pasta", "g", 100, 9.50, 50, 1.50, 1.10, 90, "esterno"),
    ("LOZ", "Lozione / soluzione cutanea", "ml", 100, 7.00, 100, 1.20, 1.20, 30, "esterno"),
    ("SOL", "Soluzione orale", "ml", 100, 8.00, 100, 1.20, 1.20, 14, "interno"),
    ("SOS", "Sospensione orale", "ml", 100, 9.50, 100, 1.50, 1.20, 14, "interno"),
    ("SCI", "Sciroppo", "ml", 100, 8.50, 100, 1.30, 1.20, 30, "interno"),
    ("SUP", "Supposte", "n", 6, 9.00, 6, 1.80, 0.80, 90, "rettale"),
    ("OVU", "Ovuli", "n", 6, 9.00, 6, 1.80, 0.80, 90, "vaginale"),
    ("COL", "Colliro (non sterile: non allestire)", "ml", 10, 10.00, 10, 2.00, 1.00, 7, "oftalmico"),
    # Forme standard Magistra aggiunte (schermate inviate da Elia, 17/12/2026).
    # (codice, nome, unità, q.base, onorario_base, q.incremento, incremento, recipiente, validità_giorni, uso)
    ("BOL", "Boli", "pz", 10, 12.00, 10, 1.20, 0.90, 90, "interno"),
    ("CAC", "Cachet (Cialdini)", "pz", 10, 11.00, 10, 1.20, 0.90, 90, "interno"),
    ("CPR", "Compresse", "cpr", 20, 12.00, 10, 1.20, 0.90, 180, "interno"),
    ("CSP", "Compresse spatolate", "cpr", 20, 12.00, 10, 1.20, 0.90, 180, "interno"),
    ("CML", "Caramelle", "pz", 10, 11.00, 10, 1.20, 0.90, 180, "interno"),
    ("CIO", "Cioccolatini", "pz", 10, 11.00, 10, 1.20, 0.90, 180, "interno"),
    ("LEC", "Lecca lecca", "pz", 10, 11.00, 10, 1.20, 0.90, 180, "interno"),
    ("GLT", "Gelatine", "pz", 10, 11.00, 10, 1.20, 0.90, 180, "interno"),
    ("GOM", "Gomme da masticare", "pz", 10, 11.00, 10, 1.20, 0.90, 180, "interno"),
    ("CND", "Candelette", "pz", 6, 9.00, 6, 1.80, 0.80, 90, "rettale"),
    ("CRO", "Crocchette medicate uso vet.", "pz", 10, 11.00, 10, 1.20, 0.90, 180, "veterinario"),
    ("FLM", "Film orosolubili / orodispersibili", "pz", 10, 12.00, 10, 1.20, 0.80, 180, "interno"),
    ("GRN", "Granulato", "g", 100, 9.50, 10, 1.50, 0.50, 180, "interno"),
    ("GRA", "Granuli", "g", 100, 9.50, 10, 1.50, 0.50, 180, "interno"),
    ("DRV", "Miscelazione droghe vegetali", "g", 100, 9.00, 100, 1.30, 0.50, 180, "interno"),
    ("DPI", "DPI (polvere inalatoria)", "pz", 10, 12.00, 10, 1.20, 0.80, 180, "esterno"),
    ("CER", "Cerotti", "pz", 10, 10.00, 10, 1.30, 0.90, 180, "esterno"),
    ("EMP", "Empiastri", "g", 100, 9.50, 50, 1.50, 1.10, 180, "esterno"),
    ("OME", "Diluizione omeopatica", "ml", 100, 8.00, 100, 1.20, 1.20, 30, "interno"),
    ("EML", "Emulsione", "ml", 100, 9.50, 100, 1.50, 1.20, 14, "esterno"),
    ("ESS", "Emulsione sterile monoflacone", "ml", 100, 13.00, 100, 1.50, 1.50, 7, "interno"),
    ("ESM", "Emulsioni sterili multiflacone", "ml", 100, 13.00, 100, 1.50, 1.50, 7, "interno"),
    ("ETR", "Estratto liquido e Tintura", "ml", 100, 9.00, 100, 1.20, 1.20, 180, "interno"),
    ("FIA", "Fiale", "ml", 10, 13.00, 10, 1.50, 1.20, 7, "interno"),
    ("LQD", "Liquida", "ml", 100, 8.00, 100, 1.20, 1.20, 30, "interno"),
    ("OLI", "Miscele di olii", "ml", 100, 8.50, 100, 1.20, 1.20, 180, "esterno"),
    ("OFL", "Oftalmica liquida (collirio)", "ml", 10, 10.00, 10, 2.00, 1.00, 7, "oftalmico"),
    ("OFS", "Oftalmica semisolida", "g", 10, 10.00, 10, 2.00, 1.00, 30, "oftalmico"),
]

SUPPLEMENTI_DEMO = [
    ("PER", "Sostanze pericolose / tossiche", 2.50, "pericolosa"),
    ("STU", "Sostanze stupefacenti", 2.50, "stupefacente"),
    ("URG", "Allestimento urgente", 3.00, "manuale"),
    ("NOT", "Servizio notturno", 4.00, "manuale"),
    ("VET", "Preparazione per uso veterinario", 0.00, "manuale"),
]

PARAMETRI_DEMO = {
    "iva": "10",
    "iva_inclusa": "1",
    "arrotondamento": "0.01",
    "ricarico_sostanze": "1.0",
    "dati_demo": "1",
}

DEFAULT_LABEL_CONFIG = {
    "campi": {
        "intestazione": True, "numero": True, "data": True, "nome": True,
        "composizione": True, "eccipienti": True, "quantita": True,
        "posologia": True, "modo_uso": True, "uso": True, "avvertenze": True,
        "conservazione": True, "scadenza": True, "paziente": True, "medico": True,
        "prezzo": True, "prezzo_dettaglio": True, "farmacista": True,
        "bambini": True, "qr": False,
    },
    "font_pt": 7.5, "titolo_pt": 11, "margine_mm": 3, "colonne": 1,
    "accento": "#15171C", "bordo": True,
    "testo_bambini": "Tenere fuori dalla portata e dalla vista dei bambini",
    # v4 · etichette a colori: con stile «classico» i colori/logo/pittogramma non cambiano la stampa di oggi
    "stile": "classico", "palette": "salvia",
    "colore_principale": "#82B5A0", "colore_secondario": "#2A2F2D", "colore_testo_fascia": "#FFFFFF",
    "colore_testo": "#1F2422", "colore_sfondo": "#FFFFFF", "colore_avviso": "#B4433A",
    "testo_banda": "", "logo": "", "pittogramma": "",
}

# v4 · modelli d'esempio nei nuovi stili: (nome, larghezza, altezza, modifiche al config)
MODELLI_STILE = [
    ("Fascia salvia 90×60 mm", 90, 60, {
        "stile": "fascia", "palette": "salvia", "pittogramma": "mortaio", "colonne": 2, "font_pt": 6.5, "titolo_pt": 14,
        "margine_mm": 3, "bordo": False, "campi": {"prezzo_dettaglio": False, "medico": False}}),
    ("Bicolore bosco 100×70 mm", 100, 70, {
        "stile": "bicolore", "palette": "bosco", "colore_principale": "#1F4D3A", "colore_secondario": "#A8834A",
        "colore_testo_fascia": "#FFFFFF", "colore_testo": "#1B2420", "colore_sfondo": "#FFFFFF", "colore_avviso": "#B4433A",
        "pittogramma": "foglia", "font_pt": 7, "titolo_pt": 13, "margine_mm": 3, "bordo": False}),
    ("Minimal ambra 80×50 mm", 80, 50, {
        "stile": "minimal", "palette": "ambra", "colore_principale": "#C98A2E", "colore_secondario": "#3B2A1A",
        "colore_testo_fascia": "#FFFFFF", "colore_testo": "#2A2118", "colore_sfondo": "#FFFFFF", "colore_avviso": "#A8321F",
        "pittogramma": "crema", "font_pt": 6.5, "titolo_pt": 11, "margine_mm": 3, "bordo": False,
        "campi": {"prezzo_dettaglio": False, "medico": False, "uso": False, "modo_uso": False, "farmacista": False}}),
]


def seed_modelli_stile(conn, farmacia_id: int) -> int:
    """Aggiunge i modelli d'esempio a colori (idempotente: salta i nomi già presenti). Non tocca gli altri modelli."""
    esistenti = {r["nome"] for r in conn.execute(
        "SELECT nome FROM template_etichette WHERE farmacia_id=? AND utente_id IS NULL", (farmacia_id,))}
    n = 0
    for nome, w, h, mod in MODELLI_STILE:
        if nome in esistenti:
            continue
        cfg = json.loads(json.dumps(DEFAULT_LABEL_CONFIG))
        for k, v in mod.items():
            if k == "campi":
                cfg["campi"].update(v)
            else:
                cfg[k] = v
        conn.execute("INSERT INTO template_etichette (farmacia_id, nome, larghezza_mm, altezza_mm, config_json) VALUES (?,?,?,?,?)",
                     (farmacia_id, nome, w, h, json.dumps(cfg)))
        n += 1
    return n


def seed_farmacia(farmacia_id: int) -> None:
    """Popola una nuova farmacia con banca dati, tariffa e template DEMO."""
    conn = get_db()
    conn.executemany(
        "INSERT INTO sostanze (farmacia_id, nome, cas, prezzo_grammo, unita, densita, pericolosa, ruolo_tipico, scorta_minima) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        [(farmacia_id, n, c, p, u, d, per, r, 20 if r == "eccipiente" else 2) for n, c, p, u, d, per, r in SOSTANZE_DEMO])
    conn.execute(
        "INSERT INTO sostanze (farmacia_id, nome, prezzo_grammo, unita, stupefacente, pericolosa, note) VALUES (?,?,?,?,?,?,?)",
        (farmacia_id, "Sostanza stupefacente di esempio", 2.0, "g", "Tab. (da verificare)", 1,
         "Voce dimostrativa per provare il supplemento stupefacenti"))
    conn.executemany(
        "INSERT INTO forme (farmacia_id, codice, nome, unita, quantita_base, onorario_base, quantita_incremento, incremento, recipiente, validita_giorni, uso) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [(farmacia_id, *f) for f in FORME_DEMO])
    conn.executemany(
        "INSERT INTO supplementi (farmacia_id, codice, descrizione, importo, condizione) VALUES (?,?,?,?,?)",
        [(farmacia_id, *s) for s in SUPPLEMENTI_DEMO])
    conn.executemany("INSERT INTO parametri (farmacia_id, chiave, valore) VALUES (?,?,?)",
                     [(farmacia_id, k, v) for k, v in PARAMETRI_DEMO.items()])
    conn.execute(
        "INSERT INTO template_etichette (farmacia_id, nome, larghezza_mm, altezza_mm, config_json, predefinito) VALUES (?,?,?,?,?,1)",
        (farmacia_id, "Standard 90×60 mm", 90, 60, json.dumps(DEFAULT_LABEL_CONFIG)))
    compact = json.loads(json.dumps(DEFAULT_LABEL_CONFIG))
    compact["font_pt"] = 6.5
    compact["campi"]["prezzo_dettaglio"] = False
    compact["campi"]["medico"] = False
    conn.execute(
        "INSERT INTO template_etichette (farmacia_id, nome, larghezza_mm, altezza_mm, config_json) VALUES (?,?,?,?,?)",
        (farmacia_id, "Compatta 70×40 mm (vasetti)", 70, 40, json.dumps(compact)))
    big = json.loads(json.dumps(DEFAULT_LABEL_CONFIG))
    big["font_pt"] = 8.5
    big["colonne"] = 2
    conn.execute(
        "INSERT INTO template_etichette (farmacia_id, nome, larghezza_mm, altezza_mm, config_json) VALUES (?,?,?,?,?)",
        (farmacia_id, "Flacone 100×70 mm", 100, 70, json.dumps(big)))
    seed_modelli_stile(conn, farmacia_id)
    ids = {r["nome"]: r["id"] for r in conn.execute("SELECT id, nome FROM sostanze WHERE farmacia_id=?", (farmacia_id,))}
    oggi = date.today()
    lotti = [("Acido salicilico", "AS2611", "Fornitore Alfa", 250, 500), ("Vaselina bianca", "VB0926", "Fornitore Alfa", 1800, 5000),
             ("Minoxidil", "MX1126", "Fornitore Beta", 18, 25), ("Idrocortisone acetato", "HC0326", "Fornitore Beta", 1.5, 10),
             ("Crema base idrofila", "CB1026", "Fornitore Alfa", 2200, 5000), ("Glicole propilenico", "GP0826", "Fornitore Gamma", 900, 1000),
             ("Etanolo 96°", "ET0526", "Fornitore Gamma", 1500, 2500), ("Omeprazolo", "OM0126", "Fornitore Beta", 12, 20)]
    for i, (n, lot, forn, res, ini) in enumerate(lotti):
        scad = (oggi + timedelta(days=[400, 700, 25, 300, 15, 520, 600, 200][i])).isoformat()
        conn.execute("INSERT INTO lotti (farmacia_id, sostanza_id, lotto, fornitore, scadenza, quantita_iniziale, quantita_residua) VALUES (?,?,?,?,?,?,?)",
                     (farmacia_id, ids[n], lot, forn, scad, ini, res))
    forme = {r["codice"]: r["id"] for r in conn.execute("SELECT id, codice FROM forme WHERE farmacia_id=?", (farmacia_id,))}
    formule = [
        ("Unguento salicilico 5%", forme["UNG"], 100, "g", [["Acido salicilico", 5, "g", 0], ["Vaselina bianca", None, "g", 1]],
         "Applicare 1-2 volte al giorno sulla zona interessata", "Solo per uso esterno. Evitare il contatto con occhi e mucose.", "Conservare a temperatura inferiore a 25 °C", 90),
        ("Lozione minoxidil 5%", forme["LOZ"], 60, "ml", [["Minoxidil", 3, "g", 0], ["Glicole propilenico", 12, "ml", 0], ["Etanolo 96°", None, "ml", 1]],
         "1 ml sul cuoio capelluto asciutto, 2 volte al giorno", "Solo per uso esterno. Infiammabile. Lavare le mani dopo l'applicazione.", "Conservare ben chiuso, lontano da fonti di calore", 30),
        ("Crema idrocortisone 1%", forme["CRM"], 50, "g", [["Idrocortisone acetato", 0.5, "g", 0], ["Crema base idrofila", None, "g", 1]],
         "Applicare uno strato sottile 2 volte al giorno", "Solo per uso esterno. Non usare per periodi prolungati senza indicazione medica.", "Conservare in frigorifero (2-8 °C)", 30),
    ]
    for nome, fid, qta, un, comps, pos, avv, cons, val in formule:
        conn.execute(
            "INSERT INTO formulario (farmacia_id, nome, forma_id, quantita, unita, componenti_json, posologia, avvertenze, conservazione, validita_giorni) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (farmacia_id, nome, fid, qta, un, json.dumps([{"nome": c[0], "quantita": c[1], "unita": c[2], "qb": c[3]} for c in comps]),
             pos, avv, cons, val))
    for m in _extensions():
        if hasattr(m, "seed_farmacia"):
            m.seed_farmacia(conn, farmacia_id)
    conn.execute("INSERT INTO versioni_dati (farmacia_id, tipo, versione, fonte, righe, nuove, note) VALUES (?,?,?,?,?,?,?)",
                 (farmacia_id, "banca_dati", "demo-" + oggi.strftime("%Y.%m"), "Dati dimostrativi Giulbe Galenica", len(SOSTANZE_DEMO) + 1,
                  len(SOSTANZE_DEMO) + 1, "Valori dimostrativi: verificare su listini, Tariffa Nazionale e FUI prima dell'uso"))
    conn.commit()


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")
