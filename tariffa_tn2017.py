"""Motore di calcolo della Tariffa Nazionale dei Medicinali 2017 (DM 22/9/2017,
rettificato con G.U. n. 24 del 30/1/2018).

Prezzo di una preparazione magistrale (art. 3):
    imponibile = sostanze + 1,40 × costo_di_preparazione + supplementi + diritti + recipiente
    prezzo     = arrotonda(imponibile × 1,10)            # IVA 10%

- sostanze: prezzo Allegato A × quantità (o prezzo d'acquisto netto IVA se fuori tabella),
  arrotondato al centesimo per sostanza.
- costo_di_preparazione: Allegato B, in base alla forma farmaceutica:
    base + componenti_in_più × costo_componente (eventuale massimo)
         + operazioni_tecnologiche × costo_operazione
         + aggiustamenti per quantità/unità oltre (o sotto) la confezione di riferimento.
  All'intero costo di preparazione si applica l'incremento del 40% (art. 7).
- supplementi (art. 8): 2,50 € per ciascuna categoria presente tra
  pericolosa (frasi H), stupefacente (tab. A/B DPR 309/90), doping (L. 376/2000);
  una sostanza può attivarne più d'una, fino a 3 volte in totale.
- diritti addizionali (art. 9): servizio notturno, impostabili a parte.
- recipiente: costo del contenitore al netto dell'IVA d'acquisto.

Questo modulo è puro (nessuna dipendenza dal DB) per poterlo validare da solo.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

SUPPLEMENTO = 2.50          # art. 8, per categoria
INCREMENTO = 1.40          # art. 7, +40% sul costo di preparazione
IVA = 0.10                 # art. 3, comma 2


def arrotonda(valore: float, passo: float = 0.01) -> float:
    """Arrotondamento commerciale (metà per eccesso)."""
    if passo <= 0:
        return round(valore, 2)
    return round(math.floor(round(valore / passo, 9) + 0.5) * passo + 1e-9, 2)


@dataclass
class FormaB:
    """Una riga della Tabella dei costi di preparazione (Allegato B)."""
    codice: str
    nome: str
    base: float                       # costo base della confezione di riferimento
    per_componente: float = 0.0       # costo per ogni componente in più
    comp_inclusi: int = 1             # componenti già compresi nel costo base
    max_componenti_extra: int | None = None  # tetto ai componenti in più fatturabili
    costo_operazione: float = 2.30    # costo per operazione tecnologica in più
    rif_quantita: float | None = None  # quantità/unità della confezione di riferimento
    rif_unita: str = ""               # "u" (unità) oppure "g"/"ml"
    oltre_passo: float = 0.0          # ampiezza dello scaglione oltre il riferimento
    oltre_costo: float = 0.0          # costo per scaglione oltre il riferimento
    sotto_passo: float = 0.0          # ampiezza dello scaglione sotto il riferimento
    sotto_sconto: float = 0.0         # sconto per scaglione sotto il riferimento


# Allegato B — Tabella dei costi di preparazione (valori rettificati 30/1/2018, IVA esclusa)
ALLEGATO_B: dict[str, FormaB] = {
    "LIQ":  FormaB("LIQ", "Preparazioni liquide", 6.65, 0.80, comp_inclusi=2),
    "EST":  FormaB("EST", "Estratti liquidi e tinture", 8.00, 0.80, comp_inclusi=2),
    "EMU":  FormaB("EMU", "Emulsioni, sospensioni, miscele di oli", 13.30, 0.70, comp_inclusi=1,
                   rif_quantita=250, rif_unita="g", oltre_passo=100, oltre_costo=0.70),
    "SEM":  FormaB("SEM", "Semisolidi per applicazione cutanea", 13.30, 0.75, comp_inclusi=1,
                   rif_quantita=50, rif_unita="g", oltre_passo=50, oltre_costo=0.75),
    "POL":  FormaB("POL", "Polveri composte e piante per tisane", 6.65, 0.75, comp_inclusi=1),
    "CAR":  FormaB("CAR", "Cartine e cialdini", 11.00, 0.60, comp_inclusi=1, max_componenti_extra=4,
                   rif_quantita=10, rif_unita="u", oltre_passo=1, oltre_costo=0.25,
                   sotto_passo=1, sotto_sconto=0.35),
    "CPS":  FormaB("CPS", "Capsule", 22.00, 0.60, comp_inclusi=1, max_componenti_extra=4,
                   rif_quantita=120, rif_unita="u", oltre_passo=10, oltre_costo=2.00,
                   sotto_passo=10, sotto_sconto=1.00),
    "CPR":  FormaB("CPR", "Compresse e gomme da masticare", 33.25, 0.60, comp_inclusi=1, max_componenti_extra=4,
                   rif_quantita=100, rif_unita="u", oltre_passo=10, oltre_costo=3.00,
                   sotto_passo=10, sotto_sconto=2.00),
    "PIL":  FormaB("PIL", "Pillole, pastiglie e granulati", 19.95, 0.60, comp_inclusi=1, max_componenti_extra=4,
                   rif_quantita=20, rif_unita="u", oltre_passo=10, oltre_costo=0.15,
                   sotto_passo=10, sotto_sconto=0.30),
    "SUP":  FormaB("SUP", "Suppositori e ovuli", 13.30, 0.60, comp_inclusi=1,
                   rif_quantita=6, rif_unita="u", oltre_passo=1, oltre_costo=0.60,
                   sotto_passo=1, sotto_sconto=1.10),
    "COL":  FormaB("COL", "Colliri e preparazioni oftalmiche", 31.65, 5.00, comp_inclusi=1, costo_operazione=10.00),
    "STE":  FormaB("STE", "Soluzioni e sospensioni sterili", 53.00, 1.00, comp_inclusi=1, costo_operazione=10.70,
                   rif_quantita=10, rif_unita="u", oltre_passo=1, oltre_costo=0.40),
}


@dataclass
class VoceSostanza:
    nome: str
    costo: float  # prezzo tabellare o d'acquisto × quantità, già netto IVA


@dataclass
class Risultato:
    sostanze: float = 0.0
    costo_preparazione: float = 0.0   # già comprensivo del +40%
    supplementi: float = 0.0
    diritti: float = 0.0
    recipiente: float = 0.0
    imponibile: float = 0.0
    iva: float = 0.0
    totale: float = 0.0
    dettaglio: list[str] = field(default_factory=list)


def costo_preparazione(forma: FormaB, n_componenti: int, n_operazioni: int = 0,
                       n_unita: float | None = None) -> float:
    """Costo di preparazione (Allegato B) PRIMA dell'incremento del 40%."""
    costo = forma.base
    extra = max(0, n_componenti - forma.comp_inclusi)
    if forma.max_componenti_extra is not None:
        extra = min(extra, forma.max_componenti_extra)
    costo += extra * forma.per_componente
    costo += max(0, n_operazioni) * forma.costo_operazione
    # aggiustamento per quantità/unità oltre o sotto la confezione di riferimento
    if forma.rif_quantita and n_unita is not None:
        if n_unita > forma.rif_quantita and forma.oltre_passo:
            scaglioni = math.ceil((n_unita - forma.rif_quantita) / forma.oltre_passo - 1e-9)
            costo += scaglioni * forma.oltre_costo
        elif n_unita < forma.rif_quantita and forma.sotto_passo:
            scaglioni = math.floor((forma.rif_quantita - n_unita) / forma.sotto_passo + 1e-9)
            costo -= scaglioni * forma.sotto_sconto
    return costo


def calcola(forma: FormaB, sostanze: list[VoceSostanza], n_componenti: int,
            n_operazioni: int = 0, n_unita: float | None = None,
            categorie_supplemento: int = 0, recipiente: float = 0.0,
            diritti: float = 0.0, passo: float = 0.01) -> Risultato:
    r = Risultato()
    r.sostanze = round(sum(arrotonda(s.costo, 0.01) for s in sostanze), 2)
    prep = costo_preparazione(forma, n_componenti, n_operazioni, n_unita)
    r.costo_preparazione = round(prep * INCREMENTO, 2)
    r.supplementi = round(min(categorie_supplemento, 3) * SUPPLEMENTO, 2)
    r.diritti = round(diritti, 2)
    r.recipiente = round(recipiente, 2)
    netto = r.sostanze + r.costo_preparazione + r.supplementi + r.diritti + r.recipiente
    r.totale = arrotonda(netto * (1 + IVA), passo)
    r.imponibile = round(netto, 2)
    r.iva = round(r.totale - r.imponibile, 2)
    r.dettaglio = [
        f"Sostanze: {r.sostanze:.2f}",
        f"Costo di preparazione (B {prep:.2f} ×1,40): {r.costo_preparazione:.2f}",
        f"Supplementi: {r.supplementi:.2f}",
        f"Recipiente: {r.recipiente:.2f}",
        f"Imponibile: {r.imponibile:.2f}  +IVA 10% {r.iva:.2f}  = {r.totale:.2f}",
    ]
    return r
