"""Configurazione prezzi (Agente P, v4).

Il farmacista inserisce e modifica qui tutti i valori usati dal calcolo del prezzo:
  - prezzo delle materie prime (€/g o €/ml)              → tabella `sostanze`
  - prezzo di contenitori e materiali                    → tabella `contenitori`
  - onorari per forma, incrementi, recipiente             → tabella `forme`
  - supplementi e operazioni tecnologiche                 → `supplementi`, `operazioni_tecnologiche`
  - altri costi (sempre / per forma / a scelta)           → tabella nuova `costi_extra`
Il motore di calcolo resta `tariffa.calcola`: qui si cambiano solo i valori, non la logica.

Ogni prezzo ha uno stato «esempio» (dimostrativo, non ufficiale) o «confermato» (salvato o verificato dal
farmacista). Ogni salvataggio è registrato nel registro attività e crea una versione ripristinabile in
`versioni_dati` (tipo «prezzi»), come la tariffa. Solo il titolare modifica; gli altri ruoli vedono.
"""
from __future__ import annotations

import json
import math
from datetime import datetime

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

import db
import schema_prezzi as SP

# tipo → (tabella, campi di prezzo modificabili, campo nome, filtro "attivo")
TIPI = {
    "sostanza": ("sostanze", ("prezzo_grammo",), "nome"),
    "contenitore": ("contenitori", ("prezzo",), "nome"),
    "forma": ("forme", ("onorario_base", "quantita_base", "quantita_incremento", "incremento", "recipiente"), "nome"),
    "supplemento": ("supplementi", ("importo",), "descrizione"),
    "operazione": ("operazioni_tecnologiche", ("onorario",), "nome"),
    "extra": ("costi_extra", ("importo",), "descrizione"),
}
# campi ripristinabili dei costi extra (oltre all'importo)
EXTRA_CAMPI = ("importo", "descrizione", "modalita", "forme_json", "attivo")
MODALITA = {"sempre": "Sempre", "forme": "Solo per alcune forme", "scelta": "A scelta in preparazione"}
MAX_IMPORTO = 1_000_000


# ---------------------------------------------------------------- hook per app.calcola_prezzo

def con_stato(contenitori, operazioni, farmacia_id: int):
    """Aggiunge `prezzo_stato` a contenitori e operazioni scelti (magazzino li restituisce senza)."""
    for lista, tab in ((contenitori, "contenitori"), (operazioni, "operazioni_tecnologiche")):
        ids = [x.get("id") for x in (lista or []) if x.get("id")]
        if not ids:
            continue
        stati = {r["id"]: r["prezzo_stato"] for r in db.q(
            f"SELECT id, prezzo_stato FROM {tab} WHERE farmacia_id=? AND id IN ({','.join('?' * len(ids))})", [farmacia_id] + ids)}
        for x in lista:
            x["prezzo_stato"] = stati.get(x.get("id"), "confermato")
    return contenitori, operazioni


def costi_extra_attivi(farmacia_id: int) -> list[dict]:
    out = []
    for r in db.q("SELECT * FROM costi_extra WHERE farmacia_id=? AND attivo=1 ORDER BY ordine, id", (farmacia_id,)):
        d = dict(r)
        d["forme"] = _forme_ids(d.get("forme_json"))
        out.append(d)
    return out


def _forme_ids(raw) -> list[int]:
    try:
        v = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    out = []
    for x in v if isinstance(v, list) else []:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            pass
    return out


def _num(v):
    """Numero da input (virgola italiana), None se non valido / negativo / fuori scala."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        x = float(v)
    else:
        s = str(v or "").strip().replace("€", "").replace(" ", "")
        if not s:
            return None
        if "," in s and "." in s:  # 1.234,56
            s = s.replace(".", "")
        try:
            x = float(s.replace(",", "."))
        except ValueError:
            return None
    if not math.isfinite(x) or x < 0 or x > MAX_IMPORTO:
        return None
    return x


def prezzo_input(v) -> str:
    """Importo per <input>: virgola, almeno 2 decimali (0,50), fino a 6 per i prezzi al grammo (0,0125)."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return ""
    s = f"{x:.6f}".rstrip("0")
    intero, _, dec = s.partition(".")
    return f"{intero},{dec.ljust(2, '0')}"


def sincronizza_demo(conn, farmacia_id: int) -> dict:
    """Conteggio prezzi di esempio; quando non ce ne sono più, `dati_demo` passa a 0 (banner spento)."""
    n = SP.conta_esempio(conn, farmacia_id)
    if n["totale"] == 0:
        conn.execute("UPDATE parametri SET valore='0' WHERE farmacia_id=? AND chiave='dati_demo'", (farmacia_id,))
    return n


# ---------------------------------------------------------------- registrazione rotte

def register(app, h):
    fid, login_required, role_required = h.fid, h.login_required, h.role_required
    app.jinja_env.filters["prezzoin"] = prezzo_input

    @app.context_processor
    def ctx_prezzi():
        # il banner «dati dimostrativi» segue i prezzi di esempio ancora presenti (non più solo il flag della tariffa)
        if not g.get("user"):
            return {}
        try:
            n = SP.conta_esempio(db.get_db(), fid())["totale"]
        except Exception:  # noqa: BLE001 — il banner non deve mai rompere una pagina
            return {}
        return {"n_prezzi_esempio": n, "dati_demo": n > 0}

    def is_titolare():
        return g.user["ruolo"] == "titolare"

    def nega():
        return jsonify({"errore": "Solo il titolare può modificare i prezzi."}), 403

    def riga(tipo, rid):
        tab, campi, nome = TIPI[tipo]
        r = db.q(f"SELECT * FROM {tab} WHERE id=? AND farmacia_id=?", (rid, fid()), one=True)
        return dict(r) if r else None

    def nuova_versione(conn, snapshot: list[dict], nota: str | None, aggiornate: int, fonte: str):
        cur = conn.execute("INSERT INTO versioni_dati (farmacia_id, tipo, versione, fonte, righe, aggiornate, note, snapshot_json, operatore_id) "
                           "VALUES (?,?,?,?,?,?,?,?,?)",
                           (fid(), "prezzi", datetime.now().strftime("%Y.%m.%d-%H%M%S"), fonte, len(snapshot), aggiornate,
                            (nota or "").strip()[:300] or None, json.dumps({"voci": snapshot}, ensure_ascii=False), g.user["id"]))
        return cur.lastrowid

    def foto(tipo, r) -> dict:
        tab, campi, nome = TIPI[tipo]
        valori = {c: r.get(c) for c in (EXTRA_CAMPI if tipo == "extra" else campi)}
        return {"tipo": tipo, "id": r["id"], "nome": r.get(nome), "valori": valori,
                "prezzo_stato": r.get("prezzo_stato"), "prezzo_conferma": r.get("prezzo_conferma")}

    def stato_json(conn):
        n = sincronizza_demo(conn, fid())
        return {"esempio": n}

    # ------------------------------------------------------- pagina
    @app.get("/app/prezzi")
    @login_required
    def prezzi_view():
        f = fid()
        sost = [dict(r) for r in db.q(
            "SELECT s.id, s.nome, s.cas, s.prezzo_grammo, s.unita, s.ruolo_tipico, s.fonte, s.prezzo_stato, s.prezzo_conferma, s.attiva, "
            "(SELECT l.costo_unitario FROM lotti l WHERE l.sostanza_id=s.id AND l.farmacia_id=s.farmacia_id AND l.costo_unitario>0 "
            " ORDER BY l.id DESC LIMIT 1) ultimo_costo "
            "FROM sostanze s WHERE s.farmacia_id=? ORDER BY s.attiva DESC, s.nome COLLATE NOCASE", (f,))]
        cont = [dict(r) for r in db.q("SELECT * FROM contenitori WHERE farmacia_id=? ORDER BY attivo DESC, tipo, nome", (f,))]
        forme = [dict(r) for r in db.q("SELECT * FROM forme WHERE farmacia_id=? ORDER BY nome", (f,))]
        supp = [dict(r) for r in db.q("SELECT * FROM supplementi WHERE farmacia_id=? ORDER BY id", (f,))]
        ops = [dict(r) for r in db.q("SELECT * FROM operazioni_tecnologiche WHERE farmacia_id=? ORDER BY attiva DESC, ordine, id", (f,))]
        extra = [dict(r) for r in db.q("SELECT * FROM costi_extra WHERE farmacia_id=? ORDER BY ordine, id", (f,))]
        nomi_forme = {x["id"]: x["nome"] for x in forme}
        for e in extra:
            e["forme"] = _forme_ids(e.get("forme_json"))
            e["forme_nomi"] = [nomi_forme[i] for i in e["forme"] if i in nomi_forme]
        conn = db.get_db()
        n = sincronizza_demo(conn, f)
        conn.commit()
        versioni = db.q("SELECT v.id, v.versione, v.fonte, v.note, v.righe, v.created_at, u.nome operatore FROM versioni_dati v "
                        "LEFT JOIN utenti u ON u.id=v.operatore_id WHERE v.farmacia_id=? AND v.tipo='prezzi' ORDER BY v.id DESC LIMIT 12", (f,))
        tab = request.args.get("tab") if request.args.get("tab") in ("materie", "contenitori", "onorari", "extra") else "materie"
        return render_template("app/prezzi.html", sost=sost, cont=cont, forme=forme, supp=supp, ops=ops, extra=extra, n=n,
                               par=h.parametri(), versioni=versioni, tab=tab, filtro=request.args.get("stato") or "",
                               ro=not is_titolare(), MODALITA=MODALITA)

    # ------------------------------------------------------- salvataggio in blocco
    @app.post("/api/prezzi/salva")
    @login_required
    def api_prezzi_salva():
        if not is_titolare():
            return nega()
        data = request.get_json(force=True, silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("voci"), list):
            return jsonify({"errore": "Dati non validi"}), 400
        voci = data["voci"][:5000]
        errori, piano = [], []
        for v in voci:
            if not isinstance(v, dict) or v.get("tipo") not in TIPI or not isinstance(v.get("valori"), dict):
                errori.append("Voce non valida.")
                continue
            try:
                rid = int(v.get("id"))
            except (TypeError, ValueError):
                errori.append("Voce senza id.")
                continue
            r = riga(v["tipo"], rid)
            if not r:
                errori.append("Voce non trovata.")
                continue
            _tab, campi, nome = TIPI[v["tipo"]]
            nuovi = {}
            for c, val in v["valori"].items():
                if c not in campi:
                    continue
                x = _num(val)
                if x is None:
                    errori.append(f"{r.get(nome)}: valore «{str(val)[:20]}» non valido (numero maggiore o uguale a 0).")
                    break
                nuovi[c] = x
            else:
                piano.append((v["tipo"], r, nuovi))
        if errori:
            return jsonify({"errore": " ".join(dict.fromkeys(errori)), "errori": errori}), 422
        if not piano:
            return jsonify({"errore": "Nessun prezzo da salvare."}), 400
        conn = db.get_db()
        ora = db.now_iso()
        snapshot, cambi = [], []
        for tipo, r, nuovi in piano:
            tab, campi, nome = TIPI[tipo]
            snapshot.append(foto(tipo, r))
            for c, x in nuovi.items():
                if not SP._uguale(r.get(c), x):
                    cambi.append({"tipo": tipo, "nome": r.get(nome), "campo": c, "prima": r.get(c), "dopo": x})
            sets = "".join(f"{c}=?, " for c in nuovi)
            conn.execute(f"UPDATE {tab} SET {sets}prezzo_stato='confermato', prezzo_conferma=? WHERE id=? AND farmacia_id=?",
                         list(nuovi.values()) + [ora, r["id"], fid()])
            if tipo == "sostanza" and nuovi:
                conn.execute("UPDATE sostanze SET updated_at=? WHERE id=?", (ora, r["id"]))
        vid = nuova_versione(conn, snapshot, data.get("nota"), len({(c["tipo"], c["nome"]) for c in cambi}), "Configurazione prezzi")
        st = stato_json(conn)
        conn.commit()
        db.audit(fid(), g.user["id"], "prezzi aggiornati", "prezzi", vid,
                 {"voci": len(piano), "modificati": len(cambi), "cambi": cambi[:60]})
        return jsonify({"ok": True, "salvate": len(piano), "modificati": len(cambi), "versione": vid, **st})

    # ------------------------------------------------------- conferma senza modificare il valore
    @app.post("/api/prezzi/conferma")
    @login_required
    def api_prezzi_conferma():
        if not is_titolare():
            return nega()
        data = request.get_json(force=True, silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("voci"), list):
            return jsonify({"errore": "Dati non validi"}), 400
        conn = db.get_db()
        ora = db.now_iso()
        snapshot = []
        for v in data["voci"][:5000]:
            if not isinstance(v, dict) or v.get("tipo") not in TIPI:
                continue
            try:
                r = riga(v["tipo"], int(v.get("id")))
            except (TypeError, ValueError):
                continue
            if not r or r.get("prezzo_stato") != "esempio":
                continue
            snapshot.append(foto(v["tipo"], r))
            conn.execute(f"UPDATE {TIPI[v['tipo']][0]} SET prezzo_stato='confermato', prezzo_conferma=? WHERE id=? AND farmacia_id=?",
                         (ora, r["id"], fid()))
        if not snapshot:
            return jsonify({"ok": True, "confermati": 0, **stato_json(conn)})
        vid = nuova_versione(conn, snapshot, data.get("nota") or "Conferma dei valori visibili", 0, "Conferma prezzi")
        st = stato_json(conn)
        conn.commit()
        db.audit(fid(), g.user["id"], "prezzi confermati", "prezzi", vid,
                 {"confermati": len(snapshot), "voci": [f"{s['tipo']}: {s['nome']}" for s in snapshot[:60]]})
        return jsonify({"ok": True, "confermati": len(snapshot), "versione": vid, **st})

    # ------------------------------------------------------- altri costi
    @app.post("/api/prezzi/extra")
    @login_required
    def api_prezzi_extra():
        if not is_titolare():
            return nega()
        d = request.get_json(force=True, silent=True)
        if not isinstance(d, dict):
            return jsonify({"errore": "Dati non validi"}), 400
        descr = str(d.get("descrizione") or "").strip()[:160]
        imp = _num(d.get("importo"))
        mod = d.get("modalita") if d.get("modalita") in MODALITA else None
        err = []
        if not descr:
            err.append("Scrivi una descrizione del costo.")
        if imp is None:
            err.append("Importo non valido (numero maggiore o uguale a 0).")
        if not mod:
            err.append("Scegli quando applicare il costo.")
        validi = {r["id"] for r in db.q("SELECT id FROM forme WHERE farmacia_id=?", (fid(),))}
        forme = []
        for x in d.get("forme") or [] if isinstance(d.get("forme"), list) else []:
            try:
                i = int(x)
            except (TypeError, ValueError):
                continue
            if i in validi and i not in forme:
                forme.append(i)
        if mod == "forme" and not forme:
            err.append("Scegli almeno una forma farmaceutica.")
        if err:
            return jsonify({"errore": " ".join(err)}), 422
        attivo = 1 if d.get("attivo", True) not in (False, 0, "0", "") else 0
        conn = db.get_db()
        ora = db.now_iso()
        valori = (descr, imp, mod, json.dumps(forme if mod == "forme" else []), attivo)
        if d.get("id"):
            try:
                r = riga("extra", int(d["id"]))
            except (TypeError, ValueError):
                r = None
            if not r:
                return jsonify({"errore": "Costo non trovato"}), 404
            vid = nuova_versione(conn, [foto("extra", r)], None, 1, "Configurazione prezzi · altri costi")
            conn.execute("UPDATE costi_extra SET descrizione=?, importo=?, modalita=?, forme_json=?, attivo=?, prezzo_stato='confermato', "
                         "prezzo_conferma=? WHERE id=? AND farmacia_id=?", valori + (ora, r["id"], fid()))
            cid, azione = r["id"], "costo aggiuntivo modificato"
            dettagli = {"descrizione": descr, "prima": r["importo"], "dopo": imp, "modalita": mod, "attivo": attivo, "versione": vid}
        else:
            ordine = (db.q("SELECT MAX(ordine) m FROM costi_extra WHERE farmacia_id=?", (fid(),), one=True)["m"] or 0) + 1
            cid = conn.execute("INSERT INTO costi_extra (farmacia_id, descrizione, importo, modalita, forme_json, attivo, ordine, prezzo_stato, "
                               "prezzo_conferma) VALUES (?,?,?,?,?,?,?,'confermato',?)", (fid(),) + valori + (ordine, ora)).lastrowid
            azione, dettagli = "costo aggiuntivo creato", {"descrizione": descr, "importo": imp, "modalita": mod, "attivo": attivo}
        st = stato_json(conn)
        conn.commit()
        db.audit(fid(), g.user["id"], azione, "costo_extra", cid, dettagli)
        return jsonify({"ok": True, "id": cid, **st})

    @app.post("/api/prezzi/extra/<int:cid>/elimina")
    @login_required
    def api_prezzi_extra_elimina(cid):
        if not is_titolare():
            return nega()
        r = riga("extra", cid)
        if not r:
            return jsonify({"errore": "Costo non trovato"}), 404
        conn = db.get_db()
        conn.execute("DELETE FROM costi_extra WHERE id=? AND farmacia_id=?", (cid, fid()))
        st = stato_json(conn)
        conn.commit()
        db.audit(fid(), g.user["id"], "costo aggiuntivo eliminato", "costo_extra", cid,
                 {k: r.get(k) for k in ("descrizione", "importo", "modalita", "forme_json", "attivo")})
        return jsonify({"ok": True, **st})

    # ------------------------------------------------------- ripristino di una versione
    @app.post("/app/prezzi/versioni/<int:vid>/ripristina")
    @role_required("titolare")
    def prezzi_ripristina(vid):
        v = db.q("SELECT * FROM versioni_dati WHERE id=? AND farmacia_id=? AND tipo='prezzi'", (vid, fid()), one=True)
        if not v or not v["snapshot_json"]:
            abort(404)
        try:
            voci = json.loads(v["snapshot_json"]).get("voci") or []
        except (ValueError, AttributeError):
            voci = []
        conn = db.get_db()
        prima, n = [], 0
        for s in voci:
            tipo = s.get("tipo")
            if tipo not in TIPI or not isinstance(s.get("valori"), dict):
                continue
            r = riga(tipo, s.get("id"))
            if not r:
                continue  # voce eliminata nel frattempo
            prima.append(foto(tipo, r))
            tab, campi, _nome = TIPI[tipo]
            ammessi = EXTRA_CAMPI if tipo == "extra" else campi
            vals = {c: s["valori"][c] for c in ammessi if c in s["valori"]}
            if vals:
                conn.execute(f"UPDATE {tab} SET {', '.join(f'{c}=?' for c in vals)} WHERE id=? AND farmacia_id=?",
                             list(vals.values()) + [r["id"], fid()])
            # lo stato si ripristina dopo i valori (il trigger segna «confermato» i valori di esempio cambiati)
            conn.execute(f"UPDATE {tab} SET prezzo_stato=?, prezzo_conferma=? WHERE id=? AND farmacia_id=?",
                         (s.get("prezzo_stato") or "confermato", s.get("prezzo_conferma"), r["id"], fid()))
            n += 1
        if prima:
            nuova_versione(conn, prima, f"Prima del ripristino della versione {v['versione']}", n, "Ripristino prezzi")
        sincronizza_demo(conn, fid())
        conn.commit()
        db.audit(fid(), g.user["id"], "ripristino versione", "prezzi", vid, {"versione": v["versione"], "voci": n})
        flash(f"Ripristinati i prezzi precedenti alla versione {v['versione']} ({n} voci).", "ok")
        return redirect(url_for("prezzi_view", tab=request.form.get("tab") or None))
