"""Verifica che tariffa.calcola in modalità TN2017 riproduca gli esempi ufficiali."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tariffa  # noqa: E402

PAR = {"motore_tariffa": "tn2017", "iva": 10, "arrotondamento": 0.01}


def _sost(nome, prezzo_grammo, **extra):
    return {"id": None, "nome": nome, "prezzo_grammo": prezzo_grammo, "unita": "g", "densita": 1, **extra}


def test_finasteride_120_capsule():
    forma = {"id": 1, "codice": "CPS", "nome": "Capsule", "unita": "cps", "recipiente": 0}
    comp = [{"nome": "finasteride", "quantita": 4.43, "unita": "g"}]
    idx = {"finasteride": _sost("finasteride", 1.0, dopante=1)}
    prep = {"quantita": 4.43, "unita": "g", "tn_unita": 120, "tn_operazioni": 2}
    r = tariffa.calcola(prep, comp, idx, forma, [], PAR,
                        contenitori=[{"nome": "Barattolo", "prezzo": 0.52, "quantita": 1}])
    assert r.onorario == 37.24, r.onorario
    assert r.supplementi == 2.50, r.supplementi
    assert r.imponibile == 44.69, r.imponibile
    assert r.totale == 49.16, r.totale


def test_minoxidil_soluzione():
    forma = {"id": 2, "codice": "SOL", "nome": "Soluzione", "unita": "ml", "recipiente": 0}
    comp = [{"nome": "minoxidil", "quantita": 4.84, "unita": "g"},
            {"nome": "glicole", "quantita": 0, "unita": "g"},
            {"nome": "alcool", "quantita": 0, "unita": "g"},
            {"nome": "acqua", "quantita": 0, "unita": "g"}]
    idx = {"minoxidil": _sost("minoxidil", 1.0, dopante=1), "glicole": _sost("glicole", 0),
           "alcool": _sost("alcool", 0), "acqua": _sost("acqua", 0)}
    prep = {"quantita": 100, "unita": "ml"}
    r = tariffa.calcola(prep, comp, idx, forma, [], PAR,
                        contenitori=[{"nome": "Flacone", "prezzo": 0.82, "quantita": 1}])
    assert r.onorario == 11.55, r.onorario
    assert r.imponibile == 19.71, r.imponibile
    assert r.totale == 21.68, r.totale


def test_classico_invariato():
    # con motore_tariffa=classico il calcolo classico non cambia
    forma = {"id": 1, "codice": "CPS", "nome": "Capsule", "unita": "cps", "recipiente": 0.9,
             "onorario_base": 14.0, "quantita_base": 30, "quantita_incremento": 10, "incremento": 1.2}
    comp = [{"nome": "x", "quantita": 1, "unita": "g"}]
    idx = {"x": _sost("x", 1.0)}
    r = tariffa.calcola({"quantita": 30, "unita": "cps"}, comp, idx, forma, [], {"iva": 10, "motore_tariffa": "classico"})
    assert r.onorario == 14.0, r.onorario


def test_operazioni_in_piu_alzano_il_prezzo():
    # Capsule: 2 operazioni incluse nella forma; selezionandone 4 ne restano 2 "in più"
    # (2 × 2,30 € nel costo di preparazione). Selezionandone 2 o meno, nessun extra.
    forma = {"id": 1, "codice": "CPS", "nome": "Capsule", "unita": "cps", "recipiente": 0,
             "operazioni_incluse": 2}
    comp = [{"nome": "finasteride", "quantita": 4.43, "unita": "g"}]
    idx = {"finasteride": _sost("finasteride", 1.0, dopante=1)}
    base_prep = {"quantita": 4.43, "unita": "g", "tn_unita": 120}

    def calc(ops):
        return tariffa.calcola(dict(base_prep), comp, idx, forma, [], PAR,
                               operazioni=[{"nome": f"op{i}", "onorario": 0} for i in range(ops)])

    r0 = calc(2)   # 2 selezionate = tutte incluse → 0 extra
    r2 = calc(4)   # 4 selezionate → 2 extra
    assert r0.onorario == round(22.00 * 1.40, 2), r0.onorario                 # base capsule ×1,40
    assert r2.onorario == round((22.00 + 2 * 2.30) * 1.40, 2), r2.onorario    # +2 op in più
    assert r2.onorario > r0.onorario


def test_tn_operazioni_manuale_forza_il_numero():
    forma = {"id": 1, "codice": "CPS", "nome": "Capsule", "unita": "cps", "recipiente": 0,
             "operazioni_incluse": 2}
    comp = [{"nome": "x", "quantita": 1, "unita": "g"}]
    idx = {"x": _sost("x", 1.0)}
    # nessuna operazione selezionata ma override manuale a 3
    r = tariffa.calcola({"quantita": 1, "unita": "g", "tn_unita": 120, "tn_operazioni": 3},
                        comp, idx, forma, [], PAR)
    assert r.onorario == round((22.00 + 3 * 2.30) * 1.40, 2), r.onorario
