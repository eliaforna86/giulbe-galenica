"""Test di regressione per i bug trovati in revisione (ognuno fallisce senza la relativa correzione)."""
import io
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tariffa  # noqa: E402
from test_app import A, H, boot, csrf, prep_payload, register  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    # TESTING=False: un errore interno diventa un 500 (come in produzione) invece di un'eccezione
    return A.create_app({"DATABASE": str(tmp_path / "t.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": False})


@pytest.fixture()
def client(app):
    c = app.test_client()
    assert register(c).status_code == 302
    c.get("/app")
    return c


def giacenza(c, nome):
    return next(s for s in boot(c)["sostanze"] if s["nome"] == nome)["giacenza"]


def nuovo_operatore(app, client, email, ruolo="farmacista"):
    t = H(client)["X-CSRF-Token"]
    client.post("/app/operatori", data={"csrf": t, "nome": "Op " + ruolo, "email": email, "ruolo": ruolo})
    pwd = client.get("/app/impostazioni").data.decode().split("Password temporanea da comunicare: ")[1].split(" ")[0]
    c2 = app.test_client()
    t2 = csrf(c2)
    assert c2.post("/accedi", data={"csrf": t2, "email": email, "password": pwd}).status_code == 302
    c2.get("/app")
    return c2


# ------------------------------------------------------------------ prezzo e q.b.

def _sost():
    s = {1: {"id": 1, "nome": "A", "prezzo_grammo": 1.0, "unita": "g", "densita": 1},
         2: {"id": 2, "nome": "B", "prezzo_grammo": 0.01, "unita": "g", "densita": 1}}
    s["a"], s["b"] = s[1], s[2]
    return s


def test_qb_sottrae_componenti_in_percentuale_e_mg():
    r = tariffa.calcola({"quantita": 100, "unita": "g"}, [{"nome": "A", "quantita": 5, "unita": "%"}, {"nome": "B", "qb": True, "unita": "g"}],
                        _sost(), None, [], {})
    assert r.componenti[1]["quantita"] == pytest.approx(95)
    r = tariffa.calcola({"quantita": 100, "unita": "g"}, [{"nome": "A", "quantita": 500, "unita": "mg"}, {"nome": "B", "qb": True, "unita": "g"}],
                        _sost(), None, [], {})
    assert r.componenti[1]["quantita"] == pytest.approx(99.5)


def test_scarico_qb_con_percentuale(client):
    b = boot(client)
    v0 = giacenza(client, "Vaselina bianca")
    p = prep_payload(b, componenti=[{"nome": "Acido salicilico", "quantita": "5", "unita": "%"},
                                    {"nome": "Vaselina bianca", "qb": True, "unita": "g"}])
    assert client.post("/api/preparazioni", json=p, headers=H(client)).status_code == 200
    assert v0 - giacenza(client, "Vaselina bianca") == pytest.approx(95)


def test_arrotondamento_commerciale():
    assert tariffa.arrotonda(0.125, 0.01) == 0.13      # round() bancario dava 0,12
    assert tariffa.arrotonda(12.345, 0.01) == 12.35    # rumore float dava 12,34
    assert tariffa.arrotonda(12.325, 0.05) == 12.35
    assert tariffa.arrotonda(10.0, 0.01) == 10.0


def test_sostanza_id_non_valido_scarica_per_nome(client):
    b = boot(client)
    a0 = giacenza(client, "Acido salicilico")
    p = prep_payload(b, componenti=[{"nome": "Acido salicilico", "quantita": "5", "unita": "g", "sostanza_id": 99999999},
                                    {"nome": "Vaselina bianca", "qb": True, "unita": "g"}])
    r = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()
    assert a0 - giacenza(client, "Acido salicilico") == pytest.approx(5)
    assert r["id"]


# ------------------------------------------------------------------ input sporchi: niente 500

@pytest.mark.parametrize("kw", [
    {"data_preparazione": "31/12/2026"}, {"scadenza": "boh"}, {"quantita": "abc"},
])
def test_date_e_numeri_non_validi_danno_422(client, kw):
    b = boot(client)
    r = client.post("/api/preparazioni", json=prep_payload(b, **kw), headers=H(client))
    assert r.status_code == 422


@pytest.mark.parametrize("kw", [
    {"validita_giorni": "30,5"}, {"forma_id": "abc"},
    {"componenti": [{"nome": "Urea", "quantita": "1,5", "unita": "g", "sostanza_id": "x"}]},
])
def test_valori_tollerati_non_danno_500(client, kw):
    b = boot(client)
    r = client.post("/api/preparazioni", json=prep_payload(b, **kw), headers=H(client))
    assert r.status_code == 200, r.data


def test_parametri_url_sporchi(client):
    b = boot(client)
    pid = client.post("/api/preparazioni", json=prep_payload(b), headers=H(client)).get_json()["id"]
    for url in ["/app/preparazioni?anno=abc", "/app/preparazioni?p=x", f"/app/preparazioni/{pid}/stampa?rev=x",
                f"/app/preparazioni/{pid}/stampa?copie=x", "/app/preparazioni/nuova?da=x", "/app/preparazioni/nuova?formula=x"]:
        assert client.get(url).status_code == 200, url
    assert client.post("/api/stampe", json={"preparazione_id": pid, "copie": "x"}, headers=H(client)).status_code == 200
    assert client.post("/api/prezzo", data="[1]", headers={**H(client), "Content-Type": "application/json"}).status_code == 400
    assert client.post("/api/prezzo", json={"componenti": "abc"}, headers=H(client)).status_code == 200


def test_template_inesistente_non_lascia_preparazioni_orfane(client):
    b = boot(client)
    a0 = giacenza(client, "Acido salicilico")
    r = client.post("/api/preparazioni", json=prep_payload(b, template_id=999999), headers=H(client))
    assert r.status_code == 422
    assert giacenza(client, "Acido salicilico") == a0
    assert "Unguento salicilico" not in client.get("/app/preparazioni").data.decode()


# ------------------------------------------------------------------ isolamento tra farmacie

def test_template_e_forma_di_altra_farmacia(app):
    a = app.test_client()
    register(a, email="a@a.it")
    a.get("/app")
    ba = boot(a)
    b = app.test_client()
    register(b, email="b@b.it", farmacia="Farmacia Bravo")
    b.get("/app")
    bb = boot(b)
    r = b.post("/api/preparazioni", json=prep_payload(bb, template_id=ba["templates"][0]["id"]), headers=H(b))
    assert r.status_code == 422
    forma_a = next(f for f in ba["forme"] if f["nome"] == "Capsule")
    b.post("/api/formulario", json={"nome": "Formula B", "forma_id": forma_a["id"], "componenti": []}, headers=H(b))
    page = b.get("/app/formulario").data.decode()
    assert "Formula B" in page and "Capsule" not in page


# ------------------------------------------------------------------ stati e giacenze

def test_annullata_non_si_riattiva(app, client):
    b = boot(client)
    a0 = giacenza(client, "Acido salicilico")
    pid = client.post("/api/preparazioni", json=prep_payload(b), headers=H(client)).get_json()["id"]
    t = H(client)["X-CSRF-Token"]
    client.post(f"/app/preparazioni/{pid}/stato", data={"csrf": t, "stato": "annullata", "motivo": "Ricetta ritirata"})
    client.post(f"/app/preparazioni/{pid}/stato", data={"csrf": t, "stato": "allestita"})
    with app.app_context():
        import db
        assert db.q("SELECT stato FROM preparazioni WHERE id=?", (pid,), one=True)["stato"] == "annullata"
    # giacenze restituite una volta sola e preparazione non conteggiata come attiva senza scarico
    assert giacenza(client, "Acido salicilico") == pytest.approx(a0)


# ------------------------------------------------------------------ etichette

def test_etichetta_numero_e_prezzo_restano_quelli_del_registro(client):
    b = boot(client)
    d = client.post("/api/preparazioni", json=prep_payload(b), headers=H(client)).get_json()
    pid = d["id"]
    dati = {"numero": "9999/2000", "nome": "Nome corretto", "prezzo": {"totale": "€ 0,01"},
            "composizione": "non una lista", 'x" onmouseover="alert(1)': "v"}
    r = client.post(f"/api/preparazioni/{pid}/etichetta", json={"dati": dati, "motivo": "test"}, headers=H(client))
    assert r.status_code == 200
    page = client.get(f"/app/preparazioni/{pid}/etichetta").data.decode()
    revs = json.loads(page.split("window.__E = ")[1].split(";\nwindow.__TPL")[0])["revs"]
    ultima = json.loads(revs[0])
    assert ultima["nome"] == "Nome corretto"
    assert ultima["numero"] == d["numero"]
    assert ultima["prezzo"]["totale"] != "€ 0,01"
    assert isinstance(ultima["composizione"], list) and ultima["composizione"]
    assert not any("onmouseover" in k for k in ultima)
    assert 'data-k="${esc(k)}"' in page  # chiavi escapate anche per le revisioni già salvate


def test_template_personale_di_un_collega_non_modificabile(app, client):
    t = H(client)["X-CSRF-Token"]
    client.post("/app/etichette/salva", data={"csrf": t, "nome": "Mio titolare", "personale": "1", "c_nome": "1"})
    mio = next(x for x in boot(client)["templates"] if x["nome"] == "Mio titolare")
    c2 = nuovo_operatore(app, client, "far@f.it")
    t2 = H(c2)["X-CSRF-Token"]
    r = c2.post("/app/etichette/salva", data={"csrf": t2, "id": str(mio["id"]), "nome": "Rubato", "c_nome": "1"})
    assert r.status_code == 404
    assert any(x["nome"] == "Mio titolare" for x in boot(client)["templates"])


# ------------------------------------------------------------------ import

def _analizza(c, data: bytes, kind="preparazioni", name="r.csv"):
    r = c.post("/api/import/analizza", data={"kind": kind, "file": (io.BytesIO(data), name)}, headers=H(c),
               content_type="multipart/form-data")
    assert r.status_code == 200, r.data
    return r.get_json()


def test_import_non_scarta_numeri_gia_usati_nel_registro(client):
    b = boot(client)
    for _ in range(2):
        client.post("/api/preparazioni", json=prep_payload(b, data_preparazione="2025-03-01"), headers=H(client))
    csv_ = "Numero;Anno;Data;Nome;Paziente\n1;2025;2025-01-10;Crema X;Rossi\n2;2025;2025-01-11;Crema Y;Verdi\n7;2025;2025-01-12;Crema Z;Neri\n"
    a = _analizza(client, csv_.encode())
    r = client.post("/api/import/esegui", json={"token": a["token"], "kind": "preparazioni", "mapping": a["mapping"]},
                    headers=H(client)).get_json()
    assert r["importate"] == 3 and r["duplicati"] == 0 and r["rinumerate"] == 2
    # reimport dello stesso file: ora sì doppioni
    a2 = _analizza(client, csv_.encode())
    r2 = client.post("/api/import/esegui", json={"token": a2["token"], "kind": "preparazioni", "mapping": a2["mapping"]},
                     headers=H(client)).get_json()
    assert r2["importate"] == 0 and r2["duplicati"] == 3


def test_import_tipo_non_valido(client):
    a = _analizza(client, b"Nome;Paziente\nCrema;Rossi\n")
    for ep in ("anteprima", "esegui"):
        r = client.post(f"/api/import/{ep}", json={"token": a["token"], "kind": "zzz", "mapping": {"nome": "Nome"}}, headers=H(client))
        assert r.status_code == 400, ep


def test_import_non_gonfia_il_cookie_di_sessione(client):
    for _ in range(12):
        _analizza(client, b"Nome;Paziente\nCrema;Rossi\n")
    with client.session_transaction() as s:
        assert len(s["imports"]) <= 5


# ------------------------------------------------------------------ operatori e piano

def test_riattivazione_rispetta_limite_operatori(app, client):
    t = H(client)["X-CSRF-Token"]
    client.post("/app/abbonamento/checkout", data={"csrf": t, "piano": "solo"})  # demo: max 2 operatori
    client.post("/app/operatori", data={"csrf": t, "nome": "Uno Op", "email": "uno@f.it", "ruolo": "farmacista"})
    page = client.get("/app/impostazioni").data.decode()
    uid_uno = int(page.split("uno@f.it")[1].split("/app/operatori/")[1].split('"')[0])
    client.post(f"/app/operatori/{uid_uno}", data={"csrf": t, "azione": "disattiva"})
    client.post("/app/operatori", data={"csrf": t, "nome": "Due Op", "email": "due@f.it", "ruolo": "farmacista"})
    client.post(f"/app/operatori/{uid_uno}", data={"csrf": t, "azione": "riattiva"})
    with app.app_context():
        import db
        attivi = db.q("SELECT COUNT(*) c FROM utenti WHERE attivo=1", one=True)["c"]
    assert attivi == 2
