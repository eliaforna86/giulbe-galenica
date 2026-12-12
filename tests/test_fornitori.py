"""Test dell'anagrafica fornitori: creazione, elenco, modifica, eliminazione."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    return A.create_app({"DATABASE": str(tmp_path / "t.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})


@pytest.fixture()
def client(app):
    c = app.test_client()
    c.get("/accedi")
    with c.session_transaction() as s:
        t = s["csrf"]
    c.post("/registrati", data={"csrf": t, "farmacia": "Farmacia Test", "nome": "Anna", "email": "f@farmacia.it",
                                "password": "Password1234", "privacy": "1", "citta": "Roma"})
    c.get("/app")
    return c


def T(c):
    with c.session_transaction() as s:
        return s["csrf"]


def test_crea_elenca_modifica_elimina(client):
    # pagina vuota
    r = client.get("/app/fornitori")
    assert r.status_code == 200
    assert "Nessun fornitore" in r.get_data(as_text=True)

    # crea
    r = client.post("/app/fornitori", data={"csrf": T(client), "nome": "FAGRON Italia srl",
                                            "referente": "Marcello Gherbin", "telefono": "051535790"}, follow_redirects=True)
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "FAGRON Italia srl" in body and "Marcello Gherbin" in body

    # recupera l'id
    with client.application.app_context():
        import db
        row = db.q("SELECT id FROM fornitori WHERE nome=?", ("FAGRON Italia srl",), one=True)
    fid_ = row["id"]

    # modifica
    client.post("/app/fornitori", data={"csrf": T(client), "id": fid_, "nome": "FAGRON Italia srl",
                                        "telefono": "0550000000"}, follow_redirects=True)
    with client.application.app_context():
        import db
        assert db.q("SELECT telefono FROM fornitori WHERE id=?", (fid_,), one=True)["telefono"] == "0550000000"

    # nome obbligatorio
    client.post("/app/fornitori", data={"csrf": T(client), "nome": ""}, follow_redirects=True)
    with client.application.app_context():
        import db
        assert db.q("SELECT COUNT(*) c FROM fornitori", one=True)["c"] == 1

    # elimina
    client.post("/app/fornitori", data={"csrf": T(client), "azione": "elimina", "id": fid_}, follow_redirects=True)
    with client.application.app_context():
        import db
        assert db.q("SELECT COUNT(*) c FROM fornitori", one=True)["c"] == 0


def test_isolamento_per_farmacia(client, app):
    client.post("/app/fornitori", data={"csrf": T(client), "nome": "ACEF"}, follow_redirects=True)
    # seconda farmacia non vede il fornitore della prima
    c2 = app.test_client()
    c2.get("/accedi")
    with c2.session_transaction() as s:
        t2 = s["csrf"]
    c2.post("/registrati", data={"csrf": t2, "farmacia": "Altra", "nome": "Bea", "email": "g@farmacia.it",
                                 "password": "Password1234", "privacy": "1", "citta": "Milano"})
    c2.get("/app")
    assert "ACEF" not in c2.get("/app/fornitori").get_data(as_text=True)
