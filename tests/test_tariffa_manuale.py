"""Test della tariffa manuale sulla preparazione: l'operatore inserisce le cifre a mano."""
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
    c.post("/registrati", data={"csrf": T(c), "farmacia": "Farmacia Test", "nome": "Anna", "email": "f@farmacia.it",
                                "password": "Password1234", "privacy": "1", "citta": "Roma"})
    c.get("/app")
    return c


def T(c):
    with c.session_transaction() as s:
        return s["csrf"]


def H(c):
    return {"X-CSRF-Token": T(c)}


def db(app, sql, a=()):
    import sqlite3
    conn = sqlite3.connect(app.config["DATABASE"]); conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, a).fetchall()]
    finally:
        conn.close()


def base(c):
    b = c.get("/api/bootstrap").get_json()
    forma = next(f for f in b["forme"] if f["nome"].startswith("Unguento"))
    return {"tipo": "magistrale", "nome": "Crema libera", "forma_id": forma["id"], "quantita": "100", "unita": "g",
            "uso": "esterno", "componenti": [{"nome": "Acido salicilico", "quantita": "5", "unita": "g"},
                                             {"nome": "Vaselina bianca", "qb": True, "unita": "g"}]}


def test_tariffa_manuale_salva_le_cifre(app, client):
    import json
    p = base(client)
    p.update({"tariffa_modo": "manuale",
              "tariffa_manuale": {"materie": 3.5, "onorario": 20, "supplementi": 2.5, "recipiente": 0.8, "extra": 0, "totale": 30}})
    res = client.post("/api/preparazioni", json=p, headers=H(client)).get_json()
    assert res.get("id"), res
    row = db(app, "SELECT prezzo_totale, prezzo_json, tariffa_manuale FROM preparazioni WHERE id=?", (res["id"],))[0]
    assert row["tariffa_manuale"] == 1
    assert abs(row["prezzo_totale"] - 30.0) < 0.001
    pj = json.loads(row["prezzo_json"])
    assert pj["modo"] == "manuale"
    assert abs(pj["materie"] - 3.5) < 0.001 and abs(pj["onorario"] - 20) < 0.001
    assert abs(pj["supplementi"] - 2.5) < 0.001 and abs(pj["recipiente"] - 0.8) < 0.001
    # IVA 10% inclusa di default: imponibile ~27,27, iva ~2,73
    assert abs(pj["imponibile"] - 27.27) < 0.02 and abs(pj["iva"] - 2.73) < 0.02


def test_automatica_resta_default(app, client):
    res = client.post("/api/preparazioni", json=base(client), headers=H(client)).get_json()
    row = db(app, "SELECT tariffa_manuale, prezzo_json FROM preparazioni WHERE id=?", (res["id"],))[0]
    assert row["tariffa_manuale"] == 0
    import json
    assert json.loads(row["prezzo_json"]).get("modo", "automatico") == "automatico"
