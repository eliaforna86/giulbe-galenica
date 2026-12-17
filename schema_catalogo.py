"""Schema del Catalogo nazionale delle sostanze (Giulbe v6).

Tabella GLOBALE `catalogo_sostanze` (nessun farmacia_id): è condivisa fra tutti gli account.
- le 180 voci ufficiali (Allegato A della Tariffa Nazionale DM 22/9/2017) con prezzo al grammo
  vengono seminate una sola volta, a livello globale, da `dati_catalogo_ufficiale.json`;
- il catalogo cresce da solo: quando una farmacia importa o aggiunge una sostanza non presente,
  il suo NOME (e solo il nome) entra come fonte 'community' e diventa suggeribile a tutte.

Non si condividono mai i prezzi privati delle farmacie né altri dati: solo il nome.

Migrazioni solo additive e idempotenti. `backfill(conn)` gira una volta in `db.init_db`
(dopo SCHEMA_SQL) ed è dove avviene il seed idempotente (INSERT OR IGNORE su nome_norm).
"""
from __future__ import annotations

import json
import os

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS catalogo_sostanze (
  id INTEGER PRIMARY KEY,
  nome TEXT NOT NULL,
  nome_norm TEXT NOT NULL UNIQUE,
  prezzo_ufficiale REAL,
  fonte TEXT NOT NULL DEFAULT 'community',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_catalogo_nome_norm ON catalogo_sostanze(nome_norm);
"""

COLUMNS = []

DATA_FILE = "dati_catalogo_ufficiale.json"


def norm(nome: str | None) -> str:
    """Normalizzazione per dedup e ricerca: minuscolo, spazi ridotti, senza spazi ai bordi."""
    return " ".join((nome or "").lower().split())


def _carica_ufficiali():
    """Legge le voci ufficiali dalla root del progetto. Se il file manca o è illeggibile, ritorna []."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), DATA_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            dati = json.load(fh)
    except (OSError, ValueError):
        return []
    voci = []
    for v in dati or []:
        nome = (v.get("nome") or "").strip()
        if not nome:
            continue
        prezzo = v.get("prezzo")
        try:
            prezzo = float(prezzo) if prezzo is not None and str(prezzo).strip() != "" else None
        except (TypeError, ValueError):
            prezzo = None
        voci.append((nome, prezzo))
    return voci


def _seed_ufficiali(conn) -> None:
    """Semina le voci ufficiali. Idempotente: INSERT OR IGNORE su nome_norm (UNIQUE)."""
    for nome, prezzo in _carica_ufficiali():
        conn.execute(
            "INSERT OR IGNORE INTO catalogo_sostanze (nome, nome_norm, prezzo_ufficiale, fonte) "
            "VALUES (?,?,?, 'ufficiale')",
            (nome, norm(nome), prezzo))


def backfill(conn) -> None:
    """Eseguito una volta a livello globale in init_db (non per farmacia). Semina il catalogo ufficiale."""
    _seed_ufficiali(conn)
    _propaga_sostanze_esistenti(conn)


def _propaga_sostanze_esistenti(conn) -> None:
    """Porta nel catalogo nazionale (globale) il NOME di ogni sostanza già presente nelle farmacie,
    incluse quelle importate. Così una sostanza inserita in una farmacia (es. citisina) è poi
    trovabile e aggiungibile da tutte le altre farmacie e dal Palazzo. Solo il nome: i prezzi
    restano privati di ogni farmacia. Idempotente (INSERT OR IGNORE su nome_norm)."""
    try:
        nomi = {}
        for r in conn.execute("SELECT DISTINCT nome FROM sostanze WHERE nome IS NOT NULL AND nome<>''").fetchall():
            nn = norm(r["nome"])
            if nn and nn not in nomi:
                nomi[nn] = r["nome"]
        for nn, nome in nomi.items():
            conn.execute("INSERT OR IGNORE INTO catalogo_sostanze (nome, nome_norm, fonte) VALUES (?,?,'community')",
                         (nome, nn))
    except Exception:  # noqa: BLE001 — la propagazione non deve mai bloccare l'avvio
        pass
