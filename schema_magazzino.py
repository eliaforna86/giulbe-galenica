"""Schema del modulo Magazzino, anagrafiche e tariffazione avanzata (Agente B).

Solo migrazioni additive: nuove tabelle (CREATE ... IF NOT EXISTS) e nuove colonne su tabelle esistenti.
`backfill` è idempotente: numera i lotti già presenti, calcola lo stato A/E/S e segna come accettati
(conformi) i lotti caricati prima dell'introduzione dell'accettazione, che erano già in uso.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS contenitori (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  codice TEXT, nome TEXT NOT NULL,
  tipo TEXT DEFAULT 'vasetto',
  capacita REAL, unita_capacita TEXT DEFAULT 'ml',
  prezzo REAL NOT NULL DEFAULT 0,
  giacenza REAL NOT NULL DEFAULT 0,
  scorta_minima REAL DEFAULT 0,
  posizione TEXT, note TEXT,
  attivo INTEGER NOT NULL DEFAULT 1,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_contenitori_f ON contenitori(farmacia_id, nome);

CREATE TABLE IF NOT EXISTS lotti_contenitori (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  contenitore_id INTEGER NOT NULL REFERENCES contenitori(id) ON DELETE CASCADE,
  lotto TEXT NOT NULL, fornitore TEXT, data_arrivo TEXT, scadenza TEXT,
  quantita_iniziale REAL NOT NULL DEFAULT 0, quantita_residua REAL NOT NULL DEFAULT 0,
  prezzo_unitario REAL, n_bolla TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS scarichi_contenitori (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  preparazione_id INTEGER NOT NULL REFERENCES preparazioni(id) ON DELETE CASCADE,
  contenitore_id INTEGER REFERENCES contenitori(id) ON DELETE SET NULL,
  quantita REAL NOT NULL DEFAULT 0,
  lotti_json TEXT DEFAULT '[]',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_scar_cont_p ON scarichi_contenitori(preparazione_id);

CREATE TABLE IF NOT EXISTS operazioni_tecnologiche (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  codice TEXT, nome TEXT NOT NULL,
  onorario REAL NOT NULL DEFAULT 0,
  attiva INTEGER NOT NULL DEFAULT 1,
  ordine INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS pazienti (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  nome TEXT NOT NULL,
  data_nascita TEXT, telefono TEXT, allergie TEXT, note TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_pazienti_f ON pazienti(farmacia_id, nome);

CREATE TABLE IF NOT EXISTS medici (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  nome TEXT NOT NULL,
  specializzazione TEXT, iscrizione TEXT, telefono TEXT, note TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_medici_f ON medici(farmacia_id, nome);

CREATE TABLE IF NOT EXISTS fornitori (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  nome TEXT NOT NULL,
  referente TEXT, telefono TEXT, email TEXT, indirizzo TEXT, piva TEXT, note TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_fornitori_f ON fornitori(farmacia_id, nome);

CREATE TABLE IF NOT EXISTS ritariffazioni (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  preparazione_id INTEGER NOT NULL REFERENCES preparazioni(id) ON DELETE CASCADE,
  prima REAL, dopo REAL, prima_json TEXT, dopo_json TEXT,
  operatore_id INTEGER REFERENCES utenti(id),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS materiali_consumo (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  nome TEXT NOT NULL, unita TEXT DEFAULT 'pz',
  giacenza REAL NOT NULL DEFAULT 0, soglia REAL DEFAULT 0,
  fornitore TEXT, note TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

COLUMNS = [
    # lotti di materie prime
    ("lotti", "anno", "INTEGER"),
    ("lotti", "numero_interno", "INTEGER"),
    ("lotti", "data_arrivo", "TEXT"),
    ("lotti", "produttore", "TEXT"),
    ("lotti", "lotto_produttore", "TEXT"),
    ("lotti", "distributore", "TEXT"),
    ("lotti", "lotto_distributore", "TEXT"),
    ("lotti", "n_bolla", "TEXT"),
    ("lotti", "data_bolla", "TEXT"),
    ("lotti", "prezzo_per", "REAL"),
    ("lotti", "prezzo_per_qta", "REAL"),
    ("lotti", "incremento_trasporto", "REAL"),
    ("lotti", "costo_unitario", "REAL"),
    ("lotti", "non_scade", "INTEGER NOT NULL DEFAULT 0"),
    ("lotti", "data_accettazione", "TEXT"),
    ("lotti", "controlli", "TEXT"),
    ("lotti", "esito", "TEXT"),
    ("lotti", "operatore_accettazione", "TEXT"),
    ("lotti", "stato", "TEXT NOT NULL DEFAULT 'A'"),
    ("lotti", "primo_utilizzo", "TEXT"),
    ("lotti", "ultimo_utilizzo", "TEXT"),
    ("lotti", "posizione", "TEXT"),
    ("lotti", "note", "TEXT"),
    # sostanze
    ("sostanze", "codice_interno", "TEXT"),
    ("sostanze", "posizione", "TEXT"),
    ("sostanze", "listino_json", "TEXT"),
    ("sostanze", "prezzo_tn", "REAL"),
    ("sostanze", "prezzo_tr", "REAL"),
    ("sostanze", "prezzo_art11", "REAL"),
    ("sostanze", "prezzo_asl", "REAL"),
    ("sostanze", "frasi_h", "TEXT"),
    ("sostanze", "frasi_p", "TEXT"),
    ("sostanze", "pittogrammi", "TEXT"),
    ("sostanze", "scheda_tecnica", "TEXT"),
    # preparazioni
    ("preparazioni", "paziente_id", "INTEGER"),
    ("preparazioni", "medico_id", "INTEGER"),
    ("preparazioni", "data_ricetta", "TEXT"),
    ("preparazioni", "data_consegna", "TEXT"),
    ("preparazioni", "n_confezioni", "INTEGER DEFAULT 1"),
    ("preparazioni", "q_confezione", "REAL"),
    ("preparazioni", "contenitori_json", "TEXT"),
    ("preparazioni", "operazioni_json", "TEXT"),
    # componenti
    ("componenti", "perdita", "REAL DEFAULT 0"),
    ("componenti", "quantita_pesata", "REAL"),
    # anagrafiche: campi importabili da altri gestionali (v5)
    ("pazienti", "codice_fiscale", "TEXT"),
    ("pazienti", "email", "TEXT"),
    ("medici", "email", "TEXT"),
    ("contenitori", "fornitore", "TEXT"),
    # forme: operazioni tecnologiche incluse e obbligatorie (definite qui per essere
    # disponibili PRIMA del backfill del magazzino, che le popola).
    ("forme", "operazioni_incluse", "INTEGER NOT NULL DEFAULT 2"),
    ("forme", "operazioni_obblig", "TEXT"),
    ("forme", "operazioni_consig", "TEXT"),
]

INDEXES = """
CREATE INDEX IF NOT EXISTS ix_lotti_num ON lotti(farmacia_id, anno, numero_interno);
CREATE INDEX IF NOT EXISTS ix_lotti_sost ON lotti(farmacia_id, sostanza_id, stato);
CREATE INDEX IF NOT EXISTS ix_prep_paz ON preparazioni(farmacia_id, paziente_id);
"""

# (codice, nome, tipo, capacità, unità, prezzo € DEMO, giacenza)
CONTENITORI_DEMO = [
    ("VAS30", "Vasetto bianco 30 ml", "vasetto", 30, "ml", 0.55, 50),
    ("VAS50", "Vasetto bianco 50 ml", "vasetto", 50, "ml", 0.65, 60),
    ("VAS100", "Vasetto bianco 100 ml", "vasetto", 100, "ml", 0.85, 40),
    ("FLA60", "Flacone ambrato 60 ml con contagocce", "flacone", 60, "ml", 0.95, 30),
    ("FLA100", "Flacone ambrato 100 ml", "flacone", 100, "ml", 1.10, 40),
    ("FLA200", "Flacone ambrato 200 ml", "flacone", 200, "ml", 1.35, 20),
    ("TUB50", "Tubetto alluminio 50 g", "tubetto", 50, "g", 0.90, 25),
    # NB: le capsule vuote NON sono contenitori ma materie prime: non si seminano qui.
    ("BAR30", "Barattolo capsule 30/60 cps", "barattolo", 60, "pz", 0.45, 50),
]

# (codice, nome, onorario aggiuntivo € DEMO — 0 = solo tracciata nel foglio di lavorazione)
OPERAZIONI_DEMO = [
    ("PES", "Pesata", 0), ("MIS", "Miscelazione", 0), ("TRI", "Triturazione / polverizzazione", 0),
    ("SET", "Setacciatura", 0), ("SOL", "Solubilizzazione", 0), ("EMU", "Emulsione a caldo", 1.50),
    ("RCP", "Ripartizione in capsule", 0), ("RCA", "Ripartizione in cartine", 0), ("RIE", "Riempimento contenitori", 0),
    ("FIL", "Filtrazione", 0), ("STE", "Sterilizzazione", 3.00), ("FUS", "Fusione e colatura (supposte/ovuli)", 0),
]

# Elenco completo delle operazioni tecnologiche (come Magistra). Codici S00xx mantenuti
# per familiarità. Vengono aggiunte a ogni farmacia (senza duplicare quelle già presenti per nome).
OPERAZIONI_STD = [
    ("S0001", "Pesata"), ("S0002", "Misura volumetrica"), ("S0003", "Dissoluzione"),
    ("S0004", "Diluizione"), ("S0005", "Miscelazione"), ("S0006", "Ripartizione"),
    ("S0007", "Riscaldamento"), ("S0008", "Sterilizzazione"), ("S0009", "Filtrazione"),
    ("S0010", "Triturazione"), ("S0011", "Polverizzazione"), ("S0012", "Setacciatura"),
    ("S0013", "Test analitici"), ("S0014", "Misura del pH"), ("S0015", "Agitazione"),
    ("S0016", "Dinamizzazione"), ("S0017", "Essiccamento"), ("S0018", "Estrazione"),
    ("S0019", "Gelificazione"), ("S0020", "Impregnazione"), ("S0021", "Incorporazione"),
    ("S0022", "Levigazione"), ("S0023", "Macinazione"), ("S0024", "Micronizzazione"),
    ("S0025", "Raffreddamento"), ("S0026", "Riempimento"), ("S0027", "Rivestimento"),
    ("S0028", "Fusione"), ("S0029", "Misura della densità"), ("S0030", "Concentrazione"),
    ("S0031", "Gastroresistenza"), ("S0032", "Unità in capsula"), ("S0033", "Compressione"),
    ("S0034", "Prelievo"), ("S0035", "Imbibizione"), ("S0036", "Sospensione"),
    ("S0037", "Decarbossilazione"), ("S0038", "Sonicazione"), ("S0039", "Corrente di azoto"),
    ("S0040", "Blisteratura"),
    # Confezionamento — operazioni facoltative scelte dall'operatore (non obbligatorie per forma):
    # se selezionate oltre quelle incluse incidono sull'onorario (TN2017: 2,30 € l'una ×1,40).
    ("S0041", "Riempimento capsule (confezionamento)"), ("S0042", "Imbustamento (confezionamento)"),
]

MEDICI_DEMO = [("Dott. L. B. (esempio)", "Dermatologia", "", ""), ("Dott.ssa A. M. (esempio)", "Medicina generale", "", "")]
PAZIENTI_DEMO = [("M. R. (esempio)", "", "Nessuna nota"), ("G. V. (esempio)", "Lanolina", "")]


def _today() -> str:
    return date.today().isoformat()


def numera_lotti(conn, farmacia_id: int | None = None) -> None:
    """Assegna anno e numero interno progressivo (per anno di arrivo) ai lotti che non l'hanno."""
    where = "WHERE numero_interno IS NULL" + (" AND farmacia_id=?" if farmacia_id else "")
    rows = conn.execute(f"SELECT id, farmacia_id, data_arrivo, data_carico FROM lotti {where} ORDER BY id",
                        (farmacia_id,) if farmacia_id else ()).fetchall()
    for r in rows:
        r = dict(r) if not isinstance(r, dict) else r
        d = (r.get("data_arrivo") or r.get("data_carico") or _today())[:10]
        try:
            anno = int(d[:4])
        except ValueError:
            anno = date.today().year
        m = conn.execute("SELECT MAX(numero_interno) m FROM lotti WHERE farmacia_id=? AND anno=?",
                         (r["farmacia_id"], anno)).fetchone()
        m = (m["m"] if isinstance(m, dict) else m[0]) or 0
        conn.execute("UPDATE lotti SET anno=?, numero_interno=?, data_arrivo=COALESCE(data_arrivo, ?) WHERE id=?",
                     (anno, m + 1, d, r["id"]))


def aggiorna_stati(conn, farmacia_id: int | None = None) -> None:
    """Stati automatici: E esaurito a giacenza 0, S scaduto, A di nuovo attivo se torna disponibile.
    I lotti in quarantena (Q) restano tali finché non vengono accettati."""
    f = " AND farmacia_id=?" if farmacia_id else ""
    a = (farmacia_id,) if farmacia_id else ()
    oggi = _today()
    conn.execute(f"UPDATE lotti SET stato='E' WHERE stato IN ('A','S') AND quantita_residua<=0.000001{f}", a)
    conn.execute(f"UPDATE lotti SET stato='S' WHERE stato='A' AND quantita_residua>0.000001 AND IFNULL(non_scade,0)=0 "
                 f"AND scadenza IS NOT NULL AND scadenza<>'' AND scadenza<?{f}", (oggi,) + a)
    conn.execute(f"UPDATE lotti SET stato='A' WHERE stato='E' AND quantita_residua>0.000001 AND "
                 f"(IFNULL(non_scade,0)=1 OR scadenza IS NULL OR scadenza='' OR scadenza>=?){f}", (oggi,) + a)
    conn.execute(f"UPDATE lotti SET stato='A' WHERE stato='S' AND (IFNULL(non_scade,0)=1 OR scadenza IS NULL OR scadenza='' "
                 f"OR scadenza>=?){f}", (oggi,) + a)


def backfill(conn) -> None:
    conn.executescript(INDEXES)
    # lotti caricati prima dell'accettazione: erano già in uso, li consideriamo accettati (registrato nelle note)
    conn.execute("UPDATE lotti SET esito='conforme', controlli=COALESCE(controlli, 'Lotto caricato prima della gestione accettazione'), "
                 "data_accettazione=COALESCE(data_accettazione, substr(data_carico,1,10)) WHERE esito IS NULL AND IFNULL(stato,'A')<>'Q'")
    numera_lotti(conn)
    aggiorna_stati(conn)
    # farmacie esistenti senza contenitori / operazioni: dati iniziali (solo se vuoti)
    for (fid_,) in [tuple(r.values()) if isinstance(r, dict) else tuple(r) for r in conn.execute("SELECT id FROM farmacie").fetchall()]:
        if not conn.execute("SELECT 1 FROM operazioni_tecnologiche WHERE farmacia_id=? LIMIT 1", (fid_,)).fetchone():
            _seed_operazioni(conn, fid_)
        if not conn.execute("SELECT 1 FROM contenitori WHERE farmacia_id=? LIMIT 1", (fid_,)).fetchone():
            _seed_contenitori(conn, fid_)
    ensure_forme_complete(conn)      # forme standard Magistra mancanti aggiunte a tutte le farmacie
    ensure_operazioni_complete(conn)
    set_obbligatorie_default(conn)
    allinea_operazioni_forme(conn)   # obbligatorie (blu) + consigliate (verdi) per forma, come Magistra
    normalizza_unita_forme(conn)
    # catalogo contenitori Magistra: caricato SOLO nella farmacia del proprietario (farmacia di prova),
    # aggiungendo i codici mancanti (idempotente). Le altre farmacie restano com'erano.
    try:
        prop = conn.execute("SELECT farmacia_id FROM utenti WHERE proprietario=1 ORDER BY id LIMIT 1").fetchone()
    except Exception:
        prop = None
    if prop:
        importa_contenitori_magistra(conn, prop["farmacia_id"] if isinstance(prop, dict) else prop[0])
    # le capsule vuote non sono contenitori (sono materie prime): togliamole dalla lista contenitori
    # disattivandole (nessun dato perso; restano nello storico degli scarichi già fatti).
    conn.execute("UPDATE contenitori SET attivo=0 WHERE tipo='capsule' AND attivo=1")


def _norm_op(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def ensure_operazioni_complete(conn, farmacia_id: int | None = None) -> None:
    """Aggiunge a ogni farmacia le operazioni tecnologiche mancanti dell'elenco standard,
    senza duplicare quelle già presenti (confronto per nome normalizzato). Idempotente."""
    fids = ([farmacia_id] if farmacia_id else
            [r["id"] for r in conn.execute("SELECT id FROM farmacie").fetchall()])
    for fid_ in fids:
        esist = {_norm_op(r["nome"]) for r in conn.execute(
            "SELECT nome FROM operazioni_tecnologiche WHERE farmacia_id=?", (fid_,)).fetchall()}
        ordine = (conn.execute("SELECT COALESCE(MAX(ordine),0) m FROM operazioni_tecnologiche WHERE farmacia_id=?",
                               (fid_,)).fetchone()["m"]) or 0
        for codice, nome in OPERAZIONI_STD:
            if _norm_op(nome) in esist:
                continue
            ordine += 1
            conn.execute("INSERT INTO operazioni_tecnologiche (farmacia_id, codice, nome, onorario, ordine) "
                         "VALUES (?,?,?,0,?)", (fid_, codice, nome, ordine))
            esist.add(_norm_op(nome))


def _obbligatorie_default(nome_forma: str) -> str:
    """Operazioni obbligatorie di default per forma (codici delle operazioni demo già presenti).
    Valori di partenza da confermare: 2 operazioni "incluse" per forma."""
    n = (nome_forma or "").lower()
    if "capsul" in n:
        return "PES,S0003"  # Pesata + Dissoluzione (come Magistra)
    if "suppost" in n or "ovul" in n:
        return "PES,FUS"
    if any(x in n for x in ("liquid", "soluzion", "sciropp", "lozion", "collir", "gocce", "sospension")):
        return "PES,S0003"  # Pesata + Dissoluzione
    # compresse, polveri, cartine, creme, pomate, gel, unguenti, paste, semisolidi, ...
    return "PES,MIS"


def normalizza_unita_forme(conn, farmacia_id: int | None = None) -> None:
    """Ripristina l'unità di misura standard di ciascuna forma dalla tabella di riferimento
    (FORME_DEMO), per codice: così Capsule torna a 'cps', Ovuli/Supposte a 'n', creme a 'g', ecc.,
    in modo uguale su tutte le farmacie. L'operatore resta libero di scegliere qualunque unità
    nella singola preparazione (il menù le offre tutte); qui si fissa solo il default della forma.
    Non tocca i preparati già salvati né le forme personalizzate (codice non standard). Idempotente."""
    import db as _db
    # unità specifiche al posto della generica 'n' del seed, così il default è parlante
    _override = {"CRT": "cartine", "SUP": "supp", "OVU": "ovuli"}
    std = {f[0]: _override.get(f[0], f[2]) for f in _db.FORME_DEMO}   # codice -> unità standard
    args_f = (farmacia_id,) if farmacia_id else ()
    where_f = " AND farmacia_id=?" if farmacia_id else ""
    for codice, unita in std.items():
        conn.execute(f"UPDATE forme SET unita=? WHERE codice=? AND IFNULL(unita,'')<>?{where_f}",
                     (unita, codice, unita, *args_f))


def set_obbligatorie_default(conn, farmacia_id: int | None = None) -> None:
    """Imposta le operazioni obbligatorie per le forme che non le hanno ancora definite,
    allineando il numero di operazioni incluse. Non tocca le forme già configurate."""
    where = "WHERE operazioni_obblig IS NULL OR operazioni_obblig=''"
    args: tuple = ()
    if farmacia_id:
        where += " AND farmacia_id=?"
        args = (farmacia_id,)
    for r in conn.execute(f"SELECT id, nome FROM forme {where}", args).fetchall():
        codes = _obbligatorie_default(r["nome"])
        n = len([c for c in codes.split(",") if c])
        conn.execute("UPDATE forme SET operazioni_obblig=?, operazioni_incluse=? WHERE id=?", (codes, n, r["id"]))


# Operazioni tecnologiche per forma, come da Magistra: (obbligatorie/blu, consigliate/verdi).
# Chiave = sottostringa del nome forma (prima corrispondenza vince: le voci più specifiche prima).
# I nomi vengono risolti nel codice reale dell'operazione di ciascuna farmacia (per nome).
# Solo le forme effettivamente nelle schermate Magistra inviate da Elia (17/12/2026), lette da quelle.
# Le forme non presenti in foto NON sono qui: restano al default semplice (set_obbligatorie_default).
FORME_OPERAZIONI = [
    ("compresse spatolate", (["Pesata", "Miscelazione", "Essiccamento", "Riempimento"], ["Macinazione"])),
    ("compress",            (["Pesata", "Miscelazione", "Compressione"], ["Macinazione"])),
    ("capsul",              (["Pesata", "Miscelazione", "Riempimento"], ["Macinazione", "Gastroresistenza"])),
    ("cartin",              (["Pesata", "Miscelazione", "Riempimento"], ["Macinazione"])),
    ("cachet",              (["Pesata", "Miscelazione", "Riempimento"], ["Macinazione", "Raffreddamento"])),
    ("cialdin",             (["Pesata", "Miscelazione", "Riempimento"], ["Macinazione", "Raffreddamento"])),
    ("bol",                 (["Pesata", "Miscelazione", "Riempimento"], ["Macinazione", "Essiccamento", "Raffreddamento"])),
    ("candelett",           (["Pesata", "Miscelazione", "Fusione", "Riempimento"], ["Macinazione", "Raffreddamento"])),
    ("caramell",            (["Pesata", "Miscelazione", "Fusione", "Riempimento"], ["Dissoluzione", "Raffreddamento"])),
    ("cioccolat",           (["Pesata", "Miscelazione", "Fusione", "Riempimento"], ["Dissoluzione", "Raffreddamento"])),
    ("crocchett",           (["Pesata", "Miscelazione", "Riempimento"], ["Macinazione", "Essiccamento"])),
    ("cerott",              (["Pesata", "Miscelazione"], ["Macinazione"])),
    ("empiastr",            (["Pesata", "Miscelazione"], ["Macinazione", "Fusione"])),
    ("dpi",                 (["Pesata", "Miscelazione"], ["Macinazione", "Micronizzazione"])),
    ("omeopat",             (["Diluizione", "Dinamizzazione", "Prelievo"], [])),
    ("emulsioni sterili",   (["Pesata", "Misura volumetrica", "Dissoluzione"], ["Filtrazione"])),
    ("emulsione sterile",   (["Pesata", "Misura volumetrica", "Dissoluzione"], ["Filtrazione"])),
    ("emulsion",            (["Pesata", "Dissoluzione", "Miscelazione"], ["Filtrazione", "Fusione"])),
    ("crem",                (["Pesata", "Miscelazione"], ["Macinazione", "Fusione", "Filtrazione"])),
    # nuove forme (2° gruppo di schermate Magistra)
    ("estratto",            (["Pesata", "Miscelazione"], ["Concentrazione", "Diluizione", "Estrazione", "Filtrazione"])),
    ("tintura",             (["Pesata", "Miscelazione"], ["Concentrazione", "Diluizione", "Estrazione", "Filtrazione"])),
    ("fiale",               (["Pesata", "Dissoluzione"], ["Filtrazione", "Misura volumetrica"])),
    ("fiala",               (["Pesata", "Dissoluzione"], ["Filtrazione", "Misura volumetrica"])),
    ("film oros",           (["Pesata", "Macinazione", "Essiccamento", "Riempimento"], ["Miscelazione"])),
    ("orodispers",          (["Pesata", "Macinazione", "Essiccamento", "Riempimento"], ["Miscelazione"])),
    ("gelatine",            (["Pesata", "Dissoluzione", "Fusione", "Miscelazione", "Riempimento"], ["Raffreddamento"])),
    ("gomme da masticare",  (["Pesata", "Miscelazione", "Compressione"], ["Macinazione"])),
    ("gomme",               (["Pesata", "Miscelazione", "Compressione"], ["Macinazione"])),
    ("granulato",           (["Pesata", "Macinazione", "Essiccamento", "Riempimento"], [])),
    ("granuli",             (["Pesata", "Macinazione", "Essiccamento", "Riempimento"], [])),
    ("lecca lecca",         (["Pesata", "Dissoluzione", "Fusione"], ["Miscelazione", "Raffreddamento"])),
    ("droghe vegetali",     (["Pesata", "Miscelazione"], ["Macinazione"])),
    ("miscele di oli",      (["Pesata", "Miscelazione"], ["Dissoluzione", "Filtrazione", "Macinazione"])),
    ("miscele di olii",     (["Pesata", "Miscelazione"], ["Dissoluzione", "Filtrazione", "Macinazione"])),
    ("oftalmica semisolida",(["Pesata", "Dissoluzione", "Filtrazione"], ["Misura volumetrica"])),
    ("oftalmica liquida",   (["Pesata", "Dissoluzione", "Filtrazione", "Misura volumetrica"], [])),
    ("collir",              (["Pesata", "Dissoluzione", "Filtrazione", "Misura volumetrica"], [])),
    ("gelatin",             (["Pesata", "Dissoluzione", "Fusione", "Miscelazione", "Riempimento"], ["Raffreddamento"])),
    ("gel",                 (["Pesata", "Miscelazione"], ["Macinazione", "Fusione"])),
    ("liquida",             (["Pesata", "Dissoluzione"], ["Diluizione", "Filtrazione", "Misura del PH", "Misura della densità", "Raffreddamento"])),
]


def _codici_per_nomi(conn, fid: int, nomi: list) -> str:
    """Risolve una lista di NOMI operazione nei codici reali della farmacia (match per nome
    normalizzato). Restituisce i codici separati da virgola, nell'ordine dato, senza duplicati."""
    mappa = {}
    for r in conn.execute("SELECT codice, nome FROM operazioni_tecnologiche WHERE farmacia_id=?", (fid,)).fetchall():
        mappa[_norm_op(r["nome"])] = r["codice"]
    out = []
    for nome in nomi:
        c = mappa.get(_norm_op(nome))
        if c and c not in out:
            out.append(c)
    return ",".join(out)


def ensure_forme_complete(conn, farmacia_id: int | None = None) -> None:
    """Aggiunge a ogni farmacia le forme standard (db.FORME_DEMO) eventualmente mancanti, per codice.
    Idempotente: non tocca le forme già presenti né quelle personalizzate dalla farmacia."""
    import db as _db
    fids = [farmacia_id] if farmacia_id else [r["id"] for r in conn.execute("SELECT id FROM farmacie").fetchall()]
    for fid in fids:
        esistenti = {r["codice"] for r in conn.execute("SELECT codice FROM forme WHERE farmacia_id=?", (fid,)).fetchall()}
        for f in _db.FORME_DEMO:
            if f[0] in esistenti:
                continue
            conn.execute("INSERT INTO forme (farmacia_id, codice, nome, unita, quantita_base, onorario_base, "
                         "quantita_incremento, incremento, recipiente, validita_giorni, uso) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (fid, *f))


def allinea_operazioni_forme(conn, farmacia_id: int | None = None) -> None:
    """Allinea per OGNI farmacia le operazioni tecnologiche obbligatorie (blu) e consigliate (verdi)
    di ciascuna forma, come da Magistra (mapping FORME_OPERAZIONI). Idempotente: riscrive i valori
    standard a ogni avvio, così tutte le farmacie restano uguali. Non cambia 'operazioni_incluse'
    (resta la regola TN2017). Le forme non mappate restano invariate."""
    fids = [farmacia_id] if farmacia_id else [r["id"] for r in conn.execute("SELECT id FROM farmacie").fetchall()]
    for fid in fids:
        for r in conn.execute("SELECT id, nome FROM forme WHERE farmacia_id=?", (fid,)).fetchall():
            n = (r["nome"] or "").lower()
            match = next((v for k, v in FORME_OPERAZIONI if k in n), None)
            if not match:
                continue
            obbl = _codici_per_nomi(conn, fid, match[0])
            consig = _codici_per_nomi(conn, fid, match[1])
            if obbl:
                conn.execute("UPDATE forme SET operazioni_obblig=?, operazioni_consig=? WHERE id=?",
                             (obbl, consig, r["id"]))


def _seed_operazioni(conn, farmacia_id: int) -> None:
    conn.executemany("INSERT INTO operazioni_tecnologiche (farmacia_id, codice, nome, onorario, ordine) VALUES (?,?,?,?,?)",
                     [(farmacia_id, c, n, o, i) for i, (c, n, o) in enumerate(OPERAZIONI_DEMO)])


def _seed_contenitori(conn, farmacia_id: int) -> None:
    conn.executemany("INSERT INTO contenitori (farmacia_id, codice, nome, tipo, capacita, unita_capacita, prezzo, giacenza, scorta_minima) "
                     "VALUES (?,?,?,?,?,?,?,?,?)",
                     [(farmacia_id, c, n, t, cap, u, p, g, 10 if t != "capsule" else 200) for c, n, t, cap, u, p, g in CONTENITORI_DEMO])


_CONT_MAGISTRA_CACHE: list | None = None
_CONT_MAGISTRA_FILE = "contenitori_magistra.json"


def _carica_contenitori_magistra() -> list[dict]:
    """Carica (una sola volta) il catalogo contenitori esportato da Magistra."""
    global _CONT_MAGISTRA_CACHE
    if _CONT_MAGISTRA_CACHE is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), _CONT_MAGISTRA_FILE)
        try:
            with open(path, encoding="utf-8") as fh:
                _CONT_MAGISTRA_CACHE = json.load(fh)
        except (OSError, ValueError):
            _CONT_MAGISTRA_CACHE = []
    return _CONT_MAGISTRA_CACHE


def importa_contenitori_magistra(conn, farmacia_id: int) -> int:
    """Carica il catalogo contenitori Magistra in UNA farmacia, aggiungendo solo i codici
    non ancora presenti (idempotente). Mantiene capacità, prezzo di costo e giacenza del file.
    Ritorna il numero di contenitori effettivamente inseriti."""
    dati = _carica_contenitori_magistra()
    if not dati:
        return 0
    presenti = set()
    for r in conn.execute("SELECT codice FROM contenitori WHERE farmacia_id=? AND codice IS NOT NULL", (farmacia_id,)).fetchall():
        cod = (r["codice"] if isinstance(r, dict) else r[0]) or ""
        presenti.add(cod.strip().upper())
    nuovi = [c for c in dati if (c.get("codice") or "").strip().upper() not in presenti]
    if not nuovi:
        return 0
    conn.executemany(
        "INSERT INTO contenitori (farmacia_id, codice, nome, tipo, capacita, unita_capacita, prezzo, giacenza, scorta_minima, attivo) "
        "VALUES (?,?,?,?,?,?,?,?,0,1)",
        [(farmacia_id, c["codice"], c["nome"], c.get("tipo") or "contenitore", c.get("capacita"),
          c.get("unita_capacita") or "ml", c.get("prezzo") or 0, c.get("giacenza") or 0) for c in nuovi],
    )
    return len(nuovi)


def seed_farmacia(conn, farmacia_id: int) -> None:
    """Dati iniziali DEMO per una nuova farmacia: contenitori, operazioni tecnologiche, un paio di anagrafiche fittizie."""
    if not conn.execute("SELECT 1 FROM operazioni_tecnologiche WHERE farmacia_id=? LIMIT 1", (farmacia_id,)).fetchone():
        _seed_operazioni(conn, farmacia_id)
    ensure_forme_complete(conn, farmacia_id)
    ensure_operazioni_complete(conn, farmacia_id)
    set_obbligatorie_default(conn, farmacia_id)
    allinea_operazioni_forme(conn, farmacia_id)
    normalizza_unita_forme(conn, farmacia_id)
    if not conn.execute("SELECT 1 FROM contenitori WHERE farmacia_id=? LIMIT 1", (farmacia_id,)).fetchone():
        _seed_contenitori(conn, farmacia_id)
    conn.executemany("INSERT INTO medici (farmacia_id, nome, specializzazione, iscrizione, telefono) VALUES (?,?,?,?,?)",
                     [(farmacia_id, *m) for m in MEDICI_DEMO])
    conn.executemany("INSERT INTO pazienti (farmacia_id, nome, allergie, note) VALUES (?,?,?,?)",
                     [(farmacia_id, *p) for p in PAZIENTI_DEMO])
    conn.executemany("INSERT INTO materiali_consumo (farmacia_id, nome, unita, giacenza, soglia) VALUES (?,?,?,?,?)",
                     [(farmacia_id, "Guanti in nitrile (M)", "pz", 200, 50), (farmacia_id, "Cartine per polveri", "pz", 300, 100),
                      (farmacia_id, "Spatole monouso", "pz", 40, 20), (farmacia_id, "Etichette adesive 90×60", "pz", 500, 100)])
    # lotti demo: accettati, con produttore e posizione, numerati
    conn.execute("UPDATE lotti SET esito='conforme', data_accettazione=date('now'), controlli='Aspetto, certificato d''analisi', "
                 "produttore=COALESCE(produttore, fornitore), lotto_produttore=COALESCE(lotto_produttore, lotto) "
                 "WHERE farmacia_id=? AND esito IS NULL", (farmacia_id,))
    numera_lotti(conn, farmacia_id)
    aggiorna_stati(conn, farmacia_id)
    # listino per taglio di esempio sulla vaselina
    conn.execute("UPDATE sostanze SET listino_json=?, codice_interno='VB01', posizione='Scaffale B2' WHERE farmacia_id=? AND nome='Vaselina bianca'",
                 (json.dumps([{"taglio": 1000, "prezzo": 0.014}, {"taglio": 5000, "prezzo": 0.011}]), farmacia_id))
    sds = "Dati di esempio: verificare sulla scheda di sicurezza (SDS) del fornitore"
    conn.execute("UPDATE sostanze SET pittogrammi='GHS05,GHS07,GHS08', frasi_h='H302 H318 H361d', frasi_p='P280 P305+P351+P338 P308+P313', "
                 "scheda_tecnica=? WHERE farmacia_id=? AND nome='Acido salicilico'", (sds, farmacia_id))
    conn.execute("UPDATE sostanze SET pittogrammi='GHS02,GHS07', frasi_h='H225 H319', frasi_p='P210 P233 P305+P351+P338', "
                 "scheda_tecnica=? WHERE farmacia_id=? AND nome='Etanolo 96°'", (sds, farmacia_id))
