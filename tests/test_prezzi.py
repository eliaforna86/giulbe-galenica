"""Test della Configurazione prezzi (v4): prezzi configurabili, stato esempio/confermato, altri costi, avviso."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import schema_prezzi as SP  # noqa: E402
import tariffa  # noqa: E402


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


def boot(c):
    return c.get("/api/bootstrap").get_json()


def forma(b, nome):
    return next(f for f in b["forme"] if f["nome"].startswith(nome))


def sost(b, nome):
    return next(s for s in b["sostanze"] if s["nome"] == nome)


def payload(b, **kw):
    p = {"tipo": "magistrale", "nome": "Unguento salicilico 5%", "forma_id": forma(b, "Unguento")["id"], "quantita": "100",
         "unita": "g", "uso": "esterno", "componenti": [{"nome": "Acido salicilico", "quantita": "5", "unita": "g"},
                                                         {"nome": "Vaselina bianca", "qb": True, "unita": "g"}],
         "posologia": "2 volte al giorno", "avvertenze": "Solo per uso esterno.", "paziente": "M. R.", "medico": "Dott. X",
         "validita_giorni": 90}
    p.update(kw)
    return p


def prezzo(c, p):
    r = c.post("/api/prezzo", json=p, headers=H(c))
    assert r.status_code == 200
    return r.get_json()


def salva(c, voci, nota=None):
    return c.post("/api/prezzi/salva", json={"voci": voci, "nota": nota}, headers=H(c))


def motore_classico(app):
    """Fissa il motore tariffa su 'classico' per le farmacie del test (default prodotto = tn2017)."""
    with app.app_context():
        conn = A.db.get_db()
        for r in conn.execute("SELECT id FROM farmacie").fetchall():
            conn.execute("INSERT INTO parametri (farmacia_id, chiave, valore) VALUES (?,'motore_tariffa','classico') "
                         "ON CONFLICT(farmacia_id, chiave) DO UPDATE SET valore='classico'", (r["id"],))
        conn.commit()


def rows(app, sql, args=()):
    with app.app_context():
        return [dict(r) for r in A.db.get_db().execute(sql, args).fetchall()]


def verifica(c, p):
    return c.post("/api/avvisi/verifica", json=p, headers=H(c)).get_json()


def codici(res):
    return {a["codice"] for a in res["avvisi"]}


def operatore(app, client, ruolo="collaboratore", email="carlo@f.it"):
    client.post("/app/operatori", data={"csrf": H(client)["X-CSRF-Token"], "nome": "Carlo Coll", "email": email, "ruolo": ruolo})
    pwd = client.get("/app/impostazioni").data.decode().split("Password temporanea da comunicare: ")[1].split(" ")[0]
    c2 = app.test_client()
    assert c2.post("/accedi", data={"csrf": csrf(c2), "email": email, "password": pwd}).status_code == 302
    return c2


# ------------------------------------------------------------------ seed e stato

def test_seed_prezzi_di_esempio_e_pagina(app, client):
    for tab in ("sostanze", "contenitori", "forme", "supplementi", "operazioni_tecnologiche"):
        stati = {r["prezzo_stato"] for r in rows(app, f"SELECT prezzo_stato FROM {tab}")}
        assert stati == {"esempio"}, tab
    extra = rows(app, "SELECT * FROM costi_extra")
    assert len(extra) == 2 and all(e["prezzo_stato"] == "esempio" for e in extra)
    # i costi di esempio non cambiano i prezzi: «sempre» disattivato, l'altro solo «a scelta»
    assert {(e["modalita"], e["attivo"]) for e in extra} == {("sempre", 0), ("scelta", 1)}
    html = client.get("/app/prezzi").data.decode()
    assert "Configurazione <em>prezzi</em>" in html and "Esempio — non ufficiale, da sostituire" in html
    assert "prezzi sono ancora di esempio" in html and "Acido salicilico" in html
    assert "valori di esempio" in client.get("/app").data.decode()  # banner
    assert "Configurazione prezzi" in client.get("/app/tariffa").data.decode()


def test_risultato_espone_prezzi_esempio(client):
    b = boot(client)
    res = prezzo(client, payload(b))
    tipi = {(e["tipo"], e["nome"]) for e in res["prezzi_esempio"]}
    assert ("sostanza", "Acido salicilico") in tipi and ("sostanza", "Vaselina bianca") in tipi
    assert any(t == "forma" for t, _ in tipi)
    assert res["extra"] == 0 and not res["costi_extra"]


# ------------------------------------------------------------------ modifica prezzo → nuovo calcolo

def test_modifica_prezzo_sostanza_usata_nei_nuovi_calcoli(app, client):
    b = boot(client)
    p = payload(b)
    prima = prezzo(client, p)
    s = sost(b, "Acido salicilico")
    r = salva(client, [{"tipo": "sostanza", "id": s["id"], "valori": {"prezzo_grammo": "1,25"}}], nota="Listino marzo")
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["modificati"] == 1
    dopo = prezzo(client, payload(b))
    riga = next(x for x in dopo["righe"] if x["voce"] == "Acido salicilico")
    assert riga["importo"] == pytest.approx(5 * 1.25)
    assert dopo["materie"] == pytest.approx(prima["materie"] - 5 * s["prezzo_grammo"] + 6.25, abs=0.01)
    assert dopo["totale"] > prima["totale"]
    assert "Acido salicilico" not in {e["nome"] for e in dopo["prezzi_esempio"]}
    row = rows(app, "SELECT prezzo_grammo, prezzo_stato, prezzo_conferma FROM sostanze WHERE id=?", (s["id"],))[0]
    assert row["prezzo_grammo"] == 1.25 and row["prezzo_stato"] == "confermato" and row["prezzo_conferma"]
    v = rows(app, "SELECT * FROM versioni_dati WHERE tipo='prezzi'")
    assert len(v) == 1 and v[0]["note"] == "Listino marzo"
    snap = json.loads(v[0]["snapshot_json"])["voci"][0]
    assert snap["valori"]["prezzo_grammo"] == s["prezzo_grammo"] and snap["prezzo_stato"] == "esempio"
    au = rows(app, "SELECT * FROM audit WHERE azione='prezzi aggiornati'")
    assert au and "Acido salicilico" in au[0]["dettagli"]


def test_contenitore_onorario_supplemento_operazione(app, client):
    motore_classico(app)
    b = boot(client)
    f = forma(b, "Unguento")
    mb = client.get("/api/magazzino/bootstrap").get_json()
    cont, op = mb["contenitori"][0], mb["operazioni"][0]
    supp = next(s for s in b["supplementi"] if s["codice"] == "URG")
    r = salva(client, [
        {"tipo": "contenitore", "id": cont["id"], "valori": {"prezzo": "2,00"}},
        {"tipo": "forma", "id": f["id"], "valori": {"onorario_base": "15", "incremento": "2,5", "recipiente": "0"}},
        {"tipo": "supplemento", "id": supp["id"], "valori": {"importo": "5"}},
        {"tipo": "operazione", "id": op["id"], "valori": {"onorario": "1,5"}},
    ])
    assert r.status_code == 200, r.get_json()
    res = prezzo(client, payload(b, quantita="200", contenitori=[{"contenitore_id": cont["id"], "quantita": 1}],
                                 operazioni=[op["id"]], supplementi_manuali=["URG"]))
    assert res["onorario"] == pytest.approx(15 + 2 * 2.5)
    assert res["recipiente"] == pytest.approx(2.0)
    assert res["supplementi"] == pytest.approx(5.0)
    assert res["operazioni"] == pytest.approx(1.5)
    tipi = {e["tipo"] for e in res["prezzi_esempio"]}
    assert not tipi & {"forma", "contenitore", "supplemento", "operazione"}


def test_valori_non_validi_rifiutati(app, client):
    b = boot(client)
    s = sost(b, "Urea")
    for bad in ("-1", "abc", "1e400", "NaN"):
        r = salva(client, [{"tipo": "sostanza", "id": s["id"], "valori": {"prezzo_grammo": bad}}])
        assert r.status_code == 422, bad
    assert salva(client, [{"tipo": "tabella_finta", "id": 1, "valori": {"x": 1}}]).status_code == 422
    # campo non di prezzo ignorato (nessuna scrittura di colonne arbitrarie)
    r = salva(client, [{"tipo": "sostanza", "id": s["id"], "valori": {"nome": "Hack", "prezzo_grammo": "0,05"}}])
    assert r.status_code == 200
    assert rows(app, "SELECT nome FROM sostanze WHERE id=?", (s["id"],))[0]["nome"] == "Urea"


def test_preparazioni_salvate_non_cambiano_finche_non_ritariffate(app, client):
    motore_classico(app)
    b = boot(client)
    r = client.post("/api/preparazioni", json=payload(b), headers=H(client))
    assert r.status_code == 200, r.get_json()
    pid = r.get_json()["id"]
    tot0 = rows(app, "SELECT prezzo_totale FROM preparazioni WHERE id=?", (pid,))[0]["prezzo_totale"]
    s = sost(b, "Acido salicilico")
    assert salva(client, [{"tipo": "sostanza", "id": s["id"], "valori": {"prezzo_grammo": "2"}}]).status_code == 200
    assert rows(app, "SELECT prezzo_totale FROM preparazioni WHERE id=?", (pid,))[0]["prezzo_totale"] == tot0
    client.post(f"/app/preparazioni/{pid}/ritariffa", data={"csrf": H(client)["X-CSRF-Token"]})
    tot1 = rows(app, "SELECT prezzo_totale FROM preparazioni WHERE id=?", (pid,))[0]["prezzo_totale"]
    assert tot1 == pytest.approx(tot0 + 5 * (2 - s["prezzo_grammo"]), abs=0.02)


# ------------------------------------------------------------------ altri costi

def nuovo_costo(c, **kw):
    d = {"descrizione": "Costo test", "importo": "1,50", "modalita": "sempre", "forme": [], "attivo": True}
    d.update(kw)
    return c.post("/api/prezzi/extra", json=d, headers=H(c))


def test_costo_extra_sempre(app, client):
    motore_classico(app)
    b = boot(client)
    prima = prezzo(client, payload(b))
    r = nuovo_costo(client, descrizione="Materiale monouso", importo="0,80")
    assert r.status_code == 200, r.get_json()
    dopo = prezzo(client, payload(b))
    assert dopo["extra"] == pytest.approx(0.8)
    assert dopo["totale"] == pytest.approx(prima["totale"] + 0.8, abs=0.011)
    riga = next(x for x in dopo["righe"] if x["tipo"] == "extra")
    assert riga["voce"] == "Altri costi" and riga["dettaglio"] == "Materiale monouso"
    # ordine delle righe: materie, onorario, ..., altri costi in fondo
    assert dopo["righe"][-1]["tipo"] == "extra" and dopo["righe"][0]["tipo"] == "materia"
    # disattivato → non entra
    cid = r.get_json()["id"]
    assert nuovo_costo(client, id=cid, descrizione="Materiale monouso", importo="0,80", attivo=False).status_code == 200
    assert prezzo(client, payload(b))["extra"] == 0
    assert rows(app, "SELECT COUNT(*) n FROM audit WHERE entita='costo_extra'")[0]["n"] == 2


def test_costo_extra_per_forma(client):
    b = boot(client)
    ung, crm = forma(b, "Unguento"), forma(b, "Crema")
    assert nuovo_costo(client, modalita="forme", forme=[]).status_code == 422  # serve almeno una forma
    assert nuovo_costo(client, modalita="forme", forme=[crm["id"]], importo="2").status_code == 200
    assert prezzo(client, payload(b))["extra"] == 0
    assert prezzo(client, payload(b, forma_id=crm["id"]))["extra"] == pytest.approx(2)


def test_costo_extra_a_scelta_e_ritariffa(app, client):
    b = boot(client)
    cid = nuovo_costo(client, modalita="scelta", importo="3", descrizione="Consegna urgente").get_json()["id"]
    assert prezzo(client, payload(b))["extra"] == 0
    res = prezzo(client, payload(b, costi_extra=[cid]))
    assert res["extra"] == pytest.approx(3) and res["costi_extra_scelti"] == [cid]
    # id di un'altra natura / non numerici ignorati
    assert prezzo(client, payload(b, costi_extra=["x", None, {"id": cid}]))["extra"] == pytest.approx(3)
    pid = client.post("/api/preparazioni", json=payload(b, costi_extra=[cid]), headers=H(client)).get_json()["id"]
    tot0 = rows(app, "SELECT prezzo_totale FROM preparazioni WHERE id=?", (pid,))[0]["prezzo_totale"]
    client.post(f"/app/preparazioni/{pid}/ritariffa", data={"csrf": H(client)["X-CSRF-Token"]})
    pj = json.loads(rows(app, "SELECT prezzo_json FROM preparazioni WHERE id=?", (pid,))[0]["prezzo_json"])
    assert pj["extra"] == pytest.approx(3) and pj["totale"] == tot0  # il costo scelto resta nella ri-tariffazione


def test_costo_extra_elimina_e_validazione(client):
    assert nuovo_costo(client, descrizione="").status_code == 422
    assert nuovo_costo(client, importo="-3").status_code == 422
    assert nuovo_costo(client, modalita="boh").status_code == 422
    cid = nuovo_costo(client).get_json()["id"]
    assert client.post(f"/api/prezzi/extra/{cid}/elimina", json={}, headers=H(client)).status_code == 200
    assert prezzo(client, payload(boot(client)))["extra"] == 0


# ------------------------------------------------------------------ stato esempio / confermato

def test_conferma_e_trigger(app, client):
    b = boot(client)
    s = sost(b, "Urea")
    voci = [{"tipo": "sostanza", "id": s["id"]}]
    r = client.post("/api/prezzi/conferma", json={"voci": voci}, headers=H(client))
    assert r.status_code == 200 and r.get_json()["confermati"] == 1
    row = rows(app, "SELECT prezzo_grammo, prezzo_stato FROM sostanze WHERE id=?", (s["id"],))[0]
    assert row["prezzo_stato"] == "confermato" and row["prezzo_grammo"] == s["prezzo_grammo"]  # valore invariato
    assert client.post("/api/prezzi/conferma", json={"voci": voci}, headers=H(client)).get_json()["confermati"] == 0
    # modifica da un'altra schermata (scheda sostanza): il trigger rende confermato il prezzo cambiato
    m = sost(b, "Mentolo")
    t = H(client)["X-CSRF-Token"]
    client.post(f"/app/sostanze/{m['id']}", data={"csrf": t, "nome": "Mentolo", "prezzo_grammo": "0,2", "unita": "g"})
    assert rows(app, "SELECT prezzo_stato FROM sostanze WHERE id=?", (m["id"],))[0]["prezzo_stato"] == "confermato"
    # stesso valore riscritto (es. salvataggio tariffa senza modifiche): resta esempio
    f = forma(b, "Crema")
    client.post("/app/tariffa", data={"csrf": t, f"f{f['id']}_nome": f["nome"], f"f{f['id']}_unita": f["unita"],
                                      f"f{f['id']}_qb": "100", f"f{f['id']}_ob": "9,00", f"f{f['id']}_qi": "50",
                                      f"f{f['id']}_inc": "1,50", f"f{f['id']}_rec": "1,10", f"f{f['id']}_val": "30"})
    assert rows(app, "SELECT prezzo_stato FROM forme WHERE id=?", (f["id"],))[0]["prezzo_stato"] == "esempio"


def test_conferma_tutto_spegne_banner_e_avviso(app, client):
    b = boot(client)
    assert "prezzo_esempio" in codici(verifica(client, payload(b)))
    a = next(x for x in verifica(client, payload(b))["avvisi"] if x["codice"] == "prezzo_esempio")
    assert a["livello"] == "attenzione" and not a["bloccante"] and a["azione"]["url"].startswith("/app/prezzi")
    voci = []
    for tipo, tab in (("sostanza", "sostanze"), ("contenitore", "contenitori"), ("forma", "forme"), ("supplemento", "supplementi"),
                      ("operazione", "operazioni_tecnologiche"), ("extra", "costi_extra")):
        voci += [{"tipo": tipo, "id": r["id"]} for r in rows(app, f"SELECT id FROM {tab}")]
    r = client.post("/api/prezzi/conferma", json={"voci": voci}, headers=H(client)).get_json()
    assert r["esempio"]["totale"] == 0
    assert "prezzo_esempio" not in codici(verifica(client, payload(b)))
    html = client.get("/app").data.decode()
    assert "valori di esempio" not in html and "dati dimostrativi" not in html
    assert boot(client)["parametri"]["dati_demo"] == "0"
    assert "Tutti i prezzi sono confermati" in client.get("/app/prezzi").data.decode()


def test_regola_avviso_disattivabile(client):
    b = boot(client)
    import schema_avvisi_stampa as S
    t = H(client)["X-CSRF-Token"]
    form = {"csrf": t}
    for codice, *_r, liv in S.REGOLE:
        if codice != "prezzo_esempio":
            form[f"{codice}_attiva"] = "1"
        form[f"{codice}_livello"] = liv
    client.post("/app/avvisi/regole", data=form)
    assert "prezzo_esempio" not in codici(verifica(client, payload(b)))
    # non bloccante: la preparazione si salva anche con valori di esempio
    client.post("/app/avvisi/regole/default", data={"csrf": t})
    assert client.post("/api/preparazioni", json=payload(b), headers=H(client)).status_code == 200


def test_avviso_in_stampa_da_prezzo_salvato(client):
    b = boot(client)
    pid = client.post("/api/preparazioni", json=payload(b), headers=H(client)).get_json()["id"]
    assert "prezzo_esempio" in codici(client.post("/api/avvisi/verifica", json={"prep_id": pid}, headers=H(client)).get_json())


def test_ripristino_versione(app, client):
    b = boot(client)
    s = sost(b, "Urea")
    salva(client, [{"tipo": "sostanza", "id": s["id"], "valori": {"prezzo_grammo": "9"}}])
    vid = rows(app, "SELECT id FROM versioni_dati WHERE tipo='prezzi'")[0]["id"]
    r = client.post(f"/app/prezzi/versioni/{vid}/ripristina", data={"csrf": H(client)["X-CSRF-Token"]})
    assert r.status_code == 302
    row = rows(app, "SELECT prezzo_grammo, prezzo_stato FROM sostanze WHERE id=?", (s["id"],))[0]
    assert row["prezzo_grammo"] == s["prezzo_grammo"] and row["prezzo_stato"] == "esempio"
    assert len(rows(app, "SELECT id FROM versioni_dati WHERE tipo='prezzi'")) == 2  # lo stato prima del ripristino è conservato
    assert "Ripristina valori precedenti" in client.get("/app/tariffa").data.decode()


# ------------------------------------------------------------------ permessi, isolamento, CSRF

def test_solo_titolare_modifica(app, client):
    b = boot(client)
    s = sost(b, "Urea")
    for ruolo, email in (("collaboratore", "c@f.it"), ("farmacista", "f@f.it")):
        c2 = operatore(app, client, ruolo, email)
        html = c2.get("/app/prezzi").data.decode()
        assert "Sola lettura" in html and "Salva prezzi" not in html
        assert salva(c2, [{"tipo": "sostanza", "id": s["id"], "valori": {"prezzo_grammo": "5"}}]).status_code == 403
        assert c2.post("/api/prezzi/conferma", json={"voci": [{"tipo": "sostanza", "id": s["id"]}]}, headers=H(c2)).status_code == 403
        assert nuovo_costo(c2).status_code == 403
        vid = 1
        assert c2.post(f"/app/prezzi/versioni/{vid}/ripristina", data={"csrf": H(c2)["X-CSRF-Token"]}).status_code == 302
    assert rows(app, "SELECT prezzo_grammo FROM sostanze WHERE id=?", (s["id"],))[0]["prezzo_grammo"] == s["prezzo_grammo"]


def test_isolamento_tra_farmacie(app, client):
    b1 = boot(client)
    s1 = sost(b1, "Urea")
    cid1 = nuovo_costo(client, importo="4").get_json()["id"]
    c2 = registra(app.test_client(), "altra@farmacia.it", "Farmacia Due")
    assert salva(c2, [{"tipo": "sostanza", "id": s1["id"], "valori": {"prezzo_grammo": "99"}}]).status_code == 422
    assert c2.post("/api/prezzi/conferma", json={"voci": [{"tipo": "sostanza", "id": s1["id"]}]}, headers=H(c2)).get_json()["confermati"] == 0
    assert nuovo_costo(c2, id=cid1, importo="0").status_code == 404
    assert c2.post(f"/api/prezzi/extra/{cid1}/elimina", json={}, headers=H(c2)).status_code == 404
    assert c2.post("/api/prezzi/extra", json={"descrizione": "x", "importo": "1", "modalita": "forme",
                                              "forme": [forma(b1, "Crema")["id"]]}, headers=H(c2)).status_code == 422
    # il costo «sempre» della farmacia 1 non entra nei prezzi della farmacia 2
    assert prezzo(c2, payload(boot(c2)))["extra"] == 0
    assert prezzo(client, payload(b1))["extra"] == pytest.approx(4)
    vid = rows(app, "SELECT id FROM versioni_dati WHERE tipo='prezzi'")
    assert not vid  # nessuna versione: la creazione di costi non è un cambio di prezzo esistente
    salva(client, [{"tipo": "sostanza", "id": s1["id"], "valori": {"prezzo_grammo": "1"}}])
    vid = rows(app, "SELECT id FROM versioni_dati WHERE tipo='prezzi'")[0]["id"]
    assert c2.post(f"/app/prezzi/versioni/{vid}/ripristina", data={"csrf": H(c2)["X-CSRF-Token"]}).status_code == 404
    assert "Urea" in c2.get("/app/prezzi").data.decode()
    assert rows(app, "SELECT prezzo_grammo FROM sostanze WHERE id=?", (s1["id"],))[0]["prezzo_grammo"] == 1


def test_csrf_richiesto(client):
    s = sost(boot(client), "Urea")
    r = client.post("/api/prezzi/salva", json={"voci": [{"tipo": "sostanza", "id": s["id"], "valori": {"prezzo_grammo": "5"}}]})
    assert r.status_code == 400
    assert client.post("/api/prezzi/extra", json={"descrizione": "x", "importo": "1", "modalita": "sempre"}).status_code == 400
    assert client.post("/app/prezzi/versioni/1/ripristina", data={}).status_code == 400


# ------------------------------------------------------------------ migrazione

def test_backfill_idempotente_e_farmacie_esistenti(app, client):
    b = boot(client)
    s = sost(b, "Urea")
    f = forma(b, "Crema")
    with app.app_context():
        conn = A.db.get_db()
        # simula una farmacia di produzione precedente alla v4: colonne con DEFAULT 'confermato', nessun flag, nessun costo
        for tab in ("sostanze", "contenitori", "forme", "supplementi", "operazioni_tecnologiche"):
            conn.execute(f"UPDATE {tab} SET prezzo_stato='confermato'")
        conn.execute("DELETE FROM costi_extra")
        conn.execute("DELETE FROM parametri WHERE chiave=?", (SP.FLAG_INIT,))
        conn.execute("UPDATE sostanze SET prezzo_grammo=0.5, fonte='manuale' WHERE id=?", (s["id"],))  # modificata a mano
        conn.execute("UPDATE forme SET onorario_base=12 WHERE id=?", (f["id"],))  # onorario cambiato
        conn.commit()
        SP.backfill(conn)
        SP.backfill(conn)
        conn.commit()
        st = {r["nome"]: r["prezzo_stato"] for r in conn.execute("SELECT nome, prezzo_stato FROM sostanze")}
        assert st["Urea"] == "confermato" and st["Acido salicilico"] == "esempio"
        fo = {r["id"]: r["prezzo_stato"] for r in conn.execute("SELECT id, prezzo_stato FROM forme")}
        assert fo[f["id"]] == "confermato" and list(fo.values()).count("esempio") == len(fo) - 1
        assert conn.execute("SELECT COUNT(*) n FROM costi_extra").fetchone()["n"] == 2
        assert conn.execute("SELECT COUNT(*) n FROM parametri WHERE chiave=?", (SP.FLAG_INIT,)).fetchone()["n"] == 1
        # una volta inizializzata, il backfill non tocca più gli stati
        conn.execute("UPDATE sostanze SET prezzo_stato='confermato'")
        SP.backfill(conn)
        assert conn.execute("SELECT COUNT(*) n FROM sostanze WHERE prezzo_stato='esempio'").fetchone()["n"] == 0
        # tariffa già dichiarata verificata (dati_demo=0): onorari e supplementi restano confermati
        conn.execute("UPDATE forme SET prezzo_stato='confermato'")
        conn.execute("DELETE FROM parametri WHERE chiave=?", (SP.FLAG_INIT,))
        conn.execute("UPDATE parametri SET valore='0' WHERE chiave='dati_demo'")
        SP.backfill(conn)
        assert conn.execute("SELECT COUNT(*) n FROM forme WHERE prezzo_stato='esempio'").fetchone()["n"] == 0
        conn.commit()
    # ri-avvio completo dell'app sullo stesso database: init_db idempotente
    A.create_app({"DATABASE": app.config["DATABASE"], "TMP_DIR": app.config["TMP_DIR"], "TESTING": True})
    assert rows(app, "SELECT COUNT(*) n FROM costi_extra")[0]["n"] == 2


def test_tariffa_calcola_retrocompatibile():
    s = {1: {"id": 1, "nome": "X", "prezzo_grammo": 1.0, "unita": "g"}, "x": {"id": 1, "nome": "X", "prezzo_grammo": 1.0, "unita": "g"}}
    forma_ = {"id": 7, "nome": "Crema", "unita": "g", "onorario_base": 10, "quantita_base": 100, "quantita_incremento": 0,
              "incremento": 0, "recipiente": 1}
    r = tariffa.calcola({"quantita": 100, "unita": "g"}, [{"nome": "X", "quantita": 2, "unita": "g"}], s, forma_, [], {"iva": "10", "motore_tariffa": "classico"})
    assert r.totale == 13 and r.extra == 0 and r.prezzi_esempio == []
    ce = [{"id": 1, "descrizione": "A", "importo": 1, "modalita": "sempre"},
          {"id": 2, "descrizione": "B", "importo": 2, "modalita": "forme", "forme": [7]},
          {"id": 3, "descrizione": "C", "importo": 4, "modalita": "forme", "forme": [8]},
          {"id": 4, "descrizione": "D", "importo": 8, "modalita": "scelta", "prezzo_stato": "esempio"}]
    r = tariffa.calcola({"quantita": 100, "unita": "g", "costi_extra": [4]}, [{"nome": "X", "quantita": 2, "unita": "g"}], s, forma_, [],
                        {"iva": "10", "motore_tariffa": "classico"}, costi_extra=ce)
    assert r.extra == 11 and r.totale == 24
    assert r.prezzi_esempio == [{"tipo": "extra", "id": 4, "nome": "D"}]
