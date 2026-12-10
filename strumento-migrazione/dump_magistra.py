#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Strumento di migrazione Giulbe — estrattore per Magistra 3 (Galeno Sistemi).

COME FUNZIONA
-------------
Magistra 3 tiene i dati in un database Firebird 3 CIFRATO
(`...\\Magistra3\\data\\MAGISTRA.FDB`). La chiave di cifratura è sul PC e viene
fornita automaticamente dal motore Firebird di Magistra (plugin KeyHolder):
infatti Magistra apre il database senza chiedere nulla.

Questo strumento usa **lo stesso motore Firebird di Magistra** (la cartella
`...\\Magistra3\\bin\\firebird3`) per aprire il database in modalità *embedded*
(locale, senza server e senza password). Così ottiene i dati **già decifrati**,
li legge in sola lettura e li salva in `migrazione-giulbe.zip` (un CSV per
tabella + manifest.json), pronto per la sezione «Importa archivio» di Giulbe.

IMPORTANTE
----------
- Sola lettura: non modifica né cancella nulla.
- **Chiudi Magistra prima di avviarlo**: in modalità embedded il database dev'essere
  libero. Se Magistra è aperto, il file è occupato e la lettura non parte.
- Non aggira nessuna protezione: usa il motore e la chiave già presenti sul PC,
  come fa Magistra stesso.

USO
---
    migrazione-giulbe.exe                      # automatico
    migrazione-giulbe.exe --engine "C:\\...\\bin\\firebird3" --database "C:\\...\\MAGISTRA.FDB"
    migrazione-giulbe.exe --diagnostica        # prova solo la connessione

STATO: BETA.
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import glob
import json
import os
import sys
import zipfile

VERSIONE = "0.9.8-beta"
OUTPUT_ZIP = "migrazione-giulbe.zip"
# Cartella da cui è stato lanciato: lì scriviamo lo zip (prima di spostarci nel motore).
START_DIR = os.getcwd()

# Percorsi tipici dell'installazione Magistra 3 (Galeno Sistemi).
RADICI_GALENO = [
    r"C:\Galeno Sistemi\Magistra3",
    r"D:\Galeno Sistemi\Magistra3",
    r"C:\Program Files (x86)\Galeno Sistemi\Magistra3",
    r"C:\Program Files\Galeno Sistemi\Magistra3",
]

SALTA_PREFISSI = ("RDB$", "MON$", "SEC$")


def _log(m: str) -> None:
    print(m, flush=True)


def _trova_installazione(engine_arg, db_arg):
    """Ritorna (engine_dir, database_path) individuando l'installazione Magistra."""
    engine = engine_arg
    database = db_arg
    if not engine or not database:
        for radice in RADICI_GALENO:
            if os.path.isdir(radice):
                e = os.path.join(radice, "bin", "firebird3")
                d = os.path.join(radice, "data", "MAGISTRA.FDB")
                if os.path.exists(os.path.join(e, "fbclient.dll")) and os.path.exists(d):
                    engine = engine or e
                    database = database or d
                    break
    # Ricerca più ampia se non trovato nei percorsi tipici
    if not engine or not database:
        for base in (r"C:\\", r"D:\\"):
            if not os.path.isdir(base):
                continue
            for fb in glob.glob(os.path.join(base, "**", "firebird3", "fbclient.dll"), recursive=True):
                e = os.path.dirname(fb)
                root = os.path.dirname(os.path.dirname(e))  # ...\Magistra3
                d = os.path.join(root, "data", "MAGISTRA.FDB")
                if os.path.exists(d):
                    engine = engine or e
                    database = database or d
                    break
            if engine and database:
                break
    return engine, database


def _prepara_motore(engine_dir: str):
    """Fa in modo che fbclient carichi il motore, i plugin e la chiave di Magistra.

    La chiave è far trovare a fbclient.dll le sue DLL vicine (icu, libcrypto,
    msvcr, plugin keyholder/DbCrypt): per questo ci spostiamo DENTRO la cartella
    del motore (CWD) e la aggiungiamo alla ricerca DLL. Lo zip verrà comunque
    scritto in START_DIR.
    """
    os.environ["FIREBIRD"] = engine_dir
    try:
        os.add_dll_directory(engine_dir)  # Python 3.8+ Windows
    except Exception:
        pass
    os.environ["PATH"] = engine_dir + os.pathsep + os.environ.get("PATH", "")
    try:
        os.chdir(engine_dir)  # così le dipendenze di fbclient.dll si risolvono dalla CWD
    except Exception:
        pass


def _precarica_dipendenze(engine_dir: str):
    """Pre-carica le DLL del motore con ricerca 'alterata' così fbclient trova le sue
    dipendenze nella propria cartella (necessario su Python 3.8+ e in modalità frozen)."""
    import ctypes
    LOAD_WITH_ALTERED_SEARCH_PATH = 0x00000008
    deps = [
        "msvcr100.dll", "msvcp100.dll", "msvcr120.dll",
        "icudt52.dll", "icuuc52.dll", "icuin52.dll",
        "libcrypto-1_1.dll", "libssl-1_1.dll", "ib_util.dll",
    ]
    for d in deps:
        p = os.path.join(engine_dir, d)
        if os.path.exists(p):
            try:
                ctypes.WinDLL(p, winmode=LOAD_WITH_ALTERED_SEARCH_PATH)
            except Exception:
                pass
    fbclient = os.path.join(engine_dir, "fbclient.dll")
    try:
        ctypes.WinDLL(fbclient, winmode=LOAD_WITH_ALTERED_SEARCH_PATH)
    except Exception:
        pass


def _connetti(engine_dir: str, database: str):
    """Connessione embedded al database cifrato usando il motore di Magistra."""
    import fdb
    _precarica_dipendenze(engine_dir)
    fbclient = os.path.join(engine_dir, "fbclient.dll")
    # Carica ESATTAMENTE il client di Magistra (quello col plugin della chiave).
    fdb.load_api(fbclient)
    # host=None + database = connessione embedded (locale). In embedded SYSDBA è fidato.
    return fdb.connect(database=database, user="SYSDBA", password="masterkey",
                       charset="WIN1252")


def _tabelle(cur) -> list[str]:
    cur.execute(
        "SELECT TRIM(RDB$RELATION_NAME) FROM RDB$RELATIONS "
        "WHERE COALESCE(RDB$SYSTEM_FLAG,0)=0 AND RDB$VIEW_BLR IS NULL "
        "ORDER BY RDB$RELATION_NAME")
    out = []
    for (n,) in cur.fetchall():
        n = (n or "").strip()
        if n and not n.upper().startswith(SALTA_PREFISSI):
            out.append(n)
    return out


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray)):
        for enc in ("utf-8", "latin-1"):
            try:
                return v.decode(enc)
            except Exception:
                pass
        return f"[blob {len(v)} byte]"
    if isinstance(v, (_dt.datetime, _dt.date)):
        return v.isoformat()
    return v


def _q(nome: str) -> str:
    return '"' + nome.replace('"', '""') + '"'


def esporta(engine_dir, database, solo_diagnostica=False) -> int:
    _log(f"Motore Firebird: {engine_dir}")
    _log(f"Database:        {database}")
    _prepara_motore(engine_dir)
    try:
        con = _connetti(engine_dir, database)
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        _log("")
        _log("NON È STATO POSSIBILE APRIRE IL DATABASE.")
        _log(f"Dettaglio tecnico: {msg}")
        _log("")
        if "lock" in msg.lower() or "in use" in msg.lower() or "332" in msg or "shutdown" in msg.lower():
            _log("Sembra che il database sia OCCUPATO: CHIUDI MAGISTRA e riprova.")
        elif "crypt" in msg.lower() or "key" in msg.lower():
            _log("Il motore non ha trovato la chiave di cifratura. Scrivimi questo messaggio.")
        else:
            _log("Chiudi Magistra e riprova. Se persiste, mandami una foto di questa finestra.")
        return 3

    cur = con.cursor()
    try:
        tabelle = _tabelle(cur)
    except Exception as e:  # noqa: BLE001
        _log(f"Collegato, ma non riesco a leggere l'elenco tabelle: {e}")
        con.close()
        return 4

    _log(f"Database aperto e leggibile. Trovate {len(tabelle)} tabelle.")
    if solo_diagnostica:
        for t in tabelle[:60]:
            _log(f"  · {t}")
        con.close()
        _log("DIAGNOSTICA OK: la lettura funziona. Rilancia senza --diagnostica per esportare.")
        return 0

    manifest = {"strumento": "giulbe-migrazione", "versione": VERSIONE,
                "generato": _dt.datetime.now().isoformat(timespec="seconds"),
                "database": os.path.basename(database), "tabelle": []}
    zip_path = os.path.join(START_DIR, OUTPUT_ZIP)
    tmp = os.path.join(START_DIR, "giulbe_export_tmp")
    os.makedirs(tmp, exist_ok=True)
    totale = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for t in tabelle:
            try:
                cur.execute(f"SELECT * FROM {_q(t)}")
            except Exception as e:  # noqa: BLE001
                _log(f"  salto {t} ({e})")
                continue
            cols = [d[0] for d in cur.description]
            p = os.path.join(tmp, f"{t}.csv")
            n = 0
            with open(p, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f, delimiter=";")
                w.writerow(cols)
                while True:
                    rows = cur.fetchmany(1000)
                    if not rows:
                        break
                    for r in rows:
                        w.writerow([_cell(v) for v in r])
                        n += 1
            zf.write(p, arcname=f"tabelle/{t}.csv")
            manifest["tabelle"].append({"nome": t, "colonne": cols, "righe": n})
            totale += n
            _log(f"  {t}: {n} righe")
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    con.close()
    for t in tabelle:
        fp = os.path.join(tmp, f"{t}.csv")
        if os.path.exists(fp):
            os.remove(fp)
    try:
        os.rmdir(tmp)
    except OSError:
        pass
    _log("")
    _log(f"FATTO. {len(manifest['tabelle'])} tabelle, {totale} righe in tutto.")
    _log(f"File creato: {zip_path}")
    _log("Ora carica questo file nella sezione «Importa archivio» di Giulbe.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Estrattore dati Giulbe per Magistra 3")
    ap.add_argument("--engine", help="Cartella del motore Firebird di Magistra (bin\\firebird3)")
    ap.add_argument("--database", help="Percorso di MAGISTRA.FDB")
    ap.add_argument("--diagnostica", action="store_true")
    args = ap.parse_args(argv)

    _log(f"Strumento di migrazione Giulbe  v{VERSIONE}")
    _log("Sola lettura. CHIUDI MAGISTRA prima di continuare.")
    _log("")

    engine, database = _trova_installazione(args.engine, args.database)
    if not engine or not database:
        _log("Non ho trovato l'installazione di Magistra in automatico.")
        _log("Rilancia indicando le due cartelle, es.:")
        _log('  migrazione-giulbe.exe --engine "C:\\Galeno Sistemi\\Magistra3\\bin\\firebird3" '
             '--database "C:\\Galeno Sistemi\\Magistra3\\data\\MAGISTRA.FDB"')
        return 1

    try:
        return esporta(engine, database, args.diagnostica)
    except Exception as e:  # noqa: BLE001
        _log(f"Errore imprevisto: {e}")
        _log("Mandami una foto di questa finestra.")
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
