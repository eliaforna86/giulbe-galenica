"""Test dell'importazione v5: nuovi tipi (onorari, contenitori, pazienti, medici, lotti + densità),
pacchetto zip multi-file, prezzi importati confermati, ruoli, CSRF, isolamento farmacia, idempotenza."""
import io
import json
import os
import sys
import zipfile

import pytest
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import importer as imp  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    return A.create_app({"DATABASE": str(tmp_path / "t.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})


def csrf(c):
    c.get("/accedi")
    with c.session_transaction() as s:
        return s["csrf"]


def registra(c, email="titolare@farmacia.it", farmacia="Farmacia Test"):
    t = csrf(c)
    r = c.post("/registrati", data={"csrf": t, "farmacia": farmacia, "nome": "Anna Test", "email": email,
                                    "password": "Password1234", "privacy": "1", "citta": "Roma"})
    assert r.status_code == 302
    c.get("/app")
    return c


@pytest.fixture()
def client(app):
    return registra(app.test_client())


def H(c):
    with c.session_transaction() as s:
        return {"X-CSRF-Token": s["csrf"]}


def rows(app, sql, args=()):
    with app.app_context():
        return [dict(r) for r in A.db.get_db().execute(sql, args).fetchall()]


def operatore(app, client, ruolo, email):
    client.post("/app/operatori", data={"csrf": H(client)["X-CSRF-Token"], "nome": "Op " + ruolo, "email": email, "ruolo": ruolo})
    import sqlite3
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.execute("UPDATE utenti SET password_hash=? WHERE email=?", (generate_password_hash("Password1234"), email))
    conn.commit()
    conn.close()
    c2 = app.test_client()
    assert c2.post("/accedi", data={"csrf": csrf(c2), "email": email, "password": "Password1234"}).status_code == 302
    c2.get("/app")  # rigenera il token csrf nella sessione dopo il login
    return c2


def analizza(c, data: bytes, kind, name="x.csv"):
    r = c.post("/api/import/analizza", data={"kind": kind, "file": (io.BytesIO(data), name)}, headers=H(c),
               content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def esegui(c, a, kind, **extra):
    body = {"token": a["token"], "kind": kind, "mapping": a["mapping"], "sorgente": "generico", **extra}
    return c.post("/api/import/esegui", json=body, headers=H(c))


def importa(c, data, kind, name="x.csv", **extra):
    a = analizza(c, data, kind, name)
    r = esegui(c, a, kind, **extra)
    assert r.status_code == 200, r.get_json()
    return r.get_json()


# dati di esempio
ONORARI = ("Codice;Forma;Unità;Q.tà base;Onorario base;Q.tà incremento;Incremento;Recipiente;Validità;Uso\n"
           "CRM;Crema;g;100;11,50;50;2,00;1,30;30;esterno\n"
           "SHM;Shampoo;ml;100;13,00;100;1,80;1,50;60;esterno\n").encode()
CONTENITORI = ("Nome;Tipo;Capienza;Unità;Prezzo;Fornitore\n"
               "Vasetto bianco 30 ml;vasetto;30;ml;0,70;Alfa\n"
               "Airless 50 ml;flacone;50;ml;1,90;Beta\n").encode()
PAZIENTI = ("Nome;Codice fiscale;Telefono;Email;Note\n"
            "Mario Rossi;RSSMRA80A01H501U;3331112222;mario@x.it;Allergico\n"
            "Lucia Bianchi;BNCLCU85B41F205K;3334445555;;\n").encode()
MEDICI = ("Nome;Specializzazione;N. iscrizione albo;Telefono;Email\n"
          "Dott. Verdi;Dermatologia;MI12345;028889999;verdi@x.it\n"
          "Dott.ssa Neri;Pediatria;RM54321;069990000;\n").encode()
SOSTANZE = ("Nome sostanza;CAS;Prezzo €/g;Unità;Densità;Fornitore\n"
            "Acido mandelico;611-71-2;0,45;g;1;Alfa\n"
            "Acido salicilico;69-72-7;0,12;g;1;Alfa\n").encode()
LOTTI = ("Sostanza;Lotto;Scadenza;Quantità;Fornitore\n"
         "Acido salicilico;LOT-AS-01;2027-05-01;250;Alfa\n"
         "Sostanza Inesistente;LOT-XX-99;2027-01-01;100;Beta\n").encode()


# ------------------------------------------------------------------ normalize + dedupe (puro importer)

def test_normalize_onorari():
    h, r = imp.read_table(ONORARI, "o.csv")
    n = imp.normalize(r, imp.suggest_mapping(h, "onorari"), "onorari")
    assert n["skipped"] == 0 and len(n["rows"]) == 2
    crm = n["rows"][0]
    assert crm["codice"] == "CRM" and crm["onorario_base"] == 11.5 and crm["quantita_base"] == 100
    assert imp.dedupe_key(crm, "onorari") == "onor|crm"


def test_normalize_contenitori_e_dedupe():
    h, r = imp.read_table(CONTENITORI, "c.csv")
    n = imp.normalize(r, imp.suggest_mapping(h, "contenitori"), "contenitori")
    assert len(n["rows"]) == 2 and n["rows"][0]["capienza"] == 30 and n["rows"][0]["prezzo"] == 0.70
    assert imp.dedupe_key(n["rows"][0], "contenitori") == "cont|vasettobianco30ml|300"


def test_normalize_pazienti_medici_dedupe():
    h, r = imp.read_table(PAZIENTI, "p.csv")
    n = imp.normalize(r, imp.suggest_mapping(h, "pazienti"), "pazienti")
    assert n["rows"][0]["codice_fiscale"] == "RSSMRA80A01H501U"
    assert imp.dedupe_key(n["rows"][0], "pazienti") == "paz|rssmra80a01h501u"
    assert imp.dedupe_key({"nome": "Solo Nome"}, "pazienti") == "paz|solonome"
    h, r = imp.read_table(MEDICI, "m.csv")
    n = imp.normalize(r, imp.suggest_mapping(h, "medici"), "medici")
    assert n["rows"][0]["albo"] == "MI12345"
    assert imp.dedupe_key(n["rows"][0], "medici") == "med|mi12345"


def test_normalize_lotti_e_densita_sostanze():
    h, r = imp.read_table(LOTTI, "l.csv")
    n = imp.normalize(r, imp.suggest_mapping(h, "lotti"), "lotti")
    assert len(n["rows"]) == 2 and n["rows"][0]["lotto"] == "LOT-AS-01"
    assert imp.dedupe_key(n["rows"][0], "lotti") == "lot|acidosalicilico|lotas01"
    h, r = imp.read_table(SOSTANZE, "s.csv")
    n = imp.normalize(r, imp.suggest_mapping(h, "sostanze"), "sostanze")
    assert n["rows"][0]["densita"] == 1


def test_detect_kind():
    assert imp.detect_kind(["Codice", "Forma", "Onorario base", "Recipiente"]) == "onorari"
    assert imp.detect_kind(["Nome", "Codice fiscale", "Telefono"]) == "pazienti"
    assert imp.detect_kind(["Nome", "Specializzazione", "N. iscrizione albo"]) == "medici"
    assert imp.detect_kind(["Sostanza", "Lotto", "Scadenza", "Quantità"]) == "lotti"
    assert imp.detect_kind(["Nome", "Tipo", "Capienza", "Prezzo"]) == "contenitori"
    assert imp.detect_kind(["colonna senza senso", "pippo"]) is None


# ------------------------------------------------------------------ executor via endpoint

def test_import_onorari_conferma_prezzi_e_toglie_demo(app, client):
    assert rows(app, "SELECT valore FROM parametri WHERE chiave='dati_demo'")[0]["valore"] == "1"
    r = importa(client, ONORARI, "onorari", "onorari.csv")
    assert r["aggiornate"] == 1 and r["nuove"] == 1  # CRM esiste (demo), SHM nuova
    stati = {x["nome"]: x["prezzo_stato"] for x in rows(app, "SELECT nome, prezzo_stato FROM forme WHERE farmacia_id=1")}
    assert stati["Crema"] == "confermato" and stati["Shampoo"] == "confermato"
    assert rows(app, "SELECT onorario_base FROM forme WHERE nome='Crema' AND farmacia_id=1")[0]["onorario_base"] == 11.5
    assert rows(app, "SELECT valore FROM parametri WHERE chiave='dati_demo'")[0]["valore"] == "0"


def test_import_contenitori_prezzi_confermati(app, client):
    r = importa(client, CONTENITORI, "contenitori", "cont.csv")
    assert r["nuove"] == 1 and r["aggiornate"] == 1  # Vasetto 30 ml esiste (demo), Airless nuovo
    air = rows(app, "SELECT prezzo, prezzo_stato FROM contenitori WHERE nome='Airless 50 ml' AND farmacia_id=1")[0]
    assert air["prezzo"] == 1.9 and air["prezzo_stato"] == "confermato"
    vas = rows(app, "SELECT prezzo, prezzo_stato FROM contenitori WHERE nome='Vasetto bianco 30 ml' AND farmacia_id=1")[0]
    assert vas["prezzo"] == 0.70 and vas["prezzo_stato"] == "confermato"


def test_import_sostanze_densita_e_prezzo_confermato(app, client):
    importa(client, SOSTANZE, "sostanze", "sost.csv")
    man = rows(app, "SELECT prezzo_grammo, densita, prezzo_stato, fonte FROM sostanze WHERE nome='Acido mandelico' AND farmacia_id=1")[0]
    assert man["prezzo_grammo"] == 0.45 and man["densita"] == 1 and man["prezzo_stato"] == "confermato"
    assert man["fonte"] == "listino:sost.csv"  # flusso a file singolo mantiene la fonte listino
    sal = rows(app, "SELECT prezzo_stato FROM sostanze WHERE nome='Acido salicilico' AND farmacia_id=1")[0]
    assert sal["prezzo_stato"] == "confermato"  # era 'esempio', prezzo importato lo conferma


def test_import_pazienti_medici(app, client):
    assert importa(client, PAZIENTI, "pazienti", "p.csv")["nuove"] == 2
    assert rows(app, "SELECT codice_fiscale FROM pazienti WHERE nome='Mario Rossi' AND farmacia_id=1")[0]["codice_fiscale"] == "RSSMRA80A01H501U"
    assert importa(client, MEDICI, "medici", "m.csv")["nuove"] == 2
    assert rows(app, "SELECT iscrizione FROM medici WHERE nome='Dott. Verdi' AND farmacia_id=1")[0]["iscrizione"] == "MI12345"


def test_import_lotti_salta_sostanza_assente(app, client):
    importa(client, SOSTANZE, "sostanze", "sost.csv")  # crea Acido salicilico/mandelico
    r = importa(client, LOTTI, "lotti", "lotti.csv")
    assert r["nuove"] == 1 and r["senza_sostanza"] == 1 and "Sostanza Inesistente" in r["mancanti"]
    lot = rows(app, "SELECT lotto, stato, esito FROM lotti WHERE lotto='LOT-AS-01'")
    assert lot and lot[0]["stato"] == "A" and lot[0]["esito"] == "conforme"


# ------------------------------------------------------------------ idempotenza

@pytest.mark.parametrize("data,kind,name", [
    (ONORARI, "onorari", "o.csv"), (CONTENITORI, "contenitori", "c.csv"),
    (PAZIENTI, "pazienti", "p.csv"), (MEDICI, "medici", "m.csv"), (SOSTANZE, "sostanze", "s.csv"),
])
def test_idempotenza_reimport_zero_nuovi(app, client, data, kind, name):
    importa(client, data, kind, name)
    r2 = importa(client, data, kind, name)
    assert r2["nuove"] == 0


def test_idempotenza_lotti(app, client):
    importa(client, SOSTANZE, "sostanze", "s.csv")
    importa(client, LOTTI, "lotti", "l.csv")
    r2 = importa(client, LOTTI, "lotti", "l.csv")
    assert r2["nuove"] == 0 and r2["duplicati"] == 1


# ------------------------------------------------------------------ ruoli

def test_onorari_contenitori_solo_titolare(app, client):
    for ruolo, email in (("farmacista", "f@f.it"), ("collaboratore", "c@f.it")):
        c2 = operatore(app, client, ruolo, email)
        for data, kind in ((ONORARI, "onorari"), (CONTENITORI, "contenitori")):
            a = analizza(c2, data, kind)
            assert esegui(c2, a, kind).status_code == 403


def test_farmacista_importa_anagrafiche_e_lotti(app, client):
    c2 = operatore(app, client, "farmacista", "f2@f.it")
    assert esegui(c2, analizza(c2, PAZIENTI, "pazienti"), "pazienti").status_code == 200
    assert esegui(c2, analizza(c2, MEDICI, "medici"), "medici").status_code == 200
    importa(client, SOSTANZE, "sostanze", "s.csv")
    assert esegui(c2, analizza(c2, LOTTI, "lotti"), "lotti").status_code == 200


# ------------------------------------------------------------------ CSRF

def test_csrf_obbligatorio(client):
    a = analizza(client, PAZIENTI, "pazienti")
    r = client.post("/api/import/esegui", json={"token": a["token"], "kind": "pazienti", "mapping": a["mapping"]})
    assert r.status_code == 400


# ------------------------------------------------------------------ isolamento farmacia

def test_isolamento_farmacia(app):
    ca = registra(app.test_client(), "a@f.it", "Farmacia A")
    cb = registra(app.test_client(), "b@f.it", "Farmacia B")
    importa(ca, PAZIENTI, "pazienti", "p.csv")
    fa = rows(app, "SELECT farmacia_id FROM utenti WHERE email='a@f.it'")[0]["farmacia_id"]
    fb = rows(app, "SELECT farmacia_id FROM utenti WHERE email='b@f.it'")[0]["farmacia_id"]
    assert rows(app, "SELECT COUNT(*) n FROM pazienti WHERE nome='Mario Rossi' AND farmacia_id=?", (fa,))[0]["n"] == 1
    assert rows(app, "SELECT COUNT(*) n FROM pazienti WHERE nome='Mario Rossi' AND farmacia_id=?", (fb,))[0]["n"] == 0


# ------------------------------------------------------------------ pacchetto (zip)

def make_bundle(manifest=True):
    buf = io.BytesIO()
    files = {"sostanze.csv": SOSTANZE, "lotti.csv": LOTTI, "onorari.csv": ONORARI,
             "contenitori.csv": CONTENITORI, "pazienti.csv": PAZIENTI, "medici.csv": MEDICI}
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
        if manifest:
            z.writestr("manifest.json", json.dumps({"files": [
                {"name": "sostanze.csv", "kind": "sostanze"}, {"name": "lotti.csv", "kind": "lotti"},
                {"name": "onorari.csv", "kind": "onorari"}, {"name": "contenitori.csv", "kind": "contenitori"},
                {"name": "pazienti.csv", "kind": "pazienti"}, {"name": "medici.csv", "kind": "medici"}]}))
    return buf.getvalue()


def test_read_bundle_rileva_tutti_i_tipi():
    entries = imp.read_bundle(make_bundle(manifest=False))
    kinds = {e["filename"]: e["kind"] for e in entries}
    assert kinds["sostanze.csv"] == "sostanze" and kinds["lotti.csv"] == "lotti"
    assert kinds["onorari.csv"] == "onorari" and kinds["pazienti.csv"] == "pazienti" and kinds["medici.csv"] == "medici"


def test_read_bundle_manifest_con_valore_lista_degrada_ad_autodetect():
    # manifest nel formato prodotto dallo strumento di migrazione reale: chiave con valore lista.
    # Non deve andare in errore: il tipo va rilevato dagli header (auto-detect).
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("sostanze.csv", SOSTANZE)
        z.writestr("pazienti.csv", PAZIENTI)
        z.writestr("manifest.json", json.dumps(
            {"strumento": "giulbe", "tabelle": [{"nome": "SOSTANZE"}, {"nome": "PAZIENTI"}]}))
    entries = imp.read_bundle(buf.getvalue())  # non deve sollevare TypeError
    kinds = {e["filename"]: e["kind"] for e in entries}
    assert kinds["sostanze.csv"] == "sostanze" and kinds["pazienti.csv"] == "pazienti"


def test_read_bundle_manifest_files_con_kind_lista():
    # anche nel formato "files" un "kind" non-stringa (lista) non deve rompere nulla
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("medici.csv", MEDICI)
        z.writestr("manifest.json", json.dumps({"files": [{"name": "medici.csv", "kind": ["medici"]}]}))
    entries = imp.read_bundle(buf.getvalue())
    assert {e["filename"]: e["kind"] for e in entries}["medici.csv"] == "medici"


def bundle_analizza(c, data):
    r = c.post("/api/import/bundle/analizza", data={"file": (io.BytesIO(data), "migrazione-giulbe.zip")},
               headers=H(c), content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_bundle_analizza_ed_esegui_con_undo(app, client):
    data = make_bundle()
    a = bundle_analizza(client, data)
    assert a["totali"]["pazienti"] == 2 and a["totali"]["sostanze"] == 1  # Acido salicilico esiste già (demo)
    r = client.post("/api/import/bundle/esegui", json={"token": a["token"]}, headers=H(client))
    assert r.status_code == 200, r.get_json()
    res = r.get_json()
    assert res["riepilogo"]["pazienti"]["nuove"] == 2
    assert res["riepilogo"]["lotti"]["nuove"] == 1  # sostanza assente saltata
    assert rows(app, "SELECT valore FROM parametri WHERE chiave='dati_demo'")[0]["valore"] == "0"
    assert rows(app, "SELECT COUNT(*) n FROM pazienti WHERE nome='Mario Rossi'")[0]["n"] == 1
    paz_prima = rows(app, "SELECT COUNT(*) n FROM pazienti")[0]["n"]
    # annulla il pacchetto
    vid = res["versione_id"]
    assert client.post(f"/app/versioni/{vid}/ripristina", headers=H(client), data={"csrf": H(client)["X-CSRF-Token"]}).status_code == 302
    assert rows(app, "SELECT COUNT(*) n FROM pazienti WHERE nome='Mario Rossi'")[0]["n"] == 0
    assert rows(app, "SELECT COUNT(*) n FROM pazienti")[0]["n"] < paz_prima


def test_bundle_idempotente(app, client):
    data = make_bundle()
    a = bundle_analizza(client, data)
    client.post("/api/import/bundle/esegui", json={"token": a["token"]}, headers=H(client))
    a2 = bundle_analizza(client, data)
    r2 = client.post("/api/import/bundle/esegui", json={"token": a2["token"]}, headers=H(client)).get_json()
    assert sum(k["nuove"] for k in r2["riepilogo"].values()) == 0


def test_pagina_import_tre_vie_e_strumento(app, client):
    html = client.get("/app/import").data.decode()
    assert all(x in html for x in ('id="via-file"', 'id="via-pacchetto"', 'id="via-richiedi"'))
    assert "data-beta" in html and "in validazione" in html
    assert 'value="onorari"' in html and 'value="pazienti"' in html and 'value="lotti"' in html
    assert "prezzi reali della" in html  # avviso prezzi importati
    z = client.get("/app/import/strumento-migrazione.zip")
    assert z.status_code == 200
    assert "attachment" in (z.headers.get("Content-Disposition") or "")
    if z.data[:2] == b"MZ":
        # l'eseguibile Windows compilato è presente: viene servito quello
        assert "migrazione-giulbe.exe" in (z.headers.get("Content-Disposition") or "")
    else:
        # fallback: pacchetto sorgente con lo script
        zf = zipfile.ZipFile(io.BytesIO(z.data))
        assert any("dump_magistra.py" in n for n in zf.namelist())


def test_bundle_solo_titolare(app, client):
    c2 = operatore(app, client, "farmacista", "fb@f.it")
    r = c2.post("/api/import/bundle/analizza", data={"file": (io.BytesIO(make_bundle()), "m.zip")},
                headers=H(c2), content_type="multipart/form-data")
    assert r.status_code == 403
