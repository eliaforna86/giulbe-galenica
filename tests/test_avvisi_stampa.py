"""Test avvisi di compilazione, sostanze dopanti e stampa su foglio A4 a griglia."""
import io
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import schema_avvisi_stampa as S  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    return A.create_app({"DATABASE": str(tmp_path / "t.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})


def csrf(c):
    c.get("/accedi")
    with c.session_transaction() as s:
        return s["csrf"]


def register(c, email="titolare@farmacia.it", farmacia="Farmacia Test"):
    t = csrf(c)
    r = c.post("/registrati", data={"csrf": t, "farmacia": farmacia, "nome": "Anna Test", "email": email,
                                    "password": "Password1234", "privacy": "1", "citta": "Roma"})
    assert r.status_code == 302
    return c


@pytest.fixture()
def client(app):
    return register(app.test_client())


def H(c):
    with c.session_transaction() as s:
        return {"X-CSRF-Token": s["csrf"]}


def boot(c):
    return c.get("/api/bootstrap").get_json()


def forma(b, nome):
    return next(f for f in b["forme"] if f["nome"].startswith(nome))


def payload(b, **kw):
    p = {"tipo": "magistrale", "nome": "Unguento salicilico 5%", "forma_id": forma(b, "Unguento")["id"], "quantita": "100",
         "unita": "g", "uso": "esterno", "componenti": [{"nome": "Acido salicilico", "quantita": "5", "unita": "g"},
                                                        {"nome": "Vaselina bianca", "qb": True, "unita": "g"}],
         "posologia": "2 volte al giorno", "avvertenze": "Solo per uso esterno.", "paziente": "M. R.", "medico": "Dott. X",
         "validita_giorni": 90}
    p.update(kw)
    return p


def verifica(c, p):
    r = c.post("/api/avvisi/verifica", json=p, headers=H(c))
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def codici(res):
    return {a["codice"] for a in res["avvisi"]}


def capsule_furosemide(b, **kw):
    p = payload(b, nome="Furosemide 10 mg capsule", forma_id=forma(b, "Capsule")["id"], quantita="30", unita="cps", uso="interno",
                componenti=[{"nome": "Furosemide", "quantita": "300", "unita": "mg"},
                            {"nome": "Cellulosa microcristallina", "quantita": "3", "unita": "g"}],
                posologia="1 capsula al mattino", avvertenze="")
    p.update(kw)
    return p


# ------------------------------------------------------------------ regole

def test_preparazione_completa_senza_avvisi_gravi(client):
    res = verifica(client, payload(boot(client)))
    assert not res["bloccante"]
    assert not codici(res) & {"paziente_mancante", "medico_mancante", "somma_eccede", "qb_senza_totale", "doping_frase"}


def test_regole_base(client):
    b = boot(client)
    res = verifica(client, payload(b, paziente="", medico="", nome="", forma_id=None, validita_giorni="", scadenza=""))
    c = codici(res)
    assert {"paziente_mancante", "medico_mancante", "nome_mancante", "forma_mancante", "scadenza_mancante"} <= c
    liv = {a["codice"]: a for a in res["avvisi"]}
    assert liv["paziente_mancante"]["livello"] == "attenzione" and not liv["paziente_mancante"]["bloccante"]
    assert liv["paziente_mancante"]["campo"] == "paziente"
    # officinale: niente paziente/medico
    assert not codici(verifica(client, payload(b, tipo="officinale", paziente="", medico=""))) & {"paziente_mancante", "medico_mancante"}


def test_posologia_uso_interno_e_sostanza_sconosciuta(client):
    b = boot(client)
    res = verifica(client, payload(b, uso="interno", posologia="", componenti=[{"nome": "Sostanza inventata", "quantita": "5"},
                                                                             {"nome": "Vaselina bianca", "qb": True}]))
    assert {"posologia_mancante", "sostanza_sconosciuta"} <= codici(res)


def test_somma_e_qb_gravi(client):
    b = boot(client)
    res = verifica(client, payload(b, componenti=[{"nome": "Acido salicilico", "quantita": "60", "unita": "g"},
                                                  {"nome": "Urea", "quantita": "50", "unita": "g"}]))
    assert "somma_eccede" in codici(res) and res["bloccante"]
    # conversione: 500 mg + 50% = 50,5 g su 100 g → ok
    res = verifica(client, payload(b, componenti=[{"nome": "Acido salicilico", "quantita": "500", "unita": "mg"},
                                                  {"nome": "Urea", "quantita": "50", "unita": "%"}]))
    assert "somma_eccede" not in codici(res)
    res = verifica(client, payload(b, quantita=""))
    assert "qb_senza_totale" in codici(res) and res["bloccante"]


def test_sterile_grave(client):
    b = boot(client)
    res = verifica(client, payload(b, forma_id=forma(b, "Colli")["id"], uso="oftalmico", quantita="10", unita="ml",
                                   componenti=[{"nome": "Acqua depurata", "quantita": "10", "unita": "ml"}]))
    a = next(x for x in res["avvisi"] if x["codice"] == "sterile")
    assert a["livello"] == "grave" and a["bloccante"]


def test_giacenza_e_lotti_scaduti(client, app):
    b = boot(client)
    res = verifica(client, payload(b, componenti=[{"nome": "Acido salicilico", "quantita": "600", "unita": "g"}], quantita="1000"))
    assert "giacenza_insufficiente" in codici(res)  # lotto demo: 250 g
    with app.app_context():
        conn = A.db.get_db()
        sid = conn.execute("SELECT id FROM sostanze WHERE nome='Urea'").fetchone()["id"]
        conn.execute("INSERT INTO lotti (farmacia_id, sostanza_id, lotto, scadenza, quantita_iniziale, quantita_residua) "
                     "VALUES (1, ?, 'SCAD1', '2020-01-01', 100, 100)", (sid,))
        conn.commit()
    res = verifica(client, payload(b, componenti=[{"nome": "Urea", "quantita": "10", "unita": "g"},
                                                  {"nome": "Vaselina bianca", "qb": True}]))
    assert "lotto_scaduto" in codici(res)


def test_stupefacente_e_pericolose(client):
    b = boot(client)
    res = verifica(client, payload(b, avvertenze="", ricetta="", componenti=[
        {"nome": "Sostanza stupefacente di esempio", "quantita": "1", "unita": "g"},
        {"nome": "Vaselina bianca", "qb": True}]))
    c = codici(res)
    assert "stupefacente" in c and "pericolose_frase" in c
    per = next(a for a in res["avvisi"] if a["codice"] == "pericolose_frase")
    assert per["azione"]["tipo"] == "aggiungi_testo" and per["azione"]["testo"]


# ------------------------------------------------------------------ doping

def test_lista_base_dopanti_seed(client, app):
    with app.app_context():
        rows = {r["nome"]: r for r in A.db.get_db().execute("SELECT nome, dopante, dopante_condizione FROM sostanze")}
    assert rows["Furosemide"]["dopante"] == 1 and rows["Furosemide"]["dopante_condizione"] == ""
    assert rows["Spironolattone"]["dopante"] == 1
    assert rows["Betametasone valerato"]["dopante"] == 1 and rows["Betametasone valerato"]["dopante_condizione"] == "sistemico"
    assert rows["Finasteride"]["dopante"] == 0  # non più nella lista
    assert rows["Minoxidil"]["dopante"] == 0


def test_doping_grave_e_frase(client):
    b = boot(client)
    res = verifica(client, capsule_furosemide(b))
    a = next(x for x in res["avvisi"] if x["codice"] == "doping_frase")
    assert a["livello"] == "grave" and a["bloccante"] and a["azione"]["testo"] == S.FRASE_DOPING_DEFAULT
    # server: rifiuta il salvataggio senza frase
    r = client.post("/api/preparazioni", json=capsule_furosemide(b), headers=H(client))
    assert r.status_code == 422 and r.get_json()["bloccante"]
    # con la frase passa
    r = client.post("/api/preparazioni", json=capsule_furosemide(b, avvertenze="Attenzione. " + S.FRASE_DOPING_DEFAULT),
                    headers=H(client))
    assert r.status_code == 200, r.get_data(as_text=True)


def test_corticosteroide_topico_non_doping(client):
    b = boot(client)
    p = payload(b, componenti=[{"nome": "Betametasone valerato", "quantita": "0.1", "unita": "g"},
                               {"nome": "Vaselina bianca", "qb": True}])
    assert "doping_frase" not in codici(verifica(client, p))
    assert "doping_frase" in codici(verifica(client, {**p, "uso": "interno"}))


def test_frase_doping_configurabile(client):
    b = boot(client)
    t = csrf(client)
    assert client.post("/app/avvisi/frasi", data={"csrf": t, "frase_doping": "FRASE DOPING PERSONALIZZATA", "frase_pericolose": ""}
                       ).status_code == 302
    res = verifica(client, capsule_furosemide(b, avvertenze="frase doping personalizzata"))
    assert "doping_frase" not in codici(res)


def test_registro_simbolo_e_filtro_doping(client):
    b = boot(client)
    client.post("/api/preparazioni", json=capsule_furosemide(b, avvertenze=S.FRASE_DOPING_DEFAULT), headers=H(client))
    client.post("/api/preparazioni", json=payload(b, nome="Unguento normale"), headers=H(client))
    html = client.get("/app/preparazioni").get_data(as_text=True)
    assert "Furosemide 10 mg capsule" in html and "doping</span>" in html
    html = client.get("/app/preparazioni?doping=1").get_data(as_text=True)
    assert "Furosemide 10 mg capsule" in html and "Unguento normale" not in html


def test_gestione_dopanti_csv_e_ruoli(client, app):
    t = csrf(client)
    csvdata = "nome;CAS\nMinoxidil;\nSostanza inesistente;\n;38304-91-5\n"
    r = client.post("/app/avvisi/dopanti/csv", data={"csrf": t, "file": (io.BytesIO(csvdata.encode()), "d.csv")},
                    content_type="multipart/form-data")
    assert r.status_code == 302
    with app.app_context():
        conn = A.db.get_db()
        assert conn.execute("SELECT dopante FROM sostanze WHERE nome='Minoxidil'").fetchone()["dopante"] == 1
        sid = conn.execute("SELECT id FROM sostanze WHERE nome='Furosemide'").fetchone()["id"]
    r = client.post("/app/avvisi/dopanti", data={"csrf": t, "sostanza_id": sid, "azione": "togli"})
    assert r.status_code == 302
    with app.app_context():
        assert A.db.get_db().execute("SELECT dopante FROM sostanze WHERE id=?", (sid,)).fetchone()["dopante"] == 0
    assert "Sostanze dopanti" in client.get("/app/avvisi").get_data(as_text=True)


def test_frase_doping_su_preparazione_salvata(client, app):
    b = boot(client)
    with app.app_context():
        conn = A.db.get_db()
        conn.execute("UPDATE avvisi_regole SET bloccante=0 WHERE codice='doping_frase'")
        conn.commit()
    pid = client.post("/api/preparazioni", json=capsule_furosemide(b), headers=H(client)).get_json()["id"]
    with app.app_context():
        conn = A.db.get_db()
        conn.execute("UPDATE avvisi_regole SET bloccante=1 WHERE codice='doping_frase'")
        conn.commit()
    # stampa bloccata lato server
    r = client.post("/api/stampe", json={"preparazione_id": pid, "revisione": 1}, headers=H(client))
    assert r.status_code == 422
    assert verifica(client, {"prep_id": pid})["bloccante"]
    r = client.post(f"/api/avvisi/frase-doping/{pid}", json={}, headers=H(client))
    assert r.get_json()["revisione"] == 2
    assert not verifica(client, {"prep_id": pid})["bloccante"]
    assert client.post("/api/stampe", json={"preparazione_id": pid, "revisione": 2}, headers=H(client)).status_code == 200


# ------------------------------------------------------------------ regole configurabili e blocchi lato server

def test_titolare_disattiva_blocco(client, app):
    b = boot(client)
    p = payload(b, componenti=[{"nome": "Acido salicilico", "quantita": "150", "unita": "g"}])
    assert client.post("/api/preparazioni", json=p, headers=H(client)).status_code == 422
    t = csrf(client)
    form = {"csrf": t}
    for codice, *_r, liv in S.REGOLE:
        form[f"{codice}_attiva"] = "1"
        form[f"{codice}_livello"] = liv
        if liv == "grave" and codice != "somma_eccede":
            form[f"{codice}_bloccante"] = "1"
    assert client.post("/app/avvisi/regole", data=form).status_code == 302
    res = verifica(client, p)
    a = next(x for x in res["avvisi"] if x["codice"] == "somma_eccede")
    assert not a["bloccante"]
    assert client.post("/api/preparazioni", json=p, headers=H(client)).status_code == 200
    # disattivazione completa
    form.pop("paziente_mancante_attiva")
    client.post("/app/avvisi/regole", data=form)
    assert "paziente_mancante" not in codici(verifica(client, payload(b, paziente="")))
    # ripristino consigliato
    client.post("/app/avvisi/regole/default", data={"csrf": csrf(client)})
    assert "paziente_mancante" in codici(verifica(client, payload(b, paziente="")))


def test_modifica_bloccata_e_conferma_in_audit(client, app):
    b = boot(client)
    p = payload(b, paziente="", avvisi_confermati=[{"codice": "paziente_mancante", "livello": "attenzione", "testo": "Paziente"}])
    pid = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()["id"]
    with app.app_context():
        row = A.db.get_db().execute("SELECT * FROM audit WHERE entita_id=? AND azione LIKE 'avvisi confermati%'", (pid,)).fetchone()
    assert row and "paziente_mancante" in row["dettagli"]
    r = client.put(f"/api/preparazioni/{pid}", json=payload(b, quantita="", motivo="Errore"), headers=H(client))
    assert r.status_code == 422 and "q.b." in r.get_json()["errore"]
    r = client.post("/api/avvisi/conferma", json={"prep_id": pid, "fase": "stampa", "avvisi": [{"codice": "x", "testo": "y"}]},
                    headers=H(client))
    assert r.status_code == 200


def test_collaboratore_non_modifica_regole(client, app):
    with app.app_context():
        conn = A.db.get_db()
        conn.execute("UPDATE utenti SET ruolo='collaboratore'")
        conn.commit()
    r = client.post("/app/avvisi/regole", data={"csrf": csrf(client)})
    assert r.status_code == 302 and "/app/avvisi" not in r.location
    assert client.get("/app/avvisi").status_code == 200


def test_csrf_obbligatorio(client):
    b = boot(client)
    assert client.post("/api/avvisi/verifica", json=payload(b)).status_code == 400
    assert client.post("/api/fogli/1/nuovo", json={}).status_code == 400
    assert client.post("/app/avvisi/regole", data={}).status_code == 400


# ------------------------------------------------------------------ fogli A4

def formati(c):
    return c.get("/api/fogli").get_json()["formati"]


def test_formati_predefiniti(client):
    fs = formati(client)
    totali = sorted(f["totale"] for f in fs)
    assert totali == [6, 8, 10, 12, 14, 21, 24]
    pred = [f for f in fs if f["predefinito"]]
    assert len(pred) == 1 and pred[0]["totale"] == 8
    f21 = next(f for f in fs if f["totale"] == 21)
    assert abs(f21["larghezza"] - 63.5) < 0.1 and abs(f21["altezza"] - 38.1) < 0.1
    assert client.get("/app/fogli").status_code == 200


def test_formato_personalizzato_e_validazione(client):
    t = csrf(client)
    base = {"csrf": t, "nome": "Mio 3x6", "righe": "6", "colonne": "3", "margine_sup": "10", "margine_inf": "10", "margine_sx": "5",
            "margine_dx": "5", "spaziatura_h": "2,5", "spaziatura_v": "0", "offset_x": "0,5", "offset_y": "-1", "predefinito": "1"}
    assert client.post("/app/fogli/nuovo", data=base).status_code == 302
    f = next(x for x in formati(client) if x["nome"] == "Mio 3x6")
    assert f["totale"] == 18 and f["predefinito"] and f["offset_x"] == 0.5 and f["offset_y"] == -1
    assert abs(f["larghezza"] - (200 - 5) / 3) < 0.01
    bad = dict(base, nome="Rotto", margine_sx="150")
    assert client.post("/app/fogli/nuovo", data=bad).status_code == 400
    bad = dict(base, nome="Piccolo", righe="20", colonne="8", spaziatura_v="5")
    assert client.post("/app/fogli/nuovo", data=bad).status_code == 400
    # predefinito: la geometria non cambia, la calibrazione sì
    f8 = next(x for x in formati(client) if x["totale"] == 8)
    client.post(f"/app/fogli/{f8['id']}", data=dict(base, nome=f8["nome"], righe="2", offset_x="1,5"))
    f8b = next(x for x in formati(client) if x["id"] == f8["id"])
    assert f8b["righe"] == 4 and f8b["offset_x"] == 1.5
    assert client.get(f"/app/fogli/{f8['id']}/prova").status_code == 200


def nuova_prep(c, **kw):
    b = boot(c)
    return c.post("/api/preparazioni", json=payload(b, **kw), headers=H(c)).get_json()["id"]


def test_stampa_a4_posizioni_occupate(client, app):
    fid = next(x for x in formati(client) if x["predefinito"])["id"]
    p1, p2 = nuova_prep(client), nuova_prep(client, nome="Seconda")
    st = client.get(f"/api/fogli/{fid}/stato").get_json()
    assert st["prima_libera"] == 1 and st["libere"] == 8
    r = client.post(f"/api/fogli/{fid}/stampa", json={"items": [{"preparazione_id": p1, "posizioni": [3]}]}, headers=H(client))
    assert r.status_code == 200, r.get_data(as_text=True)
    st = r.get_json()["stato"]
    assert [o["posizione"] for o in st["occupate"]] == [3] and st["occupate"][0]["numero"]
    # la successiva propone la 4 (prima libera dopo l'ultima usata); la 1 resta comunque selezionabile
    assert st["prima_libera"] == 4 and st["prima_libera_assoluta"] == 1
    r = client.post(f"/api/fogli/{fid}/stampa", json={"items": [{"preparazione_id": p2, "posizioni": [3]}]}, headers=H(client))
    assert r.status_code == 409 and r.get_json()["conflitti"] == [3]
    r = client.post(f"/api/fogli/{fid}/stampa", json={"items": [{"preparazione_id": p2, "posizioni": [4, 5]}]}, headers=H(client))
    assert r.status_code == 200
    with app.app_context():
        s = A.db.get_db().execute("SELECT * FROM stampe WHERE preparazione_id=? ORDER BY id DESC", (p2,)).fetchone()
    assert s["modalita"] == "a4" and s["formato_id"] == fid and json.loads(s["posizioni"]) == [4, 5] and s["copie"] == 2
    assert s["motivo"] == "Prima stampa"
    # seconda stampa della stessa preparazione = ristampa
    r = client.post(f"/api/fogli/{fid}/stampa", json={"items": [{"preparazione_id": p1, "posizioni": [1]}]}, headers=H(client))
    assert r.get_json()["stampe"][0]["motivo"] == "Ristampa"
    # caselle non valide
    assert client.post(f"/api/fogli/{fid}/stampa", json={"items": [{"preparazione_id": p1, "posizioni": [9]}]},
                       headers=H(client)).status_code == 400
    # pagina di stampa
    html = client.get(f"/app/fogli/{fid}/stampa?p={p1}::6,7").get_data(as_text=True)
    assert "size: A4" in html and '"posizioni": [6, 7]' in html
    # il dettaglio mostra la stampa A4
    assert "A4 · casell" in client.get(f"/app/preparazioni/{p2}").get_data(as_text=True)


def test_stampa_a4_multipla_e_caselle_manuali(client):
    fid = next(x for x in formati(client) if x["totale"] == 6)["id"]
    p1, p2 = nuova_prep(client), nuova_prep(client, nome="Bis")
    r = client.post(f"/api/fogli/{fid}/stampa", json={"items": [{"preparazione_id": p1, "posizioni": [1, 2]},
                                                                {"preparazione_id": p2, "posizioni": [3]}]}, headers=H(client))
    assert r.status_code == 200 and len(r.get_json()["stampe"]) == 2
    st = client.post(f"/api/fogli/{fid}/casella", json={"posizione": 2, "azione": "libera"}, headers=H(client)).get_json()
    assert [o["posizione"] for o in st["occupate"]] == [1, 3] and st["prima_libera"] == 4 and st["prima_libera_assoluta"] == 2
    st = client.post(f"/api/fogli/{fid}/casella", json={"posizione": 2, "azione": "occupa", "nota": "Rovinata"},
                     headers=H(client)).get_json()
    assert any(o["posizione"] == 2 and o["manuale"] for o in st["occupate"]) and st["prima_libera"] == 4
    assert client.post(f"/api/fogli/{fid}/casella", json={"posizione": 2, "azione": "occupa"}, headers=H(client)).status_code == 409
    st = client.post(f"/api/fogli/{fid}/nuovo", json={}, headers=H(client)).get_json()
    assert st["occupate"] == [] and st["libere"] == 6
    html = client.get(f"/app/fogli/componi?ids={p1},{p2}").get_data(as_text=True)
    assert "Stampa su <em>foglio A4</em>" in html and "Bis" in html


def test_stampa_a4_bloccata_da_gravi(client, app):
    b = boot(client)
    with app.app_context():
        conn = A.db.get_db()
        conn.execute("UPDATE avvisi_regole SET bloccante=0 WHERE codice='doping_frase'")
        conn.commit()
    pid = client.post("/api/preparazioni", json=capsule_furosemide(b), headers=H(client)).get_json()["id"]
    with app.app_context():
        conn = A.db.get_db()
        conn.execute("UPDATE avvisi_regole SET bloccante=1 WHERE codice='doping_frase'")
        conn.commit()
    fid = formati(client)[0]["id"]
    r = client.post(f"/api/fogli/{fid}/stampa", json={"items": [{"preparazione_id": pid, "posizioni": [1]}]}, headers=H(client))
    assert r.status_code == 422
    assert client.get(f"/api/fogli/{fid}/stato").get_json()["occupate"] == []


def test_isolamento_tra_farmacie(app):
    c1 = register(app.test_client(), "a@uno.it", "Farmacia Uno")
    c2 = register(app.test_client(), "b@due.it", "Farmacia Due")
    pid1 = nuova_prep(c1)
    f1 = formati(c1)[0]["id"]
    f2 = formati(c2)[0]["id"]
    assert f1 != f2
    assert c2.get(f"/api/fogli/{f1}/stato").status_code == 404
    assert c2.post(f"/api/fogli/{f1}/nuovo", json={}, headers=H(c2)).status_code == 404
    assert c2.post(f"/api/fogli/{f2}/stampa", json={"items": [{"preparazione_id": pid1, "posizioni": [1]}]},
                   headers=H(c2)).status_code == 404
    assert c2.post("/api/avvisi/verifica", json={"prep_id": pid1}, headers=H(c2)).status_code == 404
    assert c2.post(f"/api/avvisi/frase-doping/{pid1}", json={}, headers=H(c2)).status_code == 404
    assert c2.get(f"/app/fogli/{f1}/stampa?p={pid1}::1").status_code == 404
    # le regole sono per farmacia
    t = csrf(c2)
    c2.post("/app/avvisi/regole", data={"csrf": t})  # tutte disattivate per la farmacia 2
    b1 = boot(c1)
    assert "paziente_mancante" in codici(verifica(c1, payload(b1, paziente="")))
    b2 = boot(c2)
    assert verifica(c2, payload(b2, paziente=""))["avvisi"] == []


def test_backfill_idempotente(app):
    with app.app_context():
        conn = A.db.get_db()
        S.backfill(conn)
        S.backfill(conn)
        conn.commit()
        assert conn.execute("SELECT COUNT(*) c FROM fogli_formati").fetchone()["c"] == 0  # nessuna farmacia ancora
    c = register(app.test_client())
    with app.app_context():
        conn = A.db.get_db()
        conn.execute("DELETE FROM avvisi_regole")
        S.backfill(conn)
        S.backfill(conn)
        conn.commit()
        assert conn.execute("SELECT COUNT(*) c FROM avvisi_regole").fetchone()["c"] == len(S.REGOLE)
        assert conn.execute("SELECT COUNT(*) c FROM fogli_formati").fetchone()["c"] == 7
    assert c.get("/app/avvisi").status_code == 200
