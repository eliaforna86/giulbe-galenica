"""Schema per avvisi di compilazione, sostanze dopanti e stampa su fogli A4 a griglia.

Migrazioni solo additive: tabelle nuove con IF NOT EXISTS, colonne nuove via COLUMNS,
seed per le farmacie nuove e backfill idempotente per quelle già in produzione.
"""
from __future__ import annotations

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS avvisi_regole (
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  codice TEXT NOT NULL,
  attiva INTEGER NOT NULL DEFAULT 1,
  livello TEXT NOT NULL DEFAULT 'attenzione' CHECK (livello IN ('info','attenzione','grave')),
  bloccante INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (farmacia_id, codice)
);

CREATE TABLE IF NOT EXISTS fogli_formati (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  codice TEXT,
  nome TEXT NOT NULL,
  righe INTEGER NOT NULL, colonne INTEGER NOT NULL,
  pagina_l REAL NOT NULL DEFAULT 210, pagina_h REAL NOT NULL DEFAULT 297,
  margine_sup REAL NOT NULL DEFAULT 0, margine_inf REAL NOT NULL DEFAULT 0,
  margine_sx REAL NOT NULL DEFAULT 0, margine_dx REAL NOT NULL DEFAULT 0,
  spaziatura_h REAL NOT NULL DEFAULT 0, spaziatura_v REAL NOT NULL DEFAULT 0,
  offset_x REAL NOT NULL DEFAULT 0, offset_y REAL NOT NULL DEFAULT 0,
  predefinito INTEGER NOT NULL DEFAULT 0,
  sistema INTEGER NOT NULL DEFAULT 0,
  note TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_fogli_f ON fogli_formati(farmacia_id);

CREATE TABLE IF NOT EXISTS fogli_posizioni (
  id INTEGER PRIMARY KEY,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  formato_id INTEGER NOT NULL REFERENCES fogli_formati(id) ON DELETE CASCADE,
  posizione INTEGER NOT NULL,
  preparazione_id INTEGER REFERENCES preparazioni(id) ON DELETE SET NULL,
  revisione INTEGER,
  stampa_id INTEGER REFERENCES stampe(id) ON DELETE SET NULL,
  operatore_id INTEGER REFERENCES utenti(id),
  manuale INTEGER NOT NULL DEFAULT 0,
  nota TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (farmacia_id, formato_id, posizione)
);
"""

COLUMNS = [
    ("stampe", "modalita", "TEXT DEFAULT 'rotolo'"),
    ("stampe", "formato_id", "INTEGER"),
    ("stampe", "posizioni", "TEXT"),
    # '' = sempre dopante; 'sistemico' = solo per uso interno/rettale (es. corticosteroidi)
    ("sostanze", "dopante_condizione", "TEXT DEFAULT ''"),
    ("sostanze", "dopante_fonte", "TEXT"),
    # categoria avvertenza obbligatoria Tabella 1.9 (salicilati, borico, bismuto, canfora, lassativi, mentolo)
    ("sostanze", "avvertenza_cat", "TEXT DEFAULT ''"),
]

# ------------------------------------------------------------------ regole avvisi
# (codice, titolo, descrizione, livello di default)
REGOLE = [
    ("nome_mancante", "Nome preparazione mancante", "La preparazione non ha un nome.", "grave"),
    ("forma_mancante", "Forma farmaceutica non selezionata", "Senza forma non si applica l'onorario corretto.", "attenzione"),
    ("paziente_mancante", "Paziente mancante", "Magistrale senza paziente (bastano le iniziali).", "attenzione"),
    ("medico_mancante", "Medico prescrittore mancante", "Magistrale senza medico prescrittore.", "attenzione"),
    ("posologia_mancante", "Posologia mancante (uso interno)", "Preparazione per uso interno senza posologia.", "attenzione"),
    ("scadenza_mancante", "Data limite di utilizzo mancante", "Né data limite né giorni di validità.", "attenzione"),
    ("somma_eccede", "Somma componenti superiore al totale", "La somma delle quantità supera la quantità totale.", "grave"),
    ("qb_senza_totale", "q.b. senza quantità totale", "Un componente è «q.b.» ma manca la quantità totale.", "grave"),
    ("sostanza_sconosciuta", "Sostanza non in banca dati", "Componente non presente in banca dati: costo 0 e nessuno scarico.", "attenzione"),
    ("lotto_scaduto", "Solo lotti scaduti", "La sostanza ha giacenza solo in lotti scaduti.", "attenzione"),
    ("giacenza_insufficiente", "Giacenza insufficiente", "La quantità richiesta supera la giacenza dei lotti validi.", "attenzione"),
    ("sterile", "Preparazione oftalmica / sterile", "Richiede laboratorio e procedure sterili (NBP-FU integrali).", "grave"),
    ("doping_frase", "Sostanza dopante senza frase in etichetta",
     "Contiene una sostanza dopante (L. 376/2000) e in avvertenze manca la frase doping.", "grave"),
    ("doping_ricetta", "Adempimenti per sostanze dopanti", "Promemoria su ricetta e trasmissione dati (L. 376/2000).", "info"),
    ("stupefacente", "Sostanza stupefacente", "Ricetta e registro secondo DPR 309/90.", "attenzione"),
    ("pericolose_frase", "Sostanze pericolose senza avvertenze", "Contiene sostanze pericolose e mancano le avvertenze.", "attenzione"),
    ("prezzo_esempio", "Prezzo calcolato con valori di esempio",
     "Il prezzo usa prezzi o onorari di esempio (non ufficiali) non ancora confermati in Configurazione prezzi.", "attenzione"),
]
REGOLE_IDX = {r[0]: r for r in REGOLE}

FRASE_DOPING_DEFAULT = ("Per chi svolge attività sportiva: l'uso del farmaco senza necessità terapeutica costituisce doping "
                        "e può determinare comunque positività ai test anti-doping.")
FRASE_PERICOLOSE_DEFAULT = "Contiene sostanze pericolose: seguire attentamente le istruzioni d'uso e non superare le dosi indicate."

# ------------------------------------------------------------------ avvertenze obbligatorie Tabella 1.9
# Avvertenze obbligatorie da riportare in etichetta per alcune categorie di sostanze (Tabella 1.9,
# revisione 17/01/2018). Si attivano in automatico quando una sostanza "taggata" è nella formula.
# chiave categoria -> (etichetta leggibile, frase obbligatoria)
AVVERTENZE_TAB19 = {
    "salicilati": ("Salicilati (ac. acetilsalicilico e derivati)",
                   "L'assunzione del prodotto deve avvenire a stomaco pieno, particolarmente quando sia "
                   "necessario somministrare il prodotto stesso a dosi elevate e per periodi prolungati di tempo."),
    "borico": ("Acido borico e suoi sali",
               "Da usarsi esclusivamente per uso esterno, evitando l'applicazione quando la cute sia infiammata o "
               "comunque lesa. Da non somministrare ai bambini al di sotto dei tre anni di età, ad eccezione delle "
               "preparazioni per uso oftalmico e delle forme farmaceutiche non in uso in pediatria."),
    "bismuto": ("Bismuto sali (basici)",
                "L'uso prolungato ad alte dosi può indurre intolleranze varie. Il prodotto va applicato per brevi "
                "periodi e sotto il controllo del medico."),
    "canfora": ("Canfora",
                "Il preparato è controindicato nei bambini inferiori ai due anni con predisposizione al laringospasmo "
                "e alle convulsioni e deve essere utilizzato con precauzione nei bambini anche di età superiore."),
    "lassativi": ("Lassativi (sostanze ad azione lassativa)",
                  "L'uso continuativo di lassativi può provocare assuefazione o danno di diverso tipo. Non usare "
                  "lassativi se sono presenti dolori addominali, nausea e vomito. Se la costipazione è ostinata "
                  "consultare il medico."),
    "mentolo": ("Mentolo",
                "Nei bambini sotto i due anni, con disposizione al laringospasmo e alle convulsioni, consultare il "
                "medico prima di applicare il prodotto."),
}

# auto-tag per nome sostanza (prefisso/sottostringa, minuscolo) -> categoria
_TAG19_PER_NOME = [
    ("acido acetilsalicilico", "salicilati"), ("acetilsalicil", "salicilati"), ("salicilato", "salicilati"),
    ("acido salicilico", "salicilati"),
    ("acido borico", "borico"), ("borato", "borico"), ("sodio borato", "borico"), ("borace", "borico"),
    ("bismuto", "bismuto"),
    ("canfora", "canfora"),
    ("mentolo", "mentolo"),
]

# ------------------------------------------------------------------ lista base sostanze dopanti
# DA VERIFICARE sulla lista ministeriale vigente (L. 376/2000, decreto di aggiornamento annuale).
# Si applica solo alle sostanze già presenti in banca dati, per nome (esatto o come prefisso: «Betametasone valerato»).
# (nome base, condizione) — 'sistemico' = dopante solo per vie sistemiche (orale, rettale, iniettiva).
DOPANTI_BASE = [
    # glucocorticoidi: vietati per via sistemica
    ("betametasone", "sistemico"), ("desametasone", "sistemico"), ("prednisone", "sistemico"),
    ("prednisolone", "sistemico"), ("metilprednisolone", "sistemico"), ("idrocortisone", "sistemico"),
    ("triamcinolone", "sistemico"), ("deflazacort", "sistemico"), ("budesonide", "sistemico"),
    ("clobetasolo", "sistemico"), ("fludrocortisone", "sistemico"), ("cortisone", "sistemico"),
    # diuretici e agenti mascheranti
    ("furosemide", ""), ("idroclorotiazide", ""), ("clortalidone", ""), ("spironolattone", ""), ("canrenone", ""),
    ("acetazolamide", ""), ("amiloride", ""), ("triamterene", ""), ("indapamide", ""), ("torasemide", ""),
    ("bumetanide", ""), ("probenecid", ""),
    # beta-bloccanti
    ("propranololo", ""), ("atenololo", ""), ("metoprololo", ""), ("bisoprololo", ""), ("nadololo", ""),
    ("sotalolo", ""), ("carvedilolo", ""), ("timololo", ""),
    # stimolanti
    ("efedrina", ""), ("pseudoefedrina", ""), ("metilefedrina", ""), ("metilfenidato", ""), ("modafinil", ""),
    # agenti anabolizzanti e ormoni
    ("testosterone", ""), ("deidroepiandrosterone", ""), ("dhea", ""), ("prasterone", ""), ("nandrolone", ""),
    ("clenbuterolo", ""),
    # beta-2 agonisti
    ("salbutamolo", ""), ("terbutalina", ""), ("formoterolo", ""), ("salmeterolo", ""),
    # modulatori ormonali e metabolici
    ("tamoxifene", ""), ("clomifene", ""), ("anastrozolo", ""), ("letrozolo", ""), ("trimetazidina", ""),
    # cannabinoidi
    ("cannabis", ""), ("dronabinol", ""), ("nabilone", ""),
]
FONTE_LISTA_BASE = "Lista base Giulbe — da verificare sulla lista ministeriale vigente (L. 376/2000)"

# ------------------------------------------------------------------ fogli A4 predefiniti
# Misure tipiche dei fogli più diffusi (formati tipo Avery/Herma): verificare sul foglio acquistato.
# (codice, nome, righe, colonne, sup, inf, sx, dx, spaz_h, spaz_v)
FOGLI_PREDEFINITI = [
    ("A4-6", "6 etichette (2×3) · 99,1×93,1 mm", 3, 2, 8.8, 8.8, 4.65, 4.65, 2.5, 0),
    ("A4-8", "8 etichette (2×4) · 99,1×67,7 mm", 4, 2, 13.1, 13.1, 4.65, 4.65, 2.5, 0),
    ("A4-10", "10 etichette (2×5) · 99,1×57 mm", 5, 2, 6, 6, 4.65, 4.65, 2.5, 0),
    ("A4-12", "12 etichette (2×6) · 105×48 mm", 6, 2, 4.5, 4.5, 0, 0, 0, 0),
    ("A4-14", "14 etichette (2×7) · 99,1×38,1 mm", 7, 2, 15.15, 15.15, 4.65, 4.65, 2.5, 0),
    ("A4-21", "21 etichette (3×7) · 63,5×38,1 mm", 7, 3, 15.15, 15.15, 7.25, 7.25, 2.5, 0),
    ("A4-24", "24 etichette (3×8) · 63,5×33,9 mm", 8, 3, 12.9, 12.9, 7.25, 7.25, 2.5, 0),
]
FOGLIO_DEFAULT = "A4-8"


def _norm(s: str) -> str:
    return " ".join(str(s or "").lower().split())


def match_dopante(nome: str, base: str) -> bool:
    n, b = _norm(nome), _norm(base)
    return n == b or n.startswith(b + " ")


def applica_lista_base(conn, farmacia_id: int) -> int:
    """Marca come dopanti le sostanze della farmacia che corrispondono alla lista base. Restituisce quante."""
    n = 0
    for s in conn.execute("SELECT id, nome, dopante FROM sostanze WHERE farmacia_id=?", (farmacia_id,)).fetchall():
        s = dict(s) if not isinstance(s, dict) else s
        if s["dopante"]:
            continue
        for base, cond in DOPANTI_BASE:
            if match_dopante(s["nome"], base):
                conn.execute("UPDATE sostanze SET dopante=1, dopante_condizione=?, dopante_fonte=? WHERE id=?",
                             (cond, FONTE_LISTA_BASE, s["id"]))
                n += 1
                break
    return n


def _seed_regole(conn, farmacia_id: int) -> None:
    for codice, _t, _d, livello in REGOLE:
        conn.execute("INSERT OR IGNORE INTO avvisi_regole (farmacia_id, codice, attiva, livello, bloccante) VALUES (?,?,?,?,?)",
                     (farmacia_id, codice, 1, livello, 1 if livello == "grave" else 0))


def _seed_fogli(conn, farmacia_id: int) -> None:
    esistenti = {r[0] if not isinstance(r, dict) else r["codice"] for r in
                 conn.execute("SELECT codice FROM fogli_formati WHERE farmacia_id=? AND sistema=1", (farmacia_id,)).fetchall()}
    ha_pred = conn.execute("SELECT 1 FROM fogli_formati WHERE farmacia_id=? AND predefinito=1", (farmacia_id,)).fetchone()
    for codice, nome, righe, col, sup, inf, sx, dx, sh, sv in FOGLI_PREDEFINITI:
        if codice in esistenti:
            continue
        conn.execute("INSERT INTO fogli_formati (farmacia_id, codice, nome, righe, colonne, margine_sup, margine_inf, margine_sx, "
                     "margine_dx, spaziatura_h, spaziatura_v, predefinito, sistema, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
                     (farmacia_id, codice, nome, righe, col, sup, inf, sx, dx, sh, sv,
                      1 if (codice == FOGLIO_DEFAULT and not ha_pred) else 0,
                      "Misure tipiche: verificare sul foglio acquistato e calibrare con il foglio di prova"))


def _seed_parametri(conn, farmacia_id: int) -> None:
    for k, v in (("frase_doping", FRASE_DOPING_DEFAULT), ("frase_pericolose", FRASE_PERICOLOSE_DEFAULT)):
        conn.execute("INSERT OR IGNORE INTO parametri (farmacia_id, chiave, valore) VALUES (?,?,?)", (farmacia_id, k, v))


def _seed_doping(conn, farmacia_id: int) -> None:
    # una sola volta per farmacia: se il titolare poi toglie un flag, non lo rimettiamo
    if conn.execute("SELECT 1 FROM parametri WHERE farmacia_id=? AND chiave='doping_lista_base'", (farmacia_id,)).fetchone():
        return
    applica_lista_base(conn, farmacia_id)
    conn.execute("INSERT OR IGNORE INTO parametri (farmacia_id, chiave, valore) VALUES (?,?,?)",
                 (farmacia_id, "doping_lista_base", "1"))


def tag_avvertenze_default(conn, farmacia_id: int | None = None) -> None:
    """Assegna la categoria avvertenza Tabella 1.9 alle sostanze riconosciute per nome
    (salicilati, acido borico, bismuto, canfora, mentolo). Non tocca i tag già impostati
    a mano (diversi da ''). I lassativi vanno taggati a mano (non deducibili dal nome)."""
    where = "WHERE IFNULL(avvertenza_cat,'')=''"
    args: tuple = ()
    if farmacia_id:
        where += " AND farmacia_id=?"
        args = (farmacia_id,)
    for s in conn.execute(f"SELECT id, nome FROM sostanze {where}", args).fetchall():
        nome = (s["nome"] or "").lower()
        for frammento, cat in _TAG19_PER_NOME:
            if frammento in nome:
                conn.execute("UPDATE sostanze SET avvertenza_cat=? WHERE id=?", (cat, s["id"]))
                break


def seed_farmacia(conn, farmacia_id: int) -> None:
    _seed_regole(conn, farmacia_id)
    _seed_fogli(conn, farmacia_id)
    _seed_parametri(conn, farmacia_id)
    _seed_doping(conn, farmacia_id)
    tag_avvertenze_default(conn, farmacia_id)


def backfill(conn) -> None:
    ids = [r["id"] if isinstance(r, dict) else r[0] for r in conn.execute("SELECT id FROM farmacie").fetchall()]
    for f in ids:
        _seed_regole(conn, f)
        _seed_fogli(conn, f)
        _seed_parametri(conn, f)
        _seed_doping(conn, f)
    tag_avvertenze_default(conn)
