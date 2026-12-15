"""Test del lead commerciale dalla landing (richiesta demo).

La landing NON registra più una farmacia: raccoglie un contatto (nome, telefono, email),
lo salva in `lead_demo` e il proprietario lo gestisce da /proprietario/richieste.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import db  # noqa: E402

OWNER_EMAIL = "proprietario@giulbe.it"
OWNER_PWD = "OwnerPass1234"


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("FORMA_OWNER_EMAIL", OWNER_EMAIL)
    monkeypatch.setenv("FORMA_OWNER_PASSWORD", OWNER_PWD)
    monkeypatch.setenv("FORMA_OWNER_NOME", "Elia Proprietario")
    monkeypatch.delenv("FORMA_OWNER_RESET", raising=False)
    return A.create_app({"DATABASE": str(tmp_path / "t.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})


def csrf(c):
    c.get("/richiedi-demo")
    with c.session_transaction() as s:
        return s["csrf"]


def rows(app, sql, args=()):
    with app.app_context():
        return [dict(r) for r in db.get_db().execute(sql, args).fetchall()]


def owner_client(app):
    c = app.test_client()
    c.get("/accedi")
    with c.session_transaction() as s:
        tok = s["csrf"]
    assert c.post("/accedi", data={"csrf": tok, "email": OWNER_EMAIL, "password": OWNER_PWD}).status_code == 302
    return c


def test_form_demo_visibile(app):
    c = app.test_client()
    r = c.get("/richiedi-demo")
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "Richiedi la demo" in body
    assert 'name="telefono"' in body and 'name="email"' in body and 'name="nome"' in body
    # non deve creare account: nessun campo password
    assert 'name="password"' not in body


def test_lead_salvato(app):
    c = app.test_client()
    r = c.post("/richiedi-demo", data={"csrf": csrf(c), "nome": "Mario Rossi", "farmacia": "Farmacia Centrale",
                                       "citta": "Milano", "telefono": "333 1234567", "email": "mario@farmacia.it",
                                       "messaggio": "Vorrei vederla sulle creme", "privacy": "1"})
    assert r.status_code == 200
    assert "ricontattiamo" in r.get_data(as_text=True).lower()
    lead = rows(app, "SELECT * FROM lead_demo")
    assert len(lead) == 1
    assert lead[0]["nome"] == "Mario Rossi" and lead[0]["email"] == "mario@farmacia.it"
    assert lead[0]["stato"] == "nuovo"
    # nessuna farmacia/utente creati dal form lead
    assert rows(app, "SELECT * FROM utenti WHERE email='mario@farmacia.it'") == []


def test_validazione(app):
    c = app.test_client()
    r = c.post("/richiedi-demo", data={"csrf": csrf(c), "nome": "", "telefono": "12", "email": "non-valida",
                                       "privacy": ""}, follow_redirects=False)
    assert r.status_code == 400
    assert rows(app, "SELECT * FROM lead_demo") == []


def test_honeypot_scarta(app):
    c = app.test_client()
    r = c.post("/richiedi-demo", data={"csrf": csrf(c), "nome": "Bot", "telefono": "333 0000000",
                                       "email": "bot@spam.it", "privacy": "1", "azienda": "spam srl"})
    assert r.status_code == 200
    # honeypot pieno → nessun lead salvato
    assert rows(app, "SELECT * FROM lead_demo") == []


def test_proprietario_vede_e_aggiorna(app):
    pub = app.test_client()
    pub.post("/richiedi-demo", data={"csrf": csrf(pub), "nome": "Luisa Bianchi", "telefono": "347 7654321",
                                     "email": "luisa@farmacia.it", "privacy": "1"})
    c = owner_client(app)
    r = c.get("/proprietario/richieste")
    assert r.status_code == 200
    assert "Luisa Bianchi" in r.get_data(as_text=True)
    lid = rows(app, "SELECT id FROM lead_demo")[0]["id"]
    with c.session_transaction() as s:
        tok = s["csrf"]
    c.post("/proprietario/richieste", data={"csrf": tok, "azione": "stato", "id": lid,
                                            "stato": "contattato", "note": "richiamata"})
    lead = rows(app, "SELECT * FROM lead_demo WHERE id=?", (lid,))[0]
    assert lead["stato"] == "contattato" and lead["note"] == "richiamata"


def test_richieste_protette(app):
    c = app.test_client()
    r = c.get("/proprietario/richieste")
    assert r.status_code in (302, 403)
