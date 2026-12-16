"""Validazione del motore TN2017 contro gli esempi ufficiali pubblicati
(Ordine dei Farmacisti di Lucca, Tariffa Nazionale dei Medicinali 29/1/2018)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tariffa_tn2017 as T  # noqa: E402


def test_arrotondamento():
    assert T.arrotonda(44.69 * 1.10) == 49.16
    assert T.arrotonda(19.71 * 1.10) == 21.68
    assert T.arrotonda(42.09 * 1.10) == 46.30


def test_minoxidil_soluzione_100ml():
    # Allegato B n.1 (liquide): base 6,65 + 2 comp in più ×0,80 = 8,25 ; ×1,40 = 11,55
    forma = T.ALLEGATO_B["LIQ"]
    r = T.calcola(forma, [T.VoceSostanza("minoxidil 5%", 4.84)],
                  n_componenti=4, n_operazioni=0, categorie_supplemento=1, recipiente=0.82)
    assert r.costo_preparazione == 11.55, r.costo_preparazione
    assert r.imponibile == 19.71, r.imponibile
    assert r.totale == 21.68, r.totale


def test_finasteride_120_capsule():
    # Allegato B n.7 (capsule): base 22,00 + 2 operazioni ×2,30 = 26,60 ; ×1,40 = 37,24
    forma = T.ALLEGATO_B["CPS"]
    r = T.calcola(forma, [T.VoceSostanza("finasteride", 4.43)],
                  n_componenti=1, n_operazioni=2, n_unita=120,
                  categorie_supplemento=1, recipiente=0.52)
    assert r.costo_preparazione == 37.24, r.costo_preparazione
    assert r.imponibile == 44.69, r.imponibile
    assert r.totale == 49.16, r.totale


def test_supplementi_massimo_tre():
    forma = T.ALLEGATO_B["LIQ"]
    r = T.calcola(forma, [], n_componenti=2, categorie_supplemento=5)
    assert r.supplementi == 7.50  # max 3 × 2,50


def test_capsule_sotto_120():
    # 100 capsule: 22,00 - 2 scaglioni da 10 sotto ×1,00 = 20,00 (pre-incremento)
    forma = T.ALLEGATO_B["CPS"]
    assert T.costo_preparazione(forma, n_componenti=1, n_operazioni=0, n_unita=100) == 20.00


def test_capsule_oltre_120():
    # 140 capsule: 22,00 + 2 scaglioni da 10 oltre ×2,00 = 26,00
    forma = T.ALLEGATO_B["CPS"]
    assert T.costo_preparazione(forma, n_componenti=1, n_operazioni=0, n_unita=140) == 26.00


def test_amitriptilina_crema_esempio_ufficiale():
    # Esempio ufficiale (tabella confronto 1993 vs 2017): crema semisolida,
    # 5 componenti (4 in più), 2 operazioni tecnologiche in più, 100 g (50 g oltre),
    # 1 categoria di supplemento (sostanze pericolose, NO doping), contenitore 0,32.
    forma = T.ALLEGATO_B["SEM"]
    r = T.calcola(forma, [T.VoceSostanza("totale sostanze", 5.34)],
                  n_componenti=5, n_operazioni=2, n_unita=100,
                  categorie_supplemento=1, recipiente=0.32)
    assert round(T.costo_preparazione(forma, 5, 2, 100), 2) == 21.65
    assert r.costo_preparazione == 30.31, r.costo_preparazione     # ×1,40
    # la "parte preparazione" ivata come mostrata nell'esempio (senza sostanze)
    parte_prep = T.arrotonda((r.costo_preparazione + r.supplementi + r.recipiente) * 1.10)
    assert parte_prep == 36.44, parte_prep
    assert r.totale == 42.32, r.totale                              # totale con sostanze
