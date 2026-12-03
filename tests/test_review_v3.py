"""Revisione v3 (avvisi, stampa A4, magazzino): ogni test fallisce senza la relativa correzione."""
import json
import os
import sqlite3
import sys

import pytest
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import tariffa  # noqa: E402
from test_magazzino import H, T, boot, carica_scheda, csrf, db_rows, lotti_di, mboot, payload, registra, sid_of  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    # TESTING=False: un errore interno diventa un 500 come in produzione
    return A.create_app({"DATABASE": str(tmp_path / "t.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": False})


@pytest.fixture()
def client(app):
    return registra(app.test_client(), "rv3@farmacia.it")


def operatore(app, client, email, ruolo):
    client.post("/app/operatori", data={"csrf": T(client), "nome": "Op " + ruolo, "email": email, "ruolo": ruolo})
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.execute("UPDATE utenti SET password_hash=? WHERE email=?", (generate_password_hash("Password1234"), email))
    conn.commit()
    conn.close()
    c2 = app.test_client()
    t2 = csrf(c2)
    assert c2.post("/accedi", data={"csrf": t2, "email": email, "password": "Password1234"}).status_code == 302
    c2.get("/app")
    return c2


def giac(c, nome):
    return next(s for s in boot(c)["sostanze"] if s["nome"] == nome)["giacenza"]


# ------------------------------------------------------------------ NaN / inf / numeri enormi

def test_nan_non_passa_come_quantita_ne_come_perdita(client):
    prima = giac(client, "Acido salicilico")
    p = payload(client)
    p["componenti"][0]["quantita"] = "nan"
    r = client.post("/api/preparazioni", json=p, headers=H(client))
    assert r.status_code == 422 and giac(client, "Acido salicilico") == prima
    # NaN anche come letterale JSON (json.loads lo accetta)
    p = payload(client)
    p["componenti"][0]["perdita"] = "__NAN__"
    body = json.dumps(p).replace('"__NAN__"', "NaN")
    r = client.post("/api/preparazioni", data=body, headers={**H(client), "Content-Type": "application/json"})
    assert r.status_code == 200, r.data
    assert giac(client, "Acido salicilico") == pytest.approx(prima - 5)  # perdita non valida = 0, non «tutto il lotto»
    assert A.parse_float("inf") is None and A.parse_float("nan", 0) == 0
    assert tariffa._f("nan") == 0.0


@pytest.mark.parametrize("url", [
    "/api/fogli/99999999999999999999999/stato",
    "/app/lotti?anno_da=99999999999999999999999",
    "/app/tracciabilita?anno=2025&numero=1e300",
    "/app/resoconto?periodo=anno&anno=-1",
    "/app/preparazioni?doping=1&p=nan",
    "/app/preparazioni?forma_id=1e300",
    "/app/fogli/componi?ids=99999999999999999999999",
])
def test_parametri_url_sporchi_v3(client, url):
    assert client.get(url).status_code < 500


@pytest.mark.parametrize("url,body", [
    ("/api/avvisi/verifica", {"prep_id": "nan"}),
    ("/api/avvisi/verifica", {"forma_id": "inf", "componenti": [{"nome": "x"}]}),
    ("/api/avvisi/verifica", {"nome": 3, "paziente": 4, "avvertenze": 7, "componenti": [{"nome": 5, "quantita": 1}]}),
    ("/api/avvisi/conferma", {"prep_id": "1e300", "avvisi": [{"codice": "x"}]}),
    ("/api/fogli/1/casella", {"posizione": "nan", "azione": "occupa"}),
    ("/api/fogli/1/stampa", {"items": [{"preparazione_id": "inf", "posizioni": [1]}]}),
    ("/api/stampe", {"preparazione_id": 1, "revisione": "nan"}),
    ("/api/prezzo", {"componenti": [{"nome": "Acido salicilico", "quantita": 1, "perdita": "nan"}]}),
])
def test_json_sporchi_v3(client, url, body):
    assert client.post("/api/preparazioni", json=payload(client), headers=H(client)).get_json()["id"] == 1
    assert client.post(url, json=body, headers=H(client)).status_code < 500


def test_form_sporchi_v3(client):
    t = T(client)
    for data in ({"nome": "x", "righe": "nan", "colonne": "2"}, {"nome": "x", "righe": "2", "colonne": "2", "margine_sup": "nan"}):
        assert client.post("/app/fogli/nuovo", data={"csrf": t, **data}).status_code < 500
    assert client.post("/app/avvisi/dopanti", data={"csrf": t, "sostanza_id": "inf"}).status_code < 500


@pytest.mark.parametrize("campo,valore", [("nome", 3), ("avvertenze", ["x"]), ("medico", {"a": 1})])
def test_api_crea_campi_di_testo_non_stringa(client, campo, valore):
    p = payload(client)
    p[campo] = valore
    assert client.post("/api/preparazioni", json=p, headers=H(client)).status_code < 500
    p = payload(client)
    p["componenti"][0]["nome"] = 5
    assert client.post("/api/preparazioni", json=p, headers=H(client)).status_code < 500


# ------------------------------------------------------------------ lotti: blocco manuale

def test_lotto_bloccato_a_mano_non_si_sblocca_salvando_la_scheda(app, client):
    sid = sid_of(client, "Urea")
    carica_scheda(client, sid, lotto="UR-B", esito="conforme")
    l = lotti_di(app, sid)[-1]
    base = {"lotto": "UR-B", "quantita": "100", "quantita_residua": "100", "scadenza": l["scadenza"], "data_arrivo": l["data_arrivo"]}
    client.post(f"/app/lotti/{l['id']}", data={"csrf": T(client), **base, "esito": "conforme", "stato": "Q"})
    assert lotti_di(app, sid)[-1]["stato"] == "Q"
    # un salvataggio qualsiasi con stato «Automatico» non deve sbloccarlo
    client.post(f"/app/lotti/{l['id']}", data={"csrf": T(client), **base, "esito": "conforme", "stato": "", "note": "spostato"})
    assert lotti_di(app, sid)[-1]["stato"] == "Q"
    # un collaboratore non lo sblocca (né in automatico né chiedendo «Attivo»)
    c2 = operatore(app, client, "coll3@f.it", "collaboratore")
    c2.post(f"/app/lotti/{l['id']}", data={"csrf": T(c2), **base, "stato": "A"})
    assert lotti_di(app, sid)[-1]["stato"] == "Q"
    # il farmacista sì, esplicitamente
    client.post(f"/app/lotti/{l['id']}", data={"csrf": T(client), **base, "esito": "conforme", "stato": "A"})
    assert lotti_di(app, sid)[-1]["stato"] == "A"


# ------------------------------------------------------------------ avvisi: giacenza come lo scarico

def test_avviso_giacenza_non_conta_lotti_in_quarantena(app, client):
    t = T(client)
    client.post("/app/sostanze/nuova", data={"csrf": t, "nome": "Sostanza Q", "prezzo_grammo": "0,1", "unita": "g"})
    sid = sid_of(client, "Sostanza Q")
    c2 = operatore(app, client, "coll4@f.it", "collaboratore")
    carica_scheda(c2, sid, lotto="Q-1", quantita="500")  # da collaboratore: resta in quarantena
    assert lotti_di(app, sid)[-1]["stato"] == "Q"
    p = payload(client, componenti=[{"nome": "Sostanza Q", "sostanza_id": sid, "quantita": "10", "unita": "g"},
                                    {"nome": "Vaselina bianca", "qb": True, "unita": "g"}])
    res = client.post("/api/avvisi/verifica", json=p, headers=H(client)).get_json()
    assert any(a["codice"] == "giacenza_insufficiente" and a["dettaglio"] == "Sostanza Q" for a in res["avvisi"]), res


# ------------------------------------------------------------------ contenitori: correzione senza il campo

def test_correzione_senza_campo_contenitori_non_gonfia_la_giacenza(client):
    vas = next(c for c in mboot(client)["contenitori"] if c["codice"] == "VAS50")
    p = payload(client, contenitori=[{"contenitore_id": vas["id"], "quantita": 2}])
    pid = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()["id"]
    g1 = next(c for c in mboot(client)["contenitori"] if c["id"] == vas["id"])["giacenza"]
    assert g1 == vas["giacenza"] - 2
    p2 = {k: v for k, v in p.items() if k != "contenitori"}
    p2["motivo"] = "correzione posologia"
    assert client.put(f"/api/preparazioni/{pid}", json=p2, headers=H(client)).status_code == 200
    assert next(c for c in mboot(client)["contenitori"] if c["id"] == vas["id"])["giacenza"] == g1


# ------------------------------------------------------------------ dopanti: solo il titolare toglie il segno

def test_collaboratore_non_toglie_il_segno_dopante(app, client):
    sid = sid_of(client, "Furosemide") if any(s["nome"] == "Furosemide" for s in boot(client)["sostanze"]) else None
    if sid is None:
        client.post("/app/sostanze/nuova", data={"csrf": T(client), "nome": "Furosemide", "prezzo_grammo": "1", "unita": "g",
                                                 "dopante": "1"})
        sid = sid_of(client, "Furosemide")
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.execute("UPDATE sostanze SET dopante=1 WHERE id=?", (sid,))
    conn.commit()
    conn.close()
    c2 = operatore(app, client, "coll5@f.it", "collaboratore")
    c2.post(f"/app/sostanze/{sid}", data={"csrf": T(c2), "nome": "Furosemide", "prezzo_grammo": "1", "unita": "g"})
    assert db_rows(app, "SELECT dopante FROM sostanze WHERE id=?", (sid,))[0]["dopante"] == 1
    client.post(f"/app/sostanze/{sid}", data={"csrf": T(client), "nome": "Furosemide", "prezzo_grammo": "1", "unita": "g"})
    assert db_rows(app, "SELECT dopante FROM sostanze WHERE id=?", (sid,))[0]["dopante"] == 0


# ------------------------------------------------------------------ XSS: unità della sostanza

def test_unita_sostanza_solo_g_ml_ed_escapata_nell_editor(app, client):
    client.post("/app/sostanze/nuova", data={"csrf": T(client), "nome": "Sost XSS", "prezzo_grammo": "1",
                                             "unita": "<img src=x onerror=alert(1)>"})
    assert db_rows(app, "SELECT unita FROM sostanze WHERE nome='Sost XSS'")[0]["unita"] == "g"
    js = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "js", "editor.js")).read()
    assert "/${s.unita}" not in js and "${esc(s.unita)}" in js


# ------------------------------------------------------------------ import magazzino: accettazione dei lotti

def test_import_magazzino_da_collaboratore_lotti_in_quarantena(app, client):
    from test_app import FIX, _analizza
    c2 = operatore(app, client, "coll6@f.it", "collaboratore")
    a = _analizza(c2, os.path.join(FIX, "sostanze_listino.csv"), "sostanze")
    r = c2.post("/api/import/esegui", json={"token": a["token"], "kind": "sostanze", "mapping": a["mapping"], "modalita": "magazzino"},
                headers=H(c2)).get_json()
    assert r["importate"] > 0
    lotti = db_rows(app, "SELECT stato, esito FROM lotti WHERE lotto IN ('L2301','L2302')")
    assert lotti and all(l["stato"] == "Q" and l["esito"] is None for l in lotti)
    # un riavvio (init_db → backfill) non li accetta d'ufficio
    A.create_app({"DATABASE": app.config["DATABASE"], "TMP_DIR": app.config["TMP_DIR"], "TESTING": False})
    assert all(l["stato"] == "Q" and l["esito"] is None for l in db_rows(app, "SELECT stato, esito FROM lotti WHERE lotto IN ('L2301','L2302')"))


def test_import_magazzino_da_farmacista_lotti_accettati(app, client):
    from test_app import FIX, _analizza
    a = _analizza(client, os.path.join(FIX, "sostanze_listino.csv"), "sostanze")
    client.post("/api/import/esegui", json={"token": a["token"], "kind": "sostanze", "mapping": a["mapping"], "modalita": "magazzino"},
                headers=H(client))
    lotti = db_rows(app, "SELECT stato, esito, controlli FROM lotti WHERE lotto IN ('L2301','L2302')")
    assert lotti and all(l["stato"] == "A" and l["esito"] == "conforme" and "Importato" in l["controlli"] for l in lotti)
