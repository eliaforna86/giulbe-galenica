"""Schema dell'Account Proprietario (Giulbe v7) — il «padrone del palazzo».

Un account super-amministratore sopra tutte le farmacie. Governa SOLO il livello CONDIVISO /
GLOBALE (catalogo nazionale delle sostanze e comunicazioni) che per costruzione raggiunge ogni
farmacia, e NON tocca mai i dati privati delle farmacie (sostanze, prezzi, preparazioni, pazienti).

Qui vivono:
- la colonna globale `utenti.proprietario` (flag del ruolo super-admin);
- le tabelle GLOBALI `comunicazioni`, `comunicazioni_lette`, `attivita_proprietario`.

Migrazioni solo additive e idempotenti (CREATE … IF NOT EXISTS, ADD COLUMN se manca).
`backfill(conn)` gira una volta in `db.init_db` ed è idempotente.
"""
from __future__ import annotations

SCHEMA_SQL = """
-- Comunicazioni GLOBALI del proprietario: valgono per tutte le farmacie.
CREATE TABLE IF NOT EXISTS comunicazioni (
  id INTEGER PRIMARY KEY,
  titolo TEXT NOT NULL,
  testo TEXT NOT NULL,
  richiedi_conferma INTEGER NOT NULL DEFAULT 0,
  attiva INTEGER NOT NULL DEFAULT 1,
  autore_utente_id INTEGER REFERENCES utenti(id),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_comunicazioni_attiva ON comunicazioni(attiva);

-- Una riga per farmacia che ha letto/chiuso una comunicazione (UNIQUE su comunicazione+farmacia).
CREATE TABLE IF NOT EXISTS comunicazioni_lette (
  id INTEGER PRIMARY KEY,
  comunicazione_id INTEGER NOT NULL REFERENCES comunicazioni(id) ON DELETE CASCADE,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  utente_id INTEGER REFERENCES utenti(id),
  letta_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (comunicazione_id, farmacia_id)
);
CREATE INDEX IF NOT EXISTS ix_com_lette_farmacia ON comunicazioni_lette(farmacia_id);

-- Registro globale delle azioni del proprietario (catalogo, comunicazioni…).
CREATE TABLE IF NOT EXISTS attivita_proprietario (
  id INTEGER PRIMARY KEY,
  utente_id INTEGER REFERENCES utenti(id),
  azione TEXT NOT NULL,
  dettagli TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_attivita_prop ON attivita_proprietario(id DESC);

-- Richieste di demo dalla landing pubblica: lead commerciali (la farmacia lascia i contatti
-- e viene ricontattata per avere l'accesso alla demo). Globale, visibile solo al proprietario.
CREATE TABLE IF NOT EXISTS lead_demo (
  id INTEGER PRIMARY KEY,
  nome TEXT NOT NULL,
  farmacia TEXT,
  citta TEXT,
  telefono TEXT NOT NULL,
  email TEXT NOT NULL,
  messaggio TEXT,
  stato TEXT NOT NULL DEFAULT 'nuovo',   -- nuovo | contattato | demo | cliente | archiviato
  note TEXT,
  origine TEXT DEFAULT 'landing',
  ip TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_lead_demo_stato ON lead_demo(stato, id DESC);
"""

# Flag globale del ruolo super-admin. Aggiunto in sicurezza anche su database già in uso.
COLUMNS = [
    ("utenti", "proprietario", "INTEGER NOT NULL DEFAULT 0"),
]


def backfill(conn) -> None:
    """Nessun dato da seminare: le tabelle e la colonna sono create da SCHEMA_SQL/COLUMNS.

    Presente e idempotente per rispettare il contratto dei moduli schema (db.init_db).
    """
    return None
