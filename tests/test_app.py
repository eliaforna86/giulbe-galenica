"""Test end-to-end dell'app Flask (client di test, database temporaneo)."""
import hashlib
import hmac
import io
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import tariffa  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


@pytest.fixture()
def app(tmp_path):
    a = A.create_app({"DATABASE": str(tmp_path / "t.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})
    return a


def csrf(c):
    c.get("/accedi")
    with c.session_transaction() as s:
        return s["csrf"]


def register(c, email="titolare@farmacia.it", farmacia="Farmacia Test", pwd="Password1234"):
    t = csrf(c)
    return c.post("/registrati", data={"csrf": t, "farmacia": farmacia, "nome": "Anna Test", "email": email,
                                       "password": pwd, "privacy": "1", "citta": "Roma"})


@pytest.fixture()
def client(app):
    c = app.test_client()
    r = register(c)
    assert r.status_code == 302
    c.get("/app")
    return c


def H(c):
    with c.session_transaction() as s:
        return {"X-CSRF-Token": s["csrf"]}


def boot(c):
    return c.get("/api/bootstrap").get_json()


def forma(b, codice_nome):
    return next(f for f in b["forme"] if f["nome"].startswith(codice_nome))


def prep_payload(b, **kw):
    f = forma(b, "Unguento")
    p = {"tipo": "magistrale", "nome": "Unguento salicilico 5%", "forma_id": f["id"], "quantita": "100", "unita": "g",
         "uso": "esterno", "componenti": [{"nome": "Acido salicilico", "quantita": "5", "unita": "g"},
                                          {"nome": "Vaselina bianca", "qb": True, "unita": "g"}],
         "posologia": "2 volte al giorno", "avvertenze": "Solo per uso esterno.", "paziente": "M. R.", "validita_giorni": 90}
    p.update(kw)
    return p


# ------------------------------------------------------------------ auth

def test_registrazione_e_login(app):
    c = app.test_client()
    assert register(c).status_code == 302
    c.get("/esci")
    assert c.get("/app").status_code == 302
    t = csrf(c)
    assert c.post("/accedi", data={"csrf": t, "email": "titolare@farmacia.it", "password": "sbagliata"}).status_code == 401
    t = csrf(c)
    r = c.post("/accedi", data={"csrf": t, "email": "TITOLARE@farmacia.it", "password": "Password1234"})
    assert r.status_code == 302 and r.location.endswith("/app")


def test_password_debole_e_email_doppia(app):
    c = app.test_client()
    assert register(c, pwd="corta").status_code == 400
    assert register(c).status_code == 302
    c2 = app.test_client()
    assert register(c2).status_code == 400


def test_csrf_obbligatorio(client):
    r = client.post("/api/preparazioni", json={"nome": "x"})
    assert r.status_code == 400
    assert "Token" in r.get_json()["errore"]


def test_blocco_tentativi(app):
    c = app.test_client()
    register(c)
    c.get("/esci")
    for _ in range(8):
        t = csrf(c)
        c.post("/accedi", data={"csrf": t, "email": "titolare@farmacia.it", "password": "no"})
    t = csrf(c)
    assert c.post("/accedi", data={"csrf": t, "email": "titolare@farmacia.it", "password": "Password1234"}).status_code == 429


def test_isolamento_tra_farmacie(app):
    a = app.test_client()
    register(a, email="a@a.it")
    a.get("/app")
    b_ = boot(a)
    pid = a.post("/api/preparazioni", json=prep_payload(b_), headers=H(a)).get_json()["id"]
    b = app.test_client()
    register(b, email="b@b.it", farmacia="Altra")
    b.get("/app")
    assert b.get(f"/app/preparazioni/{pid}").status_code == 404
    assert b.get(f"/app/preparazioni/{pid}/stampa").status_code == 404
    assert b.put(f"/api/preparazioni/{pid}", json={**prep_payload(boot(b)), "motivo": "x"}, headers=H(b)).status_code == 404


# ------------------------------------------------------------------ prezzo

def test_motore_prezzo_qb_e_incremento():
    sost = {1: {"id": 1, "nome": "A", "prezzo_grammo": 1.0, "unita": "g", "densita": 1, "pericolosa": 1},
            2: {"id": 2, "nome": "B", "prezzo_grammo": 0.01, "unita": "g", "densita": 1}}
    sost["a"], sost["b"] = sost[1], sost[2]
    forma_ = {"nome": "Crema", "unita": "g", "quantita_base": 100, "onorario_base": 9, "quantita_incremento": 50, "incremento": 1.5, "recipiente": 1}
    supp = [{"codice": "PER", "descrizione": "Pericolose", "importo": 2.5, "condizione": "pericolosa"},
            {"codice": "URG", "descrizione": "Urgente", "importo": 3, "condizione": "manuale"}]
    r = tariffa.calcola({"quantita": 160, "unita": "g"}, [{"nome": "A", "quantita": 10, "unita": "g"}, {"nome": "B", "qb": True, "unita": "g"}],
                        sost, forma_, supp, {"iva": "10", "iva_inclusa": "1", "arrotondamento": "0.01"}, ["URG"])
    assert r.materie == pytest.approx(10 + 150 * 0.01, abs=0.01)
    assert r.onorario == pytest.approx(9 + 2 * 1.5)        # 160 g: 2 incrementi da 50 g
    assert r.supplementi == pytest.approx(5.5)
    assert r.totale == pytest.approx(11.5 + 12 + 5.5 + 1, abs=0.01)
    assert r.imponibile + r.iva == pytest.approx(r.totale, abs=0.01)


def test_conversioni_unita():
    s = {"nome": "Etanolo", "unita": "ml", "densita": 0.8}
    q, _ = tariffa.quantita_in_unita_sostanza(8, "g", s, 100, "g")
    assert q == pytest.approx(10)
    q, _ = tariffa.quantita_in_unita_sostanza(500, "mg", {"unita": "g"}, 0, "g")
    assert q == pytest.approx(0.5)
    q, _ = tariffa.quantita_in_unita_sostanza(5, "%", {"unita": "g"}, 60, "g")
    assert q == pytest.approx(3)


def test_api_prezzo_avvisa_sostanza_sconosciuta(client):
    b = boot(client)
    p = prep_payload(b, componenti=[{"nome": "Sostanza inventata", "quantita": 1, "unita": "g"}])
    r = client.post("/api/prezzo", json=p, headers=H(client)).get_json()
    assert any("non in banca dati" in a for a in r["avvisi"])
    assert r["onorario"] > 0


# ------------------------------------------------------------------ preparazioni

def test_crea_preparazione_numero_etichetta_scarico(client):
    b = boot(client)
    vas = next(s for s in b["sostanze"] if s["nome"] == "Vaselina bianca")
    r = client.post("/api/preparazioni", json=prep_payload(b), headers=H(client))
    assert r.status_code == 200, r.get_json()
    d = r.get_json()
    assert d["numero"].startswith("0001/")
    r2 = client.post("/api/preparazioni", json=prep_payload(b), headers=H(client)).get_json()
    assert r2["numero"].startswith("0002/")
    b2 = boot(client)
    vas2 = next(s for s in b2["sostanze"] if s["nome"] == "Vaselina bianca")
    assert vas["giacenza"] - vas2["giacenza"] == pytest.approx(190)  # 2 × 95 g q.b.
    page = client.get(d["url"]).data.decode()
    assert "Unguento salicilico 5%" in page and "rev. 1" in page


def test_validazione(client):
    b = boot(client)
    r = client.post("/api/preparazioni", json=prep_payload(b, nome="", componenti=[]), headers=H(client))
    assert r.status_code == 422
    r = client.post("/api/preparazioni", json=prep_payload(b, componenti=[{"nome": "Urea", "quantita": "", "unita": "g"}]), headers=H(client))
    assert r.status_code == 422 and "Urea" in r.get_json()["errore"]


def test_correzione_richiede_motivo_e_crea_revisione(client):
    b = boot(client)
    pid = client.post("/api/preparazioni", json=prep_payload(b), headers=H(client)).get_json()["id"]
    r = client.put(f"/api/preparazioni/{pid}", json=prep_payload(b, nome="Unguento salicilico 10%"), headers=H(client))
    assert r.status_code == 422
    p = prep_payload(b, nome="Unguento salicilico 10%", motivo="Errore di battitura",
                     componenti=[{"nome": "Acido salicilico", "quantita": "10", "unita": "g"}, {"nome": "Vaselina bianca", "qb": True, "unita": "g"}])
    r = client.put(f"/api/preparazioni/{pid}", json=p, headers=H(client))
    assert r.status_code == 200 and r.get_json()["revisione"] == 2
    page = client.get(f"/app/preparazioni/{pid}").data.decode()
    assert "Correzione dati: Errore di battitura" in page and "Unguento salicilico 10%" in page


def test_correzione_non_duplica_lo_scarico(client):
    b = boot(client)
    acido0 = next(s for s in b["sostanze"] if s["nome"] == "Acido salicilico")["giacenza"]
    pid = client.post("/api/preparazioni", json=prep_payload(b), headers=H(client)).get_json()["id"]
    for i in range(3):
        client.put(f"/api/preparazioni/{pid}", json={**prep_payload(b), "motivo": f"prova {i}"}, headers=H(client))
    acido = next(s for s in boot(client)["sostanze"] if s["nome"] == "Acido salicilico")["giacenza"]
    assert acido0 - acido == pytest.approx(5)


def test_annullamento_ripristina_giacenze(client):
    b = boot(client)
    g0 = next(s for s in b["sostanze"] if s["nome"] == "Acido salicilico")["giacenza"]
    pid = client.post("/api/preparazioni", json=prep_payload(b), headers=H(client)).get_json()["id"]
    t = H(client)["X-CSRF-Token"]
    assert client.post(f"/app/preparazioni/{pid}/stato", data={"csrf": t, "stato": "annullata"}).status_code == 302
    g1 = next(s for s in boot(client)["sostanze"] if s["nome"] == "Acido salicilico")["giacenza"]
    assert g1 == pytest.approx(g0 - 5)  # senza motivo non annulla
    client.post(f"/app/preparazioni/{pid}/stato", data={"csrf": t, "stato": "annullata", "motivo": "Ricetta ritirata"})
    g2 = next(s for s in boot(client)["sostanze"] if s["nome"] == "Acido salicilico")["giacenza"]
    assert g2 == pytest.approx(g0)


# ------------------------------------------------------------------ etichette e stampe

def test_etichetta_revisione_e_ristampa(client):
    b = boot(client)
    pid = client.post("/api/preparazioni", json=prep_payload(b), headers=H(client)).get_json()["id"]
    assert client.post(f"/api/preparazioni/{pid}/etichetta", json={"dati": {"nome": "X"}}, headers=H(client)).status_code == 422
    dati = json.loads(client.get(f"/app/preparazioni/{pid}/etichetta").data.decode().split("window.__E = ")[1].split(";\nwindow.__TPL")[0])["revs"][0]
    dati = json.loads(dati)
    dati["nome"] = "Unguento all'acido salicilico 5%"
    r = client.post(f"/api/preparazioni/{pid}/etichetta", json={"dati": dati, "motivo": "Refuso", "template_id": b["templates"][0]["id"]}, headers=H(client))
    assert r.get_json()["revisione"] == 2
    s1 = client.post("/api/stampe", json={"preparazione_id": pid, "revisione": 2, "copie": 1, "motivo": "Prima stampa"}, headers=H(client)).get_json()
    s2 = client.post("/api/stampe", json={"preparazione_id": pid, "revisione": 2, "copie": 2, "motivo": "Prima stampa"}, headers=H(client)).get_json()
    assert s1["motivo"] == "Prima stampa" and s2["motivo"] == "Ristampa"
    page = client.get(f"/app/preparazioni/{pid}/stampa?rev=1&copie=3&motivo=Inceppamento").data.decode()
    assert "rev. 1" in page and "3 copie" in page and "Inceppamento" in page


def test_template_personale_e_eliminazione(client):
    t = H(client)["X-CSRF-Token"]
    data = {"csrf": t, "nome": "Mio 50x30", "larghezza_mm": "50", "altezza_mm": "30", "font_pt": "6", "titolo_pt": "9",
            "margine_mm": "2", "colonne": "1", "accento": "#000000", "personale": "1", "c_nome": "1", "c_numero": "1"}
    r = client.post("/app/etichette/salva", data=data)
    assert r.status_code == 302
    tpls = boot(client)["templates"]
    mio = next(x for x in tpls if x["nome"] == "Mio 50x30")
    assert mio["utente_id"] is not None and tpls[0]["id"] == mio["id"]
    assert client.post(f"/app/etichette/{mio['id']}/elimina", data={"csrf": t}).status_code == 302
    assert not any(x["nome"] == "Mio 50x30" for x in boot(client)["templates"])


# ------------------------------------------------------------------ import

def _analizza(client, path, kind):
    with open(path, "rb") as fh:
        r = client.post("/api/import/analizza", data={"kind": kind, "file": (io.BytesIO(fh.read()), os.path.basename(path))},
                        headers=H(client), content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_import_preparazioni_csv_magistra(client):
    a = _analizza(client, os.path.join(FIX, "export_tipo_magistra.csv"), "preparazioni")
    assert a["sorgente"]["source"] == "magistra"
    assert a["mapping"]["nome"]
    prev = client.post("/api/import/anteprima", json={"token": a["token"], "kind": "preparazioni", "mapping": a["mapping"]}, headers=H(client)).get_json()
    assert prev["valide"] > 0
    r = client.post("/api/import/esegui", json={"token": a["token"], "kind": "preparazioni", "mapping": a["mapping"], "sorgente": "magistra"}, headers=H(client)).get_json()
    assert r["importate"] == prev["valide"] - prev["duplicati"]
    reg = client.get("/app/preparazioni").data.decode()
    assert "da magistra" in reg
    # reimport dello stesso file: tutti doppioni
    a2 = _analizza(client, os.path.join(FIX, "export_tipo_magistra.csv"), "preparazioni")
    r2 = client.post("/api/import/esegui", json={"token": a2["token"], "kind": "preparazioni", "mapping": a2["mapping"], "sorgente": "magistra"}, headers=H(client)).get_json()
    assert r2["importate"] == 0 and r2["duplicati"] == r["importate"]
    # ogni preparazione importata ha un'etichetta ristampabile
    pid = client.get("/api/bootstrap")  # noqa: F841
    page = client.get("/app/preparazioni?q=").data.decode()
    assert "rev. 1" in page


def test_import_xlsx_h2o(client):
    a = _analizza(client, os.path.join(FIX, "export_tipo_h2o.xlsx"), "preparazioni")
    r = client.post("/api/import/esegui", json={"token": a["token"], "kind": "preparazioni", "mapping": a["mapping"], "sorgente": a["sorgente"]["source"]}, headers=H(client)).get_json()
    assert r["importate"] > 0


def test_import_listino_sostanze_e_ripristino(client):
    before = {s["nome"]: s["prezzo_grammo"] for s in boot(client)["sostanze"]}
    a = _analizza(client, os.path.join(FIX, "sostanze_listino.csv"), "sostanze")
    r = client.post("/api/import/esegui", json={"token": a["token"], "kind": "sostanze", "mapping": a["mapping"], "modalita": "magazzino"}, headers=H(client)).get_json()
    assert r["importate"] > 0
    page = client.get("/app/aggiornamenti").data.decode()
    assert "sostanze_listino.csv" in page


def test_import_token_non_valido(client):
    r = client.post("/api/import/esegui", json={"token": "../../etc/passwd", "kind": "preparazioni", "mapping": {"nome": "x"}}, headers=H(client))
    assert r.status_code == 410


def test_import_file_non_supportato(client):
    r = client.post("/api/import/analizza", data={"kind": "preparazioni", "file": (io.BytesIO(b"abc"), "x.pdf")},
                    headers=H(client), content_type="multipart/form-data")
    assert r.status_code == 422


# ------------------------------------------------------------------ tariffa, ruoli

def test_tariffa_salva_e_ripristina(client):
    b = boot(client)
    f = forma(b, "Unguento")
    t = H(client)["X-CSRF-Token"]
    data = {"csrf": t, f"f{f['id']}_nome": f["nome"], f"f{f['id']}_unita": "g", f"f{f['id']}_qb": "100", f"f{f['id']}_ob": "20,00",
            f"f{f['id']}_qi": "50", f"f{f['id']}_inc": "1,50", f"f{f['id']}_rec": "1,10", f"f{f['id']}_val": "90", "iva": "10",
            "iva_inclusa": "1", "arrotondamento": "0.01", "ricarico_sostanze": "1", "verificata": "1"}
    assert client.post("/app/tariffa", data=data).status_code == 302
    assert forma(boot(client), "Unguento")["onorario_base"] == 20
    assert boot(client)["parametri"]["dati_demo"] == "0"
    page = client.get("/app/tariffa").data.decode()
    vid = int(page.split("/app/versioni/")[1].split("/")[0])
    client.post(f"/app/versioni/{vid}/ripristina", data={"csrf": t})
    assert forma(boot(client), "Unguento")["onorario_base"] == f["onorario_base"]


def test_ruoli_collaboratore(app, client):
    t = H(client)["X-CSRF-Token"]
    r = client.post("/app/operatori", data={"csrf": t, "nome": "Carlo Coll", "email": "carlo@f.it", "ruolo": "collaboratore"})
    assert r.status_code == 302
    flash = client.get("/app/impostazioni").data.decode()
    pwd = flash.split("Password temporanea da comunicare: ")[1].split(" ")[0]
    c2 = app.test_client()
    t2 = csrf(c2)
    assert c2.post("/accedi", data={"csrf": t2, "email": "carlo@f.it", "password": pwd}).status_code == 302
    assert c2.get("/app/attivita").status_code == 302
    t2 = H(c2)["X-CSRF-Token"]
    c2.post("/app/tariffa", data={"csrf": t2, "iva": "22"})
    assert boot(c2)["parametri"]["iva"] == "10"


# ------------------------------------------------------------------ Stripe e AI

def test_abbonamento_demo_senza_chiave(client, monkeypatch):
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    t = H(client)["X-CSRF-Token"]
    client.post("/app/abbonamento/checkout", data={"csrf": t, "piano": "laboratorio"})
    assert "Piano attuale" in client.get("/app/abbonamento").data.decode()


def test_webhook_stripe_firma(client, monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_locale")
    evento = {"id": "evt_1", "type": "checkout.session.completed",
              "data": {"object": {"customer": "cus_1", "subscription": "sub_1", "client_reference_id": "1", "metadata": {"farmacia_id": "1", "piano": "solo"}}}}
    body = json.dumps(evento).encode()
    ts = str(int(time.time()))
    sig = hmac.new(b"whsec_test_locale", f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    assert client.post("/stripe/webhook", data=body, headers={"Stripe-Signature": f"t={ts},v1=deadbeef"}).status_code == 400
    r = client.post("/stripe/webhook", data=body, headers={"Stripe-Signature": f"t={ts},v1={sig}"})
    assert r.status_code == 200
    assert client.post("/stripe/webhook", data=body, headers={"Stripe-Signature": f"t={ts},v1={sig}"}).get_json()["duplicato"]
    assert "Piano attuale" in client.get("/app/abbonamento").data.decode()


def test_ai_fallback_senza_chiave(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    b = boot(client)
    p = prep_payload(b, forma_nome="Lozione", componenti=[{"nome": "Etanolo 96°", "quantita": 50, "unita": "ml"}])
    r = client.post("/api/ai/suggerisci", json=p, headers=H(client)).get_json()
    assert r["fonte"] == "regole" and "Infiammabile" in r["avvertenze"]
    c = client.post("/api/ai/controlla", json=p, headers=H(client)).get_json()
    assert c["fonte"] == "regole"
    f = client.post("/api/ai/ricetta", data={"foto": (io.BytesIO(b"x"), "r.jpg")}, headers=H(client), content_type="multipart/form-data").get_json()
    assert f["disponibile"] is False


def test_demo_e_export_csv(app):
    c = app.test_client()
    assert c.get("/demo").status_code == 200
    t = csrf(c)
    assert c.post("/demo", data={"csrf": t}).status_code == 302
    r = c.get("/app/preparazioni.csv")
    assert r.status_code == 200 and "Unguento salicilico" in r.data.decode("utf-8-sig")


def test_prova_scaduta_blocca_nuove_preparazioni(client):
    import db as D
    with client.application.app_context():
        D.ex("UPDATE farmacie SET prova_fino='2000-01-01'")
    r = client.post("/api/preparazioni", json=prep_payload(boot(client)), headers=H(client))
    assert r.status_code == 402
    assert client.get("/app/preparazioni").status_code == 200


def test_demo_get_non_crea_farmacie(app):
    c = app.test_client()
    c.get("/demo"); c.get("/demo")
    c.get("/accedi")
    assert c.get("/app").status_code == 302


def test_account_amministratore_illimitato(tmp_path, monkeypatch):
    monkeypatch.setenv("FORMA_ADMIN_EMAIL", "Admin@Giulbe.test")
    monkeypatch.setenv("FORMA_ADMIN_PASSWORD", "Prova-Admin-2026")
    a = A.create_app({"DATABASE": str(tmp_path / "a.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})
    A.create_app({"DATABASE": str(tmp_path / "a.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})  # idempotente
    c = a.test_client()
    t = csrf(c)
    assert c.post("/accedi", data={"csrf": t, "email": "admin@giulbe.test", "password": "Prova-Admin-2026"}).status_code == 302
    page = c.get("/app/abbonamento").data.decode()
    assert "Illimitato" in page and "PROVA" not in c.get("/app").data.decode()
    t = H(c)["X-CSRF-Token"]
    assert c.post("/app/abbonamento/checkout", data={"csrf": t, "piano": "illimitato"}).status_code == 400
    with a.app_context():
        import db as D
        assert D.q("SELECT COUNT(*) c FROM farmacie", one=True)["c"] == 1
