"""Schema del modulo Foglio di lavorazione + Simulazione lavorazione (Agente F).

Solo migrazioni additive e idempotenti:
- `impostazioni_lavorazione`: chiave/valore per farmacia (intestazione del foglio, procedura operativa, controlli,
  piè di pagina, default delle spunte). Tabella dedicata per non mescolarsi ai parametri di tariffa (che finiscono
  nelle versioni/snapshot della tariffa).
- `lavorazioni`: 1:1 con preparazioni (pulizie, procedura, esito controlli, accettazione). Una preparazione senza riga
  (vecchia o importata) stampa il foglio con i campi vuoti.
- colonne su `preparazioni`: `scarico_magazzino` / `scarico_contenitori` (default 1 = comportamento di sempre) ricordano
  se la preparazione ha scaricato le giacenze, così una correzione successiva non scarica ciò che non era stato scaricato.
- colonna `sigla` su `utenti` (sigla del preparatore stampata nel foglio).

BOZZE (simulazione senza «Copia registro»): stato='bozza' e numero NEGATIVO (-1, -2, ... per farmacia e anno).
Il vincolo UNIQUE(farmacia_id, anno, numero) resta valido, il MAX(numero) del registro ufficiale non cambia e la
numerazione ufficiale non ha buchi: il numero definitivo si assegna solo con «Registra e scarica».
"""
from __future__ import annotations

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS impostazioni_lavorazione (
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  chiave TEXT NOT NULL, valore TEXT,
  PRIMARY KEY (farmacia_id, chiave)
);

CREATE TABLE IF NOT EXISTS lavorazioni (
  preparazione_id INTEGER PRIMARY KEY REFERENCES preparazioni(id) ON DELETE CASCADE,
  farmacia_id INTEGER NOT NULL REFERENCES farmacie(id) ON DELETE CASCADE,
  pulizia_locali TEXT,
  pulizia_attrezzatura TEXT,
  procedura TEXT,
  note_procedura TEXT,
  esito TEXT,
  pulizia_piano TEXT,
  pulizia_attrezzatura_fine TEXT,
  accettazione TEXT,
  data_controllo TEXT,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_lavorazioni_f ON lavorazioni(farmacia_id);
"""

COLUMNS = [
    ("preparazioni", "scarico_magazzino", "INTEGER NOT NULL DEFAULT 1"),
    ("preparazioni", "scarico_contenitori", "INTEGER NOT NULL DEFAULT 1"),
    ("preparazioni", "tn_operazioni", "INTEGER NOT NULL DEFAULT 0"),
    ("preparazioni", "tariffa_manuale", "INTEGER NOT NULL DEFAULT 0"),
    ("utenti", "sigla", "TEXT"),
    # Controlli aggiuntivi sulla preparazione (Blocco 3): uniformità di massa e altri controlli liberi.
    ("lavorazioni", "uniformita_massa", "TEXT"),
    ("lavorazioni", "altri_controlli", "TEXT"),
    # Doping forzato manualmente dall'operatore (anche se nessuna sostanza risulta dopante).
    ("preparazioni", "doping_manuale", "INTEGER NOT NULL DEFAULT 0"),
    # formulazione acquosa (1) o solida/non acquosa/alcol≥25% (0): decide il limite di validità NBP
    ("preparazioni", "acquosa", "INTEGER NOT NULL DEFAULT 0"),
    # NB: le colonne forme.operazioni_incluse / operazioni_obblig sono definite in
    # schema_magazzino.COLUMNS, così esistono prima del backfill del magazzino che le popola.
]

CONTROLLI_DEFAULT = "\n".join([
    "verifica della correttezza delle procedure eseguite",
    "controllo dell'aspetto",
    "verifica del pH (se richiesto)",
    "controllo della quantità da dispensare",
    "controllo della tenuta del confezionamento",
    "verifica della corretta compilazione dell'etichetta",
])

# valori predefiniti (usati quando la farmacia non ha ancora salvato le impostazioni)
DEFAULTS = {
    "titolo": "Foglio di Lavorazione del Lotto",
    "sottotitolo": "(REGISTRO DELLE PREPARAZIONI)",
    "documento_n": "",
    "versione": "",
    "allegato_n": "",
    "effettivo_dal": "",
    "procedura_default": "1",
    "controlli": CONTROLLI_DEFAULT,
    "piede": "Tutti i dati sensibili verranno gestiti nel rispetto delle norme sulla privacy.",
    # default dei valori di controllo della preparazione (SI/NO, conforme/non_conforme)
    "def_pulizia_locali": "SI",
    "def_pulizia_attrezzatura": "SI",
    "def_esito": "conforme",
    "def_pulizia_piano": "SI",
    "def_pulizia_attrezzatura_fine": "SI",
    "def_accettazione": "SI",
    # default delle spunte della «Simulazione lavorazione» nell'editor
    "sim_scarica_magazzino": "1",
    "sim_scarica_contenitori": "1",
    "sim_registra": "1",
    "sim_stampa_etichetta": "1",
    "sim_stampa_foglio": "1",
    "sim_stampa_scheda": "0",
}


def backfill(conn) -> None:
    """Niente da completare: le preparazioni esistenti senza riga in `lavorazioni` stampano i campi vuoti."""
    return None
