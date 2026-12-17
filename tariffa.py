"""Motore di calcolo del prezzo delle preparazioni galeniche.

Struttura parametrica ispirata al DM 22/9/2017 (Tariffa Nazionale):
  prezzo = costo materie prime + onorario professionale (per forma farmaceutica,
           con incrementi oltre la quantità base) + supplementi + recipiente.
Tutti i valori numerici stanno nel database della farmacia e sono modificabili:
il motore non contiene importi di legge "cablati".
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import tariffa_tn2017 as TN

UNITA_MASSA = {"g": 1.0, "mg": 0.001, "mcg": 0.000001, "µg": 0.000001, "kg": 1000.0}
UNITA_VOLUME = {"ml": 1.0, "l": 1000.0, "gtt": 0.05}

# Mappa delle forme di Giulbe (codice o nome) verso le righe dell'Allegato B (Tariffa 2017).
TN_FORMA_B = {
    "CPS": "CPS", "CRT": "CAR", "CRM": "SEM", "UNG": "SEM", "GEL": "SEM", "PST": "SEM",
    "LOZ": "LIQ", "SOL": "LIQ", "SCI": "LIQ", "SOS": "EMU", "SUP": "SUP", "OVU": "SUP", "COL": "COL",
    # forme standard Magistra aggiunte
    "BOL": "PIL", "CAC": "CPR", "CPR": "CPR", "CSP": "CPR", "CML": "CPR", "CIO": "CPR",
    "LEC": "CPR", "GLT": "CPR", "GOM": "CPR", "CND": "SUP", "CRO": "CPR", "FLM": "CPR",
    "GRN": "POL", "GRA": "POL", "DRV": "POL", "DPI": "POL", "CER": "SEM", "EMP": "SEM",
    "OME": "LIQ", "EML": "EMU", "ESS": "STE", "ESM": "STE", "ETR": "EST", "FIA": "STE",
    "LQD": "LIQ", "OLI": "LIQ", "OFL": "COL", "OFS": "COL",
}
TN_FORMA_B_NOME = {
    "capsule": "CPS", "cartine": "CAR", "crema": "SEM", "unguento": "SEM", "pomata": "SEM",
    "gel": "SEM", "pasta": "SEM", "lozione": "LIQ", "soluzione": "LIQ", "liquida": "LIQ",
    "sciroppo": "LIQ", "sospensione": "EMU", "emulsione": "EMU", "supposte": "SUP",
    "suppositori": "SUP", "ovuli": "SUP", "collirio": "COL", "polvere": "POL", "cartina": "CAR",
    "capsula": "CPS", "compresse": "CPR", "pillole": "PIL",
}
# forme di Giulbe le cui quantità del totale sono "unità" (capsule, cartine, ecc.) e non grammi
TN_FORME_A_UNITA = {"CPS", "CAR", "CPR", "PIL", "SUP"}


def _tn_int(valore, default: int) -> int:
    try:
        if valore in (None, ""):
            return int(default)
        return max(0, int(float(valore)))
    except (TypeError, ValueError):
        return int(default)


def tn_forma_key(forma: dict) -> str | None:
    """Restituisce la chiave Allegato B per una forma di Giulbe (per codice, poi per nome)."""
    cod = (forma.get("codice") or "").upper()
    if cod in TN_FORMA_B:
        return TN_FORMA_B[cod]
    nome = (forma.get("nome") or "").lower()
    for parola, key in TN_FORMA_B_NOME.items():
        if parola in nome:
            return key
    return None


def _tn_unita(prep: dict, forma: dict, totale_q: float):
    """Numero di unità/grammi della confezione, per gli aggiustamenti dell'Allegato B."""
    key = tn_forma_key(forma)
    forzato = prep.get("tn_unita")
    if forzato not in (None, ""):
        try:
            return float(forzato)
        except (TypeError, ValueError):
            pass
    if key in TN_FORME_A_UNITA:
        # forme a unità (capsule, compresse, ovuli, cartine, pillole): serve il NUMERO DI PEZZI.
        # Se la quantità totale è espressa in un'unità di conteggio (pz, cps, n, u...), è già il
        # numero di pezzi; altrimenti (es. grammi) non è deducibile e serve tn_unita.
        u = (prep.get("unita") or "").lower()
        if u in ("pz", "pezzi", "cps", "cpr", "n", "u", "ovuli", "supp", "pil", "cartine", "cartina", "supposte"):
            return totale_q or None
        return None
    return totale_q or None


def tn_costo_preparazione(forma: dict, n_componenti: int, n_operazioni: int, n_unita):
    """Costo di preparazione (Allegato B) PRIMA del +40%, più la stringa di dettaglio.
    Ritorna (costo|None, dettaglio)."""
    key = tn_forma_key(forma)
    if key is None or key not in TN.ALLEGATO_B:
        return None, ""
    b = TN.ALLEGATO_B[key]
    costo = TN.costo_preparazione(b, n_componenti, n_operazioni, n_unita)
    dett = f"{b.nome}: base {b.base:.2f}"
    extra = max(0, n_componenti - b.comp_inclusi)
    if b.max_componenti_extra is not None:
        extra = min(extra, b.max_componenti_extra)
    if extra:
        dett += f" + {extra}×{b.per_componente:.2f} comp."
    if n_operazioni:
        dett += f" + {n_operazioni}×{b.costo_operazione:.2f} op."
    return costo, dett


@dataclass
class Riga:
    voce: str
    dettaglio: str
    importo: float
    tipo: str  # materia | onorario | supplemento | recipiente | operazione | extra


@dataclass
class Risultato:
    righe: list[Riga] = field(default_factory=list)
    materie: float = 0.0
    onorario: float = 0.0
    supplementi: float = 0.0
    recipiente: float = 0.0
    totale: float = 0.0
    imponibile: float = 0.0
    iva: float = 0.0
    avvisi: list[str] = field(default_factory=list)
    componenti: list[dict] = field(default_factory=list)
    operazioni: float = 0.0          # onorari aggiuntivi delle operazioni tecnologiche
    contenitori: list[dict] = field(default_factory=list)
    n_confezioni: int = 1
    extra: float = 0.0               # altri costi configurabili (Configurazione prezzi)
    costi_extra: list[dict] = field(default_factory=list)
    costi_extra_scelti: list[int] = field(default_factory=list)  # id dei costi «a scelta» indicati nel payload
    prezzi_esempio: list[dict] = field(default_factory=list)     # voci usate con prezzo ancora «esempio»
    modo: str = "automatico"         # "automatico" (tariffa calcolata) o "manuale" (cifre inserite dall'operatore)

    def to_dict(self) -> dict:
        return {
            "righe": [r.__dict__ for r in self.righe],
            "materie": self.materie, "onorario": self.onorario,
            "supplementi": self.supplementi, "recipiente": self.recipiente,
            "totale": self.totale, "imponibile": self.imponibile, "iva": self.iva,
            "avvisi": self.avvisi, "componenti": self.componenti,
            "operazioni": self.operazioni, "contenitori": self.contenitori, "n_confezioni": self.n_confezioni,
            "extra": self.extra, "costi_extra": self.costi_extra, "costi_extra_scelti": self.costi_extra_scelti,
            "prezzi_esempio": self.prezzi_esempio, "modo": self.modo,
        }


def risultato_manuale(dati: dict, n_confezioni: int = 1, iva_pct: float = 10.0,
                      iva_inclusa: bool = True) -> "Risultato":
    """Costruisce un Risultato dalle cifre inserite a mano dall'operatore (tariffa manuale).
    L'operatore è libero di modificare ogni voce e il totale; qui non si ricalcola nulla."""
    materie = _f(dati.get("materie"))
    onorario = _f(dati.get("onorario"))
    supplementi = _f(dati.get("supplementi"))
    recipiente = _f(dati.get("recipiente"))
    extra = _f(dati.get("extra"))
    totale = round(_f(dati.get("totale")), 2)
    if iva_inclusa:
        imponibile = round(totale / (1 + iva_pct / 100), 2)
    else:
        imponibile = round(totale, 2)
        totale = round(imponibile * (1 + iva_pct / 100), 2)
    iva = round(totale - imponibile, 2)
    righe = []
    for voce, imp, tp in (("Sostanze", materie, "materia"), ("Onorario", onorario, "onorario"),
                          ("Supplementi", supplementi, "supplemento"), ("Recipiente", recipiente, "recipiente"),
                          ("Altri costi", extra, "extra")):
        if imp:
            righe.append(Riga(voce, "inserito a mano", round(imp, 2), tp))
    return Risultato(righe=righe, materie=round(materie, 2), onorario=round(onorario, 2),
                     supplementi=round(supplementi, 2), recipiente=round(recipiente, 2), extra=round(extra, 2),
                     totale=totale, imponibile=imponibile, iva=iva, n_confezioni=max(1, int(n_confezioni or 1)),
                     avvisi=["Tariffa inserita manualmente dall'operatore."], modo="manuale")


def _f(v, default=0.0) -> float:
    try:
        if v is None or v == "":
            return default
        if isinstance(v, str):
            v = v.replace(",", ".")
        x = float(v)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def arrotonda(valore: float, passo: float = 0.01) -> float:
    """Arrotondamento commerciale (metà per eccesso) al passo indicato."""
    if passo <= 0:
        passo = 0.01
    # round(…, 9) elimina il rumore float (es. 12.345/0.01 = 1234.4999…); floor(x+0.5) evita
    # l'arrotondamento "bancario" di round() (0.125 -> 0.12 invece di 0.13)
    return round(math.floor(round(valore / passo, 9) + 0.5) * passo + 1e-9, 2)


def quantita_in_unita_totale(quantita: float, unita: str, totale: float, unita_totale: str) -> float | None:
    """Quantità di un componente espressa nell'unità del totale (per il calcolo del q.b.).

    None se non convertibile senza densità (es. ml in una preparazione in g)."""
    u = (unita or "g").lower().replace("μ", "µ")
    ut = (unita_totale or "g").lower()
    if u == ut:
        return quantita
    if u == "%":
        return quantita * totale / 100.0
    if u in UNITA_MASSA and ut in UNITA_MASSA:
        return quantita * UNITA_MASSA[u] / UNITA_MASSA[ut]
    if u in UNITA_VOLUME and ut in UNITA_VOLUME:
        return quantita * UNITA_VOLUME[u] / UNITA_VOLUME[ut]
    return None


def quantita_in_unita_sostanza(quantita: float, unita: str, sostanza: dict, totale: float, unita_totale: str) -> tuple[float, str | None]:
    """Converte la quantità di un componente nell'unità di prezzo della sostanza (g o ml)."""
    unita = (unita or "g").lower().replace("μ", "µ")
    target = (sostanza.get("unita") or "g").lower()
    dens = _f(sostanza.get("densita"), 1.0) or 1.0
    if unita == "%":
        quantita = quantita * totale / 100.0
        unita = (unita_totale or "g").lower()
        if unita not in UNITA_MASSA and unita not in UNITA_VOLUME:
            unita = "g"
    if unita in UNITA_MASSA:
        grammi = quantita * UNITA_MASSA[unita]
        if target in UNITA_MASSA:
            return grammi / UNITA_MASSA[target], None
        return grammi / dens, None  # g -> ml
    if unita in UNITA_VOLUME:
        ml = quantita * UNITA_VOLUME[unita]
        if target in UNITA_VOLUME:
            return ml / UNITA_VOLUME[target], None
        return ml * dens, None  # ml -> g
    return quantita, f"Unità '{unita}' non convertibile per {sostanza.get('nome')}: usata così com'è"


def calcola(prep: dict, componenti: list[dict], sostanze: dict[int | str, dict], forma: dict | None,
            supplementi: list[dict], parametri: dict, supplementi_manuali: list[str] | None = None,
            contenitori: list[dict] | None = None, operazioni: list[dict] | None = None,
            costi_extra: list[dict] | None = None) -> Risultato:
    """Calcola il prezzo. `sostanze` è indicizzato per id e per nome minuscolo.

    Aggiunte retrocompatibili (tutte facoltative):
      - componente["perdita"]: % di eccesso di lavorazione: si pesa (e si paga) teorica × (1 + perdita/100);
      - prep["n_confezioni"]: numero di confezioni (multiflacone): il recipiente fisso della forma si conta per confezione;
      - contenitori: [{"nome", "prezzo", "quantita"}] scelti dall'anagrafica: sostituiscono il recipiente fisso della forma;
      - operazioni: [{"nome", "onorario"}] operazioni tecnologiche con eventuale onorario aggiuntivo;
      - costi_extra: [{"id", "descrizione", "importo", "modalita": sempre|forme|scelta, "forme": [id forma]}] altri costi
        configurabili; quelli «a scelta» si applicano solo se il loro id è in prep["costi_extra"];
      - ogni voce (sostanza, forma, supplemento, contenitore, operazione, costo) può avere "prezzo_stato":
        se vale "esempio" la voce usata finisce in Risultato.prezzi_esempio (prezzo non ancora confermato).
    """
    r = Risultato()
    try:
        n_conf = max(int(_f(prep.get("n_confezioni"), 1) or 1), 1)
    except (TypeError, ValueError, OverflowError):
        n_conf = 1
    r.n_confezioni = n_conf
    passo = _f(parametri.get("arrotondamento"), 0.01)
    ricarico = _f(parametri.get("ricarico_sostanze"), 1.0) or 1.0
    totale_q = _f(prep.get("quantita"))
    unita_tot = prep.get("unita") or (forma or {}).get("unita") or "g"
    supplementi_manuali = supplementi_manuali or []

    # quantità "q.b. a" : il resto fino al totale (solo se stessa unità di misura)
    noti = 0.0
    for c in componenti:
        if not c.get("qb") and (c.get("nome") or "").strip():
            noti += quantita_in_unita_totale(_f(c.get("quantita")), c.get("unita") or "g", totale_q, unita_tot) or 0.0

    ha_pericolose = False
    ha_stupefacenti = False
    ha_dopanti = False
    for c in componenti:
        nome = (c.get("nome") or "").strip()
        if not nome:
            continue
        s = None
        if c.get("sostanza_id"):
            try:
                s = sostanze.get(int(c["sostanza_id"]))
            except (TypeError, ValueError):
                s = None
        if s is None:
            s = sostanze.get(nome.lower())
        qta = _f(c.get("quantita"))
        unita = c.get("unita") or "g"
        if c.get("qb"):
            if totale_q and unita == unita_tot:
                qta = max(totale_q - noti, 0)
            elif not qta:
                r.avvisi.append(f"{nome}: q.b. senza quantità totale nella stessa unità, costo non calcolato")
        perdita = min(max(_f(c.get("perdita")), 0.0), 100.0)
        info = {"nome": nome, "quantita": round(qta, 4), "unita": unita, "qb": bool(c.get("qb")), "costo": 0.0,
                "sostanza_id": s["id"] if s else None}
        if perdita:
            info["perdita"] = perdita
            info["quantita_pesata"] = round(qta * (1 + perdita / 100.0), 4)
            qta = qta * (1 + perdita / 100.0)
        if s is None:
            r.avvisi.append(f"{nome}: sostanza non in banca dati, costo 0 (aggiungila o correggi il nome)")
            r.componenti.append(info)
            continue
        q_conv, warn = quantita_in_unita_sostanza(qta, unita, s, totale_q, unita_tot)
        if warn:
            r.avvisi.append(warn)
        costo = q_conv * _f(s.get("prezzo_grammo")) * ricarico
        _esempio(r, s, "sostanza", s.get("nome") or nome)
        info["costo"] = round(costo, 4)
        r.componenti.append(info)
        r.materie += costo
        if s.get("pericolosa"):
            ha_pericolose = True
        if s.get("stupefacente"):
            ha_stupefacenti = True
        if s.get("dopante"):
            ha_dopanti = True
        r.righe.append(Riga(nome, f"{_fmt(q_conv)} {s.get('unita','g')} × {_euro(_f(s.get('prezzo_grammo')))}/{s.get('unita','g')}"
                            + (f" (incl. perdita {_fmt(perdita)}%)" if perdita else ""),
                            round(costo, 4), "materia"))

    # Default NAZIONALE: Tariffa 2017 (Allegato B). Così tutte le farmacie calcolano l'onorario
    # allo stesso modo; solo chi imposta esplicitamente "classico" usa il vecchio metodo.
    motore = (parametri.get("motore_tariffa") or "tn2017").lower()

    if forma and motore == "tn2017":
        # Tariffa Nazionale 2017 (DM 22/9/2017): costo di preparazione da Allegato B,
        # incremento del 40% (art. 7). I componenti/operazioni possono essere forzati dal
        # preparato (tn_componenti / tn_operazioni) altrimenti sono dedotti dalla composizione.
        n_comp_eff = _tn_int(prep.get("tn_componenti"), sum(1 for c in componenti if (c.get("nome") or "").strip()))
        # Operazioni tecnologiche "in più" (Allegato B): ogni forma ne include un certo numero
        # nel costo base; solo quelle selezionate OLTRE le incluse costano 2,30 € l'una.
        # Il campo manuale tn_operazioni, se valorizzato, forza il numero di operazioni extra.
        incluse = _tn_int(forma.get("operazioni_incluse"), 2)
        n_sel = len(operazioni or [])
        n_op_eff = _tn_int(prep.get("tn_operazioni"), max(0, n_sel - incluse))
        n_unita = _tn_unita(prep, forma, totale_q)
        prep_b, dett_b = tn_costo_preparazione(forma, n_comp_eff, n_op_eff, n_unita)
        if prep_b is None:
            r.avvisi.append(f"Forma «{forma.get('nome')}» non mappata nella Tariffa 2017: costo di preparazione non calcolato")
        else:
            onor = prep_b * TN.INCREMENTO
            r.onorario = onor
            _esempio(r, forma, "forma", f"Costo di preparazione · {forma.get('nome')}")
            # dettaglio parlante: componenti, operazioni minime incluse + eventuali in più, incremento 40%
            op_incl = min(n_sel, incluse)
            dett_full = f"{dett_b} · {n_comp_eff} compon. · {op_incl} oper. tecnol. minime incluse · +40% (TN2017)"
            r.righe.append(Riga("Costo di preparazione (TN2017)", dett_full, round(onor, 2), "onorario"))
        rec = _f(forma.get("recipiente"))
        if rec and not contenitori:
            r.recipiente = rec
            r.righe.append(Riga("Recipiente", "Contenitore e chiusura", round(rec, 2), "recipiente"))
    elif forma:
        base = _f(forma.get("onorario_base"))
        qb = _f(forma.get("quantita_base"))
        qi = _f(forma.get("quantita_incremento"))
        inc = _f(forma.get("incremento"))
        onor = base
        dettaglio = f"{forma.get('nome')} fino a {_fmt(qb)} {forma.get('unita')}"
        if totale_q > qb and qi > 0 and inc > 0:
            n = math.ceil((totale_q - qb) / qi - 1e-9)
            onor += n * inc
            dettaglio += f" + {n} × {_euro(inc)} (ogni {_fmt(qi)} {forma.get('unita')} in più)"
        r.onorario = onor
        _esempio(r, forma, "forma", f"Onorario · {forma.get('nome')}")
        r.righe.append(Riga("Onorario professionale", dettaglio, round(onor, 2), "onorario"))
        rec = _f(forma.get("recipiente"))
        if rec and not contenitori:
            r.recipiente = rec
            r.righe.append(Riga("Recipiente", "Contenitore e chiusura", round(rec, 2), "recipiente"))
    else:
        r.avvisi.append("Forma farmaceutica non selezionata: onorario non calcolato")

    for ct in contenitori or []:
        q = _f(ct.get("quantita"), 1)
        imp = _f(ct.get("prezzo")) * q
        r.recipiente += imp
        _esempio(r, ct, "contenitore", ct.get("nome") or "Contenitore")
        r.contenitori.append({"id": ct.get("id"), "nome": ct.get("nome"), "quantita": q, "prezzo": _f(ct.get("prezzo")),
                              "importo": round(imp, 4)})
        r.righe.append(Riga("Contenitore", f"{ct.get('nome', '')} · {_fmt(q)} × {_euro(_f(ct.get('prezzo')))}", round(imp, 2), "recipiente"))

    for op in operazioni or []:
        imp = _f(op.get("onorario"))
        _esempio(r, op, "operazione", op.get("nome") or "Operazione tecnologica")
        # In Tariffa 2017 le operazioni tecnologiche sono già conteggiate nel costo di
        # preparazione (2,30 € l'una oltre quelle incluse): non si sommano come onorario a parte.
        if imp and motore != "tn2017":
            r.operazioni += imp
            r.righe.append(Riga("Operazione tecnologica", op.get("nome", ""), round(imp, 2), "operazione"))

    if motore == "tn2017":
        # Art. 8: 2,50 € per ciascuna categoria presente (pericolosa / stupefacente / doping), max 3.
        categorie = []
        if ha_pericolose:
            categorie.append("sostanza pericolosa")
        if ha_stupefacenti:
            categorie.append("stupefacente")
        if ha_dopanti:
            categorie.append("doping")
        for etichetta in categorie[:3]:
            r.supplementi += TN.SUPPLEMENTO
            r.righe.append(Riga("Supplemento", f"{etichetta} (art. 8)", TN.SUPPLEMENTO, "supplemento"))
    else:
      for s in supplementi:
        cond = s.get("condizione")
        applica = (cond == "pericolosa" and ha_pericolose) or (cond == "stupefacente" and ha_stupefacenti) \
            or (s.get("codice") in supplementi_manuali)
        if applica and _f(s.get("importo")):
            _esempio(r, s, "supplemento", s.get("descrizione") or "Supplemento")
            r.supplementi += _f(s.get("importo"))
            r.righe.append(Riga("Supplemento", s.get("descrizione", ""), round(_f(s.get("importo")), 2), "supplemento"))

    scelti = []
    for x in (prep.get("costi_extra") or []) if isinstance(prep.get("costi_extra"), list) else []:
        try:
            i = int(x.get("id") if isinstance(x, dict) else x)
        except (TypeError, ValueError):
            continue
        if i not in scelti:
            scelti.append(i)
    r.costi_extra_scelti = scelti
    forma_id = (forma or {}).get("id")
    for ce in costi_extra or []:
        mod = ce.get("modalita") or "sempre"
        forme_ce = [int(_f(x)) for x in (ce.get("forme") or [])]
        applica = (mod == "sempre") or (mod == "forme" and forma_id is not None and int(forma_id) in forme_ce) \
            or (mod == "scelta" and ce.get("id") in scelti)
        imp = _f(ce.get("importo"))
        if not applica or not imp:
            continue
        r.extra += imp
        _esempio(r, ce, "extra", ce.get("descrizione") or "Altro costo")
        r.costi_extra.append({"id": ce.get("id"), "descrizione": ce.get("descrizione"), "importo": round(imp, 2), "modalita": mod})
        r.righe.append(Riga("Altri costi", ce.get("descrizione") or "", round(imp, 2), "extra"))

    # Multi-confezione: tutto il calcolo sopra è riferito a UNA confezione (quantità e formula
    # inserite sono "per confezione"). Con N confezioni ogni voce — materie, onorario, operazioni,
    # supplementi, recipiente, altri costi — si moltiplica per N (prezzo di una confezione × N).
    if n_conf > 1:
        for _a in ("materie", "onorario", "operazioni", "supplementi", "recipiente", "extra"):
            setattr(r, _a, getattr(r, _a) * n_conf)
        for _rg in r.righe:
            _rg.importo = round(_rg.importo * n_conf, 4)
            if n_conf > 1 and "× " not in _rg.dettaglio:
                _rg.dettaglio = (_rg.dettaglio + f"  × {n_conf} conf.").strip()
        for _c in r.componenti:
            if _c.get("costo"):
                _c["costo"] = round(_c["costo"] * n_conf, 4)
        for _ct in r.contenitori:
            if _ct.get("importo"):
                _ct["importo"] = round(_ct["importo"] * n_conf, 4)

    lordo = r.materie + r.onorario + r.operazioni + r.supplementi + r.recipiente + r.extra
    iva_pct = _f(parametri.get("iva"), 10)
    # TN2017 (art. 3 c.2): l'IVA 10% si aggiunge SEMPRE al prezzo netto calcolato.
    if motore != "tn2017" and str(parametri.get("iva_inclusa", "1")) == "1":
        r.totale = arrotonda(lordo, passo)
    else:
        r.totale = arrotonda(lordo * (1 + iva_pct / 100), passo)
    r.imponibile = round(r.totale / (1 + iva_pct / 100), 2)
    r.iva = round(r.totale - r.imponibile, 2)
    r.materie = round(r.materie, 2)
    r.onorario = round(r.onorario, 2)
    r.supplementi = round(r.supplementi, 2)
    r.recipiente = round(r.recipiente, 2)
    r.operazioni = round(r.operazioni, 2)
    r.extra = round(r.extra, 2)
    return r


def _esempio(r: Risultato, voce: dict | None, tipo: str, nome: str) -> None:
    """Registra una voce usata nel calcolo il cui prezzo è ancora «esempio» (non confermato dal farmacista)."""
    if not voce or voce.get("prezzo_stato") != "esempio":
        return
    chiave = (tipo, voce.get("id"), nome)
    if any((e["tipo"], e["id"], e["nome"]) == chiave for e in r.prezzi_esempio):
        return
    r.prezzi_esempio.append({"tipo": tipo, "id": voce.get("id"), "nome": nome})


def _fmt(x: float) -> str:
    s = f"{x:,.3f}".rstrip("0").rstrip(".")
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _euro(x: float) -> str:
    return "€ " + f"{x:,.3f}".rstrip("0").rstrip(".").replace(",", "X").replace(".", ",").replace("X", ".") if x < 1 else \
        "€ " + f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
