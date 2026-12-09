"""Importazione di archivi da altri software galenici in Forma.

NOTA IMPORTANTE SUI PRESET
--------------------------
Non conosciamo i formati ufficiali di esportazione di Magistra (Galeno Sistemi)
ne' di H2O Professional. I preset ``magistra`` e ``h2o`` qui sotto NON sono
formati ufficiali: sono soltanto "alias plausibili" di intestazioni di colonna,
usati per proporre una mappatura automatica e per indovinare la provenienza.
Il sistema funziona con qualunque CSV/Excel grazie alla mappatura colonne,
che l'utente puo' sempre correggere a mano.

Il modulo usa solo la libreria standard e openpyxl.
"""
from __future__ import annotations

import csv
import difflib
import io
import json
import re
import unicodedata
import zipfile
from datetime import date, datetime, time, timedelta
from typing import Any

MAX_ROWS = 50_000
MAX_BUNDLE_FILES = 200
MAX_BUNDLE_UNCOMPRESSED = 200 * 1024 * 1024  # 200 MB totali decompressi

# Campi "firma" che identificano con sicurezza un tipo di file (per detect_kind).
_KIND_SIGNATURE: dict[str, set[str]] = {
    "preparazioni": {"numero", "paziente", "medico", "composizione", "posologia", "forma"},
    "sostanze": {"cas", "prezzo_grammo", "densita", "pericolosa", "stupefacente", "scadenza_lotto"},
    "onorari": {"onorario_base", "quantita_base", "quantita_incremento", "incremento", "recipiente"},
    "contenitori": {"capienza", "tipo"},
    "pazienti": {"codice_fiscale"},
    "medici": {"specializzazione", "albo"},
    "lotti": {"sostanza", "lotto"},
}

TARGET_FIELDS: dict[str, list[tuple[str, str]]] = {
    "preparazioni": [
        ("numero", "N. progressivo"), ("anno", "Anno"),
        ("data", "Data preparazione"), ("paziente", "Paziente/Cliente"),
        ("medico", "Medico prescrittore"), ("nome", "Nome preparazione"),
        ("forma", "Forma farmaceutica"), ("tipo", "Tipo (magistrale/officinale)"),
        ("composizione", "Composizione"), ("quantita", "Quantità totale"),
        ("unita", "Unità"), ("prezzo", "Prezzo €"), ("posologia", "Posologia"),
        ("scadenza", "Data limite utilizzo"), ("note", "Note"),
    ],
    "sostanze": [
        ("nome", "Nome sostanza"), ("cas", "CAS"), ("prezzo_grammo", "Prezzo €/g"),
        ("unita", "Unità"), ("densita", "Densità (g/ml)"), ("fornitore", "Fornitore"), ("lotto", "Lotto"),
        ("scadenza_lotto", "Scadenza lotto"), ("quantita", "Giacenza"),
        ("pericolosa", "Pericolosa (sì/no)"), ("stupefacente", "Tabella stupefacenti"),
    ],
    "onorari": [
        ("codice", "Codice"), ("nome", "Forma farmaceutica"), ("unita", "Unità"),
        ("quantita_base", "Quantità base"), ("onorario_base", "Onorario base €"),
        ("quantita_incremento", "Quantità incremento"), ("incremento", "Incremento €"),
        ("recipiente", "Recipiente €"), ("validita_giorni", "Validità (giorni)"), ("uso", "Uso"),
    ],
    "contenitori": [
        ("nome", "Nome contenitore"), ("tipo", "Tipo"), ("capienza", "Capienza"),
        ("unita", "Unità"), ("prezzo", "Prezzo €"), ("fornitore", "Fornitore"),
    ],
    "pazienti": [
        ("nome", "Nome e cognome"), ("codice_fiscale", "Codice fiscale"),
        ("telefono", "Telefono"), ("email", "Email"), ("note", "Note"),
    ],
    "medici": [
        ("nome", "Nome e cognome"), ("specializzazione", "Specializzazione"),
        ("albo", "N. iscrizione albo"), ("telefono", "Telefono"), ("email", "Email"),
    ],
    "lotti": [
        ("sostanza", "Sostanza (nome o CAS)"), ("lotto", "Lotto"), ("scadenza", "Scadenza"),
        ("quantita", "Quantità"), ("fornitore", "Fornitore"),
    ],
}
REQUIRED: dict[str, list[str]] = {
    "preparazioni": ["nome"], "sostanze": ["nome"], "onorari": ["nome"],
    "contenitori": ["nome"], "pazienti": ["nome"], "medici": ["nome"],
    "lotti": ["sostanza", "lotto"],
}

# Alias plausibili (NON ufficiali) per sorgente -> tipo -> campo.
PRESETS: dict[str, dict[str, dict[str, list[str]]]] = {
    "magistra": {
        "preparazioni": {
            "numero": ["N. Prep.", "Num. Preparazione", "Nr. Registro"],
            "anno": ["Anno Prep."],
            "data": ["Data Prep.", "Data Preparazione"],
            "paziente": ["Cliente", "Nominativo Cliente"],
            "medico": ["Medico", "Dr. Prescrittore"],
            "nome": ["Preparato", "Descrizione Preparazione"],
            "forma": ["Forma Farm."],
            "tipo": ["Tipo Prep.", "Tipologia"],
            "composizione": ["Formula", "Ricetta Galenica"],
            "quantita": ["Q.tà", "Qta Tot."],
            "unita": ["U.M."],
            "prezzo": ["Prezzo Vendita", "Tariffa"],
            "posologia": ["Modo d'uso"],
            "scadenza": ["Validità", "Utilizzare entro"],
            "note": ["Annotazioni Prep."],
        },
        "sostanze": {
            "nome": ["Materia Prima", "Descrizione Materia Prima"],
            "cas": ["Cod. CAS"],
            "prezzo_grammo": ["Costo/g", "Costo al grammo"],
            "unita": ["U.M. Mag."],
            "densita": ["Densità Mag.", "Peso Specifico"],
            "fornitore": ["Fornitore Abituale"],
            "lotto": ["N. Lotto"],
            "scadenza_lotto": ["Scad. Lotto"],
            "quantita": ["Giacenza Attuale", "Q.tà Mag."],
            "pericolosa": ["Pericolosa", "Frasi H"],
            "stupefacente": ["Tab. Stupefacenti", "Tabella DPR 309"],
        },
        # Alias plausibili (NON ufficiali) per le anagrafiche/tariffa di Magistra.
        "onorari": {
            "codice": ["Cod. Forma", "Sigla Forma"],
            "nome": ["Forma Farmaceutica", "Descrizione Forma"],
            "unita": ["U.M. Forma"],
            "quantita_base": ["Q.tà Base", "Quantità di Riferimento"],
            "onorario_base": ["Onorario Base", "Tariffa Base"],
            "quantita_incremento": ["Q.tà Incremento"],
            "incremento": ["Onorario Incremento", "Incremento Tariffa"],
            "recipiente": ["Recipiente", "Costo Recipiente"],
            "validita_giorni": ["Validità gg", "Giorni Validità"],
            "uso": ["Via di Somministrazione", "Uso"],
        },
        "contenitori": {
            "nome": ["Descrizione Contenitore", "Recipiente"],
            "tipo": ["Tipo Contenitore"],
            "capienza": ["Capacità", "Capienza"],
            "unita": ["U.M. Contenitore"],
            "prezzo": ["Prezzo Contenitore", "Costo Recipiente"],
            "fornitore": ["Fornitore Contenitore"],
        },
        "pazienti": {
            "nome": ["Nominativo Cliente", "Cliente", "Ragione Sociale"],
            "codice_fiscale": ["Codice Fiscale", "Cod. Fiscale", "C.F."],
            "telefono": ["Telefono Cliente", "Recapito"],
            "email": ["Email Cliente", "E-mail"],
            "note": ["Annotazioni Cliente", "Note Cliente"],
        },
        "medici": {
            "nome": ["Medico", "Nominativo Medico", "Dr. Prescrittore"],
            "specializzazione": ["Specializzazione", "Branca"],
            "albo": ["N. Albo", "Iscrizione Albo", "Ordine"],
            "telefono": ["Telefono Medico"],
            "email": ["Email Medico"],
        },
        "lotti": {
            "sostanza": ["Materia Prima", "Descrizione Materia Prima", "Cod. CAS"],
            "lotto": ["N. Lotto", "Lotto Fornitore"],
            "scadenza": ["Scad. Lotto", "Scadenza"],
            "quantita": ["Q.tà Lotto", "Giacenza Lotto"],
            "fornitore": ["Fornitore Abituale", "Ditta"],
        },
    },
    "h2o": {
        "preparazioni": {
            "numero": ["Progr.", "Numero Registro"],
            "anno": ["Anno Reg."],
            "data": ["Data Allestimento"],
            "paziente": ["Assistito", "Paziente"],
            "medico": ["Prescrittore"],
            "nome": ["Denominazione", "Nome Prodotto"],
            "forma": ["Forma"],
            "tipo": ["Natura", "Categoria Prep."],
            "composizione": ["Componenti", "Ingredienti"],
            "quantita": ["Quantita Preparata"],
            "unita": ["UM"],
            "prezzo": ["Importo", "Totale Euro"],
            "posologia": ["Istruzioni d'uso"],
            "scadenza": ["Scadenza Prep.", "Data Scadenza"],
            "note": ["Annotazioni"],
        },
        "sostanze": {
            "nome": ["Sostanza", "Denominazione Sostanza"],
            "cas": ["N. CAS"],
            "prezzo_grammo": ["Prezzo al grammo", "Euro/g"],
            "unita": ["UM Sostanza"],
            "fornitore": ["Ditta", "Ditta Fornitrice"],
            "lotto": ["Lotto Fornitore"],
            "scadenza_lotto": ["Scadenza Lotto"],
            "quantita": ["Q.tà in magazzino", "Scorta"],
            "pericolosa": ["Nociva", "Pericolo"],
            "stupefacente": ["Tab. Stup."],
        },
    },
}

# Alias generici: nome del campo, etichetta italiana e sinonimi comuni.
_GENERIC_EXTRA: dict[str, dict[str, list[str]]] = {
    "preparazioni": {
        "numero": ["numero", "n.", "progressivo", "n progressivo", "nr"],
        "data": ["data", "data preparazione", "data prep"],
        "paziente": ["paziente", "cliente", "paziente cliente"],
        "medico": ["medico", "prescrittore", "medico prescrittore"],
        "nome": ["nome", "preparazione", "descrizione", "nome preparazione"],
        "forma": ["forma", "forma farmaceutica"],
        "tipo": ["tipo"],
        "composizione": ["composizione", "formula", "componenti"],
        "quantita": ["quantita", "quantita totale", "qta"],
        "unita": ["unita", "um", "unita di misura"],
        "prezzo": ["prezzo", "prezzo euro", "importo"],
        "scadenza": ["data limite utilizzo", "scadenza", "limite utilizzo"],
        "note": ["note", "annotazioni"],
    },
    "sostanze": {
        "nome": ["nome", "sostanza", "nome sostanza", "descrizione", "materia prima"],
        "cas": ["cas", "n cas", "cas number"],
        "prezzo_grammo": ["prezzo", "prezzo euro g", "prezzo g", "prezzo al grammo", "costo g"],
        "unita": ["unita", "um"],
        "densita": ["densita", "densita g ml", "peso specifico", "densita gml"],
        "fornitore": ["fornitore", "ditta"],
        "lotto": ["lotto", "n lotto"],
        "scadenza_lotto": ["scadenza lotto", "scadenza", "scad lotto"],
        "quantita": ["giacenza", "quantita", "scorta"],
        "pericolosa": ["pericolosa", "pericoloso", "pericolosa si no"],
        "stupefacente": ["tabella stupefacenti", "stupefacente", "tabella"],
    },
    "onorari": {
        "codice": ["codice", "sigla", "cod forma"],
        "nome": ["nome", "forma", "forma farmaceutica", "descrizione forma"],
        "unita": ["unita", "um"],
        "quantita_base": ["quantita base", "qta base", "quantita di riferimento"],
        "onorario_base": ["onorario base", "onorario", "tariffa base", "tariffa"],
        "quantita_incremento": ["quantita incremento", "qta incremento"],
        "incremento": ["incremento", "onorario incremento"],
        "recipiente": ["recipiente", "costo recipiente"],
        "validita_giorni": ["validita giorni", "validita gg", "giorni validita"],
        "uso": ["uso", "via di somministrazione"],
    },
    "contenitori": {
        "nome": ["nome", "contenitore", "descrizione contenitore", "recipiente"],
        "tipo": ["tipo", "tipo contenitore"],
        "capienza": ["capienza", "capacita", "volume"],
        "unita": ["unita", "um", "unita capacita"],
        "prezzo": ["prezzo", "costo", "prezzo contenitore"],
        "fornitore": ["fornitore", "ditta"],
    },
    "pazienti": {
        "nome": ["nome", "paziente", "cliente", "nominativo", "nome cognome"],
        "codice_fiscale": ["codice fiscale", "cf", "cod fiscale"],
        "telefono": ["telefono", "cellulare", "recapito"],
        "email": ["email", "e mail", "posta elettronica"],
        "note": ["note", "annotazioni", "allergie"],
    },
    "medici": {
        "nome": ["nome", "medico", "prescrittore", "nominativo", "nome cognome"],
        "specializzazione": ["specializzazione", "branca", "reparto"],
        "albo": ["albo", "n albo", "iscrizione albo", "ordine", "iscrizione"],
        "telefono": ["telefono", "recapito"],
        "email": ["email", "e mail"],
    },
    "lotti": {
        "sostanza": ["sostanza", "materia prima", "nome sostanza", "cas"],
        "lotto": ["lotto", "n lotto", "numero lotto"],
        "scadenza": ["scadenza", "scad", "data scadenza"],
        "quantita": ["quantita", "giacenza", "qta"],
        "fornitore": ["fornitore", "ditta", "produttore"],
    },
}


def _key(text: Any) -> str:
    """Chiave di confronto: minuscolo, senza accenti ne' punteggiatura."""
    s = unicodedata.normalize("NFKD", str(text if text is not None else ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "", s)


def _generic_aliases(kind: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    extra = _GENERIC_EXTRA.get(kind, {})
    for field, label in TARGET_FIELDS[kind]:
        out[field] = {_key(field), _key(label)}
        out[field] |= {_key(a) for a in extra.get(field, [])}
    return out


def _preset_aliases(source: str, kind: str) -> dict[str, set[str]]:
    return {f: {_key(a) for a in al} for f, al in PRESETS[source].get(kind, {}).items()}


def _all_aliases(kind: str) -> dict[str, set[str]]:
    """Alias totali (generici + tutti i preset) per ciascun campo."""
    out = _generic_aliases(kind)
    for source in PRESETS:
        for f, al in _preset_aliases(source, kind).items():
            out[f] |= al
    return out


def _check_kind(kind: str) -> None:
    if kind not in TARGET_FIELDS:
        raise ValueError(f"Tipo di importazione non valido: {kind!r}")


# --------------------------------------------------------------------------
# Lettura file
# --------------------------------------------------------------------------

def _clean_header(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def _finish_headers(raw: list[Any]) -> list[str]:
    """Pulisce le intestazioni: rimuove code vuote, nomina vuote e duplicati."""
    headers = [_clean_header(h) for h in raw]
    while headers and not headers[-1]:
        headers.pop()
    seen: dict[str, int] = {}
    for i, h in enumerate(headers):
        if not h:
            h = f"Colonna {i + 1}"
        if h in seen:
            seen[h] += 1
            h = f"{h} ({seen[h]})"
        else:
            seen[h] = 1
        headers[i] = h
    return headers


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _detect_delimiter(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()][:30]
    if not lines:
        return ";"
    cands = [";", ",", "\t", "|"]
    scores: dict[str, tuple[int, int]] = {}
    for d in cands:
        counts = [ln.count(d) for ln in lines]
        first = counts[0]
        # righe con lo stesso numero di delimitatori dell'intestazione
        scores[d] = (sum(1 for c in counts if c == first and first > 0), first)
    best = max(cands, key=lambda d: scores[d])
    if scores[best][0] > 0:
        return best
    try:
        dialect = csv.Sniffer().sniff("\n".join(lines), delimiters=";,\t|")
        return dialect.delimiter
    except csv.Error:
        return ";"


def _read_csv(data: bytes) -> tuple[list[str], list[dict]]:
    text = _decode(data)
    delim = _detect_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    headers: list[str] | None = None
    rows: list[dict] = []
    for cells in reader:
        if not any(c.strip() for c in cells):
            continue
        if headers is None:
            headers = _finish_headers(cells)
            continue
        if len(rows) >= MAX_ROWS:
            raise ValueError(f"File troppo grande: oltre {MAX_ROWS} righe.")
        rows.append({h: (cells[i].strip() if i < len(cells) else "")
                     for i, h in enumerate(headers)})
    return headers or [], rows


def _xlsx_value(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == time(0) else v.isoformat()
    if isinstance(v, (date, time)):
        return v.isoformat()
    if isinstance(v, str):
        return v.strip()
    if v is None:
        return ""
    return v


def _read_xlsx(data: bytes) -> tuple[list[str], list[dict]]:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # file corrotto o non xlsx
        raise ValueError(f"Impossibile leggere il file Excel: {exc}") from exc
    try:
        for ws in wb.worksheets:
            headers: list[str] | None = None
            rows: list[dict] = []
            for cells in ws.iter_rows(values_only=True):
                vals = [_xlsx_value(c) for c in cells]
                if not any(str(v).strip() for v in vals):
                    continue
                if headers is None:
                    headers = _finish_headers(vals)
                    continue
                if len(rows) >= MAX_ROWS:
                    raise ValueError(f"File troppo grande: oltre {MAX_ROWS} righe.")
                rows.append({h: (vals[i] if i < len(vals) else "")
                             for i, h in enumerate(headers)})
            if headers is not None:
                return headers, rows
    finally:
        wb.close()
    return [], []


def read_table(data: bytes, filename: str) -> tuple[list[str], list[dict]]:
    """Legge un CSV/TXT o XLSX e restituisce (intestazioni, righe come dict)."""
    name = (filename or "").lower().strip()
    if name.endswith((".csv", ".txt")):
        return _read_csv(data)
    if name.endswith((".xlsx", ".xlsm")):
        return _read_xlsx(data)
    raise ValueError("Formato file non supportato: usare CSV, TXT o Excel (.xlsx/.xlsm).")


# --------------------------------------------------------------------------
# Riconoscimento sorgente e mappatura
# --------------------------------------------------------------------------

def detect_source(headers: list[str]) -> dict:
    """Indovina la sorgente ('magistra', 'h2o', 'generico') dalle intestazioni."""
    keys = {_key(h) for h in headers if _key(h)}
    n = max(len(keys), 1)
    hits: dict[str, int] = {}
    for source in PRESETS:
        others = {s for s in PRESETS if s != source}
        distinct: set[str] = set()
        for kind in TARGET_FIELDS:
            mine = set().union(*_preset_aliases(source, kind).values())
            generic = set().union(*_generic_aliases(kind).values())
            theirs = set()
            for o in others:
                theirs |= set().union(*_preset_aliases(o, kind).values())
            distinct |= mine - generic - theirs
        hits[source] = len(keys & distinct)
    ranked = sorted(hits.items(), key=lambda kv: kv[1], reverse=True)
    best, best_hits = ranked[0]
    second_hits = ranked[1][1] if len(ranked) > 1 else 0
    if best_hits >= 2 and best_hits > second_hits:
        return {"source": best, "confidence": round(min(1.0, best_hits / n + 0.2), 2)}
    known = 0
    for kind in TARGET_FIELDS:
        known = max(known, len(keys & set().union(*_all_aliases(kind).values())))
    return {"source": "generico", "confidence": round(min(1.0, known / n), 2)}


def suggest_mapping(headers: list[str], kind: str) -> dict[str, str | None]:
    """Propone la mappatura campo -> intestazione (alias esatti, poi fuzzy)."""
    _check_kind(kind)
    aliases = _all_aliases(kind)
    fields = [f for f, _ in TARGET_FIELDS[kind]]
    hkeys = {h: _key(h) for h in headers}
    mapping: dict[str, str | None] = {f: None for f in fields}
    used: set[str] = set()
    for f in fields:
        for h in headers:
            if h not in used and hkeys[h] and hkeys[h] in aliases[f]:
                mapping[f] = h
                used.add(h)
                break
    cands: list[tuple[float, int, str, str]] = []
    for order, f in enumerate(fields):
        if mapping[f] is not None:
            continue
        for h in headers:
            if h in used or not hkeys[h]:
                continue
            score = max(difflib.SequenceMatcher(None, hkeys[h], a).ratio() for a in aliases[f])
            if score >= 0.8:
                cands.append((score, -order, f, h))
    for score, _o, f, h in sorted(cands, reverse=True):
        if mapping[f] is None and h not in used:
            mapping[f] = h
            used.add(h)
    return mapping


# --------------------------------------------------------------------------
# Parsing di valori
# --------------------------------------------------------------------------

def parse_number(value: Any) -> float | None:
    """Converte numeri italiani/inglesi ('1.234,56', '€ 12,50', '3,5 g') in float.

    Restituisce None se vuoto, solleva ValueError se non numerico.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("valore non numerico")
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s:
        return None
    m = re.search(r"[-+]?\s*\d[\d.,]*", s)
    if not m:
        raise ValueError(f"numero non valido: {s!r}")
    tok = m.group(0).replace(" ", "").rstrip(".,")
    sign = -1.0 if tok.startswith("-") else 1.0
    tok = tok.lstrip("+-")
    if "," in tok and "." in tok:
        dec = "," if tok.rfind(",") > tok.rfind(".") else "."
        thou = "." if dec == "," else ","
        tok = tok.replace(thou, "").replace(dec, ".")
    elif "," in tok:
        parts = tok.split(",")
        tok = "".join(parts[:-1]) + "." + parts[-1]
    elif "." in tok:
        parts = tok.split(".")
        if len(parts) > 2:
            tok = "".join(parts)
        elif len(parts[1]) == 3 and parts[0] not in ("0", "") and len(parts[0]) <= 3:
            tok = "".join(parts)  # 1.234 -> migliaia all'italiana
    return sign * float(tok)


def _parse_date_str_parts(y: int, m: int, d: int) -> str:
    return date(y, m, d).isoformat()


def parse_date(value: Any) -> str | None:
    """Converte una data (testo, datetime, seriale Excel) in 'YYYY-MM-DD'.

    Restituisce None se vuoto, solleva ValueError se non riconosciuta.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _serial_to_date(float(value))
    s = str(value).strip()
    if not s:
        return None
    try:
        if re.fullmatch(r"\d{5,6}(?:[.,]\d+)?", s):
            return _serial_to_date(float(s.replace(",", ".")))
        m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T\s].*)?$", s)
        if m:
            return _parse_date_str_parts(int(m[1]), int(m[2]), int(m[3]))
        m = re.match(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4}|\d{2})(?:[T\s,].*)?$", s)
        if m:
            y = int(m[3])
            if len(m[3]) == 2:
                y += 2000 if y <= 69 else 1900
            return _parse_date_str_parts(y, int(m[2]), int(m[1]))
    except ValueError as exc:
        raise ValueError(f"data non valida: {s!r}") from exc
    raise ValueError(f"data non riconosciuta: {s!r}")


def _serial_to_date(serial: float) -> str:
    if not 1 <= serial < 2958466:
        raise ValueError(f"data non valida: {serial!r}")
    return (date(1899, 12, 30) + timedelta(days=int(serial))).isoformat()


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    s = re.sub(r"[ \t]+", " ", str(value)).strip()
    return s or None


def _parse_tipo(value: Any) -> str | None:
    s = _key(value)
    if not s:
        return None
    if s.startswith("mag") or s in ("m", "galenicamagistrale"):
        return "magistrale"
    if s.startswith("off") or s in ("o", "f", "fu"):
        return "officinale"
    raise ValueError(f"tipo non riconosciuto: {value!r}")


_TRUE = {"si", "s", "x", "1", "true", "vero", "yes", "y", "v"}


def _parse_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) == 1.0
    s = _key(value)
    if not s:
        return None
    return s in _TRUE


def _int_or_text(value: Any) -> int | str | None:
    """Numero progressivo: int se possibile, altrimenti testo (es. '12/B')."""
    t = _text(value)
    if t is None:
        return None
    try:
        n = parse_number(t)
    except ValueError:
        return t
    if n is not None and n.is_integer() and re.fullmatch(r"\d+(?:[.,]0+)?", t):
        return int(n)
    return t


# --------------------------------------------------------------------------
# Composizione
# --------------------------------------------------------------------------

_U = r"(?:mcg|µg|μg|ug|mg|kg|gtt|gr|ml|cps|UI|g|l)"
_NUM = r"\d+(?:[.,]\d+)?"
_UNIT_FULL = rf"(?:{_U}(?:/(?:ml|mg|g|l))?|%)"
_RE_NU = re.compile(rf"(?<![\w.,])({_NUM})\s*({_UNIT_FULL})(?![A-Za-zµμ])", re.I)
_RE_UN = re.compile(rf"(?<![\w.,µμ])({_U}(?:/(?:ml|mg|g|l))?)\s+({_NUM})(?![\d])", re.I)
_RE_QB = re.compile(
    rf"\bq\.?\s*b\.?(?![A-Za-z])(?:\s+(?:a|ad)\b)?|\bad\b(?=\s*(?:\d|{_U}\s+\d))", re.I)
_RE_SPLIT = re.compile(r"\s*(?:;|\||[\r\n]+|,(?!\d)|(?<!\d),|(?<=\s)[-–—/](?=\s))\s*")


def _norm_unit(u: str) -> str:
    def one(x: str) -> str:
        x = x.strip()
        low = x.lower()
        if low in ("µg", "μg", "ug"):
            return "mcg"
        if low == "gr":
            return "g"
        if low == "ui":
            return "UI"
        return low
    return "/".join(one(p) for p in u.split("/"))


def _extract_qty(text: str) -> tuple[float | None, str | None, str]:
    """Estrae (quantita, unita, testo senza quantita) da un frammento."""
    for rx, num_idx in ((_RE_NU, 1), (_RE_UN, 2)):
        m = rx.search(text)
        if m:
            unit = m.group(2 if num_idx == 1 else 1)
            try:
                qty = parse_number(m.group(num_idx))
            except ValueError:
                continue
            return qty, _norm_unit(unit), text[:m.start()] + " " + text[m.end():]
    return None, None, text


def _clean_name(text: str) -> str:
    text = re.sub(r"\s+", " ", text)
    return re.sub(r"^[\s:;,.\-–—]+|[\s:;,.\-–—]+$", "", text)


def parse_composizione(text: Any) -> list[dict]:
    """Scompone una composizione in componenti {sostanza, quantita, unita, qb}."""
    if text is None:
        return []
    out: list[dict] = []
    for chunk in _RE_SPLIT.split(str(text)):
        chunk = chunk.strip()
        if not chunk:
            continue
        qb = False
        m = _RE_QB.search(chunk)
        if m:
            qb = True
            q_b, u_b, name = _extract_qty(chunk[:m.start()])
            q_a, u_a, rest = _extract_qty(chunk[m.end():])
            qty, unit = (q_a, u_a) if q_a is not None else (q_b, u_b)
            if not _clean_name(name):
                name = rest
        else:
            qty, unit, name = _extract_qty(chunk)
        name = _clean_name(name)
        if not name:
            if out and out[-1]["quantita"] is None and qty is not None:
                out[-1]["quantita"], out[-1]["unita"] = qty, unit
            continue
        out.append({"sostanza": name, "quantita": qty, "unita": unit, "qb": qb})
    return out


# --------------------------------------------------------------------------
# Normalizzazione righe
# --------------------------------------------------------------------------

_DATE_FIELDS = {"data", "scadenza", "scadenza_lotto"}
_NUM_FIELDS = {"quantita", "prezzo", "prezzo_grammo", "densita", "capienza",
               "quantita_base", "onorario_base", "quantita_incremento", "incremento",
               "recipiente", "validita_giorni"}


def normalize(rows: list[dict], mapping: dict[str, str | None], kind: str) -> dict:
    """Applica la mappatura e normalizza i valori.

    Restituisce {"rows": [...], "errors": [...], "skipped": int}.
    """
    _check_kind(kind)
    fields = [f for f, _ in TARGET_FIELDS[kind]]
    out_rows: list[dict] = []
    errors: list[dict] = []
    skipped = 0

    def err(n: int, field: str, msg: str) -> None:
        errors.append({"row": n, "field": field, "message": msg})

    for n, raw in enumerate(rows, start=1):
        row: dict[str, Any] = {}
        for f in fields:
            h = mapping.get(f)
            row[f] = raw.get(h) if h else None
        missing = [f for f in REQUIRED[kind] if _text(row[f]) is None]
        if missing:
            skipped += 1
            for f in missing:
                err(n, f, "Campo obbligatorio mancante: riga saltata.")
            continue
        for f in fields:
            v = row[f]
            try:
                if f in _DATE_FIELDS:
                    row[f] = parse_date(v)
                elif f in _NUM_FIELDS:
                    row[f] = parse_number(v)
                elif f == "tipo":
                    row[f] = _parse_tipo(v)
                elif f == "pericolosa":
                    row[f] = _parse_bool(v)
                elif f == "numero":
                    row[f] = _int_or_text(v)
                elif f == "anno":
                    row[f] = _parse_anno(v)
                else:
                    row[f] = _text(v)
            except ValueError as exc:
                err(n, f, str(exc).capitalize())
                row[f] = None
        if kind == "preparazioni":
            if row["anno"] is None and row["data"]:
                row["anno"] = int(row["data"][:4])
            row["componenti"] = parse_composizione(row["composizione"])
        out_rows.append(row)
    return {"rows": out_rows, "errors": errors, "skipped": skipped}


def _parse_anno(value: Any) -> int | None:
    n = parse_number(value)
    if n is None:
        return None
    y = int(n)
    if y < 100:
        y += 2000 if y <= 69 else 1900
    if not 1900 <= y <= 2100:
        raise ValueError(f"anno non valido: {value!r}")
    return y


def dedupe_key(row: dict, kind: str) -> str:
    """Chiave di deduplicazione per una riga normalizzata.

    Preparazioni: anno+numero se presenti, altrimenti data+nome+paziente.
    Sostanze: CAS (o nome normalizzato) piu' lotto.
    """
    _check_kind(kind)
    if kind == "preparazioni":
        if row.get("anno") and row.get("numero") not in (None, ""):
            return f"prep|{row['anno']}|{_key(row['numero'])}"
        return "prep|{}|{}|{}".format(
            row.get("data") or "", _key(row.get("nome")), _key(row.get("paziente")))
    if kind == "onorari":
        base = _key(row.get("codice")) or _key(row.get("nome"))
        return f"onor|{base}"
    if kind == "contenitori":
        return "cont|{}|{}".format(_key(row.get("nome")), _key(row.get("capienza")))
    if kind == "pazienti":
        base = _key(row.get("codice_fiscale")) or _key(row.get("nome"))
        return f"paz|{base}"
    if kind == "medici":
        base = _key(row.get("albo")) or _key(row.get("nome"))
        return f"med|{base}"
    if kind == "lotti":
        base = _key(row.get("sostanza"))
        return f"lot|{base}|{_key(row.get('lotto'))}"
    base = _key(row.get("cas")) or _key(row.get("nome"))
    return f"sost|{base}|{_key(row.get('lotto'))}"


# --------------------------------------------------------------------------
# Riconoscimento del tipo di file e lettura pacchetto (zip)
# --------------------------------------------------------------------------

def detect_kind(headers: list[str]) -> str | None:
    """Indovina il tipo (`sostanze`, `onorari`, `pazienti`, ...) dalle intestazioni.

    Usa la mappatura proposta per ogni tipo: vince quello con piu' campi "firma"
    riconosciuti, purche' i campi obbligatori siano abbinabili. Restituisce None
    se nessun tipo e' plausibile (il file va saltato o indicato a mano).
    """
    hkeys = {_key(h) for h in headers if _key(h)}
    if not hkeys:
        return None
    best: tuple[int, int, str] | None = None
    for kind in TARGET_FIELDS:
        mapping = suggest_mapping(headers, kind)
        matched = {f for f, h in mapping.items() if h}
        if any(r not in matched for r in REQUIRED[kind]):
            continue
        sig = len(matched & _KIND_SIGNATURE.get(kind, set()))
        score = (sig, len(matched), kind)
        if best is None or score > best:
            best = score
    if best is None:
        return None
    # serve almeno un campo-firma oppure una corrispondenza non banale
    if best[0] == 0 and best[1] < 2:
        return None
    return best[2]


def _safe_members(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    out, totale = [], 0
    for info in zf.infolist():
        name = info.filename
        if info.is_dir() or name.startswith("__MACOSX/") or "/." in ("/" + name):
            continue
        base = name.rsplit("/", 1)[-1]
        if not base or base.startswith("."):
            continue
        totale += info.file_size
        if totale > MAX_BUNDLE_UNCOMPRESSED:
            raise ValueError("Pacchetto troppo grande una volta decompresso (oltre 200 MB).")
        out.append(info)
        if len(out) > MAX_BUNDLE_FILES:
            raise ValueError(f"Il pacchetto contiene troppi file (oltre {MAX_BUNDLE_FILES}).")
    return out


def _load_manifest(zf: zipfile.ZipFile) -> dict[str, str]:
    """Legge un eventuale manifest.json: {"files":[{"name":..,"kind":..}]} o {nome: kind}."""
    name = next((n for n in zf.namelist() if n.rsplit("/", 1)[-1].lower() == "manifest.json"), None)
    if not name:
        return {}
    try:
        data = json.loads(_decode(zf.read(name)))
    except (ValueError, OSError):
        return {}
    out: dict[str, str] = {}
    if isinstance(data, dict) and isinstance(data.get("files"), list):
        for item in data["files"]:
            if isinstance(item, dict) and item.get("name") and isinstance(item.get("kind"), str) and item["kind"] in TARGET_FIELDS:
                out[str(item["name"]).rsplit("/", 1)[-1].lower()] = item["kind"]
    elif isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, str) and v in TARGET_FIELDS:
                out[str(k).rsplit("/", 1)[-1].lower()] = v
    return out


def read_bundle(zip_bytes: bytes) -> list[dict]:
    """Apre un pacchetto .zip di CSV/XLSX e, per ogni file, propone tipo e mappatura.

    Ritorna una lista di dict {filename, kind, headers, rows, mapping, sorgente, errore}.
    Il tipo viene preso dal manifest.json (se presente) o rilevato dagli header.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        raise ValueError("Il file non e' un pacchetto .zip valido.") from exc
    out: list[dict] = []
    with zf:
        manifest = _load_manifest(zf)
        members = _safe_members(zf)
        tabellari = [m for m in members
                     if m.filename.lower().endswith((".csv", ".txt", ".xlsx", ".xlsm"))]
        if not tabellari:
            raise ValueError("Il pacchetto non contiene file CSV o Excel.")
        for info in tabellari:
            base = info.filename.rsplit("/", 1)[-1]
            entry: dict[str, Any] = {"filename": base, "kind": None, "headers": [], "rows": [],
                                     "mapping": {}, "sorgente": "generico", "errore": None}
            try:
                headers, rows = read_table(zf.read(info), base)
            except ValueError as exc:
                entry["errore"] = str(exc)
                out.append(entry)
                continue
            if not headers:
                entry["errore"] = "Nessuna intestazione di colonna."
                out.append(entry)
                continue
            kind = manifest.get(base.lower()) or detect_kind(headers)
            entry["headers"] = headers
            entry["rows"] = rows
            entry["sorgente"] = detect_source(headers)["source"]
            if kind is None:
                entry["errore"] = "Tipo di dati non riconosciuto: indicalo a mano."
            else:
                entry["kind"] = kind
                entry["mapping"] = suggest_mapping(headers, kind)
            out.append(entry)
    return out
