"""Test del modulo importer (dati fittizi)."""
import io
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import importer as imp  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return imp.read_table((FIX / name).read_bytes(), name)


def run(name, kind):
    headers, rows = load(name)
    return imp.normalize(rows, imp.suggest_mapping(headers, kind), kind)


# ---------------------------------------------------------------- read_table

def test_read_csv_magistra_cp1252_e_righe_vuote():
    headers, rows = load("export_tipo_magistra.csv")
    assert headers[0] == "N. Prep."
    assert len(rows) == 9  # riga vuota saltata
    assert rows[0]["Cliente"] == "Paziente Uno"
    assert "°" in rows[1]["Formula"]  # cp1252 decodificato correttamente


def test_read_csv_utf8_bom_e_delimitatore_virgola():
    data = "﻿Nome,CAS\nAcqua,7732-18-5\n".encode("utf-8")
    headers, rows = imp.read_table(data, "x.csv")
    assert headers == ["Nome", "CAS"]
    assert rows == [{"Nome": "Acqua", "CAS": "7732-18-5"}]


@pytest.mark.parametrize("delim", [";", ",", "\t", "|"])
def test_read_csv_rileva_delimitatori(delim):
    data = delim.join(["Nome", "Prezzo"]) + "\n" + delim.join(["A", "1"]) + "\n"
    headers, rows = imp.read_table(data.encode(), "x.txt")
    assert headers == ["Nome", "Prezzo"] and rows[0]["Prezzo"] == "1"


def test_read_csv_decimali_con_virgola_non_confondono_delimitatore():
    data = b"Nome;Prezzo\nA;1,5\nB;2,5\n"
    headers, rows = imp.read_table(data, "a.csv")
    assert headers == ["Nome", "Prezzo"] and rows[1]["Prezzo"] == "2,5"


def test_intestazioni_ripulite_e_duplicate():
    headers, _ = imp.read_table(b"  Nome   sostanza ;Lotto;Lotto\nA;1;2\n", "a.csv")
    assert headers == ["Nome sostanza", "Lotto", "Lotto (2)"]


def test_read_xlsx_datetime_iso_e_foglio_vuoto_saltato():
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.title = "Vuoto"
    ws = wb.create_sheet("Dati")
    ws.append([])
    ws.append(["Nome", "Data", "Prezzo"])
    ws.append(["A", datetime(2025, 1, 2), 3.5])
    ws.append([None, None, None])
    ws.append(["B", datetime(2025, 1, 3, 10, 30), 4])
    buf = io.BytesIO()
    wb.save(buf)
    headers, rows = imp.read_table(buf.getvalue(), "f.XLSX")
    assert headers == ["Nome", "Data", "Prezzo"]
    assert len(rows) == 2
    assert rows[0]["Data"] == "2025-01-02"
    assert rows[1]["Data"] == "2025-01-03T10:30:00"


def test_read_xlsx_fixture_h2o():
    headers, rows = load("export_tipo_h2o.xlsx")
    assert "Denominazione" in headers
    assert len(rows) == 8
    assert rows[0]["Data Allestimento"] == "2025-01-10"


def test_formato_non_supportato():
    with pytest.raises(ValueError, match="non supportato"):
        imp.read_table(b"abc", "file.pdf")


def test_limite_righe(monkeypatch):
    monkeypatch.setattr(imp, "MAX_ROWS", 3)
    data = b"Nome\n" + b"a\n" * 4
    with pytest.raises(ValueError, match="troppo grande"):
        imp.read_table(data, "a.csv")
    assert len(imp.read_table(b"Nome\n" + b"a\n" * 3, "a.csv")[1]) == 3


def test_limite_righe_default():
    assert imp.MAX_ROWS == 50_000


# ------------------------------------------------------------ detect/mapping

def test_detect_source_magistra_h2o_generico():
    assert imp.detect_source(load("export_tipo_magistra.csv")[0])["source"] == "magistra"
    assert imp.detect_source(load("export_tipo_h2o.xlsx")[0])["source"] == "h2o"
    g = imp.detect_source(load("sostanze_listino.csv")[0])
    assert g["source"] == "generico" and 0 <= g["confidence"] <= 1


def test_detect_source_intestazioni_sconosciute():
    r = imp.detect_source(["Foo", "Bar"])
    assert r["source"] == "generico" and r["confidence"] == 0.0


def test_suggest_mapping_accenti_e_punteggiatura():
    m = imp.suggest_mapping(["NOME SOSTANZA", "c.a.s.", "Unita'", "Pericolosa (sì/no)"], "sostanze")
    assert m["nome"] == "NOME SOSTANZA"
    assert m["cas"] == "c.a.s."
    assert m["unita"] == "Unita'"
    assert m["pericolosa"] == "Pericolosa (sì/no)"


def test_suggest_mapping_fuzzy():
    m = imp.suggest_mapping(["Fornitoree", "Giacenzaa"], "sostanze")
    assert m["fornitore"] == "Fornitoree" and m["quantita"] == "Giacenzaa"


def test_suggest_mapping_un_header_un_campo_e_none():
    headers = ["Nome", "Quantità"]
    m = imp.suggest_mapping(headers, "preparazioni")
    assigned = [v for v in m.values() if v]
    assert len(assigned) == len(set(assigned))
    assert m["nome"] == "Nome" and m["quantita"] == "Quantità"
    assert m["note"] is None
    assert set(m) == {f for f, _ in imp.TARGET_FIELDS["preparazioni"]}


# ------------------------------------------------------------------- valori

@pytest.mark.parametrize("raw,exp", [
    ("1.234,56", 1234.56), ("€ 12,50", 12.5), ("12.5", 12.5), ("3,5 g", 3.5),
    ("15,00 €", 15.0), ("1.234", 1234.0), ("0.125", 0.125), ("-2,5", -2.5),
    (7, 7.0), ("", None), (None, None),
])
def test_parse_number(raw, exp):
    assert imp.parse_number(raw) == exp


def test_parse_number_invalido():
    with pytest.raises(ValueError):
        imp.parse_number("abc")


@pytest.mark.parametrize("raw,exp", [
    ("15/03/2024", "2024-03-15"), ("15-03-24", "2024-03-15"), ("2024-03-15", "2024-03-15"),
    ("2024-03-15T10:30:00", "2024-03-15"), ("15.03.2024", "2024-03-15"),
    (45366, "2024-03-15"), ("45366", "2024-03-15"), (datetime(2024, 3, 15, 8), "2024-03-15"),
    ("", None),
])
def test_parse_date(raw, exp):
    assert imp.parse_date(raw) == exp


@pytest.mark.parametrize("raw", ["31/02/2024", "ieri", "99-99-99"])
def test_parse_date_invalida(raw):
    with pytest.raises(ValueError):
        imp.parse_date(raw)


# ----------------------------------------------------------------- normalize

def test_normalize_magistra_completo():
    res = run("export_tipo_magistra.csv", "preparazioni")
    assert res["skipped"] == 1
    assert len(res["rows"]) == 8
    r0 = res["rows"][0]
    assert r0["numero"] == 1 and r0["anno"] == 2024
    assert r0["data"] == "2024-03-15" and r0["prezzo"] == 12.5
    assert r0["tipo"] == "magistrale" and r0["quantita"] == 100.0
    assert [c["sostanza"] for c in r0["componenti"]] == ["Acido salicilico", "Vaselina bianca"]
    assert res["rows"][1]["prezzo"] == 1234.56
    assert res["rows"][2]["data"] == "2024-03-20" and res["rows"][2]["tipo"] == "magistrale"
    assert res["rows"][3]["tipo"] == "officinale"


def test_normalize_errori_riga_senza_nome_e_data_errata():
    res = run("export_tipo_magistra.csv", "preparazioni")
    fields = {(e["row"], e["field"]) for e in res["errors"]}
    assert (5, "nome") in fields  # riga 5 dei dati: senza nome
    assert (6, "data") in fields  # 31/02/2024
    bad = next(r for r in res["rows"] if r["nome"].startswith("Capsule di melatonina"))
    assert bad["data"] is None


def test_normalize_anno_ricavato_dalla_data():
    res = run("export_tipo_magistra.csv", "preparazioni")
    r = next(x for x in res["rows"] if x["paziente"] == "Paziente Sette")
    assert r["numero"] is None and r["anno"] == 2024  # anno dalla data


def test_normalize_h2o_xlsx_seriale_e_datetime():
    res = run("export_tipo_h2o.xlsx", "preparazioni")
    assert res["skipped"] == 1 and len(res["rows"]) == 7
    assert res["rows"][0]["data"] == "2025-01-10"
    assert res["rows"][2]["data"] == "2025-02-11"  # seriale 45699
    assert res["rows"][1]["prezzo"] == 18.5
    assert res["rows"][0]["scadenza"] == "2025-04-10"


def test_normalize_sostanze():
    res = run("sostanze_listino.csv", "sostanze")
    assert res["skipped"] == 1 and len(res["rows"]) == 8
    by = {r["nome"]: r for r in res["rows"]}
    assert by["Acido salicilico"]["prezzo_grammo"] == 0.45
    assert by["Acido salicilico"]["pericolosa"] is True
    assert by["Vaselina bianca"]["quantita"] == 5000.0
    assert by["Vaselina bianca"]["pericolosa"] is False
    assert by["Minoxidil"]["pericolosa"] is True  # "x"
    assert by["Minoxidil"]["scadenza_lotto"] == "2026-09-30"
    assert by["Metadone cloridrato"]["stupefacente"] == "Tabella 1"
    assert by["Melatonina"]["scadenza_lotto"] == "2027-02-28"
    assert all("componenti" not in r for r in res["rows"])


def test_normalize_mapping_parziale_e_header_inesistente():
    rows = [{"A": "Crema", "B": "x"}, {"A": "", "B": "y"}]
    res = imp.normalize(rows, {"nome": "A", "note": "ZZZ"}, "preparazioni")
    assert res["skipped"] == 1 and res["rows"][0]["note"] is None
    assert res["rows"][0]["componenti"] == []
    assert res["errors"][0]["row"] == 2


def test_normalize_tipo_booleani_e_numero_testuale():
    rows = [{"N": "12/B", "T": "Off.", "P": "SI", "Nome": "X"},
            {"N": "7.0", "T": "boh", "P": "no", "Nome": "Y"}]
    m = {"numero": "N", "tipo": "T", "nome": "Nome"}
    res = imp.normalize(rows, m, "preparazioni")
    assert res["rows"][0]["numero"] == "12/B" and res["rows"][0]["tipo"] == "officinale"
    assert res["rows"][1]["numero"] == 7
    assert res["rows"][1]["tipo"] is None
    assert any(e["field"] == "tipo" and e["row"] == 2 for e in res["errors"])
    res = imp.normalize([{"P": v, "N": "a"} for v in ["sì", "si", "x", "1", "true", "no", ""]],
                        {"pericolosa": "P", "nome": "N"}, "sostanze")
    assert [r["pericolosa"] for r in res["rows"]] == [True, True, True, True, True, False, None]


def test_normalize_kind_non_valido():
    with pytest.raises(ValueError):
        imp.normalize([], {}, "altro")


# ------------------------------------------------------- parse_composizione

def comp(text):
    return [(c["sostanza"], c["quantita"], c["unita"], c["qb"]) for c in imp.parse_composizione(text)]


def test_composizione_punto_e_virgola_e_qb():
    assert comp("Acido salicilico 2 g; Vaselina bianca q.b. a 100 g") == [
        ("Acido salicilico", 2.0, "g", False), ("Vaselina bianca", 100.0, "g", True)]


def test_composizione_trattini_percentuale_e_ad():
    assert comp("Minoxidil 5% - Glicole propilenico 20 ml - Etanolo 96° ad 100 ml") == [
        ("Minoxidil", 5.0, "%", False), ("Glicole propilenico", 20.0, "ml", False),
        ("Etanolo 96°", 100.0, "ml", True)]


def test_composizione_unita_prima_del_numero_e_slash():
    assert comp("Idrocortisone acetato g 1,00 / Crema base g 99,00") == [
        ("Idrocortisone acetato", 1.0, "g", False), ("Crema base", 99.0, "g", False)]


def test_composizione_concentrazione():
    assert comp("Omeprazolo 2 mg/ml") == [("Omeprazolo", 2.0, "mg/ml", False)]


def test_composizione_virgola_separatore_vs_decimale():
    assert comp("Lidocaina 1,5 g, Acqua q.b. a 100 g") == [
        ("Lidocaina", 1.5, "g", False), ("Acqua", 100.0, "g", True)]


def test_composizione_pipe_acapo_unita_varie():
    res = comp("Colecalciferolo 25000 UI | Lattosio q.b.\nMelatonina 500 µg\nGocce 10 gtt\nX 2 cps")
    assert res[0] == ("Colecalciferolo", 25000.0, "UI", False)
    assert res[1] == ("Lattosio", None, None, True)
    assert res[2] == ("Melatonina", 500.0, "mcg", False)
    assert res[3][2] == "gtt" and res[4][2] == "cps"


def test_composizione_vuota_e_senza_quantita():
    assert imp.parse_composizione("") == [] and imp.parse_composizione(None) == []
    assert comp("Acqua depurata") == [("Acqua depurata", None, None, False)]


def test_composizione_nome_con_numeri_non_unita():
    assert comp("Vitamina B12 1 mg") == [("Vitamina B12", 1.0, "mg", False)]


# --------------------------------------------------------------- dedupe_key

def test_dedupe_key_preparazioni():
    a = {"anno": 2024, "numero": 5, "nome": "X"}
    assert imp.dedupe_key(a, "preparazioni") == imp.dedupe_key({**a, "nome": "Y"}, "preparazioni")
    b = {"anno": None, "numero": None, "data": "2024-01-01", "nome": "Crema  Urea", "paziente": "Paziente Uno"}
    c = {**b, "nome": "crema urea", "paziente": "PAZIENTE uno"}
    assert imp.dedupe_key(b, "preparazioni") == imp.dedupe_key(c, "preparazioni")
    assert imp.dedupe_key(b, "preparazioni") != imp.dedupe_key({**b, "data": "2024-01-02"}, "preparazioni")


def test_dedupe_key_sostanze():
    a = {"cas": "69-72-7", "nome": "Acido salicilico", "lotto": "L1"}
    b = {"cas": "69-72-7", "nome": "Salicilico acido", "lotto": "l1"}
    assert imp.dedupe_key(a, "sostanze") == imp.dedupe_key(b, "sostanze")
    assert imp.dedupe_key(a, "sostanze") != imp.dedupe_key({**a, "lotto": "L2"}, "sostanze")
    n1 = {"cas": None, "nome": "Vaselina Bianca", "lotto": "A"}
    assert imp.dedupe_key(n1, "sostanze") == imp.dedupe_key({**n1, "nome": "vaselina bianca"}, "sostanze")
