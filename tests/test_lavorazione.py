"""Test del foglio di lavorazione (come Magistra), scheda tecnica, impostazioni e simulazione lavorazione (bozze, flag di scarico)."""
import os
import re
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    return A.create_app({"DATABASE": str(tmp_path / "t.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})


def T(c):
    with c.session_transaction() as s:
        return s["csrf"]


def H(c):
    return {"X-CSRF-Token": T(c)}


def registra(c, email):
    c.get("/accedi")
    r = c.post("/registrati", data={"csrf": T(c), "farmacia": "Farmacia " + email, "nome": "Anna Test", "email": email,
                                    "password": "Password1234", "privacy": "1", "citta": "Roma"})
    assert r.status_code == 302
    c.get("/app")
    return c


@pytest.fixture()
def client(app):
    return registra(app.test_client(), "f@farmacia.it")


def boot(c):
    return c.get("/api/bootstrap").get_json()


def mboot(c):
    return c.get("/api/magazzino/bootstrap").get_json()


def db_rows(app, sql, args=()):
    import sqlite3
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def payload(c, **kw):
    b = boot(c)
    forma = next(f for f in b["forme"] if f["nome"].startswith("Unguento"))
    p = {"tipo": "magistrale", "nome": "Unguento salicilico 5%", "forma_id": forma["id"], "quantita": "100", "unita": "g",
         "uso": "esterno", "componenti": [{"nome": "Acido salicilico", "quantita": "5", "unita": "g", "perdita": "10"},
                                          {"nome": "Vaselina bianca", "qb": True, "unita": "g"}],
         "paziente": "M. R.", "validita_giorni": 90, "posologia": "Applicare 2 volte al giorno",
         "conservazione": "Conservare lontano da fonti di luce e calore"}
    p.update(kw)
    return p


def giac_sost(app, nome):
    return db_rows(app, "SELECT COALESCE(SUM(l.quantita_residua),0) g FROM lotti l JOIN sostanze s ON s.id=l.sostanza_id WHERE s.nome=?",
                   (nome,))[0]["g"]


def giac_cont(c, cid):
    return next(x for x in mboot(c)["contenitori"] if x["id"] == cid)["giacenza"]


def vasetto(c):
    return next(x for x in mboot(c)["contenitori"] if x["codice"] == "VAS100")


# ------------------------------------------------------------------ foglio

def test_foglio_con_lotti_contenitori_perdita(app, client):
    cont = vasetto(client)
    client.post(f"/app/contenitori/{cont['id']}/lotti", data={"csrf": T(client), "lotto": "VC-77", "quantita": "10",
                                                              "prezzo_unitario": "0,58", "data_arrivo": "2026-08-06"})
    ops = mboot(client)["operazioni"][:2]
    p = payload(client, contenitori=[{"contenitore_id": cont["id"], "quantita": 1}], operazioni=[o["id"] for o in ops],
                lavorazione={"pulizia_locali": "SI", "pulizia_attrezzatura": "SI", "procedura": "6", "esito": "conforme",
                             "accettazione": "SI", "note_procedura": "Integrazione di prova"})
    res = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()
    html = client.get(f"/app/preparazioni/{res['id']}/foglio").get_data(as_text=True)
    assert "Foglio di Lavorazione del Lotto" in html and "(REGISTRO DELLE PREPARAZIONI)" in html
    assert "RIFERIMENTI ALLE PROCEDURE OPERATIVE ED EVENTUALI INTEGRAZIONI" in html
    assert "Procedura Operativa n. 6" in html and "Integrazione di prova" in html
    assert "Acido salicilico" in html and "Vaselina bianca" in html
    # perdita 10%: 5 g teorici -> 5,5 g pesati, nella colonna QT. TOTALE
    assert "5,5 g" in html and ">10<" in html
    # lotto impiegato con numero interno ANNO NUMERO
    lot = db_rows(app, "SELECT l.anno, l.numero_interno FROM lotti l JOIN sostanze s ON s.id=l.sostanza_id "
                       "WHERE s.nome='Acido salicilico' AND l.quantita_residua < l.quantita_iniziale")[0]
    assert f"{lot['anno']} {lot['numero_interno']:06d}" in html and "Lotto impiegato" in html
    # contenitori con lotto, costo e vendita
    assert "CONTENITORI" in html and cont["nome"] in html and "VC-77" in html and "0,5800" in html
    # operazioni, frasi etichetta, controlli, esito conforme
    assert ops[0]["nome"] in html and "Applicare 2 volte al giorno" in html
    assert "verifica della correttezza delle procedure eseguite" in html
    assert re.search(r"CONFORME \[ <b>X</b> \]", html)
    assert "Tutti i dati sensibili verranno gestiti nel rispetto delle norme sulla privacy." in html
    assert "ECC." in html and ">SI<" in html  # vaselina q.b. = eccipiente
    # scheda tecnica e stampa combinata
    st = client.get(f"/app/preparazioni/{res['id']}/scheda-tecnica").get_data(as_text=True)
    assert "SCHEDA TECNICA" in st and "Acido salicilico" in st and "Data limite di utilizzazione" in st
    both = client.get(f"/app/preparazioni/{res['id']}/stampe?foglio=1&scheda=1&auto=1").get_data(as_text=True)
    assert both.count('class="a4') == 2 and "window.print()" in both


def test_foglio_preparazione_senza_dati_lavorazione(app, client):
    """Preparazione vecchia/importata: nessuna riga lavorazioni -> il foglio si stampa con campi vuoti."""
    res = client.post("/api/preparazioni", json=payload(client), headers=H(client)).get_json()
    with app.app_context():
        import db
        conn = db.get_db()
        conn.execute("DELETE FROM lavorazioni WHERE preparazione_id=?", (res["id"],))
        conn.execute("UPDATE preparazioni SET prezzo_json=NULL, operazioni_json=NULL, contenitori_json=NULL WHERE id=?", (res["id"],))
        conn.commit()
    r = client.get(f"/app/preparazioni/{res['id']}/foglio")
    assert r.status_code == 200 and "Procedura Operativa n." in r.get_data(as_text=True)
    # si compilano dal foglio (pannello controlli)
    r = client.post(f"/app/preparazioni/{res['id']}/lavorazione", data={"csrf": T(client), "pulizia_locali": "NO", "esito": "non_conforme",
                                                                       "procedura": "9"})
    assert r.status_code == 302
    html = client.get(f"/app/preparazioni/{res['id']}/foglio").get_data(as_text=True)
    assert "Procedura Operativa n. 9" in html and re.search(r"NON CONFORME \[ <b>X</b> \]", html)
    assert client.get(f"/api/preparazioni/{res['id']}/lavorazione").get_json()["lavorazione"]["pulizia_locali"] == "NO"


def test_correzione_salva_controlli(app, client):
    res = client.post("/api/preparazioni", json=payload(client), headers=H(client)).get_json()
    p = payload(client, motivo="Errore di battitura", lavorazione={"procedura": "12", "esito": "conforme"})
    assert client.put(f"/api/preparazioni/{res['id']}", json=p, headers=H(client)).status_code == 200
    assert db_rows(app, "SELECT procedura FROM lavorazioni WHERE preparazione_id=?", (res["id"],))[0]["procedura"] == "12"


# ------------------------------------------------------------------ impostazioni

def test_impostazioni_e_default(app, client):
    assert client.get("/app/lavorazione").status_code == 200
    assert client.get("/app/lavorazione/anteprima").status_code == 200  # senza preparazioni: esempio
    r = client.post("/app/lavorazione", data={"csrf": T(client), "documento_n": "18", "versione": "5", "allegato_n": "2",
                                              "effettivo_dal": "01/01/05", "procedura_default": "6", "titolo": "Foglio di Lavorazione del Lotto",
                                              "sottotitolo": "(REGISTRO DELLE PREPARAZIONI)", "controlli": "controllo A\ncontrollo B",
                                              "piede": "Piede personalizzato", "def_pulizia_locali": "NO", "def_esito": "conforme",
                                              "sim_scarica_magazzino": "1", "sim_registra": "1", "sim_stampa_foglio": "1"})
    assert r.status_code == 302
    res = client.post("/api/preparazioni", json=payload(client), headers=H(client)).get_json()  # senza «lavorazione»: default
    lav = db_rows(app, "SELECT * FROM lavorazioni WHERE preparazione_id=?", (res["id"],))[0]
    assert lav["procedura"] == "6" and lav["pulizia_locali"] == "NO" and lav["esito"] == "conforme"
    html = client.get(f"/app/preparazioni/{res['id']}/foglio").get_data(as_text=True)
    for t in ("Documento n.18", "Versione 5", "ALLEGATO N.2", "Effettivo dal 01/01/05", "controllo B", "Piede personalizzato"):
        assert t in html
    ed = client.get("/app/preparazioni/nuova").get_data(as_text=True)
    assert 'id="sim-scarica-contenitori" >' in ed or 'id="sim-scarica-contenitori"  >' in ed  # tolta nelle impostazioni
    assert 'id="sim-stampa-scheda" >' in ed and 'id="btn-esegui"' in ed
    # sigla del preparatore
    uid = db_rows(app, "SELECT id FROM utenti WHERE email='f@farmacia.it'")[0]["id"]
    client.post("/app/lavorazione/sigle", data={"csrf": T(client), f"sigla_{uid}": "3100"})
    assert "3100" in client.get(f"/app/preparazioni/{res['id']}/foglio").get_data(as_text=True)


def test_collaboratore_non_modifica_impostazioni(app, client):
    with app.app_context():
        import db
        db.ex("UPDATE utenti SET ruolo='collaboratore' WHERE email='f@farmacia.it'")
    client.post("/app/lavorazione", data={"csrf": T(client), "documento_n": "99"})
    assert not db_rows(app, "SELECT * FROM impostazioni_lavorazione WHERE chiave='documento_n'")


# ------------------------------------------------------------------ flag di scarico

def test_flag_scarico_rispettati(app, client):
    cont = vasetto(client)
    g_sal, g_vas, g_cont = giac_sost(app, "Acido salicilico"), giac_sost(app, "Vaselina bianca"), giac_cont(client, cont["id"])
    p = payload(client, contenitori=[{"contenitore_id": cont["id"], "quantita": 1}], scarica_magazzino=False, scarica_contenitori=False)
    res = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()
    assert not res["bozza"] and "/" in res["numero"] and not res["numero"].startswith("BOZZA")
    assert giac_sost(app, "Acido salicilico") == g_sal and giac_sost(app, "Vaselina bianca") == g_vas
    assert giac_cont(client, cont["id"]) == g_cont
    # una correzione non scarica ciò che non era stato scaricato
    client.put(f"/api/preparazioni/{res['id']}", json=dict(p, motivo="Quantità errata"), headers=H(client))
    assert giac_sost(app, "Acido salicilico") == g_sal and giac_cont(client, cont["id"]) == g_cont
    # solo contenitori tolti: il magazzino si scarica, i contenitori no
    p2 = payload(client, contenitori=[{"contenitore_id": cont["id"], "quantita": 1}], scarica_contenitori=False)
    client.post("/api/preparazioni", json=p2, headers=H(client))
    assert abs(giac_sost(app, "Acido salicilico") - (g_sal - 5.5)) < 1e-9 and giac_cont(client, cont["id"]) == g_cont
    # default (nessun flag): scarica tutto come sempre
    client.post("/api/preparazioni", json=payload(client, contenitori=[{"contenitore_id": cont["id"], "quantita": 1}]), headers=H(client))
    assert giac_cont(client, cont["id"]) == g_cont - 1


# ------------------------------------------------------------------ bozza

def test_bozza_senza_numero_poi_registrazione(app, client):
    cont = vasetto(client)
    g_sal, g_cont = giac_sost(app, "Acido salicilico"), giac_cont(client, cont["id"])
    uff = client.post("/api/preparazioni", json=payload(client), headers=H(client)).get_json()
    g_sal -= 5.5
    p = payload(client, nome="Simulazione crema", contenitori=[{"contenitore_id": cont["id"], "quantita": 1}], registra=False)
    res = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()
    assert res["bozza"] and res["numero"].startswith("BOZZA")
    row = db_rows(app, "SELECT numero, stato FROM preparazioni WHERE id=?", (res["id"],))[0]
    assert row["numero"] < 0 and row["stato"] == "bozza"
    assert abs(giac_sost(app, "Acido salicilico") - g_sal) < 1e-9 and giac_cont(client, cont["id"]) == g_cont
    # seconda bozza: numero provvisorio diverso (vincolo UNIQUE rispettato)
    res2 = client.post("/api/preparazioni", json=dict(p, nome="Simulazione 2"), headers=H(client)).get_json()
    assert res2["numero"] != res["numero"]
    # fuori dal registro ufficiale e dai conteggi, visibile col filtro «Bozze»
    reg = client.get("/app/preparazioni").get_data(as_text=True)
    assert "Simulazione crema" not in reg and "Unguento salicilico" in reg
    assert "Simulazione crema" in client.get("/app/preparazioni?stato=bozza").get_data(as_text=True)
    assert "Simulazione crema" not in client.get("/app/preparazioni.csv").get_data(as_text=True)
    assert "SIMULAZIONE" in client.get(f"/app/preparazioni/{res['id']}/foglio").get_data(as_text=True)
    det = client.get(f"/app/preparazioni/{res['id']}").get_data(as_text=True)
    assert "Registra e scarica" in det
    # una bozza non si consegna
    client.post(f"/app/preparazioni/{res['id']}/stato", data={"csrf": T(client), "stato": "consegnata"})
    assert db_rows(app, "SELECT stato FROM preparazioni WHERE id=?", (res["id"],))[0]["stato"] == "bozza"
    # il numero ufficiale successivo non è stato consumato dalla bozza
    num_uff = db_rows(app, "SELECT numero FROM preparazioni WHERE id=?", (uff["id"],))[0]["numero"]
    r = client.post(f"/app/preparazioni/{res['id']}/registra", data={"csrf": T(client)})
    assert r.status_code == 302
    row = db_rows(app, "SELECT numero, anno, stato, data_preparazione FROM preparazioni WHERE id=?", (res["id"],))[0]
    assert row["numero"] == num_uff + 1 and row["stato"] == "allestita" and row["anno"] == date.today().year
    assert abs(giac_sost(app, "Acido salicilico") - (g_sal - 5.5)) < 1e-9 and giac_cont(client, cont["id"]) == g_cont - 1
    assert db_rows(app, "SELECT COUNT(*) n FROM etichette WHERE preparazione_id=?", (res["id"],))[0]["n"] == 2
    # registrare due volte non fa nulla
    client.post(f"/app/preparazioni/{res['id']}/registra", data={"csrf": T(client)})
    assert abs(giac_sost(app, "Acido salicilico") - (g_sal - 5.5)) < 1e-9
    assert "Simulazione crema" in client.get("/app/preparazioni").get_data(as_text=True)


# ------------------------------------------------------------------ sicurezza

def test_isolamento_tra_farmacie(app, client):
    res = client.post("/api/preparazioni", json=payload(client, registra=False), headers=H(client)).get_json()
    client.post("/app/lavorazione", data={"csrf": T(client), "documento_n": "18", "titolo": "X"})
    altro = registra(app.test_client(), "altra@farmacia.it")
    for u in (f"/app/preparazioni/{res['id']}/foglio", f"/app/preparazioni/{res['id']}/scheda-tecnica",
              f"/app/preparazioni/{res['id']}/stampe?foglio=1", f"/api/preparazioni/{res['id']}/lavorazione"):
        assert altro.get(u).status_code == 404
    assert altro.post(f"/app/preparazioni/{res['id']}/registra", data={"csrf": T(altro)}).status_code == 404
    assert altro.post(f"/app/preparazioni/{res['id']}/lavorazione", data={"csrf": T(altro), "procedura": "1"}).status_code == 404
    assert "Documento n.18" not in altro.get("/app/lavorazione/anteprima").get_data(as_text=True)
    # sigla di un utente di un'altra farmacia: non modificabile
    uid = db_rows(app, "SELECT id FROM utenti WHERE email='f@farmacia.it'")[0]["id"]
    altro.post("/app/lavorazione/sigle", data={"csrf": T(altro), f"sigla_{uid}": "HACK"})
    assert db_rows(app, "SELECT sigla FROM utenti WHERE id=?", (uid,))[0]["sigla"] is None
    assert db_rows(app, "SELECT stato FROM preparazioni WHERE id=?", (res["id"],))[0]["stato"] == "bozza"


def test_csrf(app, client):
    res = client.post("/api/preparazioni", json=payload(client, registra=False), headers=H(client)).get_json()
    assert client.post(f"/app/preparazioni/{res['id']}/registra").status_code == 400
    assert client.post(f"/app/preparazioni/{res['id']}/lavorazione", data={"procedura": "1"}).status_code == 400
    assert client.post("/app/lavorazione", data={"documento_n": "1"}).status_code == 400
    assert client.post("/app/lavorazione/sigle", data={"sigla_1": "x"}).status_code == 400
    assert client.post("/api/preparazioni", json=payload(client, registra=False)).status_code == 400
    assert db_rows(app, "SELECT stato FROM preparazioni WHERE id=?", (res["id"],))[0]["stato"] == "bozza"


# ------------------------------------------------------------------ costi extra «a scelta» (Configurazione prezzi) nell'editor

def test_costi_extra_editor(app, client):
    r = client.get("/api/lavorazione/costi-extra")
    assert r.status_code == 200
    ce = r.get_json()["costi_extra"]
    with app.app_context():
        import db
        fid_ = db.q("SELECT farmacia_id FROM utenti WHERE email='f@farmacia.it'", one=True)["farmacia_id"]
        cid = db.ex("INSERT INTO costi_extra (farmacia_id, descrizione, importo, modalita, attivo) VALUES (?,?,?,?,1)",
                    (fid_, "Consegna a domicilio", 2.5, "scelta"))
    ce = client.get("/api/lavorazione/costi-extra").get_json()["costi_extra"]
    assert any(c["id"] == cid and c["modalita"] == "scelta" for c in ce)
    senza = client.post("/api/prezzo", json=payload(client), headers=H(client)).get_json()
    con = client.post("/api/prezzo", json=payload(client, costi_extra=[cid]), headers=H(client)).get_json()
    assert con["extra"] - senza["extra"] == pytest.approx(2.5) and cid in con["costi_extra_scelti"]
    # isolamento: un'altra farmacia non vede il costo
    altro = registra(app.test_client(), "ce@farmacia.it")
    assert not any(c["id"] == cid for c in altro.get("/api/lavorazione/costi-extra").get_json()["costi_extra"])


def test_bozza_non_diventa_allestita_dal_cambio_stato(app, client):
    """Review: «allestita» dal cambio stato lasciava la bozza nel registro col numero provvisorio e senza scarico."""
    g_sal = giac_sost(app, "Acido salicilico")
    res = client.post("/api/preparazioni", json=payload(client, registra=False), headers=H(client)).get_json()
    client.post(f"/app/preparazioni/{res['id']}/stato", data={"csrf": T(client), "stato": "allestita"})
    row = db_rows(app, "SELECT numero, stato FROM preparazioni WHERE id=?", (res["id"],))[0]
    assert row["stato"] == "bozza" and row["numero"] < 0
    assert abs(giac_sost(app, "Acido salicilico") - g_sal) < 1e-9
    # annullare una bozza resta possibile
    client.post(f"/app/preparazioni/{res['id']}/stato", data={"csrf": T(client), "stato": "annullata", "motivo": "prova"})
    assert db_rows(app, "SELECT stato FROM preparazioni WHERE id=?", (res["id"],))[0]["stato"] == "annullata"
    assert abs(giac_sost(app, "Acido salicilico") - g_sal) < 1e-9
