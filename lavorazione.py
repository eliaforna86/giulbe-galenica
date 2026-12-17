"""Foglio di lavorazione (come Magistra), scheda tecnica officinale e simulazione lavorazione (Agente F).

Rotte:
- GET/POST /app/lavorazione                      impostazioni del foglio (intestazione, procedura, controlli, default) + anteprima
- GET      /app/lavorazione/anteprima            anteprima del foglio con l'ultima preparazione (o dati di esempio)
- POST     /app/lavorazione/sigle                sigla del preparatore (la propria; il titolare anche degli altri)
- GET      /app/preparazioni/<pid>/foglio        foglio di lavorazione (sostituisce la vista di app.py, stesso endpoint)
- GET      /app/preparazioni/<pid>/scheda-tecnica scheda tecnica (preparazioni officinali)
- GET      /app/preparazioni/<pid>/stampe        foglio e/o scheda in un'unica finestra (?foglio=1&scheda=1&auto=1)
- POST     /app/preparazioni/<pid>/lavorazione   salva pulizie, procedura, esito controlli, accettazione
- POST     /app/preparazioni/<pid>/registra      registra una BOZZA: numero definitivo + scarico magazzino/contenitori

Bozze: vedi schema_lavorazione (numero negativo, stato 'bozza', nessuno scarico finché non si registra).
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

import db
import schema_avvisi_stampa as SA
import schema_lavorazione as SL

SI_NO = ("SI", "NO")
CAMPI_SINO = ("pulizia_locali", "pulizia_attrezzatura", "pulizia_piano", "pulizia_attrezzatura_fine", "accettazione")
CHIAVI_TESTO = {"titolo": 120, "sottotitolo": 120, "documento_n": 30, "versione": 30, "allegato_n": 30, "effettivo_dal": 30,
                "procedura_default": 40, "controlli": 3000, "piede": 400}
CHIAVI_SINO = ("def_pulizia_locali", "def_pulizia_attrezzatura", "def_pulizia_piano", "def_pulizia_attrezzatura_fine",
               "def_accettazione")
CHIAVI_SPUNTE = ("sim_scarica_magazzino", "sim_scarica_contenitori", "sim_registra", "sim_stampa_etichetta",
                 "sim_stampa_foglio", "sim_stampa_scheda")


# ---------------------------------------------------------------- impostazioni

def impostazioni(farmacia_id: int, conn=None) -> dict:
    conn = conn or db.get_db()
    out = dict(SL.DEFAULTS)
    for r in conn.execute("SELECT chiave, valore FROM impostazioni_lavorazione WHERE farmacia_id=?", (farmacia_id,)).fetchall():
        if r["chiave"] in out and r["valore"] is not None:
            out[r["chiave"]] = r["valore"]
    out["controlli_lista"] = [x.strip(" -•\t") for x in (out.get("controlli") or "").splitlines() if x.strip(" -•\t")]
    return out


def _sino(v, default=""):
    v = (str(v or "")).strip().upper()
    return v if v in SI_NO else default


def _esito(v, default=""):
    v = (str(v or "")).strip().lower().replace(" ", "_").replace("-", "_")
    return v if v in ("conforme", "non_conforme") else default


def _iso(v):
    try:
        return date.fromisoformat(str(v)[:10]).isoformat()
    except (TypeError, ValueError):
        return None


def valori_default(cfg: dict) -> dict:
    return {"pulizia_locali": cfg["def_pulizia_locali"], "pulizia_attrezzatura": cfg["def_pulizia_attrezzatura"],
            "procedura": cfg["procedura_default"], "note_procedura": "", "esito": cfg["def_esito"],
            "pulizia_piano": cfg["def_pulizia_piano"], "pulizia_attrezzatura_fine": cfg["def_pulizia_attrezzatura_fine"],
            "accettazione": cfg["def_accettazione"], "data_controllo": None,
            "uniformita_massa": "", "altri_controlli": ""}


def salva_lavorazione(conn, pid: int, farmacia_id: int, payload: dict, solo_se_presente: bool = False) -> None:
    """Scrive la riga 1:1 di `lavorazioni`. Chiamata da app.crea_preparazione (con i default se il payload non ne ha)."""
    raw = payload.get("lavorazione") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        if solo_se_presente:
            return
        raw = {}
    cfg = impostazioni(farmacia_id, conn)
    d = valori_default(cfg)
    v = {}
    for k in CAMPI_SINO:
        v[k] = _sino(raw.get(k), d[k]) if k in raw else d[k]
    v["esito"] = _esito(raw.get("esito"), d["esito"]) if "esito" in raw else d["esito"]
    v["procedura"] = str(raw.get("procedura") if raw.get("procedura") is not None else d["procedura"])[:40].strip()
    v["note_procedura"] = str(raw.get("note_procedura") or "")[:1000].strip()
    v["data_controllo"] = _iso(raw.get("data_controllo"))
    v["uniformita_massa"] = str(raw.get("uniformita_massa") or "")[:200].strip()
    v["altri_controlli"] = str(raw.get("altri_controlli") or "")[:1000].strip()
    conn.execute("INSERT INTO lavorazioni (preparazione_id, farmacia_id, pulizia_locali, pulizia_attrezzatura, procedura, note_procedura, "
                 "esito, pulizia_piano, pulizia_attrezzatura_fine, accettazione, data_controllo, uniformita_massa, altri_controlli, updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP) ON CONFLICT(preparazione_id) DO UPDATE SET "
                 "pulizia_locali=excluded.pulizia_locali, pulizia_attrezzatura=excluded.pulizia_attrezzatura, procedura=excluded.procedura, "
                 "note_procedura=excluded.note_procedura, esito=excluded.esito, pulizia_piano=excluded.pulizia_piano, "
                 "pulizia_attrezzatura_fine=excluded.pulizia_attrezzatura_fine, accettazione=excluded.accettazione, "
                 "data_controllo=excluded.data_controllo, uniformita_massa=excluded.uniformita_massa, "
                 "altri_controlli=excluded.altri_controlli, updated_at=CURRENT_TIMESTAMP",
                 (pid, farmacia_id, v["pulizia_locali"], v["pulizia_attrezzatura"], v["procedura"], v["note_procedura"], v["esito"],
                  v["pulizia_piano"], v["pulizia_attrezzatura_fine"], v["accettazione"], v["data_controllo"],
                  v["uniformita_massa"], v["altri_controlli"]))


# ---------------------------------------------------------------- dati del foglio

def _codice_lotto(l: dict) -> str:
    if l.get("anno") and l.get("numero_interno"):
        return f"{l['anno']} {int(l['numero_interno']):06d}"
    return ""


def dati_foglio(h, p: dict) -> dict:
    """Tutti i dati REALI della preparazione per foglio e scheda. Campi mancanti (preparazioni importate/vecchie) = vuoti."""
    conn = db.get_db()
    fid_ = p["farmacia_id"]
    prezzo = {}
    try:
        prezzo = json.loads(p.get("prezzo_json") or "{}") or {}
    except (TypeError, ValueError):
        prezzo = {}
    pcomp = prezzo.get("componenti") or []
    comps = h.comps_of(p["id"])
    tot_q = h.parse_float(p.get("quantita"), 0) or 0
    unita_tot = p.get("unita") or "g"
    righe, peso_g, vol_ml, vol_ok = [], 0.0, 0.0, True
    cat_avvertenze, ha_dopante = [], False  # per le avvertenze automatiche in etichetta
    for i, c in enumerate(comps):
        s = conn.execute("SELECT * FROM sostanze WHERE id=? AND farmacia_id=?", (c["sostanza_id"], fid_)).fetchone() if c.get("sostanza_id") else None
        pc = next((x for x in pcomp if x.get("nome") == c["nome"]), None) or (pcomp[i] if i < len(pcomp) and pcomp[i].get("nome") == c["nome"] else None)
        q_teorica = c.get("quantita")
        if c.get("qb") and pc:
            q_teorica = pc.get("quantita")
        perdita = c.get("perdita") or (pc or {}).get("perdita") or 0
        q_tot = c.get("quantita_pesata") or (pc or {}).get("quantita_pesata") or q_teorica
        unita = c.get("unita") or "g"
        # lotti impiegati (dallo scarico FIFO, con numero interno anno/numero)
        lotti = []
        try:
            scar = json.loads(c.get("scarichi_json") or "[]") or []
        except (TypeError, ValueError):
            scar = []
        for sc in scar:
            l = conn.execute("SELECT * FROM lotti WHERE id=? AND farmacia_id=?", (sc.get("lotto_id"), fid_)).fetchone()
            if l:
                lotti.append({"codice": _codice_lotto(l), "lotto": l["lotto"], "data": l.get("data_arrivo") or (l.get("data_carico") or "")[:10],
                              "q": sc.get("q"), "unita": s["unita"] if s else unita, "costo": l.get("costo_unitario")})
        costo = next((l["costo"] for l in lotti if l.get("costo") is not None), None)
        if costo is None and s:
            costo = s["prezzo_grammo"]
        # vendita: €/unità della sostanza usato nel prezzo (costo della riga / quantità pesata nell'unità della sostanza)
        vendita = None
        if s and pc and pc.get("costo") is not None and q_tot:
            try:
                q_conv, _ = h.tariffa.quantita_in_unita_sostanza(float(q_tot), unita, s, tot_q, unita_tot)
                vendita = pc["costo"] / q_conv if q_conv else None
            except Exception:  # noqa: BLE001 — una conversione impossibile non deve bloccare la stampa
                vendita = None
        # peso totale e volume (≈) dalle quantità teoriche
        try:
            qt = float(q_teorica or 0)
        except (TypeError, ValueError):
            qt = 0.0
        dens = (s["densita"] if s and s.get("densita") else 1) or 1
        if unita in ("g", "mg", "mcg", "kg"):
            gr = qt * {"g": 1, "mg": 0.001, "mcg": 0.000001, "kg": 1000}[unita]
            peso_g += gr
            vol_ml += gr / dens
        elif unita in ("ml", "l"):
            ml = qt * (1000 if unita == "l" else 1)
            vol_ml += ml
            peso_g += ml * dens
        else:
            vol_ok = False
        righe.append({"pos": i + 1, "codice": (s.get("codice_interno") if s else "") or (f"{s['id']:05d}" if s else ""),
                      "nome": c["nome"], "q": q_teorica, "q_tot": q_tot, "unita": unita, "perdita": perdita, "qb": c.get("qb"),
                      "lotti": lotti, "lotto_txt": c.get("lotto_txt") or "", "costo": costo, "vendita": vendita,
                      "costo_unita": s["unita"] if s else unita,
                      "eccipiente": bool(c.get("qb") or (s and (s.get("ruolo_tipico") or "") == "eccipiente"))})
        if s:
            if s.get("dopante"):
                ha_dopante = True
            cat = (s.get("avvertenza_cat") or "").strip()
            if cat and cat not in cat_avvertenze:
                cat_avvertenze.append(cat)
    # contenitori: scarichi effettivi (con lotti) oppure quelli scelti (bozza / scarico tolto)
    contenitori = []
    scar_c = conn.execute("SELECT sc.*, c.codice, c.nome, c.prezzo FROM scarichi_contenitori sc LEFT JOIN contenitori c ON c.id=sc.contenitore_id "
                          "WHERE sc.preparazione_id=? AND sc.farmacia_id=? ORDER BY sc.id", (p["id"], fid_)).fetchall()
    if scar_c:
        for sc in scar_c:
            lotti, costo = [], None
            for lj in json.loads(sc.get("lotti_json") or "[]"):
                l = conn.execute("SELECT * FROM lotti_contenitori WHERE id=? AND farmacia_id=?", (lj.get("lotto_id"), fid_)).fetchone()
                if l:
                    lotti.append({"lotto": l["lotto"], "data": l.get("data_arrivo") or "", "q": lj.get("q")})
                    if costo is None and l.get("prezzo_unitario") is not None:
                        costo = l["prezzo_unitario"]
            contenitori.append({"codice": sc.get("codice") or "", "nome": sc.get("nome") or "—", "q": sc["quantita"], "lotti": lotti,
                                "costo": costo if costo is not None else sc.get("prezzo"), "vendita": sc.get("prezzo")})
    else:
        try:
            scelti = json.loads(p.get("contenitori_json") or "[]") or []
        except (TypeError, ValueError):
            scelti = []
        for x in scelti:
            r = conn.execute("SELECT * FROM contenitori WHERE id=? AND farmacia_id=?", (x.get("contenitore_id"), fid_)).fetchone()
            if r:
                contenitori.append({"codice": r.get("codice") or "", "nome": r["nome"], "q": x.get("quantita"), "lotti": [],
                                    "costo": r["prezzo"], "vendita": r["prezzo"]})
    # operazioni tecnologiche
    operazioni = []
    try:
        op_ids = [int(x) for x in json.loads(p.get("operazioni_json") or "[]")]
    except (TypeError, ValueError):
        op_ids = []
    if op_ids:
        rows = conn.execute(f"SELECT nome FROM operazioni_tecnologiche WHERE farmacia_id=? AND id IN ({','.join('?' * len(op_ids))}) "
                            "ORDER BY ordine, id", [fid_] + op_ids).fetchall()
        operazioni = [r["nome"] for r in rows]
    if not operazioni:
        operazioni = [o.get("nome") for o in (prezzo.get("operazioni_dettaglio") or []) if isinstance(o, dict) and o.get("nome")]
    n_conf = int(p.get("n_confezioni") or 1) or 1
    # Multi-confezione: quantità e formula sono riferite a UNA confezione; il totale è × N confezioni.
    q_conf = tot_q or None                 # quantità per confezione (come inserita)
    q_conf_g = peso_g or None              # peso per confezione
    q_conf_ml = None
    if unita_tot == "ml" and q_conf:
        q_conf_ml = q_conf
    elif vol_ok and vol_ml and abs(vol_ml - peso_g) > 1e-6:
        q_conf_ml = vol_ml                 # volume per confezione
    peso_tot = (peso_g * n_conf) if peso_g else None   # peso totale del lotto (tutte le confezioni)
    operatore = conn.execute("SELECT nome, sigla, iniziali FROM utenti WHERE id=? AND farmacia_id=?",
                             (p.get("operatore_id"), fid_)).fetchone() if p.get("operatore_id") else None
    lav = conn.execute("SELECT * FROM lavorazioni WHERE preparazione_id=? AND farmacia_id=?", (p["id"], fid_)).fetchone()
    # avvertenze obbligatorie automatiche: doping (se presente sostanza dopante) + Tabella 1.9 per categoria
    avvertenze_auto = []
    if ha_dopante or p.get("doping_manuale"):
        fr = conn.execute("SELECT valore FROM parametri WHERE farmacia_id=? AND chiave='frase_doping'", (fid_,)).fetchone()
        avvertenze_auto.append((fr["valore"] if fr and fr["valore"] else SA.FRASE_DOPING_DEFAULT))
    for cat in cat_avvertenze:
        if cat in SA.AVVERTENZE_TAB19:
            avvertenze_auto.append(SA.AVVERTENZE_TAB19[cat][1])
    return {
        "cfg": impostazioni(fid_, conn), "lav": lav or {}, "righe": righe, "contenitori": contenitori, "operazioni": operazioni,
        "avvertenze_auto": avvertenze_auto,
        "prezzo": prezzo, "n_conf": n_conf, "q_conf": q_conf, "q_conf_g": q_conf_g, "q_conf_ml": q_conf_ml,
        "peso_g": peso_g if peso_g else None, "peso_tot": peso_tot, "operatore": operatore,
        "sigla": (operatore.get("sigla") or operatore.get("iniziali") or "") if operatore else "",
        "codice": p.get("codice_formula") or f"{p['id']:06d}",
        "tariffazione": prezzo.get("tariffazione") or ("Magistrale" if p.get("tipo") == "magistrale" else "Officinale")
                        + (" · Tariffa nazionale" if prezzo.get("righe") else (" · prezzo importato" if p.get("prezzo_totale") else "")),
        "bozza": p.get("stato") == "bozza",
    }


def _esempio(h) -> dict:
    """Preparazione fittizia per l'anteprima quando la farmacia non ne ha ancora."""
    oggi = date.today().isoformat()
    return {"id": 0, "farmacia_id": h.fid(), "numero": 1, "anno": date.today().year, "tipo": "magistrale", "nome": "Esempio — Minoxidil 2% soluzione",
            "forma_nome": "Soluzione", "quantita": 50, "unita": "ml", "uso": "esterno", "data_preparazione": oggi,
            "scadenza": (date.today() + timedelta(days=60)).isoformat(), "posologia": "Applicare 1 ml sul cuoio capelluto due volte al dì",
            "avvertenze": "", "conservazione": "Conservare lontano da fonti di luce e calore", "prezzo_totale": 13.9, "prezzo_json": "{}",
            "operatore_id": g.user["id"], "stato": "allestita", "n_confezioni": 1, "contenitori_json": None, "operazioni_json": None}


# ---------------------------------------------------------------- rotte

def register(app, h):
    fid, login_required, role_required = h.fid, h.login_required, h.role_required
    G = h.get_prep.__globals__  # funzioni di app.py (next_numero, salva_componenti, ...): stesso modulo, stesse regole

    @app.context_processor
    def _ctx_lavorazione():
        return {"lav_cfg": lambda: impostazioni(fid()) if g.get("user") else dict(SL.DEFAULTS)}

    def render_stampe(p, documenti, auto=False, anteprima=False):
        d = dati_foglio(h, p)
        return render_template("app/foglio.html", p=p, d=d, documenti=documenti, auto=auto, anteprima=anteprima,
                               comps=h.comps_of(p["id"]) if p.get("id") else [], prezzo=d["prezzo"], operatore=d["operatore"])

    # ------------------------------------------------------- foglio (stesso endpoint «foglio» di app.py)
    def foglio(pid):
        p = h.get_prep(pid)
        return render_stampe(p, ["foglio"], auto=request.args.get("auto") == "1")
    if "foglio" in app.view_functions:
        app.view_functions["foglio"] = login_required(foglio)

    @app.get("/app/preparazioni/<int:pid>/scheda-tecnica")
    @login_required
    def scheda_tecnica(pid):
        p = h.get_prep(pid)
        return render_stampe(p, ["scheda"], auto=request.args.get("auto") == "1")

    @app.get("/app/preparazioni/<int:pid>/stampe")
    @login_required
    def stampe_lavorazione(pid):
        p = h.get_prep(pid)
        docs = [k for k in ("foglio", "scheda") if request.args.get(k) == "1"] or ["foglio"]
        return render_stampe(p, docs, auto=request.args.get("auto") == "1")

    @app.post("/app/preparazioni/<int:pid>/lavorazione")
    @login_required
    def salva_lavorazione_view(pid):
        p = h.get_prep(pid)
        f = request.form
        conn = db.get_db()
        salva_lavorazione(conn, pid, fid(), {"lavorazione": {k: f.get(k) for k in
                                                            CAMPI_SINO + ("esito", "procedura", "note_procedura", "data_controllo")}})
        conn.commit()
        db.audit(fid(), g.user["id"], "controlli di lavorazione aggiornati", "preparazione", pid,
                 {"esito": f.get("esito"), "procedura": f.get("procedura")})
        flash("Controlli e pulizie salvati.", "ok")
        nxt = f.get("next")
        return redirect(url_for("foglio", pid=p["id"]) if nxt != "dettaglio" else url_for("dettaglio", pid=p["id"]))

    @app.post("/app/preparazioni/<int:pid>/registra")
    @login_required
    def registra_bozza(pid):
        p = h.get_prep(pid)
        if p["stato"] != "bozza":
            flash("La preparazione è già registrata.", "errore")
            return redirect(url_for("dettaglio", pid=pid))
        conn = db.get_db()
        oggi = date.today()
        try:
            delta = (date.fromisoformat(p["scadenza"][:10]) - date.fromisoformat(p["data_preparazione"][:10])) if p.get("scadenza") else None
        except ValueError:
            delta = None
        numero = G["next_numero"](oggi.year)
        cur = conn.execute("UPDATE preparazioni SET numero=?, anno=?, stato='allestita', data_preparazione=?, scadenza=?, updated_at=? "
                           "WHERE id=? AND farmacia_id=? AND stato='bozza'",
                           (numero, oggi.year, oggi.isoformat(), (oggi + delta).isoformat() if delta is not None else p["scadenza"],
                            db.now_iso(), pid, fid()))
        if cur.rowcount != 1:  # registrata nel frattempo da un'altra richiesta (doppio clic): niente secondo scarico
            conn.rollback()
            flash("La preparazione è già registrata.", "errore")
            return redirect(url_for("dettaglio", pid=pid))
        # scarico: ricostruisce il payload dalla bozza e usa la stessa logica del salvataggio (FIFO, perdita %, contenitori)
        import magazzino
        comps = h.comps_of(pid)
        p2 = dict(h.get_prep(pid))
        payload = magazzino.payload_da_preparazione(p2, comps)
        for c, cc in zip(payload["componenti"], comps):
            c["lotto"] = cc.get("lotto_txt") or ""
        payload.update({k: p2.get(k) for k in ("paziente", "medico", "paziente_id", "medico_id")})
        avvisi = G["salva_componenti"](conn, pid, payload, h.sostanze_index(), scarico=True)
        conn.commit()
        p3 = h.get_prep(pid)
        ultima = db.q("SELECT * FROM etichette WHERE preparazione_id=? ORDER BY revisione DESC LIMIT 1", (pid,), one=True)
        dati = h.build_label_data(p3, h.comps_of(pid), h.farmacia_row(), g.user["nome"])
        db.ex("INSERT INTO etichette (preparazione_id, revisione, template_id, dati_json, motivo, operatore_id) VALUES (?,?,?,?,?,?)",
              (pid, (ultima["revisione"] if ultima else 0) + 1, ultima["template_id"] if ultima else None,
               json.dumps(dati, ensure_ascii=False), "Registrazione della bozza", g.user["id"]))
        db.audit(fid(), g.user["id"], "registrazione bozza", "preparazione", pid,
                 {"numero": h.numero_txt(p3), "da": h.numero_txt(p), "avvisi": avvisi})
        for a in avvisi:
            flash(a, "errore")
        flash(f"Registrata con il n. {h.numero_txt(p3)}" + (": giacenze scaricate." if (p3.get("scarico_magazzino") or p3.get("scarico_contenitori")) else "."), "ok")
        return redirect(url_for("dettaglio", pid=pid))

    # una bozza non si consegna né diventa «allestita» dal cambio stato (resterebbe col numero provvisorio e senza
    # scarico): prima si registra. Si può solo annullare.
    orig_stato = app.view_functions.get("cambia_stato")
    if orig_stato:
        def cambia_stato_bozza(pid, *a, **kw):
            if g.get("user") and request.form.get("stato") in ("consegnata", "allestita"):
                p = db.q("SELECT stato FROM preparazioni WHERE id=? AND farmacia_id=?", (pid, fid()), one=True)
                if p and p["stato"] == "bozza":
                    flash("È una bozza (simulazione): usa «Registra» per darle il numero definitivo e scaricare le giacenze.", "errore")
                    return redirect(url_for("dettaglio", pid=pid))
            return orig_stato(pid, *a, **kw)
        cambia_stato_bozza.__wrapped__ = orig_stato
        app.view_functions["cambia_stato"] = cambia_stato_bozza

    # correzione dall'editor: salva anche i controlli di lavorazione se inviati
    orig_mod = app.view_functions.get("api_modifica")
    if orig_mod:
        def api_modifica_lav(pid, *a, **kw):
            resp = orig_mod(pid, *a, **kw)
            status = resp[1] if isinstance(resp, tuple) else getattr(resp, "status_code", 200)
            if status == 200 and g.get("user"):
                payload = request.get_json(force=True, silent=True)
                if isinstance(payload, dict) and isinstance(payload.get("lavorazione"), dict):
                    conn = db.get_db()
                    if conn.execute("SELECT 1 FROM preparazioni WHERE id=? AND farmacia_id=?", (pid, fid())).fetchone():
                        salva_lavorazione(conn, pid, fid(), payload, solo_se_presente=True)
                        conn.commit()
            return resp
        api_modifica_lav.__wrapped__ = orig_mod
        app.view_functions["api_modifica"] = api_modifica_lav

    # ------------------------------------------------------- impostazioni del foglio
    @app.route("/app/lavorazione", methods=["GET", "POST"])
    @login_required
    def lavorazione_impostazioni():
        if request.method == "POST":
            if g.user["ruolo"] not in ("titolare", "farmacista"):
                flash("Le impostazioni del foglio le modifica il titolare o un farmacista.", "errore")
                return redirect(url_for("lavorazione_impostazioni"))
            f = request.form
            conn = db.get_db()
            vals = {}
            for k, n in CHIAVI_TESTO.items():
                vals[k] = (f.get(k) or "").replace("\r\n", "\n").strip()[:n]
            if not vals["titolo"]:
                vals["titolo"] = SL.DEFAULTS["titolo"]
            for k in CHIAVI_SINO:
                vals[k] = _sino(f.get(k), "SI")
            vals["def_esito"] = _esito(f.get("def_esito"), "conforme")
            for k in CHIAVI_SPUNTE:
                vals[k] = "1" if f.get(k) else "0"
            for k, v in vals.items():
                conn.execute("INSERT INTO impostazioni_lavorazione (farmacia_id, chiave, valore) VALUES (?,?,?) "
                             "ON CONFLICT(farmacia_id, chiave) DO UPDATE SET valore=excluded.valore", (fid(), k, v))
            conn.commit()
            db.audit(fid(), g.user["id"], "impostazioni foglio di lavorazione")
            flash("Impostazioni del foglio di lavorazione salvate.", "ok")
            return redirect(url_for("lavorazione_impostazioni"))
        utenti = db.q("SELECT id, nome, ruolo, iniziali, sigla, attivo FROM utenti WHERE farmacia_id=? ORDER BY attivo DESC, nome", (fid(),))
        return render_template("app/lavorazione.html", cfg=impostazioni(fid()), utenti=utenti)

    @app.get("/app/lavorazione/anteprima")
    @login_required
    def lavorazione_anteprima():
        r = db.q("SELECT id FROM preparazioni WHERE farmacia_id=? AND stato!='bozza' ORDER BY created_at DESC, id DESC LIMIT 1", (fid(),), one=True)
        p = dict(h.get_prep(r["id"])) if r else _esempio(h)
        return render_stampe(p, ["foglio"], anteprima=True)

    @app.post("/app/lavorazione/sigle")
    @login_required
    def lavorazione_sigle():
        f = request.form
        conn = db.get_db()
        n = 0
        for k, v in f.items():
            if not k.startswith("sigla_"):
                continue
            try:
                uid = int(k[6:])
            except ValueError:
                continue
            if uid != g.user["id"] and g.user["ruolo"] != "titolare":
                continue  # ognuno la propria; il titolare anche quelle degli altri
            cur = conn.execute("UPDATE utenti SET sigla=? WHERE id=? AND farmacia_id=?", ((v or "").strip()[:20] or None, uid, fid()))
            n += cur.rowcount
        conn.commit()
        db.audit(fid(), g.user["id"], "sigle preparatori aggiornate")
        flash("Sigla aggiornata." if n == 1 else f"Sigle aggiornate ({n}).", "ok")
        return redirect(url_for("lavorazione_impostazioni") + "#sigle")

    @app.get("/api/preparazioni/<int:pid>/lavorazione")
    @login_required
    def api_lavorazione_prep(pid):
        h.get_prep(pid)
        r = db.q("SELECT pulizia_locali, pulizia_attrezzatura, procedura, note_procedura, esito, pulizia_piano, "
                 "pulizia_attrezzatura_fine, accettazione, data_controllo FROM lavorazioni WHERE preparazione_id=? AND farmacia_id=?",
                 (pid, fid()), one=True)
        return jsonify({"lavorazione": r})

    @app.get("/api/lavorazione/costi-extra")
    @login_required
    def api_costi_extra_scelta():
        """Altri costi «a scelta» (Configurazione prezzi) proposti come chip nell'editor."""
        try:
            rows = db.q("SELECT id, descrizione, importo, modalita FROM costi_extra WHERE farmacia_id=? AND attivo=1 "
                        "ORDER BY ordine, id", (fid(),))
        except Exception:  # noqa: BLE001 — modulo prezzi assente: nessun costo extra
            rows = []
        return jsonify({"costi_extra": [dict(r) for r in rows]})

    @app.get("/api/lavorazione/impostazioni")
    @login_required
    def api_lavorazione_impostazioni():
        cfg = impostazioni(fid())
        return jsonify({k: v for k, v in cfg.items()})
