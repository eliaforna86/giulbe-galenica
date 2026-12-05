"""v4 · Etichette a colori: stili di layout, colori, logo, pittogramma, modelli d'esempio, duplica."""
import base64
import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import db  # noqa: E402

PNG_1PX = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
SVG_OK = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4" fill="#fff"/></svg>'
ESEMPI = [m[0] for m in db.MODELLI_STILE]


def durl(tipo, raw):
    return f"data:image/{tipo};base64," + base64.b64encode(raw).decode()


@pytest.fixture()
def app(tmp_path):
    return A.create_app({"DATABASE": str(tmp_path / "t.sqlite3"), "TMP_DIR": str(tmp_path / "tmp"), "TESTING": True})


def csrf(c):
    c.get("/accedi")
    with c.session_transaction() as s:
        return s["csrf"]


def nuovo_client(app, email, farmacia):
    c = app.test_client()
    t = csrf(c)
    r = c.post("/registrati", data={"csrf": t, "farmacia": farmacia, "nome": "Anna Test", "email": email,
                                    "password": "Password1234", "privacy": "1", "citta": "Roma"})
    assert r.status_code == 302
    c.get("/app")
    return c


@pytest.fixture()
def client(app):
    return nuovo_client(app, "titolare@farmacia.it", "Farmacia Test")


def tok(c):
    with c.session_transaction() as s:
        return s["csrf"]


def templates(c):
    return c.get("/api/bootstrap").get_json()["templates"]


def cfg_di(c, nome):
    t = next(x for x in templates(c) if x["nome"] == nome)
    return t, json.loads(t["config_json"]) if "config_json" in t else t["config"]


def salva(c, **kw):
    data = {"csrf": tok(c), "nome": "Prova stile", "larghezza_mm": "90", "altezza_mm": "60", "font_pt": "7", "titolo_pt": "12",
            "margine_mm": "3", "colonne": "1", "accento": "#000000", "c_nome": "1", "c_numero": "1"}
    data.update(kw)
    return c.post("/app/etichette/salva", data=data)


def rows(app, sql, args=()):
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def cfg_db(app, nome, farmacia_id=None):
    sql = "SELECT * FROM template_etichette WHERE nome=?" + (" AND farmacia_id=?" if farmacia_id else "")
    r = rows(app, sql, (nome, farmacia_id) if farmacia_id else (nome,))
    assert r, nome
    return r[-1], json.loads(r[-1]["config_json"])


# ------------------------------------------------------------------ salvataggio e validazione

def test_salva_stile_colori_pittogramma(app, client):
    r = salva(client, nome="Fascia mia", stile="fascia", palette="terracotta", colore_principale="#c0644a",
              colore_secondario="#3A2620", colore_testo_fascia="#ffffff", colore_testo="#2B201C", colore_sfondo="#FFFCF8",
              colore_avviso="#9E2B25", pittogramma="crema", testo_banda="Capsule vegetali", logo="")
    assert r.status_code == 302
    _, c = cfg_db(app, "Fascia mia")
    assert c["stile"] == "fascia" and c["palette"] == "terracotta" and c["pittogramma"] == "crema"
    assert c["colore_principale"] == "#C0644A" and c["colore_sfondo"] == "#FFFCF8"
    assert c["testo_banda"] == "Capsule vegetali" and c["logo"] == ""
    # le chiavi esistenti restano
    assert c["campi"]["nome"] and c["font_pt"] == 7


def test_colori_non_validi_rifiutati(app, client):
    salva(client, nome="Colori brutti", stile="cornice", colore_principale="red", colore_secondario="#12345",
          colore_testo="#GGGGGG", colore_sfondo="#fff", colore_avviso="javascript:alert(1)", colore_testo_fascia="#ABCDEF;x")
    _, c = cfg_db(app, "Colori brutti")
    d = db.DEFAULT_LABEL_CONFIG
    for k in ("colore_principale", "colore_secondario", "colore_testo", "colore_sfondo", "colore_avviso", "colore_testo_fascia"):
        assert c[k] == d[k], k


def test_colore_non_valido_mantiene_il_precedente(app, client):
    salva(client, nome="Prec", stile="minimal", colore_principale="#112233")
    t, _ = cfg_db(app, "Prec")
    salva(client, id=str(t["id"]), nome="Prec", stile="minimal", colore_principale="blu")
    _, c = cfg_db(app, "Prec")
    assert c["colore_principale"] == "#112233"


def test_stile_e_pittogramma_fuori_whitelist(app, client):
    salva(client, nome="Strano", stile="<script>", palette="arcobaleno", pittogramma="teschio",
          testo_banda="<b>Banda</b>" + "x" * 80)
    _, c = cfg_db(app, "Strano")
    assert c["stile"] == "classico" and c["palette"] == "salvia" and c["pittogramma"] == ""
    assert "<" not in c["testo_banda"] and len(c["testo_banda"]) <= 40


def test_logo_png_e_svg_validi(app, client):
    salva(client, nome="Con logo", stile="fascia", logo=durl("png", PNG_1PX))
    _, c = cfg_db(app, "Con logo")
    assert c["logo"].startswith("data:image/png;base64,")
    salva(client, nome="Con svg", stile="fascia", logo=durl("svg+xml", SVG_OK))
    _, c = cfg_db(app, "Con svg")
    assert c["logo"].startswith("data:image/svg+xml;base64,")


@pytest.mark.parametrize("logo", [
    durl("png", b"\x89PNG\r\n\x1a\n" + b"0" * (151 * 1024)),                       # troppo grande
    durl("gif", b"GIF89a....."),                                                       # tipo non ammesso
    durl("png", b"non sono un png"),                                                   # contenuto non coerente
    durl("jpeg", b"\x89PNG\r\n\x1a\n"),                                                # jpeg falso
    "data:image/svg+xml;base64," + base64.b64encode(b'<svg><script>alert(1)</script></svg>').decode(),
    "data:image/svg+xml;base64," + base64.b64encode(b'<svg onload="alert(1)"></svg>').decode(),
    "data:image/svg+xml;base64," + base64.b64encode(b'<svg><image href="https://x.y/a.png"/></svg>').decode(),
    "data:image/svg+xml;base64," + base64.b64encode(b'<svg><foreignObject></foreignObject></svg>').decode(),
    "data:text/html;base64,PGgxPg==",
    "https://example.org/logo.png",
    "data:image/png;base64,@@@",
])
def test_logo_non_valido_rifiutato(app, client, logo):
    r = salva(client, nome="Logo cattivo", stile="fascia", logo=logo)
    assert r.status_code == 302
    _, c = cfg_db(app, "Logo cattivo")
    assert c["logo"] == ""
    html = client.get(r.headers["Location"]).data.decode()
    assert "Logo" in html  # messaggio d'errore mostrato


def test_logo_non_valido_mantiene_quello_precedente_e_rimozione(app, client):
    salva(client, nome="Logo ok", stile="bicolore", logo=durl("png", PNG_1PX))
    t, c = cfg_db(app, "Logo ok")
    buono = c["logo"]
    salva(client, id=str(t["id"]), nome="Logo ok", stile="bicolore", logo=durl("gif", b"GIF89a"))
    assert cfg_db(app, "Logo ok")[1]["logo"] == buono
    # senza il campo logo nel form (vecchio client) il logo resta
    salva(client, id=str(t["id"]), nome="Logo ok", stile="bicolore")
    assert cfg_db(app, "Logo ok")[1]["logo"] == buono
    salva(client, id=str(t["id"]), nome="Logo ok", stile="bicolore", logo=buono, logo_rimuovi="1")
    assert cfg_db(app, "Logo ok")[1]["logo"] == ""


# ------------------------------------------------------------------ retrocompatibilità

def test_modello_vecchio_resta_classico(app, client):
    """Un modello salvato prima della v4 (senza chiavi nuove) si apre, si stampa e si risalva come classico."""
    vecchio = {k: v for k, v in db.DEFAULT_LABEL_CONFIG.items()
               if k in ("campi", "font_pt", "titolo_pt", "margine_mm", "colonne", "accento", "bordo", "testo_bambini")}
    fid_ = rows(app, "SELECT id FROM farmacie")[0]["id"]
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.execute("INSERT INTO template_etichette (farmacia_id, nome, larghezza_mm, altezza_mm, config_json) VALUES (?,?,?,?,?)",
                 (fid_, "Vecchio 80x50", 80, 50, json.dumps(vecchio)))
    conn.commit()
    conn.close()
    t, _ = cfg_db(app, "Vecchio 80x50")
    page = client.get(f"/app/etichette?t={t['id']}")
    assert page.status_code == 200
    assert 'name="stile" value="classico"' in page.data.decode()
    # il config grezzo arriva intatto alle pagine (nessuna chiave forzata)
    assert json.loads(rows(app, "SELECT config_json FROM template_etichette WHERE id=?", (t["id"],))[0]["config_json"]) == vecchio
    # risalvato da un client vecchio (senza i campi nuovi): resta classico
    salva(client, id=str(t["id"]), nome="Vecchio 80x50")
    assert cfg_db(app, "Vecchio 80x50")[1]["stile"] == "classico"


def test_default_config_classico():
    d = db.DEFAULT_LABEL_CONFIG
    assert d["stile"] == "classico" and d["logo"] == "" and d["pittogramma"] == ""
    for k in A.COLORI_ETICHETTA:
        assert len(d[k]) == 7 and d[k].startswith("#")


def test_modelli_base_invariati(app, client):
    """I tre modelli storici della farmacia restano con lo stile classico."""
    for nome in ("Standard 90×60 mm", "Compatta 70×40 mm (vasetti)", "Flacone 100×70 mm"):
        assert cfg_db(app, nome)[1].get("stile", "classico") == "classico"


# ------------------------------------------------------------------ modelli d'esempio

def test_modelli_esempio_seed(app, client):
    nomi = [t["nome"] for t in templates(client)]
    for n in ESEMPI:
        assert n in nomi
    stili = {cfg_db(app, n)[1]["stile"] for n in ESEMPI}
    assert stili == {"fascia", "bicolore", "minimal"}
    # il predefinito resta lo Standard
    assert templates(client)[0]["nome"] == "Standard 90×60 mm"


def test_esempi_backfill_idempotente_senza_toccare_modelli(app, client):
    fid_ = rows(app, "SELECT id FROM farmacie")[0]["id"]
    # simula una farmacia esistente prima della v4: niente modelli d'esempio, un modello personalizzato
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.execute("DELETE FROM template_etichette WHERE farmacia_id=? AND nome IN (%s)" % ",".join("?" * len(ESEMPI)), (fid_, *ESEMPI))
    conn.commit()
    conn.close()
    salva(client, nome="Mio modello", stile="classico")
    prima = {r["id"]: r["config_json"] for r in rows(app, "SELECT id, config_json FROM template_etichette WHERE farmacia_id=?", (fid_,))}
    r = client.post("/app/etichette/esempi", data={"csrf": tok(client)})
    assert r.status_code == 302
    dopo = rows(app, "SELECT id, nome, config_json FROM template_etichette WHERE farmacia_id=?", (fid_,))
    assert {d["id"]: d["config_json"] for d in dopo if d["id"] in prima} == prima
    assert sorted(d["nome"] for d in dopo if d["id"] not in prima) == sorted(ESEMPI)
    client.post("/app/etichette/esempi", data={"csrf": tok(client)})
    assert len(rows(app, "SELECT id FROM template_etichette WHERE farmacia_id=?", (fid_,))) == len(dopo)


def test_esempi_solo_titolare(app, client):
    fid_ = rows(app, "SELECT id FROM farmacie")[0]["id"]
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.execute("DELETE FROM template_etichette WHERE farmacia_id=? AND nome=?", (fid_, ESEMPI[0]))
    conn.execute("UPDATE utenti SET ruolo='collaboratore' WHERE farmacia_id=?", (fid_,))
    conn.commit()
    conn.close()
    client.post("/app/etichette/esempi", data={"csrf": tok(client)})
    assert not rows(app, "SELECT id FROM template_etichette WHERE farmacia_id=? AND nome=?", (fid_, ESEMPI[0]))


# ------------------------------------------------------------------ duplica e isolamento

def test_duplica_modello(app, client):
    salva(client, nome="Da copiare", stile="cornice", palette="ottanio", pittogramma="goccia")
    t, c = cfg_db(app, "Da copiare")
    r = client.post(f"/app/etichette/{t['id']}/duplica", data={"csrf": tok(client)})
    assert r.status_code == 302
    copia, cc = cfg_db(app, "Copia di Da copiare")
    assert cc == c and copia["id"] != t["id"] and copia["larghezza_mm"] == t["larghezza_mm"]
    assert copia["predefinito"] in (0, None)


def test_isolamento_tra_farmacie(app, client):
    salva(client, nome="Segreto A", stile="fascia", logo=durl("png", PNG_1PX))
    t, _ = cfg_db(app, "Segreto A")
    altro = nuovo_client(app, "b@farmacia.it", "Farmacia B")
    fid_b = rows(app, "SELECT id FROM farmacie WHERE nome='Farmacia B'")[0]["id"]
    # B ha i suoi modelli d'esempio, distinti
    assert {r["nome"] for r in rows(app, "SELECT nome FROM template_etichette WHERE farmacia_id=?", (fid_b,))} >= set(ESEMPI)
    assert "Segreto A" not in [x["nome"] for x in templates(altro)]
    assert altro.post(f"/app/etichette/{t['id']}/duplica", data={"csrf": tok(altro)}).status_code == 404
    assert altro.post("/app/etichette/salva", data={"csrf": tok(altro), "id": str(t["id"]), "nome": "Rubato",
                                                     "stile": "minimal"}).status_code == 404
    assert cfg_db(app, "Segreto A")[1]["stile"] == "fascia"
    # i modelli d'esempio aggiunti da B non toccano A
    n_a = len(rows(app, "SELECT id FROM template_etichette WHERE farmacia_id<>?", (fid_b,)))
    altro.post("/app/etichette/esempi", data={"csrf": tok(altro)})
    assert len(rows(app, "SELECT id FROM template_etichette WHERE farmacia_id<>?", (fid_b,))) == n_a


def test_pagina_modelli_mostra_controlli(client):
    html = client.get("/app/etichette").data.decode()
    for s in ('id="stili"', 'id="pal"', 'id="pitti"', 'name="colore_principale"', 'id="logo-file"', "Duplica modello",
              "Aggiungi modelli d'esempio"):
        assert s in html, s
