"""Avvisi di compilazione (etichetta e preparazione), sostanze dopanti e stampa su fogli A4 a griglia.

Regole: ogni farmacia può attivare/disattivare ogni regola e decidere se blocca (tabella avvisi_regole).
Politica di default: «avvisa con conferma, blocca solo i gravi». I gravi bloccanti sono verificati anche
lato server (api_crea / api_modifica / api_stampa / stampa A4), così non si aggirano dal browser.
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import unicodedata
from datetime import date

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

import schema_avvisi_stampa as S

_H = None  # helper condivisi, impostati da register()

USO_SISTEMICO = ("interno", "rettale")


# =============================================================== utilità

def _h():
    if _H is None:
        raise RuntimeError("avvisi_stampa non registrato")
    return _H


def _db():
    return _h().db


def _fid() -> int:
    return _h().fid()


def norm_txt(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    s = s.lower().replace("’", "'")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def contiene_frase(testo, frase) -> bool:
    f = norm_txt(frase)
    return bool(f) and f in norm_txt(testo)


def frasi(par: dict | None = None) -> dict:
    par = par if par is not None else _h().parametri()
    return {"doping": (par.get("frase_doping") or S.FRASE_DOPING_DEFAULT).strip(),
            "pericolose": (par.get("frase_pericolose") or S.FRASE_PERICOLOSE_DEFAULT).strip()}


def regole_farmacia(farmacia_id: int | None = None) -> dict:
    """Configurazione effettiva delle regole: {codice: {attiva, livello, bloccante, titolo, descrizione, default}}."""
    fid = farmacia_id or _fid()
    salvate = {r["codice"]: r for r in _db().q("SELECT * FROM avvisi_regole WHERE farmacia_id=?", (fid,))}
    out = {}
    for codice, titolo, descr, livello in S.REGOLE:
        r = salvate.get(codice)
        out[codice] = {"codice": codice, "titolo": titolo, "descrizione": descr, "default": livello,
                       "attiva": bool(r["attiva"]) if r else True,
                       "livello": r["livello"] if r else livello,
                       "bloccante": bool(r["bloccante"]) if r else livello == "grave"}
    return out


def dopante_attivo(s: dict, uso: str) -> bool:
    if not s or not s.get("dopante"):
        return False
    if (uso or "") == "veterinario":
        return False
    if (s.get("dopante_condizione") or "") == "sistemico":
        return (uso or "esterno") in USO_SISTEMICO
    return True


# =============================================================== motore regole

def _risolvi(c: dict, idx: dict):
    h = _h()
    s = None
    sid = h.parse_float(c.get("sostanza_id")) if c.get("sostanza_id") not in (None, "") else None
    if sid is not None and sid == sid and abs(sid) < 1e12:
        s = idx.get(int(sid))
    return s or idx.get((c.get("nome") or "").strip().lower())


def _giacenze(farmacia_id: int) -> dict:
    oggi = date.today().isoformat()
    out: dict = {}
    # «valida» = quello che lo scarico può davvero usare (app.scarica_lotti): lotti Attivi, accettati conformi, non scaduti.
    # Quarantena / non conformi non contano, altrimenti l'avviso di giacenza insufficiente non scatta.
    scaricabile = ("IFNULL(stato,'A')='A' AND IFNULL(esito,'conforme')='conforme' AND "
                   "(IFNULL(non_scade,0)=1 OR scadenza IS NULL OR scadenza='' OR scadenza>=?)")
    for r in _db().q(f"SELECT sostanza_id, SUM(CASE WHEN {scaricabile} THEN quantita_residua ELSE 0 END) valida, "
                     "SUM(CASE WHEN IFNULL(non_scade,0)=0 AND scadenza<>'' AND scadenza<? THEN quantita_residua ELSE 0 END) scaduta, "
                     "COUNT(*) n FROM lotti WHERE farmacia_id=? GROUP BY sostanza_id", (oggi, oggi, farmacia_id)):
        out[r["sostanza_id"]] = {"valida": r["valida"] or 0, "scaduta": r["scaduta"] or 0, "n": r["n"]}
    return out


def _scarichi_propri(prep_id: int | None) -> dict:
    """Quantità già scaricate da questa preparazione (in modifica tornano disponibili)."""
    out: dict = {}
    if not prep_id:
        return out
    for c in _db().q("SELECT c.sostanza_id, c.scarichi_json FROM componenti c JOIN preparazioni p ON p.id=c.preparazione_id "
                     "WHERE c.preparazione_id=? AND p.farmacia_id=?", (prep_id, _fid())):
        for s in json.loads(c["scarichi_json"] or "[]"):
            out[c["sostanza_id"]] = out.get(c["sostanza_id"], 0) + (s.get("q") or 0)
    return out


_CAMPI_TESTO = ("tipo", "uso", "nome", "forma_nome", "unita", "paziente", "medico", "ricetta", "posologia", "avvertenze", "scadenza")


def _testi(payload: dict) -> dict:
    """Copia del payload con i campi di testo come stringhe (un numero o una lista dal client non deve dare 500)."""
    t = lambda v: v if isinstance(v, str) or v is None else str(v)  # noqa: E731
    p = {**payload, **{k: t(payload.get(k)) for k in _CAMPI_TESTO if k in payload}}
    comps = payload.get("componenti")
    p["componenti"] = [{**c, "nome": t(c.get("nome")), "unita": t(c.get("unita"))}
                       for c in (comps if isinstance(comps, list) else []) if isinstance(c, dict)]
    return p


def verifica(payload: dict, fase: str = "salvataggio", prep_id: int | None = None) -> dict:
    """Applica le regole attive al payload dell'editor. Restituisce {avvisi, bloccante, conteggi}."""
    payload = _testi(payload)
    h = _h()
    tariffa = h.tariffa
    pf = h.parse_float
    fid = _fid()
    reg = regole_farmacia(fid)
    par = h.parametri()
    fr = frasi(par)
    idx = h.sostanze_index()
    out: list[dict] = []

    def add(codice, testo, campo=None, azione=None, dettaglio=None):
        r = reg[codice]
        if not r["attiva"]:
            return
        a = {"codice": codice, "livello": r["livello"], "bloccante": bool(r["bloccante"]), "testo": testo,
             "titolo": r["titolo"], "campo": campo}
        if azione:
            a["azione"] = azione
        if dettaglio:
            a["dettaglio"] = dettaglio
        out.append(a)

    comps = [c for c in (payload.get("componenti") or []) if isinstance(c, dict) and (c.get("nome") or "").strip()]
    tipo = payload.get("tipo") or "magistrale"
    uso = payload.get("uso") or "esterno"
    tot = pf(payload.get("quantita"))
    unita_tot = payload.get("unita") or "g"
    avvertenze = payload.get("avvertenze") or ""

    forma = None
    if pf(payload.get("forma_id")):
        forma = _db().q("SELECT * FROM forme WHERE id=? AND farmacia_id=?", (int(pf(payload["forma_id"])), fid), one=True)
    forma_nome = (forma["nome"] if forma else payload.get("forma_nome")) or ""

    # --- dati generali
    if not (payload.get("nome") or "").strip():
        add("nome_mancante", "Manca il nome della preparazione.", "nome")
    if not forma and not (payload.get("forma_nome") or "").strip():
        add("forma_mancante", "Forma farmaceutica non selezionata: l'onorario e la validità potrebbero non essere corretti.", "forma")
    if tipo == "magistrale":
        if not (payload.get("paziente") or "").strip():
            add("paziente_mancante", "Paziente non indicato (bastano le iniziali).", "paziente")
        if not (payload.get("medico") or "").strip():
            add("medico_mancante", "Medico prescrittore non indicato per una preparazione magistrale.", "medico")
    if uso == "interno" and not (payload.get("posologia") or "").strip():
        add("posologia_mancante", "Uso interno senza posologia: indicala in etichetta.", "posologia")
    if not payload.get("scadenza") and not pf(payload.get("validita_giorni")) and not (forma and forma["validita_giorni"]):
        add("scadenza_mancante", "Data limite di utilizzo non indicata.", "scadenza")

    # --- quantità
    if any(c.get("qb") for c in comps) and not tot:
        add("qb_senza_totale", "C'è un componente «q.b.» ma manca la quantità totale: impossibile calcolare quanto basta.", "quantita")
    if tot:
        somma = 0.0
        for c in comps:
            if c.get("qb"):
                continue
            q = tariffa.quantita_in_unita_totale(pf(c.get("quantita"), 0) or 0, c.get("unita") or "g", tot, unita_tot)
            somma += q or 0
        if somma > tot * 1.0005 + 1e-9:
            add("somma_eccede", f"La somma dei componenti ({h.fmt_num(round(somma, 3))} {unita_tot}) supera la quantità totale "
                                f"({h.fmt_num(tot)} {unita_tot}).", "quantita")

    # --- sterile / oftalmico
    if uso == "oftalmico" or re.search(r"collir|oftalm|steril|iniett|parenter", norm_txt(forma_nome)):
        add("sterile", "Preparazione oftalmica o sterile: richiede laboratorio e procedure sterili (NBP-FU integrali). "
                       "Non allestire senza i requisiti.", "forma")

    # --- componenti
    giac = _giacenze(fid) if fase != "stampa" else {}
    propri = _scarichi_propri(prep_id) if fase != "stampa" else {}
    dopanti, stupef, peric = [], [], []
    for c in comps:
        nome = c["nome"].strip()
        s = _risolvi(c, idx)
        if not s:
            add("sostanza_sconosciuta", f"«{nome}» non è in banca dati: costo 0 e nessuno scarico di magazzino.", "componenti",
                dettaglio=nome)
            continue
        if dopante_attivo(s, uso):
            dopanti.append(s["nome"])
        if s.get("stupefacente"):
            stupef.append(f"{s['nome']} ({s['stupefacente']})")
        if s.get("pericolosa"):
            peric.append(s["nome"])
        if fase == "stampa":
            continue
        # quantità richiesta nell'unità della sostanza
        q = pf(c.get("quantita"), 0) or 0
        if c.get("qb") and tot:
            noti = sum(tariffa.quantita_in_unita_totale(pf(x.get("quantita"), 0) or 0, x.get("unita") or "g", tot, unita_tot) or 0
                       for x in comps if not x.get("qb"))
            q = max(tot - noti, 0)
        if q <= 0:
            continue
        need, _ = tariffa.quantita_in_unita_sostanza(q, (c.get("unita") or "g") if not c.get("qb") else unita_tot, s, tot or 0, unita_tot)
        gi = giac.get(s["id"], {"valida": 0, "scaduta": 0, "n": 0})
        disp = gi["valida"] + propri.get(s["id"], 0)
        if need > disp + 1e-6:
            if gi["scaduta"] > 0 and disp <= 1e-9:
                add("lotto_scaduto", f"{s['nome']}: in magazzino solo lotti scaduti ({h.fmt_num(round(gi['scaduta'], 3))} {s['unita']}). "
                                     "Carica un lotto valido.", "componenti", dettaglio=s["nome"])
            elif not gi["n"]:
                add("giacenza_insufficiente", f"{s['nome']}: nessun lotto caricato, lo scarico di magazzino non sarà possibile.",
                    "componenti", dettaglio=s["nome"])
            else:
                add("giacenza_insufficiente", f"{s['nome']}: servono {h.fmt_num(round(need, 3))} {s['unita']}, "
                                              f"disponibili {h.fmt_num(round(disp, 3))} {s['unita']} nei lotti validi.",
                    "componenti", dettaglio=s["nome"])

    if dopanti:
        elenco = ", ".join(sorted(set(dopanti)))
        if not contiene_frase(avvertenze, fr["doping"]):
            add("doping_frase", f"Contiene sostanze dopanti ({elenco}): in etichetta manca la frase prevista (L. 376/2000).",
                "avvertenze", azione={"tipo": "aggiungi_testo", "campo": "avvertenze", "testo": fr["doping"],
                                      "label": "Aggiungi frase doping"})
        add("doping_ricetta", f"Sostanze dopanti ({elenco}): ricetta non ripetibile da conservare e dati da trasmettere al "
                              "Ministero della Salute (da verificare sulla normativa vigente).", "ricetta")
    if stupef:
        add("stupefacente", f"Contiene stupefacenti: {', '.join(stupef)}. Serve la ricetta prevista dal DPR 309/90 e la registrazione "
                            "nel registro di entrata e uscita." + ("" if (payload.get("ricetta") or "").strip()
                                                                    else " Manca il riferimento della ricetta."), "ricetta")
    if peric and not avvertenze.strip():
        add("pericolose_frase", f"Contiene sostanze pericolose ({', '.join(sorted(set(peric)))}): aggiungi le avvertenze.",
            "avvertenze", azione={"tipo": "aggiungi_testo", "campo": "avvertenze", "testo": fr["pericolose"],
                                  "label": "Aggiungi avvertenza"})

    # --- prezzo calcolato con valori di esempio non confermati (Configurazione prezzi)
    if reg.get("prezzo_esempio", {}).get("attiva"):
        esempi = prezzi_esempio(payload, fase, prep_id)
        if esempi:
            nomi = [e.get("nome") or "" for e in esempi]
            elenco = ", ".join(nomi[:4]) + (f" e altri {len(nomi) - 4}" if len(nomi) > 4 else "")
            add("prezzo_esempio", f"Il prezzo usa {len(nomi)} {'valore di esempio non ufficiale' if len(nomi) == 1 else 'valori di esempio non ufficiali'} "
                                  f"({elenco}): sostituiscili o confermali in Configurazione prezzi.", None,
                azione={"tipo": "link", "url": "/app/prezzi?stato=esempio", "label": "Apri Configurazione prezzi"})

    ordine = {"grave": 0, "attenzione": 1, "info": 2}
    out.sort(key=lambda a: (not a["bloccante"], ordine.get(a["livello"], 3)))
    cont = {k: sum(1 for a in out if a["livello"] == k) for k in ("grave", "attenzione", "info")}
    return {"avvisi": out, "bloccante": any(a["bloccante"] for a in out), "conteggi": cont}


def prezzi_esempio(payload: dict, fase: str, prep_id: int | None) -> list[dict]:
    """Voci del prezzo ancora «esempio»: dal prezzo salvato per una preparazione registrata in stampa,
    altrimenti ricalcolando il prezzo del payload dell'editor."""
    try:
        if fase == "stampa" and prep_id:
            p = _db().q("SELECT prezzo_json FROM preparazioni WHERE id=? AND farmacia_id=?", (prep_id, _fid()), one=True)
            return (json.loads(p["prezzo_json"] or "{}").get("prezzi_esempio") or []) if p else []
        res, _forma = _h().calcola_prezzo(json.loads(json.dumps(payload, default=str)))
        return res.prezzi_esempio
    except Exception:  # noqa: BLE001 — un avviso non deve mai impedire salvataggio o stampa
        return []


def payload_da_prep(pid: int, revisione: int | None = None, etichetta: dict | None = None) -> dict:
    """Ricostruisce il payload dell'editor da una preparazione salvata; avvertenze dall'etichetta (revisione o bozza)."""
    h = _h()
    p = h.get_prep(pid)
    comps = h.comps_of(pid)
    payload = {k: p[k] for k in ("tipo", "nome", "forma_id", "forma_nome", "quantita", "unita", "uso", "paziente", "medico",
                                 "ricetta", "posologia", "avvertenze", "scadenza", "data_preparazione")}
    payload["componenti"] = [{"nome": c["nome"], "sostanza_id": c["sostanza_id"], "quantita": c["quantita"], "unita": c["unita"],
                              "qb": c["qb"]} for c in comps]
    if isinstance(etichetta, dict):
        dati = etichetta
    else:
        e = _db().q("SELECT dati_json FROM etichette WHERE preparazione_id=? " + ("AND revisione=? " if revisione else "") +
                    "ORDER BY revisione DESC LIMIT 1", (pid, revisione) if revisione else (pid,), one=True)
        dati = json.loads(e["dati_json"]) if e else {}
    if isinstance(dati.get("avvertenze"), str):
        payload["avvertenze"] = dati["avvertenze"]
    return payload


def blocchi(payload: dict, fase: str = "salvataggio", prep_id: int | None = None) -> list[dict]:
    """Solo gli avvisi bloccanti attivi (usato dal server per rifiutare con 422)."""
    return [a for a in verifica(payload, fase, prep_id)["avvisi"] if a["bloccante"]]


def risposta_blocco(bl: list[dict]):
    testo = "Operazione bloccata da avvisi gravi: " + " ".join(a["testo"] for a in bl)
    return jsonify({"errore": testo, "errori": [a["testo"] for a in bl], "avvisi": bl, "bloccante": True}), 422


def blocchi_stampa(pid: int, revisione=None) -> list[dict]:
    rev = _h().parse_float(revisione)
    return blocchi(payload_da_prep(pid, int(rev) if rev else None), "stampa", pid)


def audit_conferma(prep_id, fase: str, avvisi) -> None:
    """Registra nel registro attività che l'operatore ha confermato procedendo nonostante gli avvisi."""
    if not isinstance(avvisi, list) or not avvisi:
        return
    pul = [{"codice": str(a.get("codice") or "")[:40], "livello": str(a.get("livello") or "")[:12],
            "testo": str(a.get("testo") or "")[:300]} for a in avvisi[:30] if isinstance(a, dict)]
    _db().audit(_fid(), g.user["id"], f"avvisi confermati ({fase})"[:60], "preparazione", prep_id,
                {"avvisi": pul, "n": len(pul)})


# =============================================================== fogli A4

def geometria(f) -> dict:
    """Dimensione casella e posizione (mm) di ogni casella, numerate da 1 per righe (sinistra→destra, alto→basso)."""
    f = dict(f)
    r, c = max(int(f["righe"]), 1), max(int(f["colonne"]), 1)
    pl, ph = float(f.get("pagina_l") or 210), float(f.get("pagina_h") or 297)
    w = (pl - f["margine_sx"] - f["margine_dx"] - (c - 1) * f["spaziatura_h"]) / c
    hh = (ph - f["margine_sup"] - f["margine_inf"] - (r - 1) * f["spaziatura_v"]) / r
    celle = []
    for i in range(r * c):
        rr, cc = divmod(i, c)
        celle.append({"n": i + 1, "x": round(f["margine_sx"] + cc * (w + f["spaziatura_h"]), 3),
                      "y": round(f["margine_sup"] + rr * (hh + f["spaziatura_v"]), 3)})
    f.update({"larghezza": round(w, 2), "altezza": round(hh, 2), "totale": r * c, "celle": celle, "pagina_l": pl, "pagina_h": ph})
    return f


def valida_formato(d: dict) -> tuple[dict, list[str]]:
    pf = _h().parse_float
    err = []
    out = {"nome": (d.get("nome") or "").strip()[:80]}
    if not out["nome"]:
        err.append("Dai un nome al formato.")
    for k, lo, hi in (("righe", 1, 20), ("colonne", 1, 8)):
        v = pf(d.get(k))
        if v is None or int(v) != v or not lo <= v <= hi:
            err.append(f"{k.capitalize()}: un numero intero tra {lo} e {hi}.")
            v = lo
        out[k] = int(v)
    for k in ("margine_sup", "margine_inf", "margine_sx", "margine_dx", "spaziatura_h", "spaziatura_v"):
        v = pf(d.get(k), 0)
        if v is None or v < 0 or v > 100:
            err.append("Margini e spaziature: valori in mm tra 0 e 100.")
            v = 0
        out[k] = v
    for k in ("offset_x", "offset_y"):
        v = pf(d.get(k), 0)
        if v is None or abs(v) > 20:
            err.append("Calibrazione: offset tra −20 e +20 mm.")
            v = 0
        out[k] = v
    if not err:
        geo = geometria({**out, "pagina_l": 210, "pagina_h": 297})
        if geo["larghezza"] < 15 or geo["altezza"] < 10:
            err.append(f"Le caselle risultano troppo piccole ({geo['larghezza']}×{geo['altezza']} mm): controlla margini e spaziature.")
    return out, err


def get_formato(formato_id) -> dict:
    f = _db().q("SELECT * FROM fogli_formati WHERE id=? AND farmacia_id=?", (formato_id, _fid()), one=True)
    if not f:
        abort(404)
    return f


def stato_foglio(formato_id: int) -> dict:
    f = geometria(get_formato(formato_id))
    occ = _db().q("SELECT fp.*, p.numero, p.anno, p.nome pnome, u.nome operatore FROM fogli_posizioni fp "
                  "LEFT JOIN preparazioni p ON p.id=fp.preparazione_id AND p.farmacia_id=fp.farmacia_id "
                  "LEFT JOIN utenti u ON u.id=fp.operatore_id WHERE fp.farmacia_id=? AND fp.formato_id=? ORDER BY fp.posizione",
                  (_fid(), formato_id))
    occupate = []
    for o in occ:
        occupate.append({"posizione": o["posizione"], "preparazione_id": o["preparazione_id"],
                         "numero": f"{int(o['numero']):04d}/{o['anno']}" if o["numero"] else None, "nome": o["pnome"],
                         "revisione": o["revisione"], "operatore": o["operatore"], "data": o["created_at"],
                         "manuale": bool(o["manuale"]), "nota": o["nota"]})
    usate = {o["posizione"] for o in occupate}
    libere = [n for n in range(1, f["totale"] + 1) if n not in usate]
    # proposta: la prima libera DOPO l'ultima usata (le caselle prima si considerano già staccate dal foglio);
    # se non ce ne sono, la prima libera in assoluto (es. caselle liberate a mano)
    dopo = [n for n in libere if n > max(usate)] if usate else libere
    proposta = (dopo or libere or [None])[0]
    return {"formato": f, "occupate": occupate, "libere": len(libere), "prima_libera": proposta,
            "prima_libera_assoluta": libere[0] if libere else None}


def formati_farmacia() -> list[dict]:
    return [geometria(f) for f in _db().q("SELECT * FROM fogli_formati WHERE farmacia_id=? ORDER BY predefinito DESC, sistema DESC, "
                                          "righe*colonne, id", (_fid(),))]


# =============================================================== rotte

def register(app, h) -> None:
    global _H
    _H = h
    db = h.db
    login_required, role_required, fid = h.login_required, h.role_required, h.fid

    def doping_ids(ids) -> set:
        ids = [int(i) for i in ids if i]
        if not ids:
            return set()
        qm = ",".join("?" * len(ids))
        rows = db.q(f"SELECT c.preparazione_id pid, p.uso, s.dopante, s.dopante_condizione FROM componenti c "
                    f"JOIN preparazioni p ON p.id=c.preparazione_id JOIN sostanze s ON s.id=c.sostanza_id "
                    f"WHERE p.farmacia_id=? AND s.dopante=1 AND c.preparazione_id IN ({qm})", [fid()] + ids)
        return {r["pid"] for r in rows if dopante_attivo(r, r["uso"])}

    app.jinja_env.globals["doping_ids"] = lambda rows: doping_ids([r["id"] for r in rows])

    # ------------------------------------------------------- registro: filtro «solo doping»
    orig_registro = app.view_functions.get("preparazioni")

    def _registro_doping():
        qtxt = (request.args.get("q") or "").strip()
        anno = request.args.get("anno") or ""
        stato = request.args.get("stato") or ""
        page = max(int(h.parse_float(request.args.get("p"), 1) or 1), 1)
        where = ["p.farmacia_id=?", "EXISTS (SELECT 1 FROM componenti c JOIN sostanze s ON s.id=c.sostanza_id "
                                    "WHERE c.preparazione_id=p.id AND s.dopante=1 AND (IFNULL(s.dopante_condizione,'')='' "
                                    "OR p.uso IN ('interno','rettale')) AND p.uso!='veterinario')"]
        args: list = [fid()]
        if qtxt:
            where.append("(p.nome LIKE ? OR p.paziente LIKE ? OR p.medico LIKE ? OR CAST(p.numero AS TEXT)=? OR EXISTS "
                         "(SELECT 1 FROM componenti c WHERE c.preparazione_id=p.id AND c.nome LIKE ?))")
            like = f"%{qtxt}%"
            args += [like, like, like, qtxt.split("/")[0].lstrip("0") or "0", like]
        if h.parse_float(anno):
            where.append("p.anno=?")
            args.append(int(h.parse_float(anno)))
        if stato:
            where.append("p.stato=?")
            args.append(stato)
        else:  # bozze (simulazioni) solo con il filtro «Bozze»
            where.append("p.stato!='bozza'")
        w = " AND ".join(where)
        tot = db.q(f"SELECT COUNT(*) c FROM preparazioni p WHERE {w}", args, one=True)["c"]
        rows = db.q(f"SELECT p.*, u.nome AS operatore, (SELECT COUNT(*) FROM etichette e WHERE e.preparazione_id=p.id) AS revisioni "
                    f"FROM preparazioni p LEFT JOIN utenti u ON u.id=p.operatore_id WHERE {w} "
                    f"ORDER BY p.anno DESC, p.numero DESC LIMIT 40 OFFSET ?", args + [(page - 1) * 40])
        anni = [r["anno"] for r in db.q("SELECT DISTINCT anno FROM preparazioni WHERE farmacia_id=? ORDER BY anno DESC", (fid(),))]
        return render_template("app/preparazioni.html", rows=rows, tot=tot, page=page, pages=max((tot + 39) // 40, 1),
                               qtxt=qtxt, anno=anno, stato=stato, anni=anni, solo_doping=True)

    if orig_registro:
        def registro_con_doping(*a, **kw):
            if request.args.get("doping") == "1" and g.get("user"):
                return _registro_doping()
            return orig_registro(*a, **kw)
        registro_con_doping.__wrapped__ = orig_registro
        app.view_functions["preparazioni"] = registro_con_doping

    # ------------------------------------------------------- API avvisi
    @app.post("/api/avvisi/verifica")
    @login_required
    def api_avvisi_verifica():
        data = request.get_json(force=True, silent=True)
        if not isinstance(data, dict):
            return jsonify({"errore": "Dati non validi"}), 400
        fase = data.get("fase") if data.get("fase") in ("salvataggio", "stampa", "etichetta") else "salvataggio"
        pid = int(h.parse_float(data.get("prep_id"), 0) or 0) or None
        if pid and not data.get("componenti"):
            # verifica di una preparazione salvata (dettaglio / editor etichetta)
            payload = payload_da_prep(pid, int(h.parse_float(data.get("revisione"), 0) or 0) or None, data.get("etichetta"))
            res = verifica(payload, "stampa", pid)
        else:
            if pid:
                h.get_prep(pid)
            res = verifica(data, "salvataggio", pid)  # dall'editor: preparazione ancora da salvare (anche con «Salva e stampa»)
        return jsonify(res)

    @app.post("/api/avvisi/conferma")
    @login_required
    def api_avvisi_conferma():
        data = request.get_json(force=True, silent=True) or {}
        pid = int(h.parse_float(data.get("prep_id"), 0) or 0) or None
        if pid:
            h.get_prep(pid)
        fase = str(data.get("fase") or "salvataggio")[:20]
        audit_conferma(pid, fase, data.get("avvisi"))
        return jsonify({"ok": True})

    @app.post("/api/avvisi/frase-doping/<int:pid>")
    @login_required
    def api_frase_doping(pid):
        """Aggiunge la frase doping alle avvertenze (registro + nuova revisione dell'etichetta)."""
        p = h.get_prep(pid)
        frase = frasi()["doping"]
        ultima = db.q("SELECT * FROM etichette WHERE preparazione_id=? ORDER BY revisione DESC LIMIT 1", (pid,), one=True)
        dati = json.loads(ultima["dati_json"]) if ultima else {}
        avv_e = dati.get("avvertenze") or ""
        if contiene_frase(avv_e, frase) and contiene_frase(p["avvertenze"], frase):
            return jsonify({"ok": True, "gia_presente": True})
        nuovo = (avv_e.rstrip() + (" " if avv_e.strip() else "") + frase) if not contiene_frase(avv_e, frase) else avv_e
        dati["avvertenze"] = nuovo
        conn = db.get_db()
        if not contiene_frase(p["avvertenze"], frase):
            av = p["avvertenze"] or ""
            conn.execute("UPDATE preparazioni SET avvertenze=?, updated_at=? WHERE id=? AND farmacia_id=?",
                         (av.rstrip() + (" " if av.strip() else "") + frase, db.now_iso(), pid, fid()))
        rev = (ultima["revisione"] if ultima else 0) + 1
        conn.execute("INSERT INTO etichette (preparazione_id, revisione, template_id, dati_json, motivo, operatore_id) VALUES (?,?,?,?,?,?)",
                     (pid, rev, ultima["template_id"] if ultima else None, json.dumps(dati, ensure_ascii=False),
                      "Aggiunta frase doping (L. 376/2000)", g.user["id"]))
        conn.commit()
        db.audit(fid(), g.user["id"], f"etichetta rev. {rev}", "preparazione", pid, {"motivo": "Aggiunta frase doping"})
        return jsonify({"ok": True, "revisione": rev})

    # ------------------------------------------------------- pagina regole e dopanti
    @app.get("/app/avvisi")
    @login_required
    def avvisi_view():
        dop = db.q("SELECT s.*, (SELECT COUNT(*) FROM componenti c JOIN preparazioni p ON p.id=c.preparazione_id "
                   "WHERE c.sostanza_id=s.id AND p.farmacia_id=s.farmacia_id) usi FROM sostanze s "
                   "WHERE s.farmacia_id=? AND s.dopante=1 ORDER BY s.nome", (fid(),))
        altre = db.q("SELECT id, nome, cas FROM sostanze WHERE farmacia_id=? AND dopante=0 AND attiva=1 ORDER BY nome", (fid(),))
        return render_template("app/avvisi.html", regole=list(regole_farmacia().values()), frasi=frasi(), dopanti=dop,
                               altre=altre, lista_base=S.DOPANTI_BASE, fonte_base=S.FONTE_LISTA_BASE,
                               import_esito=None)

    @app.post("/app/avvisi/regole")
    @role_required("titolare")
    def avvisi_salva_regole():
        f = request.form
        conn = db.get_db()
        cambi = []
        attuali = regole_farmacia()
        for codice, *_ in S.REGOLE:
            att = 1 if f.get(f"{codice}_attiva") else 0
            liv = f.get(f"{codice}_livello")
            liv = liv if liv in ("info", "attenzione", "grave") else attuali[codice]["livello"]
            blo = 1 if f.get(f"{codice}_bloccante") else 0
            a = attuali[codice]
            if (bool(att), liv, bool(blo)) != (a["attiva"], a["livello"], a["bloccante"]):
                cambi.append({"codice": codice, "attiva": att, "livello": liv, "bloccante": blo})
            conn.execute("INSERT INTO avvisi_regole (farmacia_id, codice, attiva, livello, bloccante, updated_at) VALUES (?,?,?,?,?,?) "
                         "ON CONFLICT(farmacia_id, codice) DO UPDATE SET attiva=excluded.attiva, livello=excluded.livello, "
                         "bloccante=excluded.bloccante, updated_at=excluded.updated_at", (fid(), codice, att, liv, blo, db.now_iso()))
        conn.commit()
        if cambi:
            db.audit(fid(), g.user["id"], "regole avvisi modificate", "avvisi", None, {"cambi": cambi})
        flash("Regole degli avvisi salvate." if cambi else "Nessuna modifica alle regole.", "ok")
        return redirect(url_for("avvisi_view"))

    @app.post("/app/avvisi/regole/default")
    @role_required("titolare")
    def avvisi_regole_default():
        db.ex("DELETE FROM avvisi_regole WHERE farmacia_id=?", (fid(),))
        S._seed_regole(db.get_db(), fid())
        db.get_db().commit()
        db.audit(fid(), g.user["id"], "regole avvisi ripristinate", "avvisi")
        flash("Ripristinate le impostazioni consigliate: avvisa con conferma, blocca solo i gravi.", "ok")
        return redirect(url_for("avvisi_view"))

    @app.post("/app/avvisi/frasi")
    @role_required("titolare")
    def avvisi_salva_frasi():
        conn = db.get_db()
        for k, default in (("frase_doping", S.FRASE_DOPING_DEFAULT), ("frase_pericolose", S.FRASE_PERICOLOSE_DEFAULT)):
            v = (request.form.get(k) or "").strip()[:500] or default
            conn.execute("INSERT INTO parametri (farmacia_id, chiave, valore) VALUES (?,?,?) "
                         "ON CONFLICT(farmacia_id, chiave) DO UPDATE SET valore=excluded.valore", (fid(), k, v))
        conn.commit()
        db.audit(fid(), g.user["id"], "frasi di avvertenza modificate", "avvisi")
        flash("Frasi di avvertenza salvate.", "ok")
        return redirect(url_for("avvisi_view") + "#frasi")

    @app.post("/app/avvisi/dopanti")
    @role_required("titolare")
    def avvisi_dopante():
        f = request.form
        sid = int(h.parse_float(f.get("sostanza_id"), 0) or 0)
        s = db.q("SELECT * FROM sostanze WHERE id=? AND farmacia_id=?", (sid, fid()), one=True)
        if not s:
            abort(404)
        azione = f.get("azione")
        cond = "sistemico" if f.get("condizione") == "sistemico" else ""
        if azione == "togli":
            db.ex("UPDATE sostanze SET dopante=0, updated_at=? WHERE id=? AND farmacia_id=?", (db.now_iso(), sid, fid()))
            msg = f"{s['nome']} non è più segnata come dopante."
        else:
            db.ex("UPDATE sostanze SET dopante=1, dopante_condizione=?, dopante_fonte=COALESCE(?, dopante_fonte, 'manuale'), "
                  "updated_at=? WHERE id=? AND farmacia_id=?",
                  (cond, "manuale" if azione == "aggiungi" else None, db.now_iso(), sid, fid()))
            msg = f"{s['nome']} segnata come dopante{' (solo uso sistemico)' if cond else ''}."
        db.audit(fid(), g.user["id"], "lista dopanti modificata", "sostanza", sid,
                 {"nome": s["nome"], "azione": azione or "aggiungi", "condizione": cond})
        flash(msg, "ok")
        return redirect(url_for("avvisi_view") + "#dopanti")

    @app.post("/app/avvisi/dopanti/lista-base")
    @role_required("titolare")
    def avvisi_lista_base():
        conn = db.get_db()
        n = S.applica_lista_base(conn, fid())
        conn.commit()
        db.audit(fid(), g.user["id"], "lista base dopanti applicata", "avvisi", None, {"marcate": n})
        flash(f"Lista base applicata: {n} sostanze marcate come dopanti. Verifica sulla lista ministeriale vigente.", "ok")
        return redirect(url_for("avvisi_view") + "#dopanti")

    @app.post("/app/avvisi/dopanti/csv")
    @role_required("titolare")
    def avvisi_dopanti_csv():
        up = request.files.get("file")
        if not up:
            flash("Scegli un file CSV (nome; CAS).", "errore")
            return redirect(url_for("avvisi_view") + "#dopanti")
        raw = up.read()
        try:
            testo = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            testo = raw.decode("latin-1")
        delim = ";" if testo.count(";") >= testo.count(",") else ","
        sost = [dict(r) for r in db.q("SELECT id, nome, cas, dopante FROM sostanze WHERE farmacia_id=?", (fid(),))]
        per_cas = {(s["cas"] or "").strip(): s for s in sost if (s["cas"] or "").strip()}
        marcate, gia, non_trovate = [], 0, []
        conn = db.get_db()
        for i, row in enumerate(csv.reader(io.StringIO(testo), delimiter=delim)):
            if not row or not (row[0] or "").strip():
                continue
            nome = row[0].strip()
            cas = (row[1].strip() if len(row) > 1 else "")
            cond = "sistemico" if len(row) > 2 and "sistem" in row[2].lower() else ""
            if i == 0 and norm_txt(nome) in ("nome", "sostanza", "principio attivo"):
                continue
            hit = per_cas.get(cas) if cas else None
            hits = [hit] if hit else [s for s in sost if S.match_dopante(s["nome"], nome)]
            if not hits:
                non_trovate.append(nome)
                continue
            for s in hits:
                if s["dopante"]:
                    gia += 1
                    continue
                conn.execute("UPDATE sostanze SET dopante=1, dopante_condizione=?, dopante_fonte=? WHERE id=? AND farmacia_id=?",
                             (cond, f"Import CSV {date.today().isoformat()}", s["id"], fid()))
                s["dopante"] = 1
                marcate.append(s["nome"])
        conn.commit()
        db.audit(fid(), g.user["id"], "import CSV dopanti", "avvisi", None,
                 {"marcate": len(marcate), "gia": gia, "non_trovate": non_trovate[:50]})
        flash(f"Import completato: {len(marcate)} sostanze marcate, {gia} già presenti, {len(non_trovate)} non trovate in banca dati"
              + (f" ({', '.join(non_trovate[:8])}{'…' if len(non_trovate) > 8 else ''})" if non_trovate else "") + ".", "ok")
        return redirect(url_for("avvisi_view") + "#dopanti")

    # ------------------------------------------------------- fogli: pagine
    @app.get("/app/fogli")
    @login_required
    def fogli_view():
        formati = formati_farmacia()
        stati = {f["id"]: stato_foglio(f["id"]) for f in formati}
        return render_template("app/fogli.html", formati=formati, stati=stati)

    @app.route("/app/fogli/nuovo", methods=["GET", "POST"])
    @role_required("titolare", "farmacista")
    def foglio_nuovo():
        return _foglio_form(None)

    @app.route("/app/fogli/<int:formato_id>", methods=["GET", "POST"])
    @role_required("titolare", "farmacista")
    def foglio_modifica(formato_id):
        return _foglio_form(get_formato(formato_id))

    def _foglio_form(f):
        if request.method == "POST":
            dati, err = valida_formato(request.form)
            if f and f["sistema"]:
                # i formati predefiniti: si cambiano solo calibrazione (e nome); per misure diverse si crea un personalizzato
                dati = {**{k: f[k] for k in ("righe", "colonne", "margine_sup", "margine_inf", "margine_sx", "margine_dx",
                                             "spaziatura_h", "spaziatura_v")},
                        "nome": dati["nome"] or f["nome"], "offset_x": dati["offset_x"], "offset_y": dati["offset_y"]}
                err = [e for e in err if e.startswith("Calibrazione")]
            if err:
                for e in err:
                    flash(e, "errore")
                return render_template("app/fogli_form.html", f=f, form=request.form), 400
            cols = ["nome", "righe", "colonne", "margine_sup", "margine_inf", "margine_sx", "margine_dx", "spaziatura_h",
                    "spaziatura_v", "offset_x", "offset_y"]
            if f:
                db.ex(f"UPDATE fogli_formati SET {', '.join(c + '=?' for c in cols)} WHERE id=? AND farmacia_id=?",
                      [dati[c] for c in cols] + [f["id"], fid()])
                nid = f["id"]
                db.audit(fid(), g.user["id"], "formato foglio modificato", "foglio", nid, {"nome": dati["nome"]})
            else:
                nid = db.ex(f"INSERT INTO fogli_formati (farmacia_id, {', '.join(cols)}) VALUES (?{',?' * len(cols)})",
                            [fid()] + [dati[c] for c in cols])
                db.audit(fid(), g.user["id"], "formato foglio creato", "foglio", nid, {"nome": dati["nome"]})
            if request.form.get("predefinito"):
                _set_predefinito(nid)
            flash("Formato salvato.", "ok")
            return redirect(url_for("fogli_view"))
        return render_template("app/fogli_form.html", f=f, form=None)

    def _set_predefinito(formato_id):
        conn = db.get_db()
        conn.execute("UPDATE fogli_formati SET predefinito=0 WHERE farmacia_id=?", (fid(),))
        conn.execute("UPDATE fogli_formati SET predefinito=1 WHERE id=? AND farmacia_id=?", (formato_id, fid()))
        conn.commit()

    @app.post("/app/fogli/<int:formato_id>/predefinito")
    @role_required("titolare", "farmacista")
    def foglio_predefinito(formato_id):
        f = get_formato(formato_id)
        _set_predefinito(formato_id)
        db.audit(fid(), g.user["id"], "formato foglio predefinito", "foglio", formato_id, {"nome": f["nome"]})
        flash(f"«{f['nome']}» è ora il formato predefinito.", "ok")
        return redirect(url_for("fogli_view"))

    @app.post("/app/fogli/<int:formato_id>/elimina")
    @role_required("titolare")
    def foglio_elimina(formato_id):
        f = get_formato(formato_id)
        if f["sistema"]:
            flash("I formati predefiniti non si eliminano: puoi non usarli.", "errore")
            return redirect(url_for("fogli_view"))
        conn = db.get_db()
        conn.execute("UPDATE stampe SET formato_id=NULL WHERE formato_id=? AND farmacia_id=?", (formato_id, fid()))
        conn.execute("DELETE FROM fogli_posizioni WHERE formato_id=? AND farmacia_id=?", (formato_id, fid()))
        conn.execute("DELETE FROM fogli_formati WHERE id=? AND farmacia_id=?", (formato_id, fid()))
        if f["predefinito"]:
            r = conn.execute("SELECT id FROM fogli_formati WHERE farmacia_id=? ORDER BY sistema DESC, id LIMIT 1", (fid(),)).fetchone()
            if r:
                conn.execute("UPDATE fogli_formati SET predefinito=1 WHERE id=?", (r["id"],))
        conn.commit()
        db.audit(fid(), g.user["id"], "formato foglio eliminato", "foglio", formato_id, {"nome": f["nome"]})
        flash("Formato eliminato.", "ok")
        return redirect(url_for("fogli_view"))

    @app.get("/app/fogli/<int:formato_id>/prova")
    @login_required
    def foglio_prova(formato_id):
        f = geometria(get_formato(formato_id))
        return render_template("app/stampa_a4.html", f=f, items=[], prova=True, motivo="", template=None, config={})

    # ------------------------------------------------------- fogli: API
    @app.get("/api/fogli")
    @login_required
    def api_fogli():
        return jsonify({"formati": [{k: v for k, v in f.items() if k != "celle"} for f in formati_farmacia()]})

    @app.get("/api/fogli/<int:formato_id>/stato")
    @login_required
    def api_foglio_stato(formato_id):
        return jsonify(stato_foglio(formato_id))

    @app.post("/api/fogli/<int:formato_id>/nuovo")
    @login_required
    def api_foglio_nuovo(formato_id):
        f = get_formato(formato_id)
        n = db.q("SELECT COUNT(*) c FROM fogli_posizioni WHERE farmacia_id=? AND formato_id=?", (fid(), formato_id), one=True)["c"]
        db.ex("DELETE FROM fogli_posizioni WHERE farmacia_id=? AND formato_id=?", (fid(), formato_id))
        db.audit(fid(), g.user["id"], "nuovo foglio A4", "foglio", formato_id, {"formato": f["nome"], "caselle_azzerate": n})
        return jsonify(stato_foglio(formato_id))

    @app.post("/api/fogli/<int:formato_id>/casella")
    @login_required
    def api_foglio_casella(formato_id):
        f = geometria(get_formato(formato_id))
        data = request.get_json(force=True, silent=True) or {}
        pos = int(h.parse_float(data.get("posizione"), 0) or 0)
        if not 1 <= pos <= f["totale"]:
            return jsonify({"errore": "Casella non valida"}), 400
        azione = data.get("azione")
        nota = (data.get("nota") or "").strip()[:120]
        if azione == "libera":
            prima = db.q("SELECT preparazione_id, revisione FROM fogli_posizioni WHERE farmacia_id=? AND formato_id=? AND posizione=?",
                         (fid(), formato_id, pos), one=True)
            db.ex("DELETE FROM fogli_posizioni WHERE farmacia_id=? AND formato_id=? AND posizione=?", (fid(), formato_id, pos))
            db.audit(fid(), g.user["id"], "casella foglio liberata", "foglio", formato_id,
                     {"posizione": pos, "nota": nota, "era": dict(prima) if prima else None})
        elif azione == "occupa":
            try:
                db.ex("INSERT INTO fogli_posizioni (farmacia_id, formato_id, posizione, operatore_id, manuale, nota) VALUES (?,?,?,?,1,?)",
                      (fid(), formato_id, pos, g.user["id"], nota or "Segnata a mano"))
            except sqlite3.IntegrityError:
                return jsonify({"errore": f"La casella {pos} è già occupata"}), 409
            db.audit(fid(), g.user["id"], "casella foglio occupata a mano", "foglio", formato_id, {"posizione": pos, "nota": nota})
        else:
            return jsonify({"errore": "Azione non valida"}), 400
        return jsonify(stato_foglio(formato_id))

    def _parse_items(raw) -> list[dict]:
        items = []
        for it in raw if isinstance(raw, list) else []:
            if not isinstance(it, dict):
                continue
            pid = int(h.parse_float(it.get("preparazione_id"), 0) or 0)
            pos = it.get("posizioni") if isinstance(it.get("posizioni"), list) else []
            pos = [int(h.parse_float(x, 0) or 0) for x in pos]
            rev = int(h.parse_float(it.get("revisione"), 0) or 0) or None
            items.append({"preparazione_id": pid, "revisione": rev, "posizioni": pos,
                          "motivo": (it.get("motivo") or "").strip()[:200]})
        return items

    @app.post("/api/fogli/<int:formato_id>/stampa")
    @login_required
    def api_foglio_stampa(formato_id):
        """Registra la stampa di una o più preparazioni sul foglio in corso: occupa le caselle e scrive il registro stampe."""
        f = geometria(get_formato(formato_id))
        data = request.get_json(force=True, silent=True) or {}
        items = _parse_items(data.get("items"))
        if not items:
            return jsonify({"errore": "Nessuna etichetta da stampare"}), 400
        tutte = [p for it in items for p in it["posizioni"]]
        if not tutte or any(not 1 <= p <= f["totale"] for p in tutte) or len(set(tutte)) != len(tutte):
            return jsonify({"errore": f"Caselle non valide: scegli posizioni diverse tra 1 e {f['totale']}."}), 400
        if len(tutte) > 200:
            return jsonify({"errore": "Troppe etichette in una volta"}), 400
        preps = {}
        for it in items:
            p = h.get_prep(it["preparazione_id"])  # 404 se di un'altra farmacia
            e = db.q("SELECT id, revisione FROM etichette WHERE preparazione_id=? " + ("AND revisione=? " if it["revisione"] else "") +
                     "ORDER BY revisione DESC LIMIT 1", (p["id"], it["revisione"]) if it["revisione"] else (p["id"],), one=True)
            if not e:
                return jsonify({"errore": f"N. {h.numero_txt(p)}: nessuna etichetta da stampare"}), 404
            it["revisione"], it["etichetta_id"] = e["revisione"], e["id"]
            preps[p["id"]] = p
            bl = blocchi_stampa(p["id"], e["revisione"])
            if bl:
                r, code = risposta_blocco(bl)
                d = r.get_json()
                d["errore"] = f"N. {h.numero_txt(p)} — " + d["errore"]
                return jsonify(d), code
        occ = {r["posizione"]: r for r in db.q("SELECT fp.posizione, p.numero, p.anno FROM fogli_posizioni fp LEFT JOIN preparazioni p "
                                                "ON p.id=fp.preparazione_id WHERE fp.farmacia_id=? AND fp.formato_id=?",
                                                (fid(), formato_id))}
        conflitti = sorted(set(tutte) & set(occ))
        if conflitti:
            return jsonify({"errore": "Caselle già usate sul foglio in corso: " + ", ".join(map(str, conflitti)) +
                                      ". Scegline altre o inizia un nuovo foglio.", "conflitti": conflitti,
                            "stato": stato_foglio(formato_id)}), 409
        conn = db.get_db()
        registrate = []
        try:
            for it in items:
                pid = it["preparazione_id"]
                gia = conn.execute("SELECT 1 FROM stampe WHERE preparazione_id=? AND tipo='etichetta'", (pid,)).fetchone()
                motivo = (it["motivo"] if it["motivo"] and it["motivo"] != "Prima stampa" else "Ristampa") if gia else "Prima stampa"
                cur = conn.execute("INSERT INTO stampe (farmacia_id, preparazione_id, etichetta_id, revisione, copie, tipo, motivo, "
                                   "operatore_id, modalita, formato_id, posizioni) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                   (fid(), pid, it["etichetta_id"], it["revisione"], len(it["posizioni"]), "etichetta", motivo,
                                    g.user["id"], "a4", formato_id, json.dumps(it["posizioni"])))
                sid = cur.lastrowid
                for pos in it["posizioni"]:
                    conn.execute("INSERT INTO fogli_posizioni (farmacia_id, formato_id, posizione, preparazione_id, revisione, stampa_id, "
                                 "operatore_id) VALUES (?,?,?,?,?,?,?)",
                                 (fid(), formato_id, pos, pid, it["revisione"], sid, g.user["id"]))
                registrate.append({"stampa_id": sid, "preparazione_id": pid, "motivo": motivo, "posizioni": it["posizioni"]})
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            return jsonify({"errore": "Una casella è stata appena usata da un altro operatore: ricarica il foglio.",
                            "stato": stato_foglio(formato_id)}), 409
        for r in registrate:
            db.audit(fid(), g.user["id"], "stampa etichetta", "preparazione", r["preparazione_id"],
                     {"motivo": r["motivo"], "modalita": "foglio A4", "formato": f["nome"], "posizioni": r["posizioni"]})
        return jsonify({"ok": True, "stampe": registrate, "stato": stato_foglio(formato_id)})

    # ------------------------------------------------------- pagina di stampa A4 e composizione
    def _items_da_query(s: str) -> list[dict]:
        """p=pid:rev:1,2|pid:rev:3  (rev può essere vuota = ultima)."""
        items = []
        for parte in (s or "").split("|"):
            bits = parte.split(":")
            if len(bits) != 3:
                continue
            try:
                items.append({"preparazione_id": int(bits[0]), "revisione": int(bits[1]) if bits[1] else None,
                              "posizioni": [int(x) for x in bits[2].split(",") if x.strip()]})
            except ValueError:
                abort(400, "Parametri di stampa non validi")
        return items

    @app.get("/app/fogli/<int:formato_id>/stampa")
    @login_required
    def foglio_stampa(formato_id):
        f = geometria(get_formato(formato_id))
        items = _items_da_query(request.args.get("p"))
        if not items:
            abort(400, "Nessuna etichetta da stampare")
        tid = request.args.get("template")
        out = []
        for it in items:
            p = h.get_prep(it["preparazione_id"])
            e = db.q("SELECT * FROM etichette WHERE preparazione_id=? " + ("AND revisione=? " if it["revisione"] else "") +
                     "ORDER BY revisione DESC LIMIT 1", (p["id"], it["revisione"]) if it["revisione"] else (p["id"],), one=True)
            if not e:
                abort(404)
            t = (db.q("SELECT * FROM template_etichette WHERE id=? AND farmacia_id=?", (tid or e["template_id"], fid()), one=True)
                 or h.template_per_utente()[0])
            out.append({"preparazione_id": p["id"], "numero": h.numero_txt(p), "nome": p["nome"], "revisione": e["revisione"],
                        "posizioni": [x for x in it["posizioni"] if 1 <= x <= f["totale"]], "dati": json.loads(e["dati_json"]),
                        "config": json.loads(t["config_json"]), "template": t["nome"],
                        "codice": f"FRM-{p['anno']}-{int(p['numero']):04d}-R{e['revisione']}"})
        return render_template("app/stampa_a4.html", f=f, items=out, prova=False, motivo=(request.args.get("motivo") or "").strip()[:200])

    @app.get("/app/fogli/componi")
    @login_required
    def foglio_componi():
        ids = []
        for x in (request.args.get("ids") or "").split(","):
            try:
                ids.append(int(x))
            except ValueError:
                continue
        preps = []
        for pid in ids[:60]:
            p = db.q("SELECT * FROM preparazioni WHERE id=? AND farmacia_id=?", (pid, fid()), one=True)
            if not p:
                continue
            e = db.q("SELECT revisione, template_id, dati_json FROM etichette WHERE preparazione_id=? ORDER BY revisione DESC LIMIT 1",
                     (pid,), one=True)
            if not e:
                continue
            stampata = bool(db.q("SELECT 1 FROM stampe WHERE preparazione_id=? AND tipo='etichetta'", (pid,), one=True))
            preps.append({"id": p["id"], "numero": h.numero_txt(p), "nome": p["nome"], "paziente": p["paziente"],
                          "revisione": e["revisione"], "template_id": e["template_id"], "stampata": stampata,
                          "stato": p["stato"], "dati": json.loads(e["dati_json"])})
        tpls = [{"id": t["id"], "nome": t["nome"], "config": json.loads(t["config_json"])} for t in h.template_per_utente()]
        return render_template("app/fogli_componi.html", preps=preps, formati=[{k: v for k, v in f.items() if k != "celle"}
                                                                              for f in formati_farmacia()], tpls=tpls)
