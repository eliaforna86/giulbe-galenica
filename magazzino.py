"""Magazzino, anagrafiche e tariffazione avanzata (Agente B).

- Lotti completi di materie prime (numerazione interna, accettazione, stati A/Q/E/S, lista globale con filtri)
- Dati aggiuntivi delle sostanze (codice, posizione, listino per taglio, prezzi fissati, pericolosità GHS)
- Contenitori con giacenza e lotti, operazioni tecnologiche con onorario, materiale di consumo
- Anagrafiche pazienti e medici, tracciabilità per lotto, resoconto, ri-tariffazione

Le funzioni a livello di modulo `extra_prezzo`, `salva_extra` e `ripristina_contenitori` sono chiamate da app.py
(calcola_prezzo / salva_componenti / ripristina_scarichi). Ogni query filtra per farmacia_id.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import date, timedelta
from functools import wraps

from flask import (Response, abort, flash, g, jsonify, redirect, render_template, request, url_for)
from markupsafe import Markup

import db
import schema_magazzino as SM

STATI_LOTTO = {"A": "Attivo", "Q": "Quarantena / da accettare", "E": "Esaurito", "S": "Scaduto"}
ESITI = {"conforme": "Conforme", "non_conforme": "Non conforme"}

# ---------------------------------------------------------------- pittogrammi GHS (SVG semplificati)
_GHS_SIMBOLI = {
    "GHS01": ('Esplosivo', '<circle cx="50" cy="58" r="12"/><path d="M50 46V36M58 40l6-7M42 40l-6-7M62 52l9-3M38 52l-9-3" '
              'stroke="#111" stroke-width="4" fill="none" stroke-linecap="round"/>'),
    "GHS02": ('Infiammabile', '<path d="M50 24c9 13 18 19 14 33-2 9-8 13-14 13s-13-5-14-14c-1-9 5-13 7-20 2 6 4 9 7 9-2-8 0-14 0-21z"/>'
              '<rect x="32" y="72" width="36" height="4"/>'),
    "GHS03": ('Comburente', '<circle cx="50" cy="62" r="10" fill="none" stroke="#111" stroke-width="4"/>'
              '<path d="M50 26c6 8 11 12 9 21-1 5-5 8-9 8s-8-3-9-8c-1-6 3-8 4-12 1 4 3 5 5 5-1-5 0-9 0-14z"/><rect x="32" y="75" width="36" height="4"/>'),
    "GHS04": ('Gas sotto pressione', '<rect x="30" y="44" width="40" height="16" rx="8" transform="rotate(-30 50 52)"/>'
              '<rect x="62" y="30" width="8" height="8" transform="rotate(-30 66 34)"/>'),
    "GHS05": ('Corrosivo', '<path d="M30 34h14l-2 8H32zM56 34h14l-2 8H58z"/><path d="M38 46v6M64 46v6" stroke="#111" stroke-width="3"/>'
              '<rect x="26" y="58" width="22" height="6"/><path d="M54 62h20v8H54z"/><path d="M60 58c2-3 6-3 8 0" fill="none" stroke="#111" stroke-width="3"/>'),
    "GHS06": ('Tossicità acuta', '<ellipse cx="50" cy="44" rx="13" ry="12"/><rect x="44" y="52" width="12" height="7"/>'
              '<circle cx="45" cy="43" r="3.5" fill="#fff"/><circle cx="55" cy="43" r="3.5" fill="#fff"/>'
              '<path d="M32 62l36 12M68 62 32 74" stroke="#111" stroke-width="5" stroke-linecap="round"/>'),
    "GHS07": ('Irritante / nocivo', '<rect x="45" y="27" width="10" height="32" rx="3"/><circle cx="50" cy="69" r="6"/>'),
    "GHS08": ('Pericolo per la salute', '<circle cx="50" cy="32" r="7"/><path d="M34 74c0-18 6-30 16-30s16 12 16 30z"/>'
              '<path d="M50 50l3 7 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1z" fill="#fff"/>'),
    "GHS09": ('Pericoloso per l\'ambiente', '<path d="M36 70V44M36 50l-8-8M36 56l9-9M36 46l6-10" stroke="#111" stroke-width="3.5" '
              'fill="none" stroke-linecap="round"/><path d="M50 66c6-7 16-7 22 0-6 7-16 7-22 0zM72 66l6-5v10z"/><rect x="26" y="74" width="50" height="3"/>'),
}
GHS = {k: v[0] for k, v in _GHS_SIMBOLI.items()}


def ghs_svg(code: str, size: int = 34) -> Markup:
    code = (code or "").strip().upper()
    if code not in _GHS_SIMBOLI:
        return Markup("")
    nome, simbolo = _GHS_SIMBOLI[code]
    return Markup(
        f'<svg class="ghs" width="{int(size)}" height="{int(size)}" viewBox="0 0 100 100" role="img" aria-label="{code} {nome}">'
        f'<title>{code} · {nome}</title><path d="M50 4 96 50 50 96 4 50Z" fill="#fff" stroke="#E30613" stroke-width="7" '
        f'stroke-linejoin="round"/><g fill="#111">{simbolo}</g></svg>')


def ghs_list(value) -> list[str]:
    return [c.strip().upper() for c in str(value or "").replace(";", ",").split(",") if c.strip().upper() in GHS]


# ---------------------------------------------------------------- helper generici

def _f(v, default=None):
    if v is None or v == "":
        return default
    try:
        x = float(str(v).replace(",", "."))
        return x if x == x and x not in (float("inf"), float("-inf")) else default
    except (TypeError, ValueError):
        return default


def _i(v, default=None):
    x = _f(v)
    return int(x) if x is not None else default


def _d(v):
    try:
        return date.fromisoformat(str(v)[:10]).isoformat()
    except (TypeError, ValueError):
        return None


def _s(v, n=300):
    v = (v or "").strip() if isinstance(v, str) else ("" if v is None else str(v))
    return v[:n] or None


def _row(r):
    return dict(r) if r is not None else None


def _farmacia_di(conn, pid: int) -> int:
    return conn.execute("SELECT farmacia_id FROM preparazioni WHERE id=?", (pid,)).fetchone()["farmacia_id"]


def _csv_response(nome: str, header: list, rows: list) -> Response:
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    if header:
        w.writerow(header)
    for r in rows:
        w.writerow(r)
    return Response("﻿" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={nome}-{date.today()}.csv"})


# ---------------------------------------------------------------- hook chiamati da app.py

def contenitori_payload(payload: dict, farmacia_id: int, conn=None) -> list[dict] | None:
    """Contenitori scelti nel payload, validati sulla farmacia. None se il payload non ne indica."""
    raw = payload.get("contenitori")
    if not isinstance(raw, list) or not raw:
        return None
    conn = conn or db.get_db()
    out = []
    for c in raw[:20]:
        if not isinstance(c, dict):
            continue
        cid = _i(c.get("contenitore_id") or c.get("id"))
        q = _f(c.get("quantita"), 1)
        if not cid or not q or q <= 0:
            continue
        r = conn.execute("SELECT id, nome, prezzo FROM contenitori WHERE id=? AND farmacia_id=?", (cid, farmacia_id)).fetchone()
        if r:
            out.append({"id": r["id"], "contenitore_id": r["id"], "nome": r["nome"], "prezzo": r["prezzo"], "quantita": min(q, 100000)})
    return out or None


def operazioni_payload(payload: dict, farmacia_id: int, conn=None) -> list[dict]:
    raw = payload.get("operazioni")
    if not isinstance(raw, list) or not raw:
        return []
    ids = []
    for x in raw[:40]:
        i = _i(x.get("id") if isinstance(x, dict) else x)
        if i and i not in ids:
            ids.append(i)
    if not ids:
        return []
    conn = conn or db.get_db()
    rows = conn.execute(f"SELECT id, nome, onorario FROM operazioni_tecnologiche WHERE farmacia_id=? AND id IN ({','.join('?' * len(ids))}) "
                        "ORDER BY ordine, id", [farmacia_id] + ids).fetchall()
    return [dict(r) for r in rows]


def extra_prezzo(payload: dict, farmacia_id: int):
    """(contenitori, operazioni) per tariffa.calcola."""
    return contenitori_payload(payload, farmacia_id), operazioni_payload(payload, farmacia_id)


def _risolvi_anagrafica(conn, farmacia_id: int, tabella: str, id_, nome) -> int | None:
    """Collega la preparazione all'anagrafica; un nome nuovo scritto al volo viene aggiunto."""
    nome = (nome or "").strip()[:120] if isinstance(nome, str) else ""
    if not nome:
        return None
    i = _i(id_)
    if i:
        r = conn.execute(f"SELECT id, nome FROM {tabella} WHERE id=? AND farmacia_id=?", (i, farmacia_id)).fetchone()
        if r and r["nome"].strip().lower() == nome.lower():
            return r["id"]
    r = conn.execute(f"SELECT id FROM {tabella} WHERE farmacia_id=? AND lower(trim(nome))=lower(?) ORDER BY id LIMIT 1",
                     (farmacia_id, nome)).fetchone()
    if r:
        return r["id"]
    return conn.execute(f"INSERT INTO {tabella} (farmacia_id, nome, note) VALUES (?,?,?)",
                        (farmacia_id, nome, "Aggiunto dall'editor preparazione")).lastrowid


def salva_extra(conn, pid: int, payload: dict, scarico: bool) -> list[str]:
    """Dati aggiuntivi della preparazione (anagrafiche, date, confezioni, contenitori, operazioni) e scarico contenitori."""
    farmacia_id = _farmacia_di(conn, pid)
    avvisi: list[str] = []
    sets, args = [], []
    sets += ["paziente_id=?", "medico_id=?"]
    args += [_risolvi_anagrafica(conn, farmacia_id, "pazienti", payload.get("paziente_id"), payload.get("paziente")),
             _risolvi_anagrafica(conn, farmacia_id, "medici", payload.get("medico_id"), payload.get("medico"))]
    for k in ("data_ricetta", "data_consegna"):
        if k in payload:
            sets.append(f"{k}=?")
            args.append(_d(payload.get(k)))
    if "n_confezioni" in payload:
        sets.append("n_confezioni=?")
        args.append(min(max(_i(payload.get("n_confezioni"), 1) or 1, 1), 1000))
    if "q_confezione" in payload:
        sets.append("q_confezione=?")
        args.append(_f(payload.get("q_confezione")))
    cont = contenitori_payload(payload, farmacia_id, conn)
    if "contenitori" not in payload:
        # correzione senza il campo: ripristina_scarichi ha già restituito i contenitori, vanno riscaricati quelli registrati
        r = conn.execute("SELECT contenitori_json FROM preparazioni WHERE id=?", (pid,)).fetchone()
        try:
            cont = contenitori_payload({"contenitori": json.loads(r["contenitori_json"] or "[]")}, farmacia_id, conn)
        except (TypeError, ValueError):
            cont = None
    if "contenitori" in payload:
        sets.append("contenitori_json=?")
        args.append(json.dumps([{"contenitore_id": c["id"], "quantita": c["quantita"]} for c in cont]) if cont else None)
    if "operazioni" in payload:
        ops = operazioni_payload(payload, farmacia_id, conn)
        sets.append("operazioni_json=?")
        args.append(json.dumps([o["id"] for o in ops]))
    conn.execute(f"UPDATE preparazioni SET {', '.join(sets)} WHERE id=?", args + [pid])
    if scarico and cont:
        # multi-confezione: la quantità dei contenitori è "per confezione" → scarico fisico × N confezioni
        n_conf = min(max(_i(payload.get("n_confezioni"), 1) or 1, 1), 1000)
        for c in cont:
            avv = _scarica_contenitore(conn, farmacia_id, pid, c["id"], c["quantita"] * n_conf)
            if avv:
                avvisi.append(avv)
    return avvisi


def _scarica_contenitore(conn, farmacia_id: int, pid: int, cid: int, q: float) -> str | None:
    ct = conn.execute("SELECT * FROM contenitori WHERE id=? AND farmacia_id=?", (cid, farmacia_id)).fetchone()
    if not ct:
        return None
    rimanente, lotti = q, []
    for l in conn.execute("SELECT * FROM lotti_contenitori WHERE contenitore_id=? AND farmacia_id=? AND quantita_residua>0 "
                          "ORDER BY scadenza IS NULL, scadenza, id", (cid, farmacia_id)).fetchall():
        if rimanente <= 1e-9:
            break
        preso = min(l["quantita_residua"], rimanente)
        conn.execute("UPDATE lotti_contenitori SET quantita_residua=quantita_residua-? WHERE id=?", (preso, l["id"]))
        lotti.append({"lotto_id": l["id"], "lotto": l["lotto"], "q": round(preso, 4)})
        rimanente -= preso
    conn.execute("UPDATE contenitori SET giacenza=giacenza-? WHERE id=?", (q, cid))
    conn.execute("INSERT INTO scarichi_contenitori (farmacia_id, preparazione_id, contenitore_id, quantita, lotti_json) VALUES (?,?,?,?,?)",
                 (farmacia_id, pid, cid, q, json.dumps(lotti)))
    if (ct["giacenza"] or 0) < q - 1e-9:
        return f"{ct['nome']}: giacenza contenitori insufficiente (disponibili {_n(ct['giacenza'])}, usati {_n(q)})"
    return None


def ripristina_contenitori(conn, pid: int) -> None:
    for s in conn.execute("SELECT * FROM scarichi_contenitori WHERE preparazione_id=?", (pid,)).fetchall():
        if s["contenitore_id"]:
            conn.execute("UPDATE contenitori SET giacenza=giacenza+? WHERE id=?", (s["quantita"], s["contenitore_id"]))
        for l in json.loads(s["lotti_json"] or "[]"):
            conn.execute("UPDATE lotti_contenitori SET quantita_residua=quantita_residua+? WHERE id=?", (l["q"], l["lotto_id"]))
    conn.execute("DELETE FROM scarichi_contenitori WHERE preparazione_id=?", (pid,))


def num_input(v) -> str:
    """Numero per i campi <input>: virgola decimale e NESSUN separatore delle migliaia (1000 non deve diventare 1.000)."""
    if v is None or v == "":
        return ""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{x:.6f}".rstrip("0").rstrip(".").replace(".", ",")


def _n(v) -> str:
    try:
        s = f"{float(v):,.3f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return ""
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def payload_da_preparazione(p, comps) -> dict:
    """Ricostruisce il payload di calcolo prezzo da una preparazione salvata (per la ri-tariffazione)."""
    pl = {"forma_id": p["forma_id"], "quantita": p["quantita"], "unita": p["unita"], "n_confezioni": p.get("n_confezioni") or 1,
          "tn_operazioni": p.get("tn_operazioni") or 0,
          "componenti": [{"nome": c["nome"], "sostanza_id": c["sostanza_id"], "quantita": c["quantita"], "unita": c["unita"],
                          "qb": c["qb"], "perdita": c.get("perdita") or 0} for c in comps],
          "supplementi_manuali": json.loads(p["supplementi_manuali"] or "[]")}
    if p.get("contenitori_json"):
        pl["contenitori"] = json.loads(p["contenitori_json"])
    if p.get("operazioni_json"):
        pl["operazioni"] = json.loads(p["operazioni_json"])
    try:  # altri costi «a scelta» indicati al salvataggio (Configurazione prezzi): restano nella ri-tariffazione
        scelti = json.loads(p.get("prezzo_json") or "{}").get("costi_extra_scelti")
        if isinstance(scelti, list) and scelti:
            pl["costi_extra"] = scelti
    except (ValueError, AttributeError):
        pass
    return pl


# ---------------------------------------------------------------- registrazione rotte

def register(app, h):
    fid, login_required, role_required = h.fid, h.login_required, h.role_required
    q, ex = db.q, db.ex
    app.jinja_env.globals.update(ghs_svg=ghs_svg, ghs_list=ghs_list, GHS=GHS, STATI_LOTTO=STATI_LOTTO, ESITI=ESITI)
    app.jinja_env.filters["numin"] = num_input

    def conn_():
        return db.get_db()

    def stati_ok():
        SM.numera_lotti(conn_(), fid())
        SM.aggiorna_stati(conn_(), fid())
        conn_().commit()

    def utente_nome():
        return g.user["nome"]

    # ------------------------------------------------------- sostanze: campi aggiuntivi (wrap delle viste di app.py)
    def salva_sostanza_extra(sid):
        if not q("SELECT 1 FROM sostanze WHERE id=? AND farmacia_id=?", (sid, fid()), one=True):
            return
        f = request.form
        if "codice_interno" not in f and "frasi_h" not in f:
            return  # form non esteso (es. test o integrazioni): non toccare i campi aggiuntivi
        listino = []
        for k in range(1, 5):
            t, pz = _f(f.get(f"taglio_{k}")), _f(f.get(f"prezzo_taglio_{k}"))
            if t and t > 0 and pz is not None and pz >= 0:
                listino.append({"taglio": t, "prezzo": pz})
        ghs = ",".join(c for c in GHS if c in f.getlist("ghs"))
        ex("UPDATE sostanze SET codice_interno=?, posizione=?, listino_json=?, prezzo_tn=?, prezzo_tr=?, prezzo_art11=?, prezzo_asl=?, "
           "frasi_h=?, frasi_p=?, pittogrammi=?, scheda_tecnica=? WHERE id=? AND farmacia_id=?",
           (_s(f.get("codice_interno"), 40), _s(f.get("posizione"), 80), json.dumps(sorted(listino, key=lambda x: x["taglio"])) if listino else None,
            _f(f.get("prezzo_tn")), _f(f.get("prezzo_tr")), _f(f.get("prezzo_art11")), _f(f.get("prezzo_asl")),
            _s(f.get("frasi_h"), 600), _s(f.get("frasi_p"), 600), ghs or None, _s(f.get("scheda_tecnica"), 2000), sid, fid()))

    orig_sostanza = app.view_functions["sostanza"]

    @wraps(orig_sostanza)
    def sostanza_view(sid):
        if g.get("user") and request.method == "GET":
            stati_ok()
        resp = orig_sostanza(sid)
        if g.get("user") and request.method == "POST":
            salva_sostanza_extra(sid)
        return resp
    app.view_functions["sostanza"] = sostanza_view

    orig_nuova = app.view_functions["nuova_sostanza"]

    @wraps(orig_nuova)
    def nuova_sostanza_view():
        resp = orig_nuova()
        if g.get("user") and request.method == "POST" and getattr(resp, "status_code", 200) in (301, 302):
            try:
                sid = int(resp.location.rstrip("/").split("/")[-1])
                salva_sostanza_extra(sid)
            except (ValueError, AttributeError):
                pass
        return resp
    app.view_functions["nuova_sostanza"] = nuova_sostanza_view

    orig_sostanze = app.view_functions["sostanze"]

    @wraps(orig_sostanze)
    def sostanze_view():
        if g.get("user"):
            stati_ok()
        return orig_sostanze()
    app.view_functions["sostanze"] = sostanze_view

    # ------------------------------------------------------- lotti
    def prossimo_numero(anno: int) -> int:
        r = q("SELECT MAX(numero_interno) m FROM lotti WHERE farmacia_id=? AND anno=?", (fid(), anno), one=True)
        return (r["m"] or 0) + 1

    def valori_lotto(f, s, esistente=None) -> dict:
        qta = _f(f.get("quantita"))
        prezzo_per, per_qta = _f(f.get("prezzo_per")), _f(f.get("prezzo_per_qta"))
        trasporto = _f(f.get("incremento_trasporto"))
        totale = _f(f.get("prezzo_acquisto"))
        base = None
        if prezzo_per is not None and per_qta:
            base = prezzo_per / per_qta
        elif totale is not None and qta:
            base = totale / qta
        elif _f(f.get("costo_unitario")) is not None:
            base = _f(f.get("costo_unitario"))
        costo = None
        if base is not None:
            costo = base + ((trasporto or 0) / qta if qta else 0)
        if totale is None and base is not None and qta:
            totale = round(base * qta, 4)
        lotto = _s(f.get("lotto"), 80) or _s(f.get("lotto_distributore"), 80)
        return {"lotto": lotto, "lotto_produttore": _s(f.get("lotto"), 80), "quantita": qta,
                "data_arrivo": _d(f.get("data_arrivo")) or (esistente or {}).get("data_arrivo") or date.today().isoformat(),
                "produttore": _s(f.get("produttore"), 120), "distributore": _s(f.get("distributore"), 120),
                "lotto_distributore": _s(f.get("lotto_distributore"), 80), "fornitore": _s(f.get("fornitore"), 120),
                "n_bolla": _s(f.get("n_bolla"), 40), "data_bolla": _d(f.get("data_bolla")), "certificato": _s(f.get("certificato"), 200),
                "prezzo_per": prezzo_per, "prezzo_per_qta": per_qta, "incremento_trasporto": trasporto,
                "prezzo_acquisto": totale, "costo_unitario": round(costo, 6) if costo is not None else None,
                "scadenza": _d(f.get("scadenza")), "non_scade": 1 if f.get("non_scade") else 0,
                "posizione": _s(f.get("posizione"), 80) or (s.get("posizione") if s else None), "note": _s(f.get("note"), 1000),
                "esito": f.get("esito") if f.get("esito") in ESITI else None,
                "data_accettazione": _d(f.get("data_accettazione")), "controlli": _s(f.get("controlli"), 1000),
                "operatore_accettazione": _s(f.get("operatore_accettazione"), 80)}

    def puo_accettare():
        return g.user["ruolo"] in ("titolare", "farmacista")

    @login_required
    def carica_lotto(sid):
        """Carico di un lotto (sostituisce la versione base di app.py, stesso endpoint e stesso URL)."""
        s = _row(q("SELECT * FROM sostanze WHERE id=? AND farmacia_id=?", (sid, fid()), one=True))
        if not s:
            abort(404)
        f = request.form
        v = valori_lotto(f, s)
        if not v["lotto"] or not v["quantita"] or v["quantita"] <= 0:
            flash("Lotto e quantità arrivata sono obbligatori.", "errore")
            return redirect(url_for("lotto_nuovo", sid=sid) if f.get("scheda") else url_for("sostanza", sid=sid))
        if not v["scadenza"] and not v["non_scade"] and f.get("scheda"):
            flash("Indica la data di scadenza/rititolazione oppure spunta «non soggetto a scadenza».", "errore")
            return redirect(url_for("lotto_nuovo", sid=sid))
        if f.get("scheda"):
            # scheda completa: senza accettazione conforme il lotto resta in quarantena (non scaricabile)
            if v["esito"] and not puo_accettare():
                v["esito"] = None
                flash("L'accettazione del lotto spetta a un farmacista: il lotto resta in quarantena.", "errore")
            stato = "A" if v["esito"] == "conforme" else "Q"
            if v["esito"]:
                v["data_accettazione"] = v["data_accettazione"] or date.today().isoformat()
                v["operatore_accettazione"] = v["operatore_accettazione"] or utente_nome()
        elif puo_accettare():
            # carico rapido (form semplice) da farmacista: lotto già controllato, subito disponibile
            stato, v["esito"] = "A", "conforme"
            v["data_accettazione"] = date.today().isoformat()
            v["operatore_accettazione"] = utente_nome()
            v["controlli"] = v["controlli"] or "Carico rapido"
        else:
            stato, v["esito"] = "Q", None
        anno = int(v["data_arrivo"][:4])
        conn = conn_()
        # numero interno: se l'operatore ne indica uno (e non è già usato per quell'anno) si rispetta,
        # altrimenti si assegna il progressivo successivo.
        num_scelto = _i(f.get("numero_interno"))
        if num_scelto and num_scelto > 0 and not conn.execute(
                "SELECT 1 FROM lotti WHERE farmacia_id=? AND anno=? AND numero_interno=?", (fid(), anno, num_scelto)).fetchone():
            numero_interno = num_scelto
        else:
            numero_interno = (conn.execute("SELECT COALESCE(MAX(numero_interno),0)+1 n FROM lotti WHERE farmacia_id=? AND anno=?",
                                           (fid(), anno)).fetchone()["n"])
        cur = conn.execute(
            "INSERT INTO lotti (farmacia_id, sostanza_id, lotto, fornitore, scadenza, quantita_iniziale, quantita_residua, prezzo_acquisto, "
            "certificato, anno, numero_interno, data_arrivo, produttore, lotto_produttore, distributore, lotto_distributore, n_bolla, "
            "data_bolla, prezzo_per, prezzo_per_qta, incremento_trasporto, costo_unitario, non_scade, data_accettazione, controlli, esito, "
            "operatore_accettazione, stato, posizione, note) VALUES (?,?,?,?,?,?,?,?,?,?,"
            "?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid(), sid, v["lotto"], v["fornitore"], v["scadenza"], v["quantita"], v["quantita"], v["prezzo_acquisto"], v["certificato"],
             anno, numero_interno, v["data_arrivo"], v["produttore"], v["lotto_produttore"], v["distributore"],
             v["lotto_distributore"], v["n_bolla"], v["data_bolla"], v["prezzo_per"], v["prezzo_per_qta"], v["incremento_trasporto"],
             v["costo_unitario"], v["non_scade"], v["data_accettazione"], v["controlli"], v["esito"], v["operatore_accettazione"],
             stato, v["posizione"], v["note"]))
        lid = cur.lastrowid
        if f.get("aggiorna_prezzo") and v["costo_unitario"]:
            conn.execute("UPDATE sostanze SET prezzo_grammo=?, updated_at=? WHERE id=? AND farmacia_id=?",
                         (round(v["costo_unitario"], 5), db.now_iso(), sid, fid()))
        SM.aggiorna_stati(conn, fid())
        conn.commit()
        l = q("SELECT anno, numero_interno FROM lotti WHERE id=?", (lid,), one=True)
        db.audit(fid(), g.user["id"], "carico lotto", "sostanza", sid,
                 {"lotto": v["lotto"], "quantita": v["quantita"], "lotto_id": lid, "stato": stato, "esito": v["esito"]})
        flash(f"Lotto {l['anno']}/{l['numero_interno']:06d} ({v['lotto']}) caricato: {_n(v['quantita'])} {s['unita']}"
              + (" · in quarantena finché non viene accettato." if stato == "Q" else "."), "ok")
        if f.get("dopo") == "etichetta":
            return redirect(url_for("etichetta_lotto", lid=lid))
        return redirect(url_for("lotto_scheda", lid=lid) if f.get("scheda") else url_for("sostanza", sid=sid))
    app.view_functions["carica_lotto"] = carica_lotto

    @app.get("/app/sostanze/<int:sid>/lotti/nuovo")
    @login_required
    def lotto_nuovo(sid):
        s = _row(q("SELECT * FROM sostanze WHERE id=? AND farmacia_id=?", (sid, fid()), one=True))
        if not s:
            abort(404)
        anno = date.today().year
        vuoto = {r["name"]: None for r in q("PRAGMA table_info(lotti)")}
        return render_template("app/lotto.html", s=s, l=None, vuoto=vuoto, prossimo=f"{anno}/{prossimo_numero(anno):06d}",
                               lotti=q("SELECT * FROM lotti WHERE sostanza_id=? AND farmacia_id=? ORDER BY anno DESC, numero_interno DESC",
                                       (sid, fid())), fornitori=fornitori(), puo_accettare=puo_accettare())

    def fornitori():
        return [r["x"] for r in q("SELECT DISTINCT x FROM (SELECT fornitore x FROM lotti WHERE farmacia_id=? UNION "
                                  "SELECT produttore FROM lotti WHERE farmacia_id=? UNION SELECT distributore FROM lotti WHERE farmacia_id=?) "
                                  "WHERE x IS NOT NULL AND x<>'' ORDER BY x", (fid(), fid(), fid()))]

    def get_lotto(lid):
        l = _row(q("SELECT * FROM lotti WHERE id=? AND farmacia_id=?", (lid, fid()), one=True))
        if not l:
            abort(404)
        return l

    @app.route("/app/lotti/<int:lid>", methods=["GET", "POST"])
    @login_required
    def lotto_scheda(lid):
        stati_ok()
        l = get_lotto(lid)
        s = _row(q("SELECT * FROM sostanze WHERE id=? AND farmacia_id=?", (l["sostanza_id"], fid()), one=True))
        if request.method == "POST":
            f = request.form
            v = valori_lotto(f, s, l)
            if not v["lotto"]:
                flash("Il lotto è obbligatorio.", "errore")
                return redirect(url_for("lotto_scheda", lid=lid))
            disp = _f(f.get("quantita_residua"), l["quantita_residua"])
            arrivata = v["quantita"] if v["quantita"] and v["quantita"] > 0 else l["quantita_iniziale"]
            if disp is None or disp < 0:
                disp = l["quantita_residua"]
            esito = v["esito"]
            if esito != l["esito"] and not puo_accettare():
                flash("L'accettazione del lotto spetta a un farmacista: esito non modificato.", "errore")
                esito = l["esito"]
                v["data_accettazione"], v["controlli"], v["operatore_accettazione"] = l["data_accettazione"], l["controlli"], l["operatore_accettazione"]
            if esito and esito != l["esito"]:
                v["data_accettazione"] = v["data_accettazione"] or date.today().isoformat()
                v["operatore_accettazione"] = v["operatore_accettazione"] or utente_nome()
            stato = l["stato"]
            richiesto = f.get("stato")
            if esito != "conforme":
                stato = "Q"
            elif richiesto == "Q":
                stato = "Q"  # blocco manuale del lotto
            elif esito != l["esito"]:
                stato = "A"  # appena accettato conforme (solo farmacista, vedi sopra): diventa attivo (E/S ricalcolati sotto)
            elif richiesto == "A" and (stato != "Q" or puo_accettare()):
                stato = "A"  # sblocco manuale di un lotto in quarantena: solo farmacista
            # altrimenti («Automatico») lo stato resta quello attuale: un lotto bloccato a mano non si sblocca salvando la scheda
            anno = l["anno"]
            numero = l["numero_interno"]
            conn = conn_()
            conn.execute(
                "UPDATE lotti SET lotto=?, lotto_produttore=?, fornitore=?, scadenza=?, quantita_iniziale=?, quantita_residua=?, "
                "prezzo_acquisto=?, certificato=?, data_arrivo=?, produttore=?, distributore=?, lotto_distributore=?, n_bolla=?, "
                "data_bolla=?, prezzo_per=?, prezzo_per_qta=?, incremento_trasporto=?, costo_unitario=?, non_scade=?, "
                "data_accettazione=?, controlli=?, esito=?, operatore_accettazione=?, stato=?, posizione=?, note=? "
                "WHERE id=? AND farmacia_id=?",
                (v["lotto"], v["lotto_produttore"], v["fornitore"], v["scadenza"], arrivata, disp, v["prezzo_acquisto"],
                 v["certificato"], v["data_arrivo"], v["produttore"], v["distributore"], v["lotto_distributore"], v["n_bolla"],
                 v["data_bolla"], v["prezzo_per"], v["prezzo_per_qta"], v["incremento_trasporto"], v["costo_unitario"],
                 v["non_scade"], v["data_accettazione"], v["controlli"], esito, v["operatore_accettazione"], stato,
                 v["posizione"], v["note"], lid, fid()))
            if f.get("aggiorna_prezzo") and v["costo_unitario"]:
                conn.execute("UPDATE sostanze SET prezzo_grammo=?, updated_at=? WHERE id=? AND farmacia_id=?",
                             (round(v["costo_unitario"], 5), db.now_iso(), l["sostanza_id"], fid()))
            SM.aggiorna_stati(conn, fid())
            conn.commit()
            dettagli = {"lotto": f"{anno}/{numero}", "stato": f"{l['stato']}→{stato}", "esito": esito}
            if abs((disp or 0) - (l["quantita_residua"] or 0)) > 1e-9:
                dettagli["rettifica_giacenza"] = f"{_n(l['quantita_residua'])}→{_n(disp)}"
            db.audit(fid(), g.user["id"], "modifica lotto", "sostanza", l["sostanza_id"], dettagli)
            flash("Lotto aggiornato." + (" Accettato conforme: ora è scaricabile." if esito == "conforme" and l["stato"] == "Q" and stato == "A" else ""), "ok")
            if f.get("dopo") == "etichetta":
                return redirect(url_for("etichetta_lotto", lid=lid))
            return redirect(url_for("lotto_scheda", lid=lid))
        usi = q("SELECT p.id pid, p.numero, p.anno, p.nome, p.paziente, p.data_preparazione, p.stato, json_extract(j.value,'$.q') qta "
                "FROM componenti c JOIN preparazioni p ON p.id=c.preparazione_id, json_each(CASE WHEN json_valid(c.scarichi_json) "
                "THEN c.scarichi_json ELSE '[]' END) j WHERE p.farmacia_id=? AND json_extract(j.value,'$.lotto_id')=? "
                "ORDER BY p.data_preparazione DESC, p.id DESC LIMIT 100", (fid(), lid))
        return render_template("app/lotto.html", s=s, l=l, prossimo=f"{l['anno']}/{(l['numero_interno'] or 0):06d}", usi=usi,
                               lotti=q("SELECT * FROM lotti WHERE sostanza_id=? AND farmacia_id=? ORDER BY anno DESC, numero_interno DESC",
                                       (l["sostanza_id"], fid())), fornitori=fornitori(), puo_accettare=puo_accettare())

    @app.post("/app/lotti/<int:lid>/accetta")
    @role_required("titolare", "farmacista")
    def lotto_accetta(lid):
        l = get_lotto(lid)
        esito = request.form.get("esito") if request.form.get("esito") in ESITI else "conforme"
        controlli = _s(request.form.get("controlli"), 1000) or l["controlli"] or "Aspetto, etichetta, certificato d'analisi"
        conn = conn_()
        conn.execute("UPDATE lotti SET esito=?, controlli=?, data_accettazione=?, operatore_accettazione=?, stato=? WHERE id=? AND farmacia_id=?",
                     (esito, controlli, date.today().isoformat(), utente_nome(), "A" if esito == "conforme" else "Q", lid, fid()))
        SM.aggiorna_stati(conn, fid())
        conn.commit()
        db.audit(fid(), g.user["id"], "accettazione lotto", "sostanza", l["sostanza_id"], {"lotto_id": lid, "esito": esito})
        flash("Lotto accettato: conforme e scaricabile." if esito == "conforme" else "Lotto non conforme: resta bloccato.", "ok")
        nxt = request.form.get("next") or ""
        return redirect(nxt if nxt.startswith("/app/") else url_for("lotto_scheda", lid=lid))

    def filtri_lotti():
        a = request.args
        fl = {k: (a.get(k) or "").strip() for k in ("anno_da", "anno_a", "num_da", "num_a", "stato", "sostanza", "fornitore",
                                                    "arrivo_da", "arrivo_a", "ritit_da", "ritit_a", "uso_da", "uso_a")}
        where, args = ["l.farmacia_id=?"], [fid()]
        for k, col, op in (("anno_da", "l.anno", ">="), ("anno_a", "l.anno", "<="), ("num_da", "l.numero_interno", ">="),
                           ("num_a", "l.numero_interno", "<=")):
            if _i(fl[k]) is not None:
                where.append(f"{col}{op}?")
                args.append(_i(fl[k]))
        if fl["stato"] in STATI_LOTTO:
            where.append("l.stato=?")
            args.append(fl["stato"])
        if fl["sostanza"]:
            where.append("(s.nome LIKE ? OR IFNULL(s.codice_interno,'') LIKE ? OR IFNULL(s.cas,'') LIKE ?)")
            args += [f"%{fl['sostanza']}%"] * 3
        if fl["fornitore"]:
            where.append("(IFNULL(l.fornitore,'') LIKE ? OR IFNULL(l.distributore,'') LIKE ? OR IFNULL(l.produttore,'') LIKE ?)")
            args += [f"%{fl['fornitore']}%"] * 3
        for k, col, op in (("arrivo_da", "l.data_arrivo", ">="), ("arrivo_a", "l.data_arrivo", "<="), ("ritit_da", "l.scadenza", ">="),
                           ("ritit_a", "l.scadenza", "<="), ("uso_da", "l.ultimo_utilizzo", ">="), ("uso_a", "l.ultimo_utilizzo", "<=")):
            if _d(fl[k]):
                where.append(f"{col}{op}?")
                args.append(_d(fl[k]))
        return fl, " AND ".join(where), args

    @app.get("/app/lotti")
    @login_required
    def lotti_lista():
        stati_ok()
        fl, w, args = filtri_lotti()
        rows = q(f"SELECT l.*, s.nome sostanza, s.unita, s.codice_interno FROM lotti l JOIN sostanze s ON s.id=l.sostanza_id "
                 f"WHERE {w} ORDER BY l.anno DESC, l.numero_interno DESC LIMIT 500", args)
        conteggi = {r["stato"]: r["c"] for r in q("SELECT stato, COUNT(*) c FROM lotti WHERE farmacia_id=? GROUP BY stato", (fid(),))}
        return render_template("app/lotti.html", rows=rows, fl=fl, conteggi=conteggi, filtri_attivi=any(fl.values()),
                               qs=request.query_string.decode())

    @app.get("/app/lotti.csv")
    @login_required
    def lotti_csv():
        stati_ok()
        _, w, args = filtri_lotti()
        rows = q(f"SELECT l.*, s.nome sostanza, s.unita, s.codice_interno FROM lotti l JOIN sostanze s ON s.id=l.sostanza_id "
                 f"WHERE {w} ORDER BY l.anno, l.numero_interno", args)
        db.audit(fid(), g.user["id"], "esportazione lotti CSV")
        return _csv_response("lotti", ["Anno", "Numero", "Data arrivo", "Codice", "Sostanza", "Lotto produttore", "Produttore",
                                       "Distributore", "Lotto distributore", "Fornitore", "N. bolla", "Data bolla", "Certificato",
                                       "Q.tà arrivata", "Q.tà disponibile", "Unità", "Costo unitario", "Scadenza/rititolazione",
                                       "Non soggetto a scadenza", "Stato", "Esito", "Data accettazione", "Controlli", "Operatore",
                                       "Primo utilizzo", "Ultimo utilizzo", "Posizione"],
                             [[r["anno"], r["numero_interno"], r["data_arrivo"], r["codice_interno"], r["sostanza"], r["lotto"],
                               r["produttore"], r["distributore"], r["lotto_distributore"], r["fornitore"], r["n_bolla"], r["data_bolla"],
                               r["certificato"], _n(r["quantita_iniziale"]), _n(r["quantita_residua"]), r["unita"], _n(r["costo_unitario"]),
                               r["scadenza"], "sì" if r["non_scade"] else "", r["stato"], ESITI.get(r["esito"] or "", ""),
                               r["data_accettazione"], r["controlli"], r["operatore_accettazione"], r["primo_utilizzo"],
                               r["ultimo_utilizzo"], r["posizione"]] for r in rows])

    # ------------------------------------------------------- contenitori, operazioni, materiale di consumo
    def get_cont(cid):
        c = _row(q("SELECT * FROM contenitori WHERE id=? AND farmacia_id=?", (cid, fid()), one=True))
        if not c:
            abort(404)
        return c

    def valori_cont(f):
        return (_s(f.get("codice"), 30), _s(f.get("nome"), 120), f.get("tipo") if f.get("tipo") in TIPI_CONT else "altro",
                _f(f.get("capacita")), _s(f.get("unita_capacita"), 10) or "ml", max(_f(f.get("prezzo"), 0) or 0, 0),
                _f(f.get("scorta_minima"), 0), _s(f.get("posizione"), 80), _s(f.get("note"), 500))

    @app.route("/app/contenitori", methods=["GET", "POST"])
    @login_required
    def contenitori():
        if request.method == "POST":
            v = valori_cont(request.form)
            if not v[1]:
                flash("Il nome del contenitore è obbligatorio.", "errore")
                return redirect(url_for("contenitori"))
            giac = max(_f(request.form.get("giacenza"), 0) or 0, 0)
            cid = ex("INSERT INTO contenitori (codice, nome, tipo, capacita, unita_capacita, prezzo, scorta_minima, posizione, note, giacenza, "
                     "farmacia_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)", v + (giac, fid()))
            db.audit(fid(), g.user["id"], "contenitore creato", "contenitore", cid, {"nome": v[1]})
            flash(f"Contenitore «{v[1]}» aggiunto.", "ok")
            return redirect(url_for("contenitori"))
        tab = request.args.get("tab") or "contenitori"
        rows = q("SELECT c.*, (SELECT COUNT(*) FROM lotti_contenitori l WHERE l.contenitore_id=c.id AND l.quantita_residua>0) n_lotti "
                 "FROM contenitori c WHERE c.farmacia_id=? ORDER BY c.attivo DESC, c.tipo, c.nome", (fid(),))
        ops = q("SELECT * FROM operazioni_tecnologiche WHERE farmacia_id=? ORDER BY ordine, id", (fid(),))
        mat = q("SELECT * FROM materiali_consumo WHERE farmacia_id=? ORDER BY nome", (fid(),))
        return render_template("app/contenitori.html", rows=rows, ops=ops, mat=mat, tab=tab, TIPI_CONT=TIPI_CONT)

    @app.route("/app/contenitori/<int:cid>", methods=["GET", "POST"])
    @login_required
    def contenitore(cid):
        c = get_cont(cid)
        if request.method == "POST":
            v = valori_cont(request.form)
            if not v[1]:
                flash("Il nome è obbligatorio.", "errore")
                return redirect(url_for("contenitore", cid=cid))
            giac = _f(request.form.get("giacenza"), c["giacenza"])
            ex("UPDATE contenitori SET codice=?, nome=?, tipo=?, capacita=?, unita_capacita=?, prezzo=?, scorta_minima=?, posizione=?, note=?, "
               "giacenza=?, attivo=? WHERE id=? AND farmacia_id=?", v + (giac, 1 if request.form.get("attivo") else 0, cid, fid()))
            db.audit(fid(), g.user["id"], "contenitore modificato", "contenitore", cid,
                     {"nome": v[1], "prezzo": v[5], "giacenza": f"{_n(c['giacenza'])}→{_n(giac)}"})
            flash("Contenitore aggiornato.", "ok")
            return redirect(url_for("contenitore", cid=cid))
        lotti = q("SELECT * FROM lotti_contenitori WHERE contenitore_id=? AND farmacia_id=? ORDER BY id DESC", (cid, fid()))
        usi = q("SELECT sc.*, p.numero, p.anno, p.nome, p.data_preparazione FROM scarichi_contenitori sc JOIN preparazioni p "
                "ON p.id=sc.preparazione_id WHERE sc.contenitore_id=? AND sc.farmacia_id=? ORDER BY sc.id DESC LIMIT 30", (cid, fid()))
        return render_template("app/contenitori_dettaglio.html", c=c, lotti=lotti, usi=usi, TIPI_CONT=TIPI_CONT)

    @app.post("/app/contenitori/<int:cid>/lotti")
    @login_required
    def contenitore_lotto(cid):
        c = get_cont(cid)
        f = request.form
        qta = _f(f.get("quantita"))
        lotto = _s(f.get("lotto"), 80)
        if not lotto or not qta or qta <= 0:
            flash("Lotto e quantità sono obbligatori.", "errore")
            return redirect(url_for("contenitore", cid=cid))
        conn = conn_()
        prezzo = _f(f.get("prezzo_unitario"))
        # prezzo "a pacco": se è indicato il prezzo dell'intera confezione (es. bolla per 60 pezzi),
        # il prezzo unitario si ricava dividendo per i pezzi caricati.
        prezzo_conf = _f(f.get("prezzo_confezione"))
        if prezzo is None and prezzo_conf is not None and qta:
            prezzo = round(prezzo_conf / qta, 5)
        conn.execute("INSERT INTO lotti_contenitori (farmacia_id, contenitore_id, lotto, fornitore, data_arrivo, scadenza, quantita_iniziale, "
                     "quantita_residua, prezzo_unitario, n_bolla) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (fid(), cid, lotto, _s(f.get("fornitore"), 120), _d(f.get("data_arrivo")) or date.today().isoformat(),
                      _d(f.get("scadenza")), qta, qta, prezzo, _s(f.get("n_bolla"), 40)))
        conn.execute("UPDATE contenitori SET giacenza=giacenza+? WHERE id=?", (qta, cid))
        if f.get("aggiorna_prezzo") and prezzo is not None:
            conn.execute("UPDATE contenitori SET prezzo=? WHERE id=?", (prezzo, cid))
        conn.commit()
        db.audit(fid(), g.user["id"], "carico lotto contenitore", "contenitore", cid, {"lotto": lotto, "quantita": qta})
        flash(f"Caricati {_n(qta)} × {c['nome']} (lotto {lotto}).", "ok")
        return redirect(url_for("contenitore", cid=cid))

    @app.post("/app/operazioni")
    @role_required("titolare")
    def operazioni_salva():
        f = request.form
        conn = conn_()
        for o in conn.execute("SELECT id FROM operazioni_tecnologiche WHERE farmacia_id=?", (fid(),)).fetchall():
            k = str(o["id"])
            if f"nome_{k}" in f:
                nome = _s(f.get(f"nome_{k}"), 120)
                if f.get(f"elimina_{k}"):
                    conn.execute("UPDATE operazioni_tecnologiche SET attiva=0 WHERE id=? AND farmacia_id=?", (o["id"], fid()))
                    continue
                conn.execute("UPDATE operazioni_tecnologiche SET nome=COALESCE(?, nome), onorario=?, attiva=? WHERE id=? AND farmacia_id=?",
                             (nome, max(_f(f.get(f"onorario_{k}"), 0) or 0, 0), 1 if f.get(f"attiva_{k}") else 0, o["id"], fid()))
        nuovo = _s(f.get("nuova_nome"), 120)
        if nuovo:
            conn.execute("INSERT INTO operazioni_tecnologiche (farmacia_id, nome, onorario, ordine) VALUES (?,?,?,?)",
                         (fid(), nuovo, max(_f(f.get("nuova_onorario"), 0) or 0, 0), 999))
        conn.commit()
        db.audit(fid(), g.user["id"], "operazioni tecnologiche aggiornate")
        flash("Operazioni tecnologiche salvate.", "ok")
        return redirect(url_for("contenitori", tab="operazioni"))

    @app.post("/app/materiali")
    @login_required
    def materiali_salva():
        f = request.form
        conn = conn_()
        for m in conn.execute("SELECT id FROM materiali_consumo WHERE farmacia_id=?", (fid(),)).fetchall():
            k = str(m["id"])
            if f.get(f"elimina_{k}"):
                conn.execute("DELETE FROM materiali_consumo WHERE id=? AND farmacia_id=?", (m["id"], fid()))
            elif f"giacenza_{k}" in f:
                conn.execute("UPDATE materiali_consumo SET giacenza=?, soglia=? WHERE id=? AND farmacia_id=?",
                             (_f(f.get(f"giacenza_{k}"), 0), _f(f.get(f"soglia_{k}"), 0), m["id"], fid()))
        nome = _s(f.get("nuovo_nome"), 120)
        if nome:
            conn.execute("INSERT INTO materiali_consumo (farmacia_id, nome, unita, giacenza, soglia, fornitore) VALUES (?,?,?,?,?,?)",
                         (fid(), nome, _s(f.get("nuovo_unita"), 10) or "pz", _f(f.get("nuovo_giacenza"), 0),
                          _f(f.get("nuovo_soglia"), 0), _s(f.get("nuovo_fornitore"), 120)))
        conn.commit()
        flash("Materiale di consumo aggiornato.", "ok")
        return redirect(url_for("contenitori", tab="materiali"))

    # ------------------------------------------------------- anagrafiche
    TAB = {"pazienti": ("nome", "data_nascita", "telefono", "allergie", "note"),
           "medici": ("nome", "specializzazione", "iscrizione", "telefono", "note")}

    def valori_anag(tipo, f):
        out = []
        for k in TAB[tipo]:
            if k == "data_nascita":
                out.append(_d(f.get(k)))
            else:
                out.append(_s(f.get(k), 120 if k == "nome" else 600))
        return out

    @app.route("/app/anagrafiche", methods=["GET", "POST"])
    @login_required
    def anagrafiche():
        tipo = request.values.get("tipo") if request.values.get("tipo") in TAB else "pazienti"
        if request.method == "POST":
            v = valori_anag(tipo, request.form)
            if not v[0]:
                flash("Il nome è obbligatorio (per i pazienti bastano le iniziali).", "errore")
                return redirect(url_for("anagrafiche", tipo=tipo))
            cols = TAB[tipo]
            nid = ex(f"INSERT INTO {tipo} (farmacia_id, {', '.join(cols)}) VALUES (?{',?' * len(cols)})", [fid()] + v)
            db.audit(fid(), g.user["id"], "anagrafica medico creata" if tipo == "medici" else "anagrafica paziente creata", tipo, nid)
            flash(f"{'Paziente' if tipo == 'pazienti' else 'Medico'} «{v[0]}» aggiunto.", "ok")
            return redirect(url_for("anagrafica", tipo=tipo, aid=nid))
        cerca = (request.args.get("q") or "").strip()
        like = f"%{cerca}%"
        if tipo == "pazienti":
            rows = q("SELECT a.*, (SELECT COUNT(*) FROM preparazioni p WHERE p.farmacia_id=a.farmacia_id AND (p.paziente_id=a.id)) n_prep, "
                     "(SELECT MAX(p.data_preparazione) FROM preparazioni p WHERE p.farmacia_id=a.farmacia_id AND p.paziente_id=a.id) ultima "
                     "FROM pazienti a WHERE a.farmacia_id=? AND (a.nome LIKE ? OR IFNULL(a.telefono,'') LIKE ?) ORDER BY a.nome LIMIT 500",
                     (fid(), like, like))
        else:
            rows = q("SELECT a.*, (SELECT COUNT(*) FROM preparazioni p WHERE p.farmacia_id=a.farmacia_id AND p.medico_id=a.id) n_prep, "
                     "(SELECT MAX(p.data_preparazione) FROM preparazioni p WHERE p.farmacia_id=a.farmacia_id AND p.medico_id=a.id) ultima "
                     "FROM medici a WHERE a.farmacia_id=? AND (a.nome LIKE ? OR IFNULL(a.specializzazione,'') LIKE ? ) ORDER BY a.nome LIMIT 500",
                     (fid(), like, like))
        n = {t: q(f"SELECT COUNT(*) c FROM {t} WHERE farmacia_id=?", (fid(),), one=True)["c"] for t in TAB}
        return render_template("app/anagrafiche.html", tipo=tipo, rows=rows, cerca=cerca, n=n)

    @app.route("/app/anagrafiche/<tipo>/<int:aid>", methods=["GET", "POST"])
    @login_required
    def anagrafica(tipo, aid):
        if tipo not in TAB:
            abort(404)
        a = _row(q(f"SELECT * FROM {tipo} WHERE id=? AND farmacia_id=?", (aid, fid()), one=True))
        if not a:
            abort(404)
        col = "paziente_id" if tipo == "pazienti" else "medico_id"
        if request.method == "POST":
            if request.form.get("azione") == "elimina":
                if g.user["ruolo"] not in ("titolare", "farmacista"):
                    flash("Solo un farmacista può eliminare un'anagrafica.", "errore")
                    return redirect(url_for("anagrafica", tipo=tipo, aid=aid))
                conn = conn_()
                conn.execute(f"UPDATE preparazioni SET {col}=NULL WHERE {col}=? AND farmacia_id=?", (aid, fid()))
                conn.execute(f"DELETE FROM {tipo} WHERE id=? AND farmacia_id=?", (aid, fid()))
                conn.commit()
                db.audit(fid(), g.user["id"], f"anagrafica eliminata ({tipo})", tipo, aid)
                flash("Anagrafica eliminata. Le preparazioni restano nel registro con il nome scritto.", "ok")
                return redirect(url_for("anagrafiche", tipo=tipo))
            v = valori_anag(tipo, request.form)
            if not v[0]:
                flash("Il nome è obbligatorio.", "errore")
                return redirect(url_for("anagrafica", tipo=tipo, aid=aid))
            ex(f"UPDATE {tipo} SET {', '.join(c + '=?' for c in TAB[tipo])} WHERE id=? AND farmacia_id=?", v + [aid, fid()])
            db.audit(fid(), g.user["id"], f"anagrafica modificata ({tipo})", tipo, aid)
            flash("Anagrafica aggiornata.", "ok")
            return redirect(url_for("anagrafica", tipo=tipo, aid=aid))
        storico = q(f"SELECT p.*, u.nome operatore FROM preparazioni p LEFT JOIN utenti u ON u.id=p.operatore_id "
                    f"WHERE p.farmacia_id=? AND p.{col}=? ORDER BY p.data_preparazione DESC, p.id DESC LIMIT 300", (fid(), aid))
        return render_template("app/anagrafiche_dettaglio.html", tipo=tipo, a=a, storico=storico)

    # ------------------------------------------------------- fornitori
    @app.route("/app/fornitori", methods=["GET", "POST"])
    @login_required
    def fornitori():
        if request.method == "POST":
            if request.form.get("azione") == "elimina":
                if g.user["ruolo"] not in ("titolare", "farmacista"):
                    flash("Solo un farmacista può eliminare un fornitore.", "errore")
                else:
                    try:
                        fid_del = int(request.form.get("id") or 0)
                    except ValueError:
                        fid_del = 0
                    ex("DELETE FROM fornitori WHERE id=? AND farmacia_id=?", (fid_del, fid()))
                    db.audit(fid(), g.user["id"], "fornitore eliminato", "fornitori", fid_del)
                    flash("Fornitore eliminato.", "ok")
                return redirect(url_for("fornitori"))
            nome = _s(request.form.get("nome"), 120)
            if not nome:
                flash("Il nome del fornitore è obbligatorio.", "errore")
                return redirect(url_for("fornitori"))
            fid_new = request.form.get("id")
            if fid_new:
                ex("UPDATE fornitori SET nome=?, referente=?, telefono=?, email=?, indirizzo=?, piva=?, note=? WHERE id=? AND farmacia_id=?",
                   (nome, _s(request.form.get("referente"), 120), _s(request.form.get("telefono"), 40),
                    _s(request.form.get("email"), 120), _s(request.form.get("indirizzo"), 200),
                    _s(request.form.get("piva"), 40), _s(request.form.get("note"), 600), int(fid_new), fid()))
                db.audit(fid(), g.user["id"], "fornitore modificato", "fornitori", int(fid_new))
                flash("Fornitore aggiornato.", "ok")
            else:
                nid = ex("INSERT INTO fornitori (farmacia_id, nome, referente, telefono, email, indirizzo, piva, note) VALUES (?,?,?,?,?,?,?,?)",
                         (fid(), nome, _s(request.form.get("referente"), 120), _s(request.form.get("telefono"), 40),
                          _s(request.form.get("email"), 120), _s(request.form.get("indirizzo"), 200),
                          _s(request.form.get("piva"), 40), _s(request.form.get("note"), 600)))
                db.audit(fid(), g.user["id"], "fornitore creato", "fornitori", nid)
                flash(f"Fornitore «{nome}» aggiunto.", "ok")
            return redirect(url_for("fornitori"))
        cerca = (request.args.get("q") or "").strip()
        like = f"%{cerca}%"
        rows = q("SELECT * FROM fornitori WHERE farmacia_id=? AND (nome LIKE ? OR IFNULL(referente,'') LIKE ?) ORDER BY nome LIMIT 500",
                 (fid(), like, like))
        return render_template("app/fornitori.html", rows=rows, cerca=cerca)

    # ------------------------------------------------------- API per l'editor
    @app.get("/api/magazzino/bootstrap")
    @login_required
    def api_magazzino_bootstrap():
        stati_ok()
        giac = {r["sostanza_id"]: r["g"] for r in q(
            "SELECT sostanza_id, SUM(quantita_residua) g FROM lotti WHERE farmacia_id=? AND stato='A' "
            "AND IFNULL(esito,'conforme')='conforme' GROUP BY sostanza_id", (fid(),))}
        quarantena = {r["sostanza_id"]: r["g"] for r in q(
            "SELECT sostanza_id, SUM(quantita_residua) g FROM lotti WHERE farmacia_id=? AND stato='Q' GROUP BY sostanza_id", (fid(),))}
        peric = {r["id"]: {"pittogrammi": ghs_list(r["pittogrammi"]), "frasi_h": r["frasi_h"] or ""} for r in q(
            "SELECT id, pittogrammi, frasi_h FROM sostanze WHERE farmacia_id=? AND (pittogrammi IS NOT NULL OR frasi_h IS NOT NULL)", (fid(),))}
        return jsonify({
            "contenitori": [dict(r) for r in q("SELECT id, codice, nome, tipo, capacita, unita_capacita, prezzo, giacenza FROM contenitori "
                                               "WHERE farmacia_id=? AND attivo=1 ORDER BY tipo, capacita, nome", (fid(),))],
            "operazioni": [dict(r) for r in q("SELECT id, codice, nome, onorario FROM operazioni_tecnologiche WHERE farmacia_id=? "
                                              "AND attiva=1 ORDER BY ordine, id", (fid(),))],
            "pazienti": [dict(r) for r in q("SELECT id, nome, data_nascita, allergie FROM pazienti WHERE farmacia_id=? ORDER BY nome LIMIT 3000",
                                            (fid(),))],
            "medici": [dict(r) for r in q("SELECT id, nome, specializzazione FROM medici WHERE farmacia_id=? ORDER BY nome LIMIT 3000", (fid(),))],
            "giacenze": giac, "quarantena": quarantena, "pericolosita": peric, "ghs": GHS,
        })

    @app.get("/app/ghs/<code>.svg")
    def ghs_img(code):
        svg = str(ghs_svg(code, 64))
        if not svg:
            abort(404)
        svg = svg.replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
        return Response(svg, mimetype="image/svg+xml", headers={"Cache-Control": "max-age=86400"})

    # ------------------------------------------------------- tracciabilità
    def ricerca_tracciabilita():
        a = request.args
        anno, numero, lotto = _i(a.get("anno")), _i(a.get("numero")), (a.get("lotto") or "").strip()
        if not (anno and numero) and not lotto:
            return None, [], [], {"anno": a.get("anno") or "", "numero": a.get("numero") or "", "lotto": lotto}
        where, args = [], []
        if anno and numero:
            where.append("(l.anno=? AND l.numero_interno=?)")
            args += [anno, numero]
        if lotto:
            where.append("(l.lotto LIKE ? OR IFNULL(l.lotto_produttore,'') LIKE ? OR IFNULL(l.lotto_distributore,'') LIKE ?)")
            args += [f"%{lotto}%"] * 3
        lotti = q(f"SELECT l.*, s.nome sostanza, s.unita FROM lotti l JOIN sostanze s ON s.id=l.sostanza_id "
                  f"WHERE l.farmacia_id=? AND ({' OR '.join(where)}) ORDER BY l.anno DESC, l.numero_interno DESC LIMIT 50", [fid()] + args)
        ids = [l["id"] for l in lotti]
        cond, cargs = [], []
        if ids:
            cond.append(f"EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(c.scarichi_json) THEN c.scarichi_json ELSE '[]' END) j "
                        f"WHERE json_extract(j.value,'$.lotto_id') IN ({','.join('?' * len(ids))}))")
            cargs += ids
        if lotto:
            cond.append("IFNULL(c.lotto_txt,'') LIKE ?")  # lotti scritti a mano o importati da altri gestionali
            cargs.append(f"%{lotto}%")
        if not cond:
            return lotti, [], [], {"anno": anno or "", "numero": numero or "", "lotto": lotto}
        prep = q(f"SELECT p.id pid, p.numero, p.anno, p.nome, p.paziente, p.medico, p.data_preparazione, p.data_consegna, p.stato, "
                 f"p.scadenza, c.nome componente, c.lotto_txt, c.scarichi_json, c.quantita, c.unita, c.qb FROM componenti c "
                 f"JOIN preparazioni p ON p.id=c.preparazione_id WHERE p.farmacia_id=? AND ({' OR '.join(cond)}) "
                 f"ORDER BY p.data_preparazione DESC, p.id DESC LIMIT 1000", [fid()] + cargs)
        out = []
        for r in prep:
            r = dict(r)
            usati = [s for s in json.loads(r["scarichi_json"] or "[]") if s.get("lotto_id") in ids]
            r["q_lotto"] = sum(s.get("q") or 0 for s in usati) if usati else None
            out.append(r)
        cont = []
        if lotto:
            cont = q("SELECT sc.*, c.nome contenitore, p.id pid, p.numero, p.anno, p.nome, p.paziente, p.medico, p.data_preparazione, p.stato "
                     "FROM scarichi_contenitori sc JOIN contenitori c ON c.id=sc.contenitore_id JOIN preparazioni p ON p.id=sc.preparazione_id "
                     "WHERE sc.farmacia_id=? AND EXISTS (SELECT 1 FROM json_each(sc.lotti_json) j WHERE json_extract(j.value,'$.lotto') LIKE ?) "
                     "ORDER BY p.data_preparazione DESC LIMIT 500", (fid(), f"%{lotto}%"))
        return lotti, out, cont, {"anno": anno or "", "numero": numero or "", "lotto": lotto}

    @app.get("/app/tracciabilita")
    @login_required
    def tracciabilita():
        stati_ok()
        lotti, prep, cont, fl = ricerca_tracciabilita()
        if request.args.get("formato") == "csv" and lotti is not None:
            db.audit(fid(), g.user["id"], "esportazione tracciabilità lotto", None, None, fl)
            return _csv_response("tracciabilita-lotto", ["N. preparazione", "Data", "Preparazione", "Componente", "Lotto",
                                                          "Q.tà dal lotto", "Paziente", "Medico", "Data consegna", "Stato"],
                                 [[f"{r['numero']:04d}/{r['anno']}", r["data_preparazione"][:10], r["nome"], r["componente"], r["lotto_txt"],
                                   _n(r["q_lotto"]) if r["q_lotto"] is not None else "", r["paziente"], r["medico"],
                                   r["data_consegna"] or "", r["stato"]] for r in prep]
                                 + [[f"{r['numero']:04d}/{r['anno']}", r["data_preparazione"][:10], r["nome"], r["contenitore"],
                                     ", ".join(x["lotto"] for x in json.loads(r["lotti_json"] or "[]")), _n(r["quantita"]),
                                     r["paziente"], r["medico"], "", r["stato"]] for r in cont])
        pazienti = len({(r["paziente"] or "").strip().lower() for r in prep if r["paziente"]})
        return render_template("app/tracciabilita.html", lotti=lotti, prep=prep, cont=cont, fl=fl, n_pazienti=pazienti,
                               n_prep=len({r["pid"] for r in prep} | {r["pid"] for r in cont}))

    # ------------------------------------------------------- resoconto
    def periodo():
        a = request.args
        oggi = date.today()
        tipo = a.get("periodo") or "mese"
        if tipo == "anno":
            anno = _i(a.get("anno"), oggi.year) or oggi.year
            anno = anno if 1 <= anno <= 9999 else oggi.year  # date() fuori intervallo → 500
            da, al, txt = date(anno, 1, 1), date(anno, 12, 31), f"Anno {anno}"
        elif tipo == "intervallo" and _d(a.get("da")) and _d(a.get("al")):
            da, al = date.fromisoformat(_d(a.get("da"))), date.fromisoformat(_d(a.get("al")))
            if al < da:
                da, al = al, da
            txt = f"Dal {da.strftime('%d/%m/%Y')} al {al.strftime('%d/%m/%Y')}"
        else:
            tipo = "mese"
            try:
                y, m = [int(x) for x in (a.get("mese") or oggi.strftime("%Y-%m")).split("-")[:2]]
                da = date(y, m, 1)
            except ValueError:
                da = oggi.replace(day=1)
            al = (da.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
            mesi = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre",
                    "novembre", "dicembre"]
            txt = f"{mesi[da.month - 1].capitalize()} {da.year}"
        return tipo, da.isoformat(), al.isoformat(), txt

    def dati_resoconto(da, al):
        base = "p.farmacia_id=? AND p.stato NOT IN ('annullata','bozza') AND date(p.data_preparazione) BETWEEN ? AND ?"
        a = (fid(), da, al)
        tot = q(f"SELECT COUNT(*) n, COALESCE(SUM(prezzo_totale),0) incasso, SUM(tipo='magistrale') mag, SUM(tipo='officinale') off "
                f"FROM preparazioni p WHERE {base}", a, one=True)
        annullate = q("SELECT COUNT(*) c FROM preparazioni p WHERE p.farmacia_id=? AND p.stato='annullata' AND "
                      "date(p.data_preparazione) BETWEEN ? AND ?", a, one=True)["c"]
        forme = q(f"SELECT COALESCE(p.forma_nome,'—') forma, COUNT(*) n, COALESCE(SUM(p.prezzo_totale),0) incasso FROM preparazioni p "
                  f"WHERE {base} GROUP BY 1 ORDER BY n DESC", a)
        operatori = q(f"SELECT COALESCE(u.nome,'—') operatore, COUNT(*) n, COALESCE(SUM(p.prezzo_totale),0) incasso FROM preparazioni p "
                      f"LEFT JOIN utenti u ON u.id=p.operatore_id WHERE {base} GROUP BY 1 ORDER BY n DESC", a)
        usate = q(f"SELECT c.nome, COUNT(DISTINCT p.id) n FROM componenti c JOIN preparazioni p ON p.id=c.preparazione_id "
                  f"WHERE {base} GROUP BY lower(c.nome) ORDER BY n DESC, c.nome LIMIT 15", a)
        consumi = q(f"SELECT s.id, s.nome, s.unita, SUM(json_extract(j.value,'$.q')) qta, COUNT(DISTINCT p.id) n, "
                    f"SUM(json_extract(j.value,'$.q') * COALESCE(l.costo_unitario, s.prezzo_grammo)) valore "
                    f"FROM componenti c JOIN preparazioni p ON p.id=c.preparazione_id JOIN sostanze s ON s.id=c.sostanza_id, "
                    f"json_each(CASE WHEN json_valid(c.scarichi_json) THEN c.scarichi_json ELSE '[]' END) j "
                    f"LEFT JOIN lotti l ON l.id=json_extract(j.value,'$.lotto_id') "
                    f"WHERE {base} AND s.farmacia_id=p.farmacia_id GROUP BY s.id ORDER BY s.nome", a)
        doping = q(f"SELECT p.id pid, p.numero, p.anno, p.nome, p.paziente, p.medico, p.data_preparazione, p.prezzo_totale, "
                   f"GROUP_CONCAT(DISTINCT s.nome) sostanze FROM preparazioni p JOIN componenti c ON c.preparazione_id=p.id "
                   f"JOIN sostanze s ON s.id=c.sostanza_id AND s.farmacia_id=p.farmacia_id WHERE {base} AND s.dopante=1 "
                   f"GROUP BY p.id ORDER BY p.data_preparazione", a)
        mesi = q(f"SELECT strftime('%Y-%m', p.data_preparazione) mese, COUNT(*) n, COALESCE(SUM(p.prezzo_totale),0) incasso "
                 f"FROM preparazioni p WHERE {base} GROUP BY 1 ORDER BY 1", a)
        cont = q("SELECT c.nome, SUM(sc.quantita) qta FROM scarichi_contenitori sc JOIN contenitori c ON c.id=sc.contenitore_id "
                 "JOIN preparazioni p ON p.id=sc.preparazione_id WHERE " + base + " GROUP BY c.id ORDER BY qta DESC", a)
        return {"tot": tot, "annullate": annullate, "forme": forme, "operatori": operatori, "usate": usate, "consumi": consumi,
                "doping": doping, "mesi": mesi, "contenitori": cont}

    @app.get("/app/resoconto")
    @login_required
    def resoconto():
        tipo, da, al, txt = periodo()
        d = dati_resoconto(da, al)
        if request.args.get("formato") == "csv":
            rows = [["Resoconto", txt], ["Preparazioni", d["tot"]["n"]], ["Incasso", _n(d["tot"]["incasso"])],
                    ["Annullate", d["annullate"]], [], ["Per forma farmaceutica", "Numero", "Incasso"]]
            rows += [[r["forma"], r["n"], _n(r["incasso"])] for r in d["forme"]]
            rows += [[], ["Per operatore", "Numero", "Incasso"]] + [[r["operatore"], r["n"], _n(r["incasso"])] for r in d["operatori"]]
            rows += [[], ["Sostanze più usate", "Preparazioni"]] + [[r["nome"], r["n"]] for r in d["usate"]]
            rows += [[], ["Consumi per sostanza", "Quantità scaricata", "Unità", "Preparazioni", "Valore al costo"]]
            rows += [[r["nome"], _n(r["qta"]), r["unita"], r["n"], _n(r["valore"])] for r in d["consumi"]]
            rows += [[], ["Contenitori usati", "Quantità"]] + [[r["nome"], _n(r["qta"])] for r in d["contenitori"]]
            rows += [[], ["Preparazioni con sostanze dopanti", "Data", "Sostanze", "Paziente", "Medico"]]
            rows += [[f"{r['numero']:04d}/{r['anno']} {r['nome']}", r["data_preparazione"][:10], r["sostanze"], r["paziente"], r["medico"]]
                     for r in d["doping"]]
            db.audit(fid(), g.user["id"], "esportazione resoconto CSV", None, None, {"periodo": txt})
            return _csv_response(f"resoconto-{da}-{al}", [], rows)
        anni = [r["a"] for r in q("SELECT DISTINCT anno a FROM preparazioni WHERE farmacia_id=? ORDER BY anno DESC", (fid(),))] or [date.today().year]
        return render_template("app/resoconto.html", d=d, tipo=tipo, da=da, al=al, txt=txt, anni=anni, args=request.args)

    # ------------------------------------------------------- ri-tariffazione
    @app.post("/app/preparazioni/<int:pid>/ritariffa")
    @login_required
    def ritariffa(pid):
        p = _row(h.get_prep(pid))
        vuole_json = request.is_json or "application/json" in (request.headers.get("Accept") or "")
        if p["stato"] == "annullata":
            if vuole_json:
                return jsonify({"errore": "Preparazione annullata: non si ri-tariffa."}), 422
            flash("Una preparazione annullata non si ri-tariffa.", "errore")
            return redirect(url_for("dettaglio", pid=pid))
        comps = h.comps_of(pid)
        res, _forma = h.calcola_prezzo(payload_da_preparazione(p, comps))
        prima, dopo = p["prezzo_totale"], res.totale
        conn = conn_()
        conn.execute("UPDATE preparazioni SET prezzo_json=?, prezzo_totale=?, updated_at=? WHERE id=? AND farmacia_id=?",
                     (json.dumps(res.to_dict()), dopo, db.now_iso(), pid, fid()))
        conn.execute("INSERT INTO ritariffazioni (farmacia_id, preparazione_id, prima, dopo, prima_json, dopo_json, operatore_id) "
                     "VALUES (?,?,?,?,?,?,?)", (fid(), pid, prima, dopo, p["prezzo_json"], json.dumps(res.to_dict()), g.user["id"]))
        conn.commit()
        p2 = h.get_prep(pid)
        ultima = q("SELECT * FROM etichette WHERE preparazione_id=? ORDER BY revisione DESC LIMIT 1", (pid,), one=True)
        rev = (ultima["revisione"] if ultima else 0) + 1
        op = q("SELECT nome FROM utenti WHERE id=?", (p2["operatore_id"],), one=True) if p2["operatore_id"] else None
        dati = h.build_label_data(p2, h.comps_of(pid), h.farmacia_row(), op["nome"] if op else g.user["nome"])
        if ultima:  # i testi già personalizzati restano quelli dell'ultima revisione: cambiano solo i prezzi
            prec = json.loads(ultima["dati_json"] or "{}")
            prec["prezzo"] = dati["prezzo"]
            dati = prec
        motivo = f"Ri-tariffazione: {h.fmt_euro(prima)} → {h.fmt_euro(dopo)}"
        ex("INSERT INTO etichette (preparazione_id, revisione, template_id, dati_json, motivo, operatore_id) VALUES (?,?,?,?,?,?)",
           (pid, rev, ultima["template_id"] if ultima else None, json.dumps(dati, ensure_ascii=False), motivo, g.user["id"]))
        db.audit(fid(), g.user["id"], "ri-tariffazione", "preparazione", pid,
                 {"prima": prima, "dopo": dopo, "revisione": rev, "motivo": "Ri-tariffazione"})
        if vuole_json:
            return jsonify({"prima": prima, "dopo": dopo, "revisione": rev, "prezzo": res.to_dict()})
        diff = (dopo or 0) - (prima or 0)
        flash(f"Ri-tariffata n. {h.numero_txt(p2)}: {h.fmt_euro(prima)} → {h.fmt_euro(dopo)}"
              + (f" ({'+' if diff > 0 else ''}{h.fmt_euro(diff).replace('€ ', '€ ')})" if abs(diff) >= 0.005 else " (invariato)")
              + f" · etichetta rev. {rev}.", "ok")
        if request.form.get("next") == "registro":
            return redirect(request.referrer if request.referrer and "/app/preparazioni" in request.referrer else url_for("preparazioni"))
        return redirect(url_for("dettaglio", pid=pid))

    @app.get("/api/preparazioni/<int:pid>/ritariffazioni")
    @login_required
    def api_ritariffazioni(pid):
        h.get_prep(pid)
        return jsonify([dict(r) for r in q("SELECT r.id, r.prima, r.dopo, r.created_at, u.nome operatore FROM ritariffazioni r "
                                           "LEFT JOIN utenti u ON u.id=r.operatore_id WHERE r.preparazione_id=? AND r.farmacia_id=? "
                                           "ORDER BY r.id DESC", (pid, fid()))])


TIPI_CONT = {"vasetto": "Vasetto", "flacone": "Flacone", "tubetto": "Tubetto", "capsule": "Capsule vuote", "barattolo": "Barattolo",
             "busta": "Busta / cartine", "siringa": "Siringa / applicatore", "altro": "Altro"}
