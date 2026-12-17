"""Test del modulo magazzino: lotti e stati, perdita %, contenitori, operazioni, anagrafiche, tracciabilità, ri-tariffa."""
import json
import os
import sys
from datetime import date, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import tariffa  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    return A.create_app({"DATABASE": str(tmp_path / "t.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})


def csrf(c):
    c.get("/accedi")
    with c.session_transaction() as s:
        return s["csrf"]


def registra(c, email):
    t = csrf(c)
    r = c.post("/registrati", data={"csrf": t, "farmacia": "Farmacia " + email, "nome": "Anna Test", "email": email,
                                    "password": "Password1234", "privacy": "1", "citta": "Roma"})
    assert r.status_code == 302
    c.get("/app")
    return c


@pytest.fixture()
def client(app):
    return registra(app.test_client(), "b@farmacia.it")


def H(c):
    with c.session_transaction() as s:
        return {"X-CSRF-Token": s["csrf"]}


def T(c):
    with c.session_transaction() as s:
        return s["csrf"]


def boot(c):
    return c.get("/api/bootstrap").get_json()


def mboot(c):
    return c.get("/api/magazzino/bootstrap").get_json()


def sid_of(c, nome):
    return next(s["id"] for s in boot(c)["sostanze"] if s["nome"] == nome)


def forma(b, nome):
    return next(f for f in b["forme"] if f["nome"].startswith(nome))


def motore_classico(app):
    """Fissa il motore tariffa su 'classico' (default prodotto = tn2017)."""
    with app.app_context():
        conn = A.db.get_db()
        for r in conn.execute("SELECT id FROM farmacie").fetchall():
            conn.execute("INSERT INTO parametri (farmacia_id, chiave, valore) VALUES (?,'motore_tariffa','classico') "
                         "ON CONFLICT(farmacia_id, chiave) DO UPDATE SET valore='classico'", (r["id"],))
        conn.commit()


def payload(c, **kw):
    b = boot(c)
    p = {"tipo": "magistrale", "nome": "Unguento salicilico 5%", "forma_id": forma(b, "Unguento")["id"], "quantita": "100", "unita": "g",
         "uso": "esterno", "componenti": [{"nome": "Acido salicilico", "quantita": "5", "unita": "g"},
                                          {"nome": "Vaselina bianca", "qb": True, "unita": "g"}],
         "paziente": "M. R.", "validita_giorni": 90}
    p.update(kw)
    return p


def db_rows(app, sql, args=()):
    import sqlite3
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def lotti_di(app, sid):
    return db_rows(app, "SELECT * FROM lotti WHERE sostanza_id=? ORDER BY id", (sid,))


def carica_scheda(c, sid, **kw):
    data = {"csrf": T(c), "scheda": "1", "lotto": "L-NEW", "quantita": "100", "data_arrivo": date.today().isoformat(),
            "scadenza": (date.today() + timedelta(days=30)).isoformat(), "prezzo_per": "20", "prezzo_per_qta": "100"}
    data.update(kw)
    return c.post(f"/app/sostanze/{sid}/lotti", data=data)


# ------------------------------------------------------------------ migrazione / seed

def test_seed_e_backfill(app, client):
    m = mboot(client)
    assert len(m["contenitori"]) >= 5 and len(m["operazioni"]) >= 8
    assert any("esempio" in p["nome"] for p in m["pazienti"])
    lotti = db_rows(app, "SELECT * FROM lotti")
    assert lotti and all(l["numero_interno"] and l["anno"] and l["stato"] == "A" and l["esito"] == "conforme" for l in lotti)
    nums = sorted(l["numero_interno"] for l in lotti if l["farmacia_id"] == lotti[0]["farmacia_id"])
    assert nums == list(range(1, len(nums) + 1))
    # backfill idempotente su un database "vecchio": lotto senza numero e senza esito
    import sqlite3
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.execute("UPDATE lotti SET numero_interno=NULL, esito=NULL WHERE id=(SELECT MIN(id) FROM lotti)")
    conn.execute("UPDATE lotti SET quantita_residua=0 WHERE id=(SELECT MAX(id) FROM lotti)")
    conn.commit()
    conn.close()
    A.create_app({"DATABASE": app.config["DATABASE"], "TMP_DIR": app.config["TMP_DIR"], "TESTING": True})
    A.create_app({"DATABASE": app.config["DATABASE"], "TMP_DIR": app.config["TMP_DIR"], "TESTING": True})
    lotti2 = db_rows(app, "SELECT * FROM lotti ORDER BY id")
    assert lotti2[0]["numero_interno"] and lotti2[0]["esito"] == "conforme"
    assert lotti2[-1]["stato"] == "E"
    assert len({(l["farmacia_id"], l["anno"], l["numero_interno"]) for l in lotti2}) == len(lotti2)
    assert db_rows(app, "SELECT COUNT(*) n FROM contenitori")[0]["n"] == len(m["contenitori"])


# ------------------------------------------------------------------ lotti

def test_lotto_quarantena_non_scaricabile_poi_accettato(app, client):
    sid = sid_of(client, "Urea")  # nessun lotto demo
    r = carica_scheda(client, sid, lotto="UR-Q1")
    assert r.status_code == 302
    l = lotti_di(app, sid)[-1]
    assert l["stato"] == "Q" and l["esito"] is None and l["numero_interno"]
    assert abs(l["costo_unitario"] - 0.2) < 1e-9
    p = payload(client, componenti=[{"nome": "Urea", "quantita": "10", "unita": "g"}, {"nome": "Vaselina bianca", "qb": True, "unita": "g"}])
    res = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()
    assert any("Urea" in a for a in res["avvisi"])
    assert lotti_di(app, sid)[-1]["quantita_residua"] == 100
    # accettazione conforme
    r = client.post(f"/app/lotti/{l['id']}/accetta", data={"csrf": T(client), "esito": "conforme"})
    assert r.status_code == 302
    l2 = lotti_di(app, sid)[-1]
    assert l2["stato"] == "A" and l2["esito"] == "conforme" and l2["operatore_accettazione"]
    res = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()
    assert not any("Urea" in a for a in res["avvisi"])
    l3 = lotti_di(app, sid)[-1]
    assert l3["quantita_residua"] == 90 and l3["primo_utilizzo"] == date.today().isoformat() and l3["ultimo_utilizzo"]


def test_non_conforme_bloccato_e_esaurito_automatico(app, client):
    sid = sid_of(client, "Urea")
    carica_scheda(client, sid, lotto="UR-NC", esito="non_conforme", controlli="Aspetto alterato")
    carica_scheda(client, sid, lotto="UR-OK", esito="conforme", quantita="5", prezzo_per="1", prezzo_per_qta="5")
    nc, ok = lotti_di(app, sid)
    assert nc["stato"] == "Q" and nc["esito"] == "non_conforme" and ok["stato"] == "A"
    p = payload(client, componenti=[{"nome": "Urea", "quantita": "5", "unita": "g"}, {"nome": "Vaselina bianca", "qb": True, "unita": "g"}])
    res = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()
    nc, ok = lotti_di(app, sid)
    assert nc["quantita_residua"] == 100 and ok["quantita_residua"] == 0 and ok["stato"] == "E"
    # annullamento: giacenza ripristinata e lotto di nuovo attivo
    client.post(f"/app/preparazioni/{res['id']}/stato", data={"csrf": T(client), "stato": "annullata", "motivo": "prova"})
    assert lotti_di(app, sid)[1]["stato"] == "A" and lotti_di(app, sid)[1]["quantita_residua"] == 5


def test_scaduto_automatico_e_non_scade(app, client):
    sid = sid_of(client, "Urea")
    carica_scheda(client, sid, lotto="UR-SC", esito="conforme", scadenza=(date.today() - timedelta(days=1)).isoformat())
    carica_scheda(client, sid, lotto="UR-NS", esito="conforme", scadenza="", non_scade="1")
    sc, ns = lotti_di(app, sid)
    assert sc["stato"] == "S" and ns["stato"] == "A" and ns["non_scade"] == 1
    p = payload(client, componenti=[{"nome": "Urea", "quantita": "3", "unita": "g"}, {"nome": "Vaselina bianca", "qb": True, "unita": "g"}])
    client.post("/api/preparazioni", json=p, headers=H(client))
    sc, ns = lotti_di(app, sid)
    assert sc["quantita_residua"] == 100 and ns["quantita_residua"] == 97
    # la scheda completa richiede scadenza o «non soggetto a scadenza»
    carica_scheda(client, sid, lotto="UR-X", scadenza="")
    assert len(lotti_di(app, sid)) == 2


def test_scheda_lotto_modifica_e_lista_filtri(app, client):
    sid = sid_of(client, "Urea")
    carica_scheda(client, sid, lotto="UR-M", fornitore="FARMALABOR Srl", quantita="1000", prezzo_per="15,69", prezzo_per_qta="1000")
    l = lotti_di(app, sid)[-1]
    r = client.get(f"/app/lotti/{l['id']}")
    assert r.status_code == 200 and b'value="1000"' in r.data  # niente separatore delle migliaia nei campi
    data = {"csrf": T(client), "lotto": "UR-M", "quantita": "1000", "quantita_residua": "1000", "prezzo_per": "15,69",
            "prezzo_per_qta": "1000", "scadenza": "2030-01-01", "esito": "conforme", "controlli": "Aspetto", "posizione": "A2",
            "data_arrivo": l["data_arrivo"], "fornitore": "FARMALABOR Srl"}
    client.post(f"/app/lotti/{l['id']}", data=data)
    l2 = lotti_di(app, sid)[-1]
    assert l2["stato"] == "A" and l2["quantita_iniziale"] == 1000 and l2["posizione"] == "A2" and abs(l2["costo_unitario"] - 0.01569) < 1e-9
    assert b"UR-M" in client.get("/app/lotti?fornitore=FARMALABOR").data
    assert b"UR-M" not in client.get("/app/lotti?stato=Q").data
    assert b"UR-M" in client.get(f"/app/lotti?anno_da={l2['anno']}&num_da={l2['numero_interno']}").data
    csv = client.get("/app/lotti.csv?sostanza=Urea").data.decode("utf-8-sig")
    assert "UR-M" in csv and "Conforme" in csv


def test_collaboratore_non_accetta(app, client):
    t = T(client)
    client.post("/app/operatori", data={"csrf": t, "nome": "Carlo Coll", "email": "coll@f.it", "password": "Password1234",
                                        "ruolo": "collaboratore"})
    import sqlite3
    from werkzeug.security import generate_password_hash
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.execute("UPDATE utenti SET password_hash=? WHERE email='coll@f.it'", (generate_password_hash("Password1234"),))
    conn.commit()
    conn.close()
    c2 = app.test_client()
    t2 = csrf(c2)
    c2.post("/accedi", data={"csrf": t2, "email": "coll@f.it", "password": "Password1234"})
    sid = sid_of(c2, "Urea")
    carica_scheda(c2, sid, lotto="UR-C", esito="conforme")
    assert lotti_di(app, sid)[-1]["stato"] == "Q"
    lid = lotti_di(app, sid)[-1]["id"]
    c2.post(f"/app/lotti/{lid}/accetta", data={"csrf": T(c2), "esito": "conforme"})
    assert lotti_di(app, sid)[-1]["stato"] == "Q"


# ------------------------------------------------------------------ prezzo: perdita, contenitori, operazioni

def test_perdita_su_costo_e_scarico(app, client):
    sid = sid_of(client, "Acido salicilico")
    base = client.post("/api/prezzo", json=payload(client), headers=H(client)).get_json()
    p = payload(client)
    p["componenti"][0]["perdita"] = "10"
    con = client.post("/api/prezzo", json=p, headers=H(client)).get_json()
    c0 = next(x for x in con["componenti"] if x["nome"] == "Acido salicilico")
    assert c0["quantita_pesata"] == 5.5 and abs(c0["costo"] - 5.5 * 0.09) < 1e-6
    assert con["materie"] > base["materie"]
    prima = sum(l["quantita_residua"] for l in lotti_di(app, sid))
    res = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()
    assert abs(prima - sum(l["quantita_residua"] for l in lotti_di(app, sid)) - 5.5) < 1e-9
    comp = db_rows(app, "SELECT * FROM componenti WHERE preparazione_id=? ORDER BY ordine", (res["id"],))
    assert comp[0]["perdita"] == 10 and comp[0]["quantita_pesata"] == 5.5 and comp[0]["quantita"] == 5


def test_tariffa_retrocompatibile():
    s = {1: {"id": 1, "nome": "X", "prezzo_grammo": 1.0, "unita": "g"}, "x": {"id": 1, "nome": "X", "prezzo_grammo": 1.0, "unita": "g"}}
    forma = {"nome": "Crema", "unita": "g", "quantita_base": 100, "onorario_base": 9, "quantita_incremento": 50, "incremento": 1.5, "recipiente": 1.1}
    par = {"iva": "10", "iva_inclusa": "1", "motore_tariffa": "classico"}
    r0 = tariffa.calcola({"quantita": 100, "unita": "g"}, [{"nome": "X", "quantita": 2, "unita": "g"}], s, forma, [], par)
    assert r0.recipiente == 1.1 and r0.operazioni == 0 and r0.totale == round(2 + 9 + 1.1, 2)
    r1 = tariffa.calcola({"quantita": 100, "unita": "g", "n_confezioni": 3}, [{"nome": "X", "quantita": 2, "unita": "g", "perdita": 50}],
                         s, forma, [], par, contenitori=None, operazioni=[{"nome": "Sterilizzazione", "onorario": 3}])
    # Multi-confezione (modello "per confezione × N"): con 3 confezioni tutto si moltiplica ×3.
    assert r1.recipiente == 3.3 and r1.materie == 9.0 and r1.operazioni == 9 and r1.totale == round(9 + 27 + 9 + 3.3, 2)
    r2 = tariffa.calcola({"quantita": 100, "unita": "g"}, [{"nome": "X", "quantita": 2, "unita": "g"}], s, forma, [], par,
                         contenitori=[{"nome": "Vasetto", "prezzo": 0.65, "quantita": 2}])
    assert r2.recipiente == 1.3 and any(x.tipo == "recipiente" and "Vasetto" in x.voce + x.dettaglio for x in r2.righe)


def test_contenitori_nel_prezzo_e_scarico(app, client):
    motore_classico(app)
    m = mboot(client)
    vas = next(c for c in m["contenitori"] if c["codice"] == "VAS50")
    op = next(o for o in m["operazioni"] if o["onorario"] > 0)
    p = payload(client, contenitori=[{"contenitore_id": vas["id"], "quantita": 2}], operazioni=[op["id"]], n_confezioni=2)
    pr = client.post("/api/prezzo", json=p, headers=H(client)).get_json()
    # modello "per confezione × N": 2 contenitori per confezione × 2 confezioni = 4 × prezzo; operazioni ×2
    assert abs(pr["recipiente"] - 4 * vas["prezzo"]) < 1e-9 and pr["operazioni"] == 2 * op["onorario"]
    res = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()
    giac = next(c for c in mboot(client)["contenitori"] if c["id"] == vas["id"])["giacenza"]
    assert giac == vas["giacenza"] - 4
    prep = db_rows(app, "SELECT * FROM preparazioni WHERE id=?", (res["id"],))[0]
    assert json.loads(prep["operazioni_json"]) == [op["id"]] and prep["n_confezioni"] == 2
    # correzione: lo scarico contenitori si ripristina e si rifà (1 per confezione × 2 confezioni = 2)
    p2 = dict(p, contenitori=[{"contenitore_id": vas["id"], "quantita": 1}], motivo="Quantità errata")
    client.put(f"/api/preparazioni/{res['id']}", json=p2, headers=H(client))
    assert next(c for c in mboot(client)["contenitori"] if c["id"] == vas["id"])["giacenza"] == vas["giacenza"] - 2
    client.post(f"/app/preparazioni/{res['id']}/stato", data={"csrf": T(client), "stato": "annullata", "motivo": "x"})
    assert next(c for c in mboot(client)["contenitori"] if c["id"] == vas["id"])["giacenza"] == vas["giacenza"]


def test_lotti_contenitori_e_pagine(app, client):
    m = mboot(client)
    cid = m["contenitori"][0]["id"]
    client.post(f"/app/contenitori/{cid}/lotti", data={"csrf": T(client), "lotto": "VC-1", "quantita": "10", "prezzo_unitario": "0,5"})
    assert next(c for c in mboot(client)["contenitori"] if c["id"] == cid)["giacenza"] == m["contenitori"][0]["giacenza"] + 10
    client.post("/api/preparazioni", json=payload(client, contenitori=[{"contenitore_id": cid, "quantita": 1}]), headers=H(client))
    assert db_rows(app, "SELECT quantita_residua FROM lotti_contenitori WHERE lotto='VC-1'")[0]["quantita_residua"] == 9
    r = client.get("/app/tracciabilita?lotto=VC-1")
    assert r.status_code == 200 and b"Unguento salicilico 5%" in r.data
    for u in ("/app/contenitori", "/app/contenitori?tab=operazioni", "/app/contenitori?tab=materiali", f"/app/contenitori/{cid}"):
        assert client.get(u).status_code == 200
    client.post("/app/contenitori", data={"csrf": T(client), "nome": "Flacone test 30 ml", "tipo": "flacone", "prezzo": "0,7", "giacenza": "5"})
    assert any(c["nome"] == "Flacone test 30 ml" for c in mboot(client)["contenitori"])


def test_operazioni_solo_titolare_e_onorario(app, client):
    op = mboot(client)["operazioni"][0]
    client.post("/app/operazioni", data={"csrf": T(client), f"nome_{op['id']}": op["nome"], f"onorario_{op['id']}": "2,5",
                                         f"attiva_{op['id']}": "on", "nuova_nome": "Liofilizzazione", "nuova_onorario": "4"})
    ops = {o["nome"]: o for o in mboot(client)["operazioni"]}
    assert ops[op["nome"]]["onorario"] == 2.5 and ops["Liofilizzazione"]["onorario"] == 4


# ------------------------------------------------------------------ anagrafiche

def test_anagrafiche_e_paziente_al_volo(app, client):
    r = client.post("/app/anagrafiche", data={"csrf": T(client), "tipo": "pazienti", "nome": "G. B.", "allergie": "lanolina"})
    assert r.status_code == 302
    paz = next(p for p in mboot(client)["pazienti"] if p["nome"] == "G. B.")
    assert paz["allergie"] == "lanolina"
    client.post("/app/anagrafiche", data={"csrf": T(client), "tipo": "medici", "nome": "Dott. Rossi", "specializzazione": "Dermatologia"})
    res = client.post("/api/preparazioni", json=payload(client, paziente="G. B.", paziente_id=paz["id"], medico="Dott. Rossi",
                                                         data_ricetta="2026-11-30", data_consegna="2026-12-04"), headers=H(client)).get_json()
    prep = db_rows(app, "SELECT * FROM preparazioni WHERE id=?", (res["id"],))[0]
    assert prep["paziente_id"] == paz["id"] and prep["medico_id"] and prep["data_consegna"] == "2026-12-04"
    # nome nuovo scritto al volo: aggiunto all'anagrafica
    client.post("/api/preparazioni", json=payload(client, paziente="Z. Q.", medico="Dott.ssa Nuova"), headers=H(client))
    m = mboot(client)
    assert any(p["nome"] == "Z. Q." for p in m["pazienti"]) and any(x["nome"] == "Dott.ssa Nuova" for x in m["medici"])
    det = client.get(f"/app/anagrafiche/pazienti/{paz['id']}")
    assert det.status_code == 200 and b"Unguento salicilico 5%" in det.data
    assert b"G. B." in client.get("/app/anagrafiche?q=G.").data
    # un id di un altro paziente con nome diverso non viene usato
    altro = next(p for p in m["pazienti"] if p["nome"] == "Z. Q.")
    r2 = client.post("/api/preparazioni", json=payload(client, paziente="G. B.", paziente_id=altro["id"]), headers=H(client)).get_json()
    assert db_rows(app, "SELECT paziente_id FROM preparazioni WHERE id=?", (r2["id"],))[0]["paziente_id"] == paz["id"]
    client.post(f"/app/anagrafiche/pazienti/{altro['id']}", data={"csrf": T(client), "azione": "elimina"})
    assert not any(p["nome"] == "Z. Q." for p in mboot(client)["pazienti"])


# ------------------------------------------------------------------ tracciabilità, registro, resoconto

def test_tracciabilita_per_lotto(app, client):
    client.post("/api/preparazioni", json=payload(client, paziente="T. R.", medico="Dott. Trac"), headers=H(client))
    l = db_rows(app, "SELECT * FROM lotti WHERE lotto='AS2611'")[0]
    r = client.get(f"/app/tracciabilita?anno={l['anno']}&numero={l['numero_interno']}")
    assert r.status_code == 200 and b"T. R." in r.data and b"Dott. Trac" in r.data
    r = client.get("/app/tracciabilita?lotto=AS2611&formato=csv")
    txt = r.data.decode("utf-8-sig")
    assert r.mimetype == "text/csv" and "T. R." in txt and "Unguento salicilico 5%" in txt
    assert b"Nessuna preparazione" in client.get("/app/tracciabilita?lotto=NON-ESISTE").data


def test_registro_filtri_avanzati(app, client):
    b = boot(client)
    client.post("/api/preparazioni", json=payload(client, medico="Dott. Alfa", paziente="A. A."), headers=H(client))
    client.post("/api/preparazioni", json=payload(client, nome="Crema idrocortisone", medico="Dott. Beta", paziente="B. B.",
                                                  forma_id=forma(b, "Crema")["id"],
                                                  componenti=[{"nome": "Idrocortisone acetato", "quantita": "1", "unita": "g"},
                                                              {"nome": "Crema base idrofila", "qb": True, "unita": "g"}]), headers=H(client))
    r = client.get("/app/preparazioni?medico=Alfa").data
    assert b"A. A." in r and b"B. B." not in r
    r = client.get("/app/preparazioni?sostanza=idrocortisone").data
    assert b"B. B." in r and b"A. A." not in r
    r = client.get(f"/app/preparazioni?forma_id={forma(b, 'Crema')['id']}").data
    assert b"B. B." in r and b"A. A." not in r
    oggi = date.today().isoformat()
    assert b"A. A." in client.get(f"/app/preparazioni?ins_da={oggi}&ins_a={oggi}").data
    assert b"A. A." not in client.get("/app/preparazioni?entro_a=2000-01-01").data


def test_resoconto(app, client):
    client.post("/api/preparazioni", json=payload(client), headers=H(client))
    r = client.get("/app/resoconto")
    assert r.status_code == 200 and b"Unguento" in r.data and b"Acido salicilico" in r.data
    assert client.get(f"/app/resoconto?periodo=anno&anno={date.today().year}").status_code == 200
    assert client.get("/app/resoconto?periodo=intervallo&da=2026-01-01&al=2026-12-31").status_code == 200
    csv = client.get("/app/resoconto?formato=csv").data.decode("utf-8-sig")
    assert "Per forma farmaceutica" in csv and "Consumi per sostanza" in csv


# ------------------------------------------------------------------ ri-tariffa

def test_ritariffa(app, client):
    motore_classico(app)
    res = client.post("/api/preparazioni", json=payload(client), headers=H(client)).get_json()
    pid = res["id"]
    prima = db_rows(app, "SELECT prezzo_totale FROM preparazioni WHERE id=?", (pid,))[0]["prezzo_totale"]
    sid = sid_of(client, "Acido salicilico")
    import sqlite3
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.execute("UPDATE sostanze SET prezzo_grammo=1.09 WHERE id=?", (sid,))
    conn.commit()
    conn.close()
    r = client.post(f"/app/preparazioni/{pid}/ritariffa", json={}, headers={**H(client), "Accept": "application/json"})
    d = r.get_json()
    assert r.status_code == 200 and abs(d["dopo"] - d["prima"] - 5.0) < 0.011 and d["prima"] == prima
    et = db_rows(app, "SELECT * FROM etichette WHERE preparazione_id=? ORDER BY revisione DESC", (pid,))
    assert et[0]["revisione"] == 2 and et[0]["motivo"].startswith("Ri-tariffazione")
    assert db_rows(app, "SELECT COUNT(*) n FROM ritariffazioni WHERE preparazione_id=?", (pid,))[0]["n"] == 1
    assert db_rows(app, "SELECT COUNT(*) n FROM audit WHERE azione='ri-tariffazione' AND entita_id=?", (pid,))[0]["n"] == 1
    # form dal registro: redirect + flash; giacenze invariate
    giac = sum(l["quantita_residua"] for l in lotti_di(app, sid))
    r = client.post(f"/app/preparazioni/{pid}/ritariffa", data={"csrf": T(client), "next": "registro"})
    assert r.status_code == 302 and sum(l["quantita_residua"] for l in lotti_di(app, sid)) == giac
    assert len(client.get(f"/api/preparazioni/{pid}/ritariffazioni").get_json()) == 2


# ------------------------------------------------------------------ sicurezza

def test_csrf_obbligatorio(app, client):
    sid = sid_of(client, "Urea")
    assert client.post(f"/app/sostanze/{sid}/lotti", data={"lotto": "X", "quantita": "1"}).status_code == 400
    assert client.post("/app/anagrafiche", data={"tipo": "pazienti", "nome": "X"}).status_code == 400
    assert client.post("/app/preparazioni/1/ritariffa", data={}).status_code == 400
    assert client.post("/app/contenitori", data={"nome": "X", "prezzo": "1"}).status_code == 400
    assert not lotti_di(app, sid)


def test_isolamento_tra_farmacie(app, client):
    res = client.post("/api/preparazioni", json=payload(client, paziente="Segreto P."), headers=H(client)).get_json()
    m1 = mboot(client)
    lid = db_rows(app, "SELECT id FROM lotti LIMIT 1")[0]["id"]
    paz = next(p for p in m1["pazienti"] if p["nome"] == "Segreto P.")
    c2 = registra(app.test_client(), "altra@farmacia.it")
    m2 = mboot(c2)
    assert not any(p["nome"] == "Segreto P." for p in m2["pazienti"])
    assert {c["id"] for c in m1["contenitori"]}.isdisjoint({c["id"] for c in m2["contenitori"]})
    assert c2.get(f"/app/lotti/{lid}").status_code == 404
    assert c2.get(f"/app/anagrafiche/pazienti/{paz['id']}").status_code == 404
    assert c2.get(f"/app/contenitori/{m1['contenitori'][0]['id']}").status_code == 404
    assert c2.post(f"/app/preparazioni/{res['id']}/ritariffa", data={"csrf": T(c2)}).status_code == 404
    assert b"Segreto P." not in c2.get("/app/tracciabilita?lotto=AS2611").data
    # contenitori e operazioni di un'altra farmacia sono ignorati nel prezzo
    p = payload(c2, contenitori=[{"contenitore_id": m1["contenitori"][0]["id"], "quantita": 5}], operazioni=[m1["operazioni"][0]["id"]])
    pr = c2.post("/api/prezzo", json=p, headers=H(c2)).get_json()
    assert not pr["contenitori"] and pr["operazioni"] == 0
    assert c2.post(f"/app/lotti/{lid}/accetta", data={"csrf": T(c2)}).status_code == 404


def test_sostanza_campi_aggiuntivi_e_ghs(app, client):
    sid = sid_of(client, "Urea")
    data = {"csrf": T(client), "nome": "Urea", "prezzo_grammo": "0,03", "unita": "g", "densita": "1", "scorta_minima": "1000",
            "ruolo_tipico": "attivo", "codice_interno": "00074", "posizione": "B1", "taglio_1": "1000", "prezzo_taglio_1": "0,018",
            "taglio_2": "5000", "prezzo_taglio_2": "0,013", "prezzo_tn": "1,5", "ghs": ["GHS07", "GHS99"], "frasi_h": "H315",
            "frasi_p": "P280", "scheda_tecnica": "https://example.org/sds.pdf"}
    client.post(f"/app/sostanze/{sid}", data=data)
    s = db_rows(app, "SELECT * FROM sostanze WHERE id=?", (sid,))[0]
    assert s["codice_interno"] == "00074" and s["pittogrammi"] == "GHS07" and s["prezzo_tn"] == 1.5
    assert json.loads(s["listino_json"]) == [{"taglio": 1000, "prezzo": 0.018}, {"taglio": 5000, "prezzo": 0.013}]
    page = client.get(f"/app/sostanze/{sid}").data
    assert b"GHS07" in page and b'value="1000"' in page
    assert mboot(client)["pericolosita"][str(sid)]["pittogrammi"] == ["GHS07"]
    svg = client.get("/app/ghs/GHS07.svg")
    assert svg.status_code == 200 and svg.mimetype == "image/svg+xml"
    assert client.get("/app/ghs/XYZ.svg").status_code == 404
    # nuova sostanza con campi aggiuntivi
    r = client.post("/app/sostanze/nuova", data={"csrf": T(client), "nome": "Sostanza Nuova", "codice_interno": "N1", "frasi_h": ""})
    assert r.status_code == 302
    assert db_rows(app, "SELECT codice_interno FROM sostanze WHERE nome='Sostanza Nuova'")[0]["codice_interno"] == "N1"
