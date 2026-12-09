#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Strumento di migrazione Giulbe — estrattore generico per database Firebird.

A COSA SERVE
------------
Gira sul PC dove è installato il gestionale galenico (Magistra o altri che usano
Firebird). Su quel PC il database è leggibile in chiaro, perché la chiave di
cifratura e il plugin sono già presenti e caricati dal motore del gestionale.
Lo strumento si collega al database ATTIVO, legge tutte le tabelle dell'utente e
le salva in un unico archivio `migrazione-giulbe.zip` (un CSV per tabella + un
manifest.json). Quell'archivio si carica poi nella sezione «Importa archivio» di
Giulbe, che riconosce i dati (prezzi materie prime, onorari, contenitori,
pazienti, medici, lotti, preparazioni) e li importa.

PRINCIPI
--------
- Sola lettura. Non scrive e non modifica nulla nel gestionale.
- Schema-agnostico: non deve conoscere in anticipo i nomi delle tabelle; le
  scopre da RDB$RELATIONS e scarica tutte le tabelle utente.
- Nessun aggiramento della cifratura: usa il motore Firebird GIÀ presente sul PC,
  che decifra da sé. Se non riesce a leggere in chiaro, lo dice e si ferma.

STATO: BETA — da validare una volta su un gestionale reale prima della
distribuzione ai clienti (vedi README-cliente.txt).

USO
---
    python dump_magistra.py                 # modalità guidata (chiede ciò che serve)
    python dump_magistra.py --database "localhost:C:\\...\\MAGISTRA.FDB" \\
        --user SYSDBA --password masterkey  # modalità esplicita
    python dump_magistra.py --diagnostica   # solo diagnosi, non esporta

Richiede il pacchetto `firebird-driver` (incluso nella versione .exe distribuita).
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import json
import os
import sys
import zipfile

VERSIONE = "0.9.0-beta"
OUTPUT_ZIP = "migrazione-giulbe.zip"

# Tabelle di sistema / tecniche da NON esportare (oltre a tutte le RDB$/MON$).
SALTA_PREFISSI = ("RDB$", "MON$", "SEC$", "SQLSELECT")

# Credenziali di uso più comune nelle installazioni Firebird incorporate.
# Non è "indovinare una password altrui": sono i valori predefiniti pubblici del
# motore sul PC del cliente stesso, usati per leggere i dati della sua farmacia.
CREDENZIALI_DEFAULT = [
    ("SYSDBA", "masterkey"),
    ("SYSDBA", "masterke"),
]


def _log(msg: str) -> None:
    print(msg, flush=True)


def _import_driver():
    try:
        import firebird.driver as fb  # type: ignore
        return fb
    except Exception:
        _log("ERRORE: manca il componente 'firebird-driver'.")
        _log("Nella versione .exe distribuita ai clienti è già incluso.")
        _log("Per lanciarlo dai sorgenti:  pip install firebird-driver")
        sys.exit(2)


def _trova_database(esplicito: str | None) -> list[str]:
    """Elenco di percorsi/stringhe di connessione da provare."""
    if esplicito:
        return [esplicito]
    candidati: list[str] = []
    # 1) percorsi tipici di installazione dei gestionali galenici
    basi = [
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        r"C:\\",
        os.path.expanduser("~"),
    ]
    nomi = ("MAGISTRA.FDB", "MAGISTRA_2.FDB", "DATI.FDB", "DATABASE.FDB")
    for base in basi:
        if not base or not os.path.isdir(base):
            continue
        for radice, _dirs, files in os.walk(base):
            prof = radice[len(base):].count(os.sep)
            if prof > 4:
                _dirs[:] = []
                continue
            for f in files:
                if f.upper() in nomi or f.upper().endswith(".FDB"):
                    candidati.append(os.path.join(radice, f))
        if candidati:
            break
    # dedup mantenendo l'ordine
    visti: set[str] = set()
    out: list[str] = []
    for c in candidati:
        if c not in visti:
            visti.add(c)
            out.append(c)
    return out


def _tenta_connessione(fb, database: str, user: str | None, password: str | None):
    """Ritorna una connessione aperta o solleva l'ultima eccezione.

    Prova, nell'ordine: credenziali fornite → credenziali predefinite pubbliche
    sul server locale → connessione incorporata (senza server).
    """
    tentativi: list[tuple[str | None, str | None]] = []
    if user:
        tentativi.append((user, password))
    tentativi.extend(CREDENZIALI_DEFAULT)
    tentativi.append((None, None))  # embedded

    ultimo = None
    for u, p in tentativi:
        try:
            if u:
                return fb.connect(database=database, user=u, password=p, charset="WIN1252")
            return fb.connect(database=database, charset="WIN1252")
        except Exception as e:  # noqa: BLE001 — proviamo la strategia successiva
            ultimo = e
    raise ultimo if ultimo else RuntimeError("Connessione non riuscita")


def _tabelle_utente(cur) -> list[str]:
    cur.execute(
        "SELECT TRIM(RDB$RELATION_NAME) FROM RDB$RELATIONS "
        "WHERE COALESCE(RDB$SYSTEM_FLAG,0)=0 AND RDB$VIEW_BLR IS NULL "
        "ORDER BY RDB$RELATION_NAME"
    )
    nomi = []
    for (nome,) in cur.fetchall():
        n = (nome or "").strip()
        if n and not n.upper().startswith(SALTA_PREFISSI):
            nomi.append(n)
    return nomi


def _valore_cella(v):
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray)):
        # BLOB testuale → prova a decodificare; BLOB binario → segnaposto
        try:
            return v.decode("utf-8")
        except Exception:
            try:
                return v.decode("latin-1")
            except Exception:
                return f"[blob {len(v)} byte]"
    if isinstance(v, (_dt.datetime, _dt.date)):
        return v.isoformat()
    return v


def _quota(nome: str) -> str:
    return '"' + nome.replace('"', '""') + '"'


def esporta(database: str, user: str | None, password: str | None,
            solo_diagnostica: bool = False) -> int:
    fb = _import_driver()
    _log(f"Connessione a: {database}")
    try:
        con = _tenta_connessione(fb, database, user, password)
    except Exception as e:  # noqa: BLE001
        _log("")
        _log("NON È STATO POSSIBILE COLLEGARSI AL DATABASE.")
        _log(f"Dettaglio tecnico: {e}")
        _log("")
        _log("Cosa fare:")
        _log(" • assicurati che il gestionale (Magistra) sia APERTO sul PC;")
        _log(" • lancia lo strumento sullo STESSO PC dove è installato il gestionale;")
        _log(" • se conosci utente e password di Firebird, rilancia con")
        _log('   --user SYSDBA --password LA_TUA_PASSWORD')
        return 3

    cur = con.cursor()
    try:
        tabelle = _tabelle_utente(cur)
    except Exception as e:  # noqa: BLE001
        _log("Collegato, ma non riesco a leggere l'elenco delle tabelle.")
        _log(f"Dettaglio: {e}")
        _log("Spesso significa che il database è cifrato e questo motore non ha la")
        _log("chiave: deve essere il gestionale stesso, aperto, a fornirla.")
        con.close()
        return 4

    _log(f"Trovate {len(tabelle)} tabelle utente.")
    if solo_diagnostica:
        for t in tabelle:
            _log(f"  · {t}")
        con.close()
        return 0

    manifest = {
        "strumento": "giulbe-migrazione",
        "versione": VERSIONE,
        "generato": _dt.datetime.now().isoformat(timespec="seconds"),
        "database": os.path.basename(database.split(":")[-1]),
        "tabelle": [],
    }

    tmp_dir = "giulbe_export_tmp"
    os.makedirs(tmp_dir, exist_ok=True)
    totale_righe = 0
    with zipfile.ZipFile(OUTPUT_ZIP, "w", zipfile.ZIP_DEFLATED) as zf:
        for t in tabelle:
            try:
                cur.execute(f"SELECT * FROM {_quota(t)}")
            except Exception as e:  # noqa: BLE001 — tabella illeggibile, si prosegue
                _log(f"  salto {t} ({e})")
                continue
            colonne = [d[0] for d in cur.description]
            csv_path = os.path.join(tmp_dir, f"{t}.csv")
            n = 0
            with open(csv_path, "w", newline="", encoding="utf-8-sig") as fcsv:
                w = csv.writer(fcsv, delimiter=";")
                w.writerow(colonne)
                while True:
                    righe = cur.fetchmany(1000)
                    if not righe:
                        break
                    for r in righe:
                        w.writerow([_valore_cella(v) for v in r])
                        n += 1
            zf.write(csv_path, arcname=f"tabelle/{t}.csv")
            manifest["tabelle"].append({"nome": t, "colonne": colonne, "righe": n})
            totale_righe += n
            _log(f"  {t}: {n} righe")
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

    con.close()
    # pulizia file temporanei
    for t in tabelle:
        p = os.path.join(tmp_dir, f"{t}.csv")
        if os.path.exists(p):
            os.remove(p)
    try:
        os.rmdir(tmp_dir)
    except OSError:
        pass

    _log("")
    _log(f"FATTO. Esportate {len(manifest['tabelle'])} tabelle, {totale_righe} righe in tutto.")
    _log(f"File creato: {os.path.abspath(OUTPUT_ZIP)}")
    _log("Ora carica questo file nella sezione «Importa archivio» di Giulbe.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Estrattore dati Giulbe per Firebird")
    ap.add_argument("--database", help="Percorso o stringa di connessione al .fdb")
    ap.add_argument("--user", help="Utente Firebird (es. SYSDBA)")
    ap.add_argument("--password", help="Password Firebird")
    ap.add_argument("--diagnostica", action="store_true",
                    help="Mostra solo cosa troverebbe, senza esportare")
    args = ap.parse_args(argv)

    _log(f"Strumento di migrazione Giulbe  v{VERSIONE}")
    _log("Sola lettura — non modifica nulla nel tuo gestionale.")
    _log("")

    candidati = _trova_database(args.database)
    if not candidati:
        _log("Non ho trovato nessun file .fdb in automatico.")
        _log('Rilancia indicando il percorso, es.:')
        _log('  python dump_magistra.py --database "localhost:C:\\...\\MAGISTRA.FDB"')
        return 1

    if not args.database and len(candidati) > 1:
        _log("Ho trovato più database. Userò il primo; per sceglierne un altro usa --database.")
        for c in candidati[:8]:
            _log(f"  · {c}")

    database = args.database or candidati[0]
    # Preferisci la connessione tramite server locale (più compatibile con la
    # cifratura, perché usa il motore già in esecuzione del gestionale).
    if not args.database and not database.lower().startswith(("localhost:", "127.0.0.1:")):
        database = "localhost:" + database

    return esporta(database, args.user, args.password, args.diagnostica)


if __name__ == "__main__":
    raise SystemExit(main())
