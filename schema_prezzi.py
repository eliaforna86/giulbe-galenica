"""Schema della Configurazione prezzi (Agente P, v4).

Ogni prezzo usato nel calcolo (materie prime, contenitori, onorari per forma, supplementi, operazioni
tecnologiche, altri costi) ha uno stato:
  - «esempio»     valore dimostrativo caricato da Giulbe, NON ufficiale, da sostituire;
  - «confermato»  valore inserito o verificato dal farmacista.

Migrazioni solo additive e idempotenti:
  - tabella nuova `costi_extra` (altri costi configurabili per farmacia);
  - colonne `prezzo_stato` / `prezzo_conferma` sulle tabelle esistenti (DEFAULT 'confermato': ciò che il
    farmacista inserisce da qualunque schermata è un suo prezzo);
  - trigger: se un prezzo «esempio» cambia valore da qualunque schermata (scheda sostanza, carico lotto,
    tariffa, contenitori, import listino) diventa «confermato»;
  - backfill una sola volta per farmacia (parametro `prezzi_stato_init`): i valori ancora uguali al seed
    demo diventano «esempio», quelli già modificati a mano / importati restano «confermato».
"""
from __future__ import annotations

TABELLE_PREZZO = {
    # tabella: colonne di prezzo che, se cambiano, rendono il valore «confermato»
    "sostanze": ("prezzo_grammo",),
    "contenitori": ("prezzo",),
    "forme": ("onorario_base", "quantita_base", "quantita_incremento", "incremento", "recipiente"),
    "supplementi": ("importo",),
    "operazioni_tecnologiche": ("onorario",),
    "costi_extra": ("importo",),
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS costi_extra (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  descrizione TEXT NOT NULL,
  importo REAL NOT NULL DEFAULT 0,
  modalita TEXT NOT NULL DEFAULT 'sempre' CHECK (modalita IN ('sempre','forme','scelta')),
  forme_json TEXT NOT NULL DEFAULT '[]',
  attivo INTEGER NOT NULL DEFAULT 1,
  ordine INTEGER NOT NULL DEFAULT 0,
  prezzo_stato TEXT NOT NULL DEFAULT 'confermato',
  prezzo_conferma TEXT,
  note TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_costi_extra_f ON costi_extra(farmacia_id, ordine);
"""

COLUMNS = []
for _t in ("sostanze", "contenitori", "forme", "supplementi", "operazioni_tecnologiche"):
    COLUMNS.append((_t, "prezzo_stato", "TEXT NOT NULL DEFAULT 'confermato'"))
    COLUMNS.append((_t, "prezzo_conferma", "TEXT"))

# Altri costi di esempio per le farmacie nuove: disattivati o «a scelta», quindi non cambiano alcun prezzo
# finché il farmacista non li attiva. (descrizione, importo € ESEMPIO, modalità, attivo)
COSTI_EXTRA_DEMO = [
    ("Materiale di consumo monouso (guanti, spatole, cartine)", 0.50, "sempre", 0),
    ("Consegna a domicilio", 3.00, "scelta", 1),
]

FLAG_INIT = "prezzi_stato_init"


def _val(row, key, i=0):
    return row[key] if isinstance(row, dict) else row[i]


def crea_trigger(conn) -> None:
    for tab, cols in TABELLE_PREZZO.items():
        cond = " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in cols)
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{tab}_prezzo_confermato AFTER UPDATE OF {', '.join(cols)} ON {tab} "
            f"WHEN OLD.prezzo_stato='esempio' AND NEW.prezzo_stato='esempio' AND ({cond}) "
            f"BEGIN UPDATE {tab} SET prezzo_stato='confermato', prezzo_conferma=datetime('now','localtime') WHERE id=NEW.id; END")


def _seed_costi_extra(conn, farmacia_id: int) -> None:
    if conn.execute("SELECT 1 FROM costi_extra WHERE farmacia_id=? LIMIT 1", (farmacia_id,)).fetchone():
        return
    conn.executemany("INSERT INTO costi_extra (farmacia_id, descrizione, importo, modalita, attivo, ordine, prezzo_stato) "
                     "VALUES (?,?,?,?,?,?,'esempio')",
                     [(farmacia_id, d, imp, m, a, i) for i, (d, imp, m, a) in enumerate(COSTI_EXTRA_DEMO)])


def _set_flag(conn, farmacia_id: int) -> None:
    conn.execute("INSERT OR IGNORE INTO parametri (farmacia_id, chiave, valore) VALUES (?,?,?)", (farmacia_id, FLAG_INIT, "1"))


def seed_farmacia(conn, farmacia_id: int) -> None:
    """Farmacia nuova: tutti i prezzi caricati dal seed sono di ESEMPIO (non ufficiali, da sostituire)."""
    if conn.execute("SELECT 1 FROM parametri WHERE farmacia_id=? AND chiave=?", (farmacia_id, FLAG_INIT)).fetchone():
        return
    for tab in ("sostanze", "contenitori", "forme", "supplementi", "operazioni_tecnologiche"):
        conn.execute(f"UPDATE {tab} SET prezzo_stato='esempio', prezzo_conferma=NULL WHERE farmacia_id=?", (farmacia_id,))
    _seed_costi_extra(conn, farmacia_id)
    _set_flag(conn, farmacia_id)


def _uguale(a, b) -> bool:
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return False


def _marca_esistente(conn, farmacia_id: int) -> None:
    """Farmacia già in uso: «esempio» solo i valori ancora identici al seed demo."""
    import db
    import schema_magazzino as SM

    # materie prime: fonte demo e prezzo ancora quello del seed (modifica a mano → fonte 'manuale'; import → fonte listino)
    demo = {n.lower(): p for n, _c, p, *_r in db.SOSTANZE_DEMO}
    demo["sostanza stupefacente di esempio"] = 2.0
    for r in conn.execute("SELECT id, nome, prezzo_grammo, fonte FROM sostanze WHERE farmacia_id=?", (farmacia_id,)).fetchall():
        nome, prezzo, fonte = _val(r, "nome", 1), _val(r, "prezzo_grammo", 2), _val(r, "fonte", 3)
        if (fonte or "demo") == "demo" and (nome or "").lower() in demo and _uguale(prezzo, demo[(nome or "").lower()]):
            conn.execute("UPDATE sostanze SET prezzo_stato='esempio' WHERE id=?", (_val(r, "id"),))
    # tariffa: se il titolare l'ha già dichiarata verificata (dati_demo=0) resta tutta confermata
    dd = conn.execute("SELECT valore FROM parametri WHERE farmacia_id=? AND chiave='dati_demo'", (farmacia_id,)).fetchone()
    if not dd or _val(dd, "valore") != "0":
        forme = {f[0]: f for f in db.FORME_DEMO}
        for r in conn.execute("SELECT id, codice, quantita_base, onorario_base, quantita_incremento, incremento, recipiente "
                              "FROM forme WHERE farmacia_id=?", (farmacia_id,)).fetchall():
            d = forme.get(_val(r, "codice", 1))
            if d and all(_uguale(_val(r, k, i + 2), d[j]) for i, (k, j) in enumerate(
                    (("quantita_base", 3), ("onorario_base", 4), ("quantita_incremento", 5), ("incremento", 6), ("recipiente", 7)))):
                conn.execute("UPDATE forme SET prezzo_stato='esempio' WHERE id=?", (_val(r, "id"),))
        supp = {s[0]: s[2] for s in db.SUPPLEMENTI_DEMO}
        for r in conn.execute("SELECT id, codice, importo FROM supplementi WHERE farmacia_id=?", (farmacia_id,)).fetchall():
            c = _val(r, "codice", 1)
            if c in supp and _uguale(_val(r, "importo", 2), supp[c]):
                conn.execute("UPDATE supplementi SET prezzo_stato='esempio' WHERE id=?", (_val(r, "id"),))
    cont = {c[0]: c[5] for c in SM.CONTENITORI_DEMO}
    for r in conn.execute("SELECT id, codice, prezzo FROM contenitori WHERE farmacia_id=?", (farmacia_id,)).fetchall():
        c = _val(r, "codice", 1)
        if c in cont and _uguale(_val(r, "prezzo", 2), cont[c]):
            conn.execute("UPDATE contenitori SET prezzo_stato='esempio' WHERE id=?", (_val(r, "id"),))
    ops = {o[0]: o[2] for o in SM.OPERAZIONI_DEMO}
    for r in conn.execute("SELECT id, codice, onorario FROM operazioni_tecnologiche WHERE farmacia_id=?", (farmacia_id,)).fetchall():
        c = _val(r, "codice", 1)
        if c in ops and _uguale(_val(r, "onorario", 2), ops[c]):
            conn.execute("UPDATE operazioni_tecnologiche SET prezzo_stato='esempio' WHERE id=?", (_val(r, "id"),))


def backfill(conn) -> None:
    crea_trigger(conn)
    ids = [_val(r, "id") for r in conn.execute("SELECT id FROM farmacie").fetchall()]
    for f in ids:
        if conn.execute("SELECT 1 FROM parametri WHERE farmacia_id=? AND chiave=?", (f, FLAG_INIT)).fetchone():
            continue
        _marca_esistente(conn, f)
        _seed_costi_extra(conn, f)
        _set_flag(conn, f)


def conta_esempio(conn, farmacia_id: int) -> dict:
    """Quanti prezzi sono ancora «esempio», per tipo (costi extra: solo quelli attivi)."""
    sql = ("SELECT 'sostanze' t, COUNT(*) n FROM sostanze WHERE farmacia_id=:f AND prezzo_stato='esempio' AND attiva=1 "
           "UNION ALL SELECT 'contenitori', COUNT(*) FROM contenitori WHERE farmacia_id=:f AND prezzo_stato='esempio' AND attivo=1 "
           "UNION ALL SELECT 'forme', COUNT(*) FROM forme WHERE farmacia_id=:f AND prezzo_stato='esempio' "
           "UNION ALL SELECT 'supplementi', COUNT(*) FROM supplementi WHERE farmacia_id=:f AND prezzo_stato='esempio' "
           "UNION ALL SELECT 'operazioni', COUNT(*) FROM operazioni_tecnologiche WHERE farmacia_id=:f AND prezzo_stato='esempio' AND attiva=1 "
           "UNION ALL SELECT 'extra', COUNT(*) FROM costi_extra WHERE farmacia_id=:f AND prezzo_stato='esempio' AND attivo=1")
    out = {_val(r, "t"): _val(r, "n", 1) for r in conn.execute(sql, {"f": farmacia_id}).fetchall()}
    out["totale"] = sum(out.values())
    return out
