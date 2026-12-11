"""Test dell'Account Proprietario (Giulbe v7): provisioning, ruolo, console, comunicazioni.

Il proprietario governa SOLO i dati globali/condivisi (catalogo nazionale, comunicazioni) e non
tocca mai i dati privati delle farmacie. Qui verifichiamo provisioning idempotente, il decorator
@proprietario_required, la vista Palazzo, il CRUD del catalogo (globale + log), e il ciclo
comunicazioni → banner → lettura → contatore con isolamento fra farmacie.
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
    c.get("/accedi")
    with c.session_transaction() as s:
        return s["csrf"]


def H(c):
    with c.session_transaction() as s:
        return {"X-CSRF-Token": s["csrf"]}


def register(c, email="titolare@farmacia.it", farmacia="Farmacia Test"):
    return c.post("/registrati", data={"csrf": csrf(c), "farmacia": farmacia, "nome": "Anna Test",
                                       "email": email, "password": "Password1234", "privacy": "1", "citta": "Roma"})


def rows(app, sql, args=()):
    with app.app_context():
        return [dict(r) for r in db.get_db().execute(sql, args).fetchall()]


def owner_client(app):
    """Client loggato come proprietario (provisioning da env nel fixture app)."""
    c = app.test_client()
    assert c.post("/accedi", data={"csrf": csrf(c), "email": OWNER_EMAIL, "password": OWNER_PWD}).status_code == 302
    c.get("/app")
    return c


def farmacia_client(app, email, nome):
    c = app.test_client()
    assert register(c, email=email, farmacia=nome).status_code == 302
    c.get("/app")
    return c


# ---------------------------------------------------------------- Parte A: provisioning e ruolo

def test_provisioning_crea_proprietario(app):
    u = rows(app, "SELECT * FROM utenti WHERE email=?", (OWNER_EMAIL,))
    assert len(u) == 1 and u[0]["proprietario"] == 1 and u[0]["ruolo"] == "titolare"
    f = rows(app, "SELECT * FROM farmacie WHERE id=?", (u[0]["farmacia_id"],))
    assert f[0]["nome"] == "Giulbe — Proprietario" and f[0]["piano"] == "illimitato" and f[0]["stato_abbonamento"] == "active"


def test_provisioning_idempotente(app):
    A.ensure_proprietario(app)
    A.ensure_proprietario(app)
    assert len(rows(app, "SELECT * FROM utenti WHERE email=?", (OWNER_EMAIL,))) == 1
    assert len(rows(app, "SELECT * FROM farmacie WHERE nome='Giulbe — Proprietario'")) == 1


def test_provisioning_nessuna_env(tmp_path, monkeypatch):
    for k in ("FORMA_OWNER_EMAIL", "FORMA_OWNER_PASSWORD", "FORMA_OWNER_NOME", "FORMA_OWNER_RESET"):
        monkeypatch.delenv(k, raising=False)
    a = A.create_app({"DATABASE": str(tmp_path / "n.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})
    assert rows(a, "SELECT COUNT(*) c FROM utenti WHERE proprietario=1")[0]["c"] == 0


def test_proprietario_required_utente_normale_403(app):
    c = farmacia_client(app, "t1@f.it", "Farmacia Uno")
    for url in ("/proprietario", "/proprietario/catalogo", "/proprietario/comunicazioni", "/proprietario/registro"):
        assert c.get(url).status_code == 403, url


def test_proprietario_required_owner_200(app):
    c = owner_client(app)
    for url in ("/proprietario", "/proprietario/catalogo", "/proprietario/comunicazioni", "/proprietario/registro"):
        assert c.get(url).status_code == 200, url


def test_proprietario_required_anonimo_redirect(app):
    c = app.test_client()
    r = c.get("/proprietario")
    assert r.status_code == 302 and "/accedi" in r.headers["Location"]


# ---------------------------------------------------------------- Parte C1: Palazzo

def test_palazzo_elenca_farmacie(app):
    farmacia_client(app, "t2@f.it", "Farmacia Due")
    c = owner_client(app)
    html = c.get("/proprietario").data.decode()
    assert "Farmacia Due" in html and "Giulbe — Proprietario" in html


# ---------------------------------------------------------------- Parte C2: Catalogo nazionale

def test_catalogo_aggiunge_voce_globale_e_logga(app):
    c = owner_client(app)
    r = c.post("/proprietario/catalogo", data={"csrf": H(c)["X-CSRF-Token"], "azione": "aggiungi",
                                               "nome": "Sostanza Padrone X", "prezzo_ufficiale": "1,50", "fonte": "ufficiale"})
    assert r.status_code == 302
    cat = rows(app, "SELECT * FROM catalogo_sostanze WHERE nome_norm='sostanza padrone x'")
    assert len(cat) == 1 and cat[0]["prezzo_ufficiale"] == pytest.approx(1.5) and cat[0]["fonte"] == "ufficiale"
    log = rows(app, "SELECT * FROM attivita_proprietario WHERE azione LIKE 'catalogo: aggiunta%'")
    assert len(log) == 1 and "Sostanza Padrone X" in log[0]["dettagli"]


def test_catalogo_voce_raggiunge_farmacia_qualsiasi(app):
    c = owner_client(app)
    c.post("/proprietario/catalogo", data={"csrf": H(c)["X-CSRF-Token"], "azione": "aggiungi",
                                           "nome": "Catalogo Globale Y", "prezzo_ufficiale": "2,00", "fonte": "ufficiale"})
    # una farmacia qualsiasi la trova via /api/catalogo (prova che la modifica è globale)
    f = farmacia_client(app, "t3@f.it", "Farmacia Tre")
    ris = f.get("/api/catalogo?q=catalogo globale", headers=H(f)).get_json()["risultati"]
    assert any(v["nome"] == "Catalogo Globale Y" for v in ris)


def test_catalogo_modifica_ed_elimina(app):
    c = owner_client(app)
    c.post("/proprietario/catalogo", data={"csrf": H(c)["X-CSRF-Token"], "azione": "aggiungi",
                                           "nome": "Voce Modificabile", "prezzo_ufficiale": "1,00", "fonte": "ufficiale"})
    cid = rows(app, "SELECT id FROM catalogo_sostanze WHERE nome_norm='voce modificabile'")[0]["id"]
    c.post("/proprietario/catalogo", data={"csrf": H(c)["X-CSRF-Token"], "azione": "modifica", "id": cid,
                                           "nome": "Voce Rinominata", "prezzo_ufficiale": "3,33", "fonte": "ufficiale"})
    v = rows(app, "SELECT * FROM catalogo_sostanze WHERE id=?", (cid,))[0]
    assert v["nome"] == "Voce Rinominata" and v["nome_norm"] == "voce rinominata" and v["prezzo_ufficiale"] == pytest.approx(3.33)
    c.post("/proprietario/catalogo", data={"csrf": H(c)["X-CSRF-Token"], "azione": "elimina", "id": cid})
    assert rows(app, "SELECT * FROM catalogo_sostanze WHERE id=?", (cid,)) == []
    azioni = {a["azione"] for a in rows(app, "SELECT azione FROM attivita_proprietario")}
    assert "catalogo: modificata voce" in azioni and "catalogo: eliminata voce" in azioni


def test_catalogo_no_duplicati(app):
    c = owner_client(app)
    d = {"csrf": H(c)["X-CSRF-Token"], "azione": "aggiungi", "nome": "Doppione Z", "fonte": "ufficiale"}
    c.post("/proprietario/catalogo", data=d)
    c.post("/proprietario/catalogo", data=d)
    assert len(rows(app, "SELECT * FROM catalogo_sostanze WHERE nome_norm='doppione z'")) == 1


def test_catalogo_csrf_obbligatorio(app):
    c = owner_client(app)
    assert c.post("/proprietario/catalogo", data={"azione": "aggiungi", "nome": "Senza Token"}).status_code == 400
    assert rows(app, "SELECT * FROM catalogo_sostanze WHERE nome_norm='senza token'") == []


# ---------------------------------------------------------------- Parte C3/D: Comunicazioni e banner

def _crea_comunicazione(c, titolo, testo, conferma=False):
    data = {"csrf": H(c)["X-CSRF-Token"], "azione": "crea", "titolo": titolo, "testo": testo}
    if conferma:
        data["richiedi_conferma"] = "1"
    return c.post("/proprietario/comunicazioni", data=data)


def test_comunicazione_banner_lettura_contatore_isolamento(app):
    a = farmacia_client(app, "a@f.it", "Farmacia A")
    b = farmacia_client(app, "b@f.it", "Farmacia B")
    owner = owner_client(app)
    assert _crea_comunicazione(owner, "Avviso Importante", "Leggere con attenzione", conferma=True).status_code == 302
    cid = rows(app, "SELECT id FROM comunicazioni WHERE titolo='Avviso Importante'")[0]["id"]

    # entrambe le farmacie vedono il banner
    assert "Avviso Importante" in a.get("/app").data.decode()
    assert "Avviso Importante" in b.get("/app").data.decode()

    # A conferma la lettura
    r = a.post(f"/api/comunicazioni/{cid}/letta", headers=H(a))
    assert r.status_code == 200 and r.get_json()["ok"] is True
    lette = rows(app, "SELECT * FROM comunicazioni_lette WHERE comunicazione_id=?", (cid,))
    assert len(lette) == 1

    # A non vede più il banner; B sì (isolamento per farmacia)
    assert "Avviso Importante" not in a.get("/app").data.decode()
    assert "Avviso Importante" in b.get("/app").data.decode()

    # il contatore del proprietario riflette "letta da 1"
    html = owner.get("/proprietario/comunicazioni").data.decode()
    assert "letta da 1 farmacie" in html


def test_comunicazione_letta_idempotente(app):
    a = farmacia_client(app, "a2@f.it", "Farmacia A2")
    owner = owner_client(app)
    _crea_comunicazione(owner, "Ripetibile", "testo")
    cid = rows(app, "SELECT id FROM comunicazioni WHERE titolo='Ripetibile'")[0]["id"]
    a.post(f"/api/comunicazioni/{cid}/letta", headers=H(a))
    a.post(f"/api/comunicazioni/{cid}/letta", headers=H(a))  # UNIQUE: resta una sola riga
    assert len(rows(app, "SELECT * FROM comunicazioni_lette WHERE comunicazione_id=?", (cid,))) == 1


def test_comunicazione_disattiva_toglie_banner(app):
    a = farmacia_client(app, "a3@f.it", "Farmacia A3")
    owner = owner_client(app)
    _crea_comunicazione(owner, "Da Disattivare", "testo")
    cid = rows(app, "SELECT id FROM comunicazioni WHERE titolo='Da Disattivare'")[0]["id"]
    assert "Da Disattivare" in a.get("/app").data.decode()
    owner.post("/proprietario/comunicazioni", data={"csrf": H(owner)["X-CSRF-Token"], "azione": "disattiva", "id": cid})
    assert "Da Disattivare" not in a.get("/app").data.decode()


def test_comunicazione_csrf_e_api_404(app):
    a = farmacia_client(app, "a4@f.it", "Farmacia A4")
    owner = owner_client(app)
    # creazione senza CSRF
    assert owner.post("/proprietario/comunicazioni", data={"azione": "crea", "titolo": "X", "testo": "Y"}).status_code == 400
    # POST letta senza CSRF
    _crea_comunicazione(owner, "Con CSRF", "testo")
    cid = rows(app, "SELECT id FROM comunicazioni WHERE titolo='Con CSRF'")[0]["id"]
    assert a.post(f"/api/comunicazioni/{cid}/letta").status_code == 400
    # comunicazione inesistente → 404
    assert a.post("/api/comunicazioni/999999/letta", headers=H(a)).status_code == 404


def test_banner_non_appare_nelle_pagine_proprietario(app):
    owner = owner_client(app)
    _crea_comunicazione(owner, "Banner Nascosto", "testo")
    # la console proprietario non mostra il banner-avviso in cima all'area app
    html = owner.get("/proprietario").data.decode()
    assert 'class="banner com-banner"' not in html


# ---------------------------------------------------------------- Parte C4: Registro attività

def test_registro_elenca_azioni(app):
    owner = owner_client(app)
    owner.post("/proprietario/catalogo", data={"csrf": H(owner)["X-CSRF-Token"], "azione": "aggiungi",
                                               "nome": "Per Il Registro", "fonte": "community"})
    _crea_comunicazione(owner, "Reg Comunicazione", "testo")
    html = owner.get("/proprietario/registro").data.decode()
    assert "catalogo: aggiunta voce" in html and "comunicazione: creata" in html


# ---------------------------------------------------------------- isolamento ruoli completo

def test_api_letta_anonimo_bloccato_senza_scrivere(app):
    """Boundary auth sulla POST read API: un anonimo (CSRF valido ma non loggato) è 401 e non scrive."""
    owner = owner_client(app)
    _crea_comunicazione(owner, "Solo Loggati", "testo")
    cid = rows(app, "SELECT id FROM comunicazioni WHERE titolo='Solo Loggati'")[0]["id"]
    anon = app.test_client()
    tok = csrf(anon)  # token CSRF valido anche da anonimo
    r = anon.post(f"/api/comunicazioni/{cid}/letta", headers={"X-CSRF-Token": tok})
    assert r.status_code == 401
    assert rows(app, "SELECT * FROM comunicazioni_lette WHERE comunicazione_id=?", (cid,)) == []


def test_contatore_conta_farmacie_distinte(app):
    """Il contatore «letta da X» conta farmacie DISTINTE: due farmacie → 2; doppio POST non gonfia."""
    a = farmacia_client(app, "d1@f.it", "Farmacia D1")
    b = farmacia_client(app, "d2@f.it", "Farmacia D2")
    owner = owner_client(app)
    _crea_comunicazione(owner, "Conteggio", "testo", conferma=True)
    cid = rows(app, "SELECT id FROM comunicazioni WHERE titolo='Conteggio'")[0]["id"]
    a.post(f"/api/comunicazioni/{cid}/letta", headers=H(a))
    a.post(f"/api/comunicazioni/{cid}/letta", headers=H(a))  # stessa farmacia due volte
    b.post(f"/api/comunicazioni/{cid}/letta", headers=H(b))
    assert len(rows(app, "SELECT * FROM comunicazioni_lette WHERE comunicazione_id=?", (cid,))) == 2
    assert "letta da 2 farmacie" in owner.get("/proprietario/comunicazioni").data.decode()


def test_utente_normale_non_raggiunge_nessuna_rotta_proprietario(app):
    c = farmacia_client(app, "normale@f.it", "Farmacia Normale")
    # GET
    for url in ("/proprietario", "/proprietario/catalogo", "/proprietario/comunicazioni", "/proprietario/registro"):
        assert c.get(url).status_code == 403
    # POST (con CSRF valido, deve comunque essere 403 per ruolo)
    tok = H(c)["X-CSRF-Token"]
    assert c.post("/proprietario/catalogo", data={"csrf": tok, "azione": "aggiungi", "nome": "Hack"}).status_code == 403
    assert c.post("/proprietario/comunicazioni", data={"csrf": tok, "azione": "crea", "titolo": "H", "testo": "H"}).status_code == 403
    # nessun dato scritto
    assert rows(app, "SELECT * FROM catalogo_sostanze WHERE nome_norm='hack'") == []
    assert rows(app, "SELECT * FROM comunicazioni WHERE titolo='H'") == []
