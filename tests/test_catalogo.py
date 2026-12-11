"""Test del Catalogo nazionale delle sostanze (Giulbe v6): seed globale, crescita, API, globalità fra tenant."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import db  # noqa: E402
import schema_catalogo  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    return A.create_app({"DATABASE": str(tmp_path / "t.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})


def csrf(c):
    c.get("/accedi")
    with c.session_transaction() as s:
        return s["csrf"]


def H(c):
    with c.session_transaction() as s:
        return {"X-CSRF-Token": s["csrf"]}


def register(c, email="titolare@farmacia.it", farmacia="Farmacia Test"):
    return c.post("/registrati", data={"csrf": csrf(c), "farmacia": farmacia, "nome": "Anna Test",
                                       "email": email, "password": "Password1234", "privacy": "1", "citta": "Roma"})


@pytest.fixture()
def client(app):
    c = app.test_client()
    assert register(c).status_code == 302
    c.get("/app")
    return c


def rows(app, sql, args=()):
    with app.app_context():
        return [dict(r) for r in db.get_db().execute(sql, args).fetchall()]


def operatore(app, client, ruolo="collaboratore", email="carlo@f.it"):
    """Crea un operatore con dato ruolo nella farmacia del client e ritorna un client loggato come lui."""
    client.post("/app/operatori", data={"csrf": H(client)["X-CSRF-Token"], "nome": "Carlo Coll", "email": email, "ruolo": ruolo})
    pwd = client.get("/app/impostazioni").data.decode().split("Password temporanea da comunicare: ")[1].split(" ")[0]
    c2 = app.test_client()
    assert c2.post("/accedi", data={"csrf": csrf(c2), "email": email, "password": pwd}).status_code == 302
    c2.get("/app")  # assicura il token CSRF in sessione per le chiamate successive
    return c2


# ---------------------------------------------------------------- seed

def test_seed_180_ufficiali(app):
    tot = rows(app, "SELECT COUNT(*) c FROM catalogo_sostanze")[0]["c"]
    uff = rows(app, "SELECT COUNT(*) c FROM catalogo_sostanze WHERE fonte='ufficiale'")[0]["c"]
    assert tot == 180 and uff == 180
    r = rows(app, "SELECT nome, prezzo_ufficiale, fonte FROM catalogo_sostanze WHERE nome_norm='acido acetilsalicilico'")
    assert r and r[0]["prezzo_ufficiale"] == pytest.approx(0.122) and r[0]["fonte"] == "ufficiale"


def test_seed_idempotente(app):
    db.init_db(app)
    db.init_db(app)
    assert rows(app, "SELECT COUNT(*) c FROM catalogo_sostanze")[0]["c"] == 180


def test_nome_norm_unico(app):
    with app.app_context():
        conn = db.get_db()
        import sqlite3
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO catalogo_sostanze (nome, nome_norm, fonte) VALUES (?,?,?)",
                         ("Acido Acetilsalicilico", "acido acetilsalicilico", "community"))


# ---------------------------------------------------------------- catalogo_upsert

def test_upsert_aggiunge_community(app):
    with app.app_context():
        A.catalogo_upsert("Sostanza Nuova X", fonte="community")
        db.get_db().commit()
    r = rows(app, "SELECT * FROM catalogo_sostanze WHERE nome_norm='sostanza nuova x'")
    assert len(r) == 1 and r[0]["fonte"] == "community" and r[0]["prezzo_ufficiale"] is None


def test_upsert_non_sovrascrive_ufficiale(app):
    with app.app_context():
        A.catalogo_upsert("acido ascorbico", prezzo_ufficiale=99.0, fonte="community")
        A.catalogo_upsert("ACIDO ASCORBICO", fonte="community")
        db.get_db().commit()
    r = rows(app, "SELECT * FROM catalogo_sostanze WHERE nome_norm='acido ascorbico'")
    assert len(r) == 1 and r[0]["fonte"] == "ufficiale"
    assert r[0]["prezzo_ufficiale"] == pytest.approx(0.059)  # prezzo ufficiale intatto, mai sovrascritto


def test_upsert_mai_prezzo_privato(app):
    # anche passando un prezzo con fonte community, non deve mai essere salvato (solo le voci ufficiali hanno prezzo)
    with app.app_context():
        A.catalogo_upsert("Materia Segreta", prezzo_ufficiale=42.0, fonte="community")
        db.get_db().commit()
    r = rows(app, "SELECT * FROM catalogo_sostanze WHERE nome_norm='materia segreta'")
    assert len(r) == 1 and r[0]["prezzo_ufficiale"] is None


def test_creazione_manuale_popola_catalogo(app, client):
    client.post("/app/sostanze/nuova", data={"csrf": H(client)["X-CSRF-Token"], "nome": "Composto Manuale Z",
                                             "prezzo_grammo": "1,50", "unita": "g"})
    r = rows(app, "SELECT * FROM catalogo_sostanze WHERE nome_norm='composto manuale z'")
    assert len(r) == 1 and r[0]["fonte"] == "community" and r[0]["prezzo_ufficiale"] is None


def test_import_popola_catalogo(app, client):
    import io
    csv_data = "Nome sostanza;Prezzo €/g\nSostanza Importata Q;2,00\n".encode("utf-8")
    a = client.post("/api/import/analizza", data={"kind": "sostanze", "file": (io.BytesIO(csv_data), "listino.csv")},
                    headers=H(client), content_type="multipart/form-data")
    assert a.status_code == 200, a.data
    aj = a.get_json()
    r2 = client.post("/api/import/esegui", json={"token": aj["token"], "kind": "sostanze", "mapping": aj["mapping"],
                                                 "sorgente": "generico", "modalita": "listino"}, headers=H(client))
    assert r2.status_code == 200, r2.data
    cat = rows(app, "SELECT * FROM catalogo_sostanze WHERE nome_norm='sostanza importata q'")
    assert len(cat) == 1 and cat[0]["fonte"] == "community" and cat[0]["prezzo_ufficiale"] is None


# ---------------------------------------------------------------- GET /api/catalogo

def test_api_catalogo_ricerca_e_ordinamento(client):
    r = client.get("/api/catalogo?q=acido", headers=H(client))
    assert r.status_code == 200
    ris = r.get_json()["risultati"]
    assert ris and len(ris) <= 30
    assert all("acido" in v["nome"].lower() for v in ris)
    # le voci ufficiali vengono prima
    assert ris[0]["fonte"] == "ufficiale"


def test_api_catalogo_q_corto(client):
    assert client.get("/api/catalogo?q=a", headers=H(client)).get_json()["risultati"] == []
    assert client.get("/api/catalogo?q=", headers=H(client)).get_json()["risultati"] == []


def test_api_catalogo_gia_presente(client):
    # "Acido salicilico" è una sostanza demo della farmacia → gia_presente True
    r = client.get("/api/catalogo?q=salicilico", headers=H(client)).get_json()["risultati"]
    sal = next((v for v in r if v["nome"].lower() == "acido salicilico"), None)
    assert sal is not None and sal["gia_presente"] is True
    # una voce ufficiale non ancora in archivio → gia_presente False
    asc = client.get("/api/catalogo?q=ascorbico", headers=H(client)).get_json()["risultati"]
    a = next((v for v in asc if v["nome"].lower() == "acido ascorbico"), None)
    assert a is not None and a["gia_presente"] is False


def test_api_catalogo_like_metacaratteri_non_jolly(client):
    # i caratteri LIKE (_ e %) digitati non devono comportarsi da jolly e restituire tutto il catalogo
    r = client.get("/api/catalogo?q=_a", headers=H(client)).get_json()["risultati"]
    assert all("_a" in v["nome"].lower() for v in r)  # match letterale, non "qualsiasi carattere + a"
    r2 = client.get("/api/catalogo?q=a%o", headers=H(client)).get_json()["risultati"]
    assert all("a%o" in v["nome"].lower() for v in r2)  # nessuna voce ufficiale contiene "a%o" letterale
    assert r2 == []


def test_api_catalogo_login_richiesto(app):
    c = app.test_client()
    assert c.get("/api/catalogo?q=acido").status_code == 401


# ---------------------------------------------------------------- POST /api/catalogo/aggiungi

def _voce(client, nome):
    r = client.get("/api/catalogo?q=" + nome.split()[0], headers=H(client)).get_json()["risultati"]
    return next(v for v in r if v["nome"].lower() == nome.lower())


def test_aggiungi_crea_sostanza_con_prezzo(app, client):
    v = _voce(client, "Acido ascorbico")
    r = client.post("/api/catalogo/aggiungi", json={"catalogo_id": v["id"]}, headers=H(client))
    assert r.status_code == 200 and r.get_json()["ok"] is True
    s = rows(app, "SELECT * FROM sostanze WHERE nome='Acido ascorbico'")
    assert len(s) == 1
    assert s[0]["prezzo_grammo"] == pytest.approx(0.059)  # prezzo dal catalogo ufficiale
    assert s[0]["fonte"] == "catalogo"
    assert s[0]["prezzo_stato"] == "esempio"  # da verificare


def test_aggiungi_no_duplicati(app, client):
    v = _voce(client, "Acido ascorbico")
    assert client.post("/api/catalogo/aggiungi", json={"catalogo_id": v["id"]}, headers=H(client)).status_code == 200
    r2 = client.post("/api/catalogo/aggiungi", json={"catalogo_id": v["id"]}, headers=H(client))
    assert r2.status_code == 200 and r2.get_json().get("gia_presente") is True
    assert len(rows(app, "SELECT * FROM sostanze WHERE nome='Acido ascorbico'")) == 1


def test_aggiungi_csrf_obbligatorio(client):
    v = _voce(client, "Acido ascorbico")
    assert client.post("/api/catalogo/aggiungi", json={"catalogo_id": v["id"]}).status_code == 400


def test_aggiungi_ruoli(app, client):
    v = _voce(client, "Acido ascorbico")
    coll = operatore(app, client, ruolo="collaboratore", email="coll@f.it")
    assert coll.post("/api/catalogo/aggiungi", json={"catalogo_id": v["id"]}, headers=H(coll)).status_code == 403
    farm = operatore(app, client, ruolo="farmacista", email="farm@f.it")
    assert farm.post("/api/catalogo/aggiungi", json={"catalogo_id": v["id"]}, headers=H(farm)).status_code == 200


def test_aggiungi_voce_inesistente(client):
    assert client.post("/api/catalogo/aggiungi", json={"catalogo_id": 999999}, headers=H(client)).status_code == 404
    assert client.post("/api/catalogo/aggiungi", json={"catalogo_id": "x"}, headers=H(client)).status_code == 400


# ---------------------------------------------------------------- globalità fra farmacie

def test_globalita_community_cross_tenant(app):
    a = app.test_client()
    assert register(a, email="a@a.it", farmacia="Farmacia A").status_code == 302
    a.get("/app")
    # la farmacia A crea una sostanza personalizzata → entra nel catalogo globale come community
    a.post("/app/sostanze/nuova", data={"csrf": H(a)["X-CSRF-Token"], "nome": "Estratto Speciale AB", "prezzo_grammo": "3,00", "unita": "g"})

    b = app.test_client()
    assert register(b, email="b@b.it", farmacia="Farmacia B").status_code == 302
    b.get("/app")
    ris = b.get("/api/catalogo?q=estratto speciale", headers=H(b)).get_json()["risultati"]
    v = next((x for x in ris if x["nome"] == "Estratto Speciale AB"), None)
    assert v is not None and v["fonte"] == "community"
    # per la farmacia B non è ancora in archivio, e il flag è isolato per farmacia
    assert v["gia_presente"] is False
    # B la aggiunge: prezzo 0 (community senza prezzo), da verificare
    r = b.post("/api/catalogo/aggiungi", json={"catalogo_id": v["id"]}, headers=H(b))
    assert r.status_code == 200 and r.get_json()["ok"] is True
    s = rows(app, "SELECT * FROM sostanze WHERE nome='Estratto Speciale AB' AND farmacia_id=(SELECT id FROM farmacie WHERE nome='Farmacia B')")
    assert len(s) == 1 and s[0]["prezzo_grammo"] == pytest.approx(0) and s[0]["prezzo_stato"] == "esempio"


def test_gia_presente_isolato_per_farmacia(app):
    a = app.test_client()
    register(a, email="a2@a.it", farmacia="Farmacia A2")
    a.get("/app")
    v = _voce(a, "Acido ascorbico")
    a.post("/api/catalogo/aggiungi", json={"catalogo_id": v["id"]}, headers=H(a))
    # per A2 ora è presente
    va = _voce(a, "Acido ascorbico")
    assert va["gia_presente"] is True
    # per una nuova farmacia B2 la stessa voce ufficiale NON risulta presente
    b = app.test_client()
    register(b, email="b2@b.it", farmacia="Farmacia B2")
    b.get("/app")
    vb = _voce(b, "Acido ascorbico")
    assert vb["gia_presente"] is False
