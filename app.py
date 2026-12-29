"""Giulbe Galenica — il laboratorio galenico nel browser.

Avvio:  python3 app.py            (http://127.0.0.1:5050)
Demo:   aprire /demo per una farmacia di prova già popolata.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import secrets
import time
import uuid
import zipfile
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template, request,
                   send_file, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import db
import importer
import integrations as ext
import schema_catalogo
import schema_proprietario  # noqa: F401 — registrato in db.SCHEMA_MODULES; importato per chiarezza
import tariffa

BASE = os.path.dirname(os.path.abspath(__file__))

# Frasi rapide selezionabili in etichetta (default). Ogni farmacia può aggiungerne di proprie
# (salvate nel parametro 'frasi_rapide'); restano sempre disponibili.
# Frasi rapide di etichetta: avvertenze/modalità standard delle preparazioni galeniche
# (Norme di Buona Preparazione FU par. 9, istruzioni operative SIFO/FOFI, etichette regionali).
FRASI_RAPIDE_DEFAULT = [
    # Obbligo NBP e precauzioni di base
    "Tenere fuori dalla portata dei bambini",
    "Agitare prima dell'uso",
    "Non superare le dosi consigliate",
    "Usare entro la data limite di utilizzo indicata",
    # Conservazione
    "Conservare a temperatura ambiente (15-25 °C)",
    "Conservare in frigorifero (2-8 °C)",
    "Conservare al riparo dalla luce",
    "Conservare al riparo dall'umidità",
    "Conservare nel contenitore ben chiuso",
    "Evitare l'esposizione alla luce solare diretta",
    # Via di somministrazione / modalità d'uso
    "Per uso esterno",
    "Per uso orale",
    "Per uso topico cutaneo",
    "Non ingerire",
    "Diluire prima dell'uso",
    "Evitare il contatto con gli occhi",
    "Applicare sulla cute pulita e asciutta",
    "Monouso: non riutilizzare",
    # Avvertenze cliniche generali
    "In gravidanza e allattamento consultare il medico prima dell'uso",
    "Interrompere l'uso in caso di reazioni indesiderate e consultare il medico",
]


# Frasi di CONSERVAZIONE: quando premute vanno nel campo "Conservazione", non in "Avvertenze".
FRASI_CONSERVAZIONE = {
    "Tenere fuori dalla portata dei bambini",
    "Conservare a temperatura ambiente (15-25 °C)",
    "Conservare in frigorifero (2-8 °C)",
    "Conservare al riparo dalla luce",
    "Conservare al riparo dall'umidità",
    "Conservare nel contenitore ben chiuso",
    "Evitare l'esposizione alla luce solare diretta",
}


def _cat_frase(testo: str) -> str:
    """Categoria di una frase rapida: 'conservazione' o 'avvertenza'.
    Oltre alle frasi standard di conservazione, riconosce per parole chiave anche quelle
    aggiunte dall'utente (es. 'Conservare...', 'al riparo dalla luce/umidità')."""
    if testo in FRASI_CONSERVAZIONE:
        return "conservazione"
    t = (testo or "").strip().lower()
    if (t.startswith("conservare") or "al riparo da" in t or "esposizione alla luce solare" in t
            or "portata dei bambini" in t or "lontano dai bambini" in t):
        return "conservazione"
    return "avvertenza"


def _frasi_rapide(par: dict) -> list:
    try:
        extra = json.loads(par.get("frasi_rapide") or "[]") or []
    except (TypeError, ValueError):
        extra = []
    return FRASI_RAPIDE_DEFAULT + [x for x in extra if x and x not in FRASI_RAPIDE_DEFAULT]


def _frasi_rapide_cat(par: dict) -> list:
    """Frasi rapide con categoria, per instradarle nel campo giusto dell'etichetta."""
    return [{"t": f, "cat": _cat_frase(f)} for f in _frasi_rapide(par)]


def _scadenza_minima_componenti(conn, fid, dprep, componenti):
    """Giorni mancanti alla scadenza più breve tra i lotti delle materie prime usate (None se ignota)."""
    d0 = date.fromisoformat(dprep)
    giorni = []
    for c in componenti or []:
        sid = parse_int(c.get("sostanza_id"))
        if not sid:
            continue
        lot = parse_int(c.get("lotto_id"))
        if lot:
            row = conn.execute("SELECT scadenza FROM lotti WHERE id=? AND farmacia_id=?", (lot, fid)).fetchone()
        else:
            row = conn.execute("SELECT scadenza FROM lotti WHERE sostanza_id=? AND farmacia_id=? AND IFNULL(stato,'A')='A' "
                               "AND scadenza IS NOT NULL ORDER BY scadenza LIMIT 1", (sid, fid)).fetchone()
        if row and row["scadenza"]:
            try:
                g = (date.fromisoformat(row["scadenza"]) - d0).days
                if g > 0:
                    giorni.append(g)
            except (TypeError, ValueError):
                pass
    return min(giorni) if giorni else None


def _max_validita_nbp(dprep, componenti_o_giorni, acquosa, conn=None, fid=None):
    """Massimo di validità (giorni) ammesso dalla regola NBP di stabilità (Manuale preparazioni
    galeniche, cap. 10). Acquose: 30 giorni. Solide / non acquose / alcol ≥25%: 25% della scadenza
    più breve dei componenti, comunque non oltre 6 mesi (180 giorni)."""
    if acquosa:
        return 30
    if isinstance(componenti_o_giorni, int):
        gmin = componenti_o_giorni
    else:
        gmin = _scadenza_minima_componenti(conn, fid, dprep, componenti_o_giorni) if conn is not None else None
    if gmin and gmin > 0:
        return max(0, min(int(gmin * 0.25), 180))
    return 180


def _cap_scadenza_nbp(conn, fid, dprep, scad, componenti, acquosa):
    """Limita la data limite di utilizzazione alla regola NBP. Restituisce (scadenza_iso, limitata)."""
    d0 = date.fromisoformat(dprep)
    max_g = _max_validita_nbp(dprep, componenti, acquosa, conn=conn, fid=fid)
    if scad:
        try:
            g_req = (date.fromisoformat(scad) - d0).days
        except (TypeError, ValueError):
            g_req = None
        if g_req is not None and g_req > max_g:
            return (d0 + timedelta(days=max_g)).isoformat(), True
        return scad, False
    return (d0 + timedelta(days=max_g)).isoformat(), False


def catalogo_upsert(nome: str, prezzo_ufficiale: float | None = None, fonte: str = "community") -> None:
    """Fa crescere il catalogo nazionale GLOBALE: inserisce il NOME della sostanza se non presente.

    Mai sovrascrive una voce esistente (INSERT OR IGNORE su nome_norm): in particolare una voce
    'ufficiale' resta 'ufficiale' e col suo prezzo. Mai salva i prezzi privati delle farmacie:
    prezzo_ufficiale viene scritto solo per voci 'ufficiale'. Non deve mai bloccare il flusso.
    """
    nome = (nome or "").strip()
    if not nome:
        return
    nn = schema_catalogo.norm(nome)
    if not nn:
        return
    prezzo = prezzo_ufficiale if fonte == "ufficiale" else None
    try:
        conn = db.get_db()
        conn.execute(
            "INSERT OR IGNORE INTO catalogo_sostanze (nome, nome_norm, prezzo_ufficiale, fonte) VALUES (?,?,?,?)",
            (nome, nn, prezzo, fonte if fonte in ("ufficiale", "community") else "community"))
    except Exception:  # noqa: BLE001 — l'upsert del catalogo non deve mai interrompere l'operazione principale
        pass


# =============================================================== app factory

def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    data_dir = os.environ.get("FORMA_DATA", os.path.join(BASE, "data"))
    os.makedirs(os.path.join(data_dir, "tmp"), exist_ok=True)
    app.config.update(
        DATABASE=os.path.join(data_dir, "forma.sqlite3"),
        TMP_DIR=os.path.join(data_dir, "tmp"),
        SECRET_KEY=os.environ.get("FORMA_SECRET_KEY") or _secret_file(data_dir),
        MAX_CONTENT_LENGTH=20 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("FORMA_HTTPS") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        APP_NAME=os.environ.get("FORMA_NAME", "Giulbe Galenica"),
    )
    if test_config:
        app.config.update(test_config)
        os.makedirs(app.config["TMP_DIR"], exist_ok=True)
    app.teardown_appcontext(db.close_db)
    db.init_db(app)
    register(app)
    register_modules(app)
    ensure_admin(app)
    ensure_proprietario(app)
    ensure_pilota(app)
    travasa_fakes_in_pilota(app)
    return app


def ensure_admin(app: Flask) -> None:
    """Crea o aggiorna l'account amministratore da variabili d'ambiente (idempotente).

    FORMA_ADMIN_EMAIL, FORMA_ADMIN_PASSWORD, FORMA_ADMIN_NOME, FORMA_ADMIN_FARMACIA.
    La password viene impostata solo alla creazione, o di nuovo se FORMA_ADMIN_RESET=1.
    La farmacia dell'account riceve il piano interno «illimitato», sempre attivo.
    """
    email = (os.environ.get("FORMA_ADMIN_EMAIL") or "").strip().lower()
    pwd = os.environ.get("FORMA_ADMIN_PASSWORD") or ""
    if not email or len(pwd) < 10:
        return
    nome = os.environ.get("FORMA_ADMIN_NOME") or "Amministratore"
    farm_nome = os.environ.get("FORMA_ADMIN_FARMACIA") or "Farmacia Giulbe"
    with app.app_context():
        u = db.q("SELECT * FROM utenti WHERE email=?", (email,), one=True)
        if not u:
            fid_ = db.ex("INSERT INTO farmacie (nome, email, direttore, piano, stato_abbonamento, prova_fino) VALUES (?,?,?,?,?,NULL)",
                         (farm_nome, email, nome, "illimitato", "active"))
            ini = "".join(p[0] for p in nome.split()[:2]).upper()
            uid = db.ex("INSERT INTO utenti (farmacia_id, nome, email, password_hash, ruolo, iniziali) VALUES (?,?,?,?,?,?)",
                        (fid_, nome, email, generate_password_hash(pwd), "titolare", ini))
            db.seed_farmacia(fid_)
            db.audit(fid_, uid, "account amministratore creato", "utente", uid)
            app.logger.warning("Giulbe: account amministratore creato per %s", email)
        else:
            db.ex("UPDATE utenti SET ruolo='titolare', attivo=1 WHERE id=?", (u["id"],))
            db.ex("UPDATE farmacie SET piano='illimitato', stato_abbonamento='active', prova_fino=NULL WHERE id=?", (u["farmacia_id"],))
            if os.environ.get("FORMA_ADMIN_RESET") == "1":
                db.ex("UPDATE utenti SET password_hash=? WHERE id=?", (generate_password_hash(pwd), u["id"]))


def ensure_proprietario(app: Flask) -> None:
    """Crea o aggiorna l'account PROPRIETARIO (super-admin / «padrone del palazzo»), idempotente.

    Variabili d'ambiente: FORMA_OWNER_EMAIL, FORMA_OWNER_PASSWORD, FORMA_OWNER_NOME
    (+ FORMA_OWNER_RESET=1 per reimpostare la password). Se non ci sono, non fa nulla.

    Modellato su ensure_admin: crea una farmacia dedicata («Giulbe — Proprietario», piano
    «illimitato», stato «active») e un utente titolare con proprietario=1. Le credenziali reali
    arrivano SOLO da env in produzione: nessun valore hardcodato.
    """
    email = (os.environ.get("FORMA_OWNER_EMAIL") or "").strip().lower()
    pwd = os.environ.get("FORMA_OWNER_PASSWORD") or ""
    if not email or len(pwd) < 10:
        return
    nome = os.environ.get("FORMA_OWNER_NOME") or "Proprietario"
    farm_nome = "Giulbe — Proprietario"
    with app.app_context():
        u = db.q("SELECT * FROM utenti WHERE email=?", (email,), one=True)
        if not u:
            fid_ = db.ex("INSERT INTO farmacie (nome, email, direttore, piano, stato_abbonamento, prova_fino) VALUES (?,?,?,?,?,NULL)",
                         (farm_nome, email, nome, "illimitato", "active"))
            ini = "".join(p[0] for p in nome.split()[:2]).upper()
            uid = db.ex("INSERT INTO utenti (farmacia_id, nome, email, password_hash, ruolo, iniziali, proprietario) VALUES (?,?,?,?,?,?,1)",
                        (fid_, nome, email, generate_password_hash(pwd), "titolare", ini))
            db.seed_farmacia(fid_)
            db.audit(fid_, uid, "account proprietario creato", "utente", uid)
            app.logger.warning("Giulbe: account proprietario creato per %s", email)
        else:
            db.ex("UPDATE utenti SET ruolo='titolare', attivo=1, proprietario=1 WHERE id=?", (u["id"],))
            db.ex("UPDATE farmacie SET piano='illimitato', stato_abbonamento='active', prova_fino=NULL WHERE id=?", (u["farmacia_id"],))
            if os.environ.get("FORMA_OWNER_RESET") == "1":
                db.ex("UPDATE utenti SET password_hash=? WHERE id=?", (generate_password_hash(pwd), u["id"]))


def ensure_pilota(app: Flask) -> None:
    """Crea un account farmacia PILOTA per il collaudo, con dati demo + catalogo contenitori
    Magistra, SENZA registro di preparazioni né dati reali di altre farmacie.

    Variabili d'ambiente: FORMA_PILOTA_EMAIL, FORMA_PILOTA_PASSWORD (obbligatorie),
    FORMA_PILOTA_NOME (referente), FORMA_PILOTA_FARMACIA (nome farmacia),
    FORMA_PILOTA_GIORNI (durata prova, default 90). Se mancano email/password, non fa nulla.
    Idempotente: se l'email esiste già, non tocca nulla (nessuna reimpostazione password)."""
    email = (os.environ.get("FORMA_PILOTA_EMAIL") or "").strip().lower()
    pwd = os.environ.get("FORMA_PILOTA_PASSWORD") or ""
    if not email or len(pwd) < 10:
        return
    nome = os.environ.get("FORMA_PILOTA_NOME") or "Titolare"
    farm_nome = os.environ.get("FORMA_PILOTA_FARMACIA") or "Farmacia pilota"
    try:
        giorni = int(os.environ.get("FORMA_PILOTA_GIORNI") or "90")
    except ValueError:
        giorni = 90
    with app.app_context():
        if db.q("SELECT 1 FROM utenti WHERE email=?", (email,), one=True):
            return
        prova = (date.today() + timedelta(days=giorni)).isoformat()
        direttore = nome if nome.lower().startswith("dott") else f"Dott. {nome}"
        fid_ = db.ex("INSERT INTO farmacie (nome, email, direttore, prova_fino) VALUES (?,?,?,?)",
                     (farm_nome, email, direttore, prova))
        ini = "".join(p[0] for p in nome.split()[:2]).upper() or "TT"
        uid = db.ex("INSERT INTO utenti (farmacia_id, nome, email, password_hash, ruolo, iniziali) VALUES (?,?,?,?,?,?)",
                    (fid_, nome, email, generate_password_hash(pwd), "titolare", ini))
        db.seed_farmacia(fid_)  # dati demo: materie prime+prezzi, lotti, forme, listino, contenitori demo, formulario — NIENTE registro
        import schema_magazzino as _sm
        conn = db.get_db()
        _sm.importa_contenitori_magistra(conn, fid_)  # + catalogo contenitori Magistra/Faches
        conn.commit()
        db.audit(fid_, uid, "account pilota creato", "farmacia", fid_)
        app.logger.warning("Giulbe: account pilota creato per %s", email)


def travasa_fakes_in_pilota(app: Flask) -> None:
    """Clona i dati della farmacia proprietario ("Fakes") nella farmacia pilota: materie prime,
    sostanze, lotti e giacenze, contenitori, forme/onorari, supplementi, costi extra, operazioni,
    fornitori, materiali di consumo, formati fogli, template etichetta, formulario e TUTTE le
    impostazioni/listino (parametri, regole avvisi, impostazioni lavorazione). Rimappa le chiavi
    esterne. NON copia il registro (preparazioni, componenti, etichette, stampe, lavorazioni,
    scarichi, posizioni fogli) né i dati personali (pazienti/medici). Segna i dati come demo.
    Idempotente: gira una sola volta (flag 'travaso_fakes' sulla farmacia pilota)."""
    email = (os.environ.get("FORMA_PILOTA_EMAIL") or "").strip().lower()
    if not email:
        return
    with app.app_context():
        conn = db.get_db()
        d = conn.execute("SELECT farmacia_id FROM utenti WHERE email=?", (email,)).fetchone()
        s = conn.execute("SELECT farmacia_id FROM utenti WHERE proprietario=1 ORDER BY id LIMIT 1").fetchone()
        if not d or not s:
            return
        dest = d["farmacia_id"] if isinstance(d, dict) else d[0]
        src = s["farmacia_id"] if isinstance(s, dict) else s[0]
        if src == dest:
            return
        fatto = conn.execute("SELECT valore FROM parametri WHERE farmacia_id=? AND chiave='travaso_fakes'", (dest,)).fetchone()
        if fatto and (fatto["valore"] if isinstance(fatto, dict) else fatto[0]) == "1":
            return
        # tabelle con PK 'id' (serve rimappare gli id dei figli), in ordine padre->figlio
        COPY_ID = ["sostanze", "forme", "contenitori", "supplementi", "costi_extra",
                   "operazioni_tecnologiche", "fornitori", "materiali_consumo", "fogli_formati",
                   "template_etichette", "lotti", "lotti_contenitori", "formulario"]
        # tabelle senza 'id' (chiave farmacia_id+...): impostazioni e listino
        COPY_NOID = ["parametri", "avvisi_regole", "impostazioni_lavorazione"]
        FKMAP = {"sostanza_id": "sostanze", "forma_id": "forme", "contenitore_id": "contenitori"}

        def cols(t):
            return [c["name"] for c in conn.execute(f"PRAGMA table_info({t})")]

        # svuota la farmacia pilota (figli prima dei padri) per rispecchiare Fakes
        for t in reversed(COPY_ID):
            conn.execute(f"DELETE FROM {t} WHERE farmacia_id=?", (dest,))
        for t in COPY_NOID:
            conn.execute(f"DELETE FROM {t} WHERE farmacia_id=?", (dest,))

        idmap: dict = {}
        for t in COPY_ID:
            idmap[t] = {}
            ins = [x for x in cols(t) if x != "id"]
            ph = ",".join("?" for _ in ins)
            for r in conn.execute(f"SELECT * FROM {t} WHERE farmacia_id=?", (src,)).fetchall():
                vals = []
                for x in ins:
                    v = r[x]
                    if x == "farmacia_id":
                        v = dest
                    elif x == "utente_id":
                        v = None  # i template personali diventano della farmacia
                    elif x in FKMAP and v is not None:
                        v = idmap.get(FKMAP[x], {}).get(v)
                    vals.append(v)
                cur = conn.execute(f"INSERT INTO {t} ({','.join(ins)}) VALUES ({ph})", vals)
                idmap[t][r["id"]] = cur.lastrowid
        for t in COPY_NOID:
            c = cols(t)
            ph = ",".join("?" for _ in c)
            for r in conn.execute(f"SELECT * FROM {t} WHERE farmacia_id=?", (src,)).fetchall():
                conn.execute(f"INSERT INTO {t} ({','.join(c)}) VALUES ({ph})",
                             [dest if x == "farmacia_id" else r[x] for x in c])
        # segna come demo + marca il travaso come fatto (idempotenza)
        for k, v in (("dati_demo", "1"), ("travaso_fakes", "1")):
            conn.execute("INSERT INTO parametri (farmacia_id, chiave, valore) VALUES (?,?,?) "
                         "ON CONFLICT(farmacia_id, chiave) DO UPDATE SET valore=excluded.valore", (dest, k, v))
        conn.commit()
        app.logger.warning("Giulbe: travaso Fakes->pilota completato (src=%s dest=%s)", src, dest)


# Moduli di funzioni aggiuntive. Ognuno espone register(app, h) dove h contiene gli helper.
FEATURE_MODULES = ["avvisi_stampa", "magazzino", "prezzi", "lavorazione"]


def register_modules(app: Flask) -> None:
    import importlib
    from types import SimpleNamespace
    h = SimpleNamespace(
        db=db, tariffa=tariffa, ext=ext, importer=importer,
        login_required=login_required, role_required=role_required, fid=fid, parametri=parametri,
        sostanze_index=sostanze_index, get_prep=get_prep, comps_of=comps_of, farmacia_row=farmacia_row,
        calcola_prezzo=calcola_prezzo, build_label_data=build_label_data, template_per_utente=template_per_utente,
        numero_txt=numero_txt, fmt_euro=fmt_euro, fmt_num=fmt_num, fmt_data=fmt_data, parse_float=parse_float,
        USO_TXT=USO_TXT,
    )
    for name in FEATURE_MODULES:
        try:
            mod = importlib.import_module(name)
        except ModuleNotFoundError as e:
            if e.name != name:
                raise
            continue
        mod.register(app, h)


def _secret_file(data_dir: str) -> str:
    path = os.path.join(data_dir, "secret.key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip()


# =============================================================== helpers

def fmt_euro(v) -> str:
    try:
        return "€ " + f"{float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return "—"


def fmt_num(v) -> str:
    if v is None or v == "":
        return ""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    s = f"{v:,.3f}".rstrip("0").rstrip(".")
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_data(v) -> str:
    if not v:
        return ""
    try:
        return datetime.fromisoformat(str(v)[:19]).strftime("%d/%m/%Y")
    except ValueError:
        return str(v)


def numero_txt(p) -> str:
    if int(p['numero']) < 0:  # bozza (simulazione non registrata): numero provvisorio negativo, vedi schema_lavorazione
        return f"BOZZA {-int(p['numero'])}/{p['anno']}"
    return f"{int(p['numero']):04d}/{p['anno']}"


def parse_float(v, default=None):
    if v is None or v == "":
        return default
    try:
        x = float(str(v).replace(",", "."))
    except ValueError:
        return default
    # NaN/inf da input (anche JSON «NaN»): non sono numeri validi e svuoterebbero i lotti allo scarico
    return x if math.isfinite(x) else default


def parse_int(v, default=None):
    """Intero da input utente ("30", "30,0", 30.0); default se non valido."""
    f = parse_float(v)
    if f is None or f != f or f in (float("inf"), float("-inf")):
        return default
    return int(f)


def parse_iso_date(v):
    """'YYYY-MM-DD' valida oppure None."""
    try:
        return date.fromisoformat(str(v)[:10]).isoformat()
    except (TypeError, ValueError):
        return None


def current_user():
    return g.get("user")


def fid() -> int:
    return g.user["farmacia_id"]


def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if not g.get("user"):
            if request.path.startswith("/api/"):
                return jsonify({"errore": "Sessione scaduta: accedi di nuovo"}), 401
            return redirect(url_for("accedi", next=request.path))
        return view(*a, **kw)
    return wrapped


def role_required(*roles):
    def deco(view):
        @wraps(view)
        @login_required
        def wrapped(*a, **kw):
            if g.user["ruolo"] not in roles:
                if request.path.startswith("/api/"):
                    return jsonify({"errore": "Permesso negato per il tuo ruolo"}), 403
                flash("Questa sezione è riservata al titolare.", "errore")
                return redirect(url_for("dashboard"))
            return view(*a, **kw)
        return wrapped
    return deco


def proprietario_required(view):
    """Riserva la rotta all'account proprietario (super-admin). 403 per chiunque altro.

    Va usato insieme a @login_required (login_required prima, per gestire la sessione scaduta).
    """
    @wraps(view)
    def wrapped(*a, **kw):
        if not g.get("user") or not g.user.get("proprietario"):
            if request.path.startswith("/api/"):
                return jsonify({"errore": "Area riservata al proprietario"}), 403
            abort(403, "Area riservata al proprietario")
        return view(*a, **kw)
    return wrapped


def parametri() -> dict:
    return {r["chiave"]: r["valore"] for r in db.q("SELECT chiave, valore FROM parametri WHERE farmacia_id=?", (fid(),))}


def sostanze_index() -> dict:
    idx: dict = {}
    for r in db.q("SELECT * FROM sostanze WHERE farmacia_id=?", (fid(),)):
        d = dict(r)
        idx[d["id"]] = d
        idx[d["nome"].lower()] = d
    return idx


def get_prep(pid: int):
    p = db.q("SELECT * FROM preparazioni WHERE id=? AND farmacia_id=?", (pid, fid()), one=True)
    if not p:
        abort(404)
    return p


def comps_of(pid: int) -> list[dict]:
    return [dict(r) for r in db.q("SELECT * FROM componenti WHERE preparazione_id=? ORDER BY ordine, id", (pid,))]


def farmacia_row():
    return db.q("SELECT * FROM farmacie WHERE id=?", (fid(),), one=True)


def componenti_validi(payload: dict) -> list[dict]:
    comps = payload.get("componenti")
    return [c for c in comps if isinstance(c, dict)] if isinstance(comps, list) else []


def calcola_prezzo(payload: dict):
    payload["componenti"] = componenti_validi(payload)
    forma = None
    if parse_int(payload.get("forma_id")):
        f = db.q("SELECT * FROM forme WHERE id=? AND farmacia_id=?", (parse_int(payload["forma_id"]), fid()), one=True)
        forma = dict(f) if f else None
    supp = [dict(r) for r in db.q("SELECT * FROM supplementi WHERE farmacia_id=?", (fid(),))]
    mag = _magazzino()
    contenitori, operazioni = mag.extra_prezzo(payload, fid()) if mag else (None, None)
    # Configurazione prezzi: stato «esempio/confermato» di contenitori e operazioni + altri costi configurabili
    costi_extra = None
    try:
        import prezzi as _prezzi
        contenitori, operazioni = _prezzi.con_stato(contenitori, operazioni, fid())
        costi_extra = _prezzi.costi_extra_attivi(fid())
    except ImportError:
        pass
    return tariffa.calcola(payload, payload.get("componenti", []), sostanze_index(), forma, supp, parametri(),
                           payload.get("supplementi_manuali") or [], contenitori=contenitori, operazioni=operazioni,
                           costi_extra=costi_extra), forma


def _magazzino():
    """Modulo magazzino (contenitori, operazioni, anagrafiche) se presente."""
    try:
        import magazzino
        return magazzino
    except ModuleNotFoundError as e:
        if e.name != "magazzino":
            raise
        return None


USO_TXT = {"esterno": "Uso esterno", "interno": "Uso interno (orale)", "rettale": "Uso rettale",
           "vaginale": "Uso vaginale", "oftalmico": "Uso oftalmico", "veterinario": "Uso veterinario"}


def composizione_righe(comps: list[dict], quantita_tot, unita_tot) -> list[dict]:
    righe = []
    for c in comps:
        if c.get("qb"):
            q = f"q.b. a {fmt_num(quantita_tot)} {unita_tot or ''}".strip()
        else:
            q = f"{fmt_num(c.get('quantita'))} {c.get('unita') or ''}".strip()
        righe.append({"nome": c.get("nome"), "quantita": q})
    return righe


def build_label_data(p, comps: list[dict], farm, operatore_nome: str | None) -> dict:
    prezzo = json.loads(p["prezzo_json"] or "{}")
    luogo = " ".join(x for x in [farm["cap"], farm["citta"], f"({farm['provincia'].upper()})" if farm["provincia"] else ""] if x)
    indir = ", ".join(x for x in [farm["indirizzo"], luogo] if x)
    return {
        "farmacia": {"nome": farm["nome"], "indirizzo": indir, "telefono": farm["telefono"] or "",
                     "direttore": farm["direttore"] or ""},
        "numero": numero_txt(p), "data": fmt_data(p["data_preparazione"]),
        "nome": p["nome"], "tipo": "Preparazione magistrale" if p["tipo"] == "magistrale" else "Preparazione officinale",
        "forma": p["forma_nome"] or "", "quantita": f"{fmt_num(p['quantita'])} {p['unita'] or ''}".strip(),
        "composizione": composizione_righe(comps, p["quantita"], p["unita"]),
        "posologia": p["posologia"] or "", "modo_uso": p["modo_uso"] or "",
        "uso": USO_TXT.get(p["uso"] or "", p["uso"] or ""),
        "avvertenze": p["avvertenze"] or "", "conservazione": p["conservazione"] or "",
        "scadenza": fmt_data(p["scadenza"]), "paziente": p["paziente"] or "", "medico": p["medico"] or "",
        "prezzo": {"totale": fmt_euro(prezzo.get("totale", p["prezzo_totale"])), "materie": fmt_euro(prezzo.get("materie")),
                   "onorario": fmt_euro(prezzo.get("onorario")), "supplementi": fmt_euro(prezzo.get("supplementi")),
                   "recipiente": fmt_euro(prezzo.get("recipiente"))},
        "farmacista": operatore_nome or "",
        "controllore": p["controllore"] or "",
    }


def next_numero(anno: int) -> int:
    r = db.q("SELECT MAX(numero) AS m FROM preparazioni WHERE farmacia_id=? AND anno=?", (fid(), anno), one=True)
    base = int(parametri().get("numero_iniziale") or 1)
    return max((r["m"] or 0) + 1, base)


def scarica_lotti(conn, sostanza: dict, quantita: float, unita: str, totale, unita_tot,
                  lotto_scelto: int | None = None) -> tuple[list, str, str | None]:
    """Scarico per scadenza (FIFO). Se l'operatore ha scelto un lotto (lotto_scelto),
    quel lotto viene usato per primo; l'eventuale eccedenza passa agli altri in ordine FIFO.
    Restituisce (scarichi, testo lotti, avviso)."""
    q_conv, _ = tariffa.quantita_in_unita_sostanza(quantita, unita, sostanza, totale or 0, unita_tot)
    if not math.isfinite(q_conv) or q_conv <= 0:
        return [], "", None
    oggi = date.today().isoformat()
    # solo lotti Attivi e accettati conformi (non in quarantena, non esauriti, non scaduti)
    lotti = list(conn.execute(
        "SELECT * FROM lotti WHERE farmacia_id=? AND sostanza_id=? AND quantita_residua>0 "
        "AND IFNULL(stato,'A')='A' AND IFNULL(esito,'conforme')='conforme' "
        "AND (IFNULL(non_scade,0)=1 OR scadenza IS NULL OR scadenza='' OR scadenza>=?) "
        "ORDER BY (IFNULL(non_scade,0)=1 OR scadenza IS NULL OR scadenza=''), scadenza, id",
        (sostanza["farmacia_id"], sostanza["id"], oggi)).fetchall())
    # il lotto scelto dall'operatore viene messo in testa (se è tra quelli disponibili)
    if lotto_scelto:
        lotti.sort(key=lambda l: 0 if l["id"] == lotto_scelto else 1)
    rimanente = q_conv
    scarichi = []
    for l in lotti:
        if rimanente <= 1e-9:
            break
        preso = min(l["quantita_residua"], rimanente)
        conn.execute("UPDATE lotti SET quantita_residua = quantita_residua - ?, primo_utilizzo = COALESCE(primo_utilizzo, ?), "
                     "ultimo_utilizzo = ?, stato = CASE WHEN quantita_residua - ? <= 0.000001 THEN 'E' ELSE stato END WHERE id=?",
                     (preso, oggi, oggi, preso, l["id"]))
        scarichi.append({"lotto_id": l["id"], "lotto": l["lotto"], "q": round(preso, 4)})
        rimanente -= preso
    avviso = None
    if rimanente > 1e-6:
        avviso = (f"{sostanza['nome']}: giacenza insufficiente nei lotti attivi e accettati "
                  f"(mancano {fmt_num(rimanente)} {sostanza['unita']})")
    return scarichi, ", ".join(s["lotto"] for s in scarichi), avviso


def ripristina_scarichi(conn, pid: int) -> None:
    for c in conn.execute("SELECT scarichi_json FROM componenti WHERE preparazione_id=?", (pid,)).fetchall():
        for s in json.loads(c["scarichi_json"] or "[]"):
            conn.execute("UPDATE lotti SET quantita_residua = quantita_residua + ?, "
                         "stato = CASE WHEN stato='E' THEN 'A' ELSE stato END WHERE id=?", (s["q"], s["lotto_id"]))
    mag = _magazzino()
    if mag:
        mag.ripristina_contenitori(conn, pid)


def salva_componenti(conn, pid: int, payload: dict, idx: dict, scarico: bool) -> list[str]:
    avvisi = []
    # simulazione lavorazione: una bozza non scarica; «Scarica magazzino/contenitori» tolti = giacenze invariate
    fl = conn.execute("SELECT stato, scarico_magazzino, scarico_contenitori FROM preparazioni WHERE id=?", (pid,)).fetchone() or {}
    bozza = fl.get("stato") == "bozza"
    scarico_cont = bool(scarico and not bozza and fl.get("scarico_contenitori", 1) != 0)
    scarico = bool(scarico and not bozza and fl.get("scarico_magazzino", 1) != 0)
    # Multi-confezione: formula e quantità sono "per confezione"; lo scarico fisico dal magazzino
    # è però per l'intero lotto, quindi × N confezioni.
    n_conf = max(1, parse_int(payload.get("n_confezioni")) or 1)
    conn.execute("DELETE FROM componenti WHERE preparazione_id=?", (pid,))
    for i, c in enumerate(payload.get("componenti", [])):
        nome = (c.get("nome") or "").strip()
        if not nome:
            continue
        # come nel motore prezzi: se l'id non è valido si cerca per nome (altrimenti prezzo sì, scarico no)
        s = (idx.get(parse_int(c["sostanza_id"])) if c.get("sostanza_id") else None) or idx.get(nome.lower())
        qta = parse_float(c.get("quantita"))
        qb = 1 if c.get("qb") else 0
        q_eff = qta
        tot = parse_float(payload.get("quantita"), 0)
        if qb and tot and (c.get("unita") or "g") == (payload.get("unita") or "g"):
            # stessa regola del motore prezzi: %, mg, ... convertiti nell'unità del totale
            noti = sum(tariffa.quantita_in_unita_totale(parse_float(x.get("quantita"), 0), x.get("unita") or "g", tot,
                                                        payload.get("unita") or "g") or 0
                       for x in payload["componenti"] if not x.get("qb") and (x.get("nome") or "").strip())
            q_eff = max(tot - noti, 0)
        # perdita di lavorazione: si pesa (e si scarica) teorica × (1 + perdita%)
        perdita = min(max(parse_float(c.get("perdita"), 0) or 0, 0), 100)
        q_pesata = q_eff * (1 + perdita / 100) if q_eff else q_eff
        scarichi, lotti_txt, avv = [], (c.get("lotto") or ""), None
        lotto_scelto = parse_int(c.get("lotto_id")) if c.get("lotto_id") else None
        if scarico and s and q_pesata:
            scarichi, auto_txt, avv = scarica_lotti(conn, s, q_pesata * n_conf, c.get("unita") or "g", parse_float(payload.get("quantita"), 0),
                                                    payload.get("unita") or "g", lotto_scelto=lotto_scelto)
            lotti_txt = lotti_txt or auto_txt
        if avv:
            avvisi.append(avv)
        conn.execute("INSERT INTO componenti (preparazione_id, sostanza_id, nome, quantita, unita, qb, lotto_txt, scarichi_json, ordine, "
                     "perdita, quantita_pesata) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (pid, s["id"] if s else None, nome, qta, c.get("unita") or "g", qb, lotti_txt, json.dumps(scarichi), i,
                      perdita, round(q_pesata, 4) if perdita and q_pesata else None))
    mag = _magazzino()
    if mag:
        avvisi += mag.salva_extra(conn, pid, payload, scarico_cont)
    return avvisi


def template_per_utente():
    return db.q("SELECT * FROM template_etichette WHERE farmacia_id=? AND (utente_id IS NULL OR utente_id=?) "
                "ORDER BY (utente_id IS NOT NULL) DESC, predefinito DESC, id", (fid(), g.user["id"]))


def stato_abbonamento(farm) -> dict:
    prova_fino = farm["prova_fino"]
    giorni = None
    if prova_fino:
        giorni = (date.fromisoformat(prova_fino[:10]) - date.today()).days
    attivo = farm["stato_abbonamento"] in ("active", "trialing") and (farm["stato_abbonamento"] != "trialing" or (giorni or 0) >= 0)
    return {"piano": farm["piano"], "stato": farm["stato_abbonamento"], "giorni_prova": giorni, "attivo": attivo,
            "stripe": ext.stripe_enabled()}


# =============================================================== routes

def register(app: Flask) -> None:
    def _fromjson(s):
        try:
            return json.loads(s) if s else {}
        except (TypeError, ValueError):
            return {}
    app.jinja_env.filters.update(euro=fmt_euro, num=fmt_num, data=fmt_data, fromjson=_fromjson)
    app.jinja_env.globals.update(numero_txt=numero_txt, USO_TXT=USO_TXT, PIANI=ext.PIANI)
    login_attempts: dict[str, list[float]] = {}

    @app.before_request
    def load_user():
        g.user = None
        uid = session.get("uid")
        if uid:
            u = db.q("SELECT u.*, f.nome AS farmacia_nome FROM utenti u JOIN farmacie f ON f.id=u.farmacia_id "
                     "WHERE u.id=? AND u.attivo=1", (uid,), one=True)
            if u:
                g.user = u
            else:
                session.clear()
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)
        if request.method in ("POST", "PUT", "DELETE", "PATCH") and request.endpoint not in ("stripe_webhook",):
            token = request.headers.get("X-CSRF-Token") or request.form.get("csrf")
            if not token or not secrets.compare_digest(token, session["csrf"]):
                if request.path.startswith("/api/"):
                    return jsonify({"errore": "Token di sicurezza non valido: ricarica la pagina"}), 400
                abort(400, "Token CSRF non valido: ricarica la pagina")

    @app.after_request
    def headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return resp

    @app.context_processor
    def ctx():
        out = {"csrf_token": session.get("csrf", ""), "user": g.get("user"), "app_name": app.config["APP_NAME"],
               "ai_on": ext.ai_enabled(), "stripe_on": ext.stripe_enabled(), "oggi": date.today()}
        if g.get("user"):
            farm = farmacia_row()
            out["farmacia"] = farm
            out["abbonamento"] = stato_abbonamento(farm)
            out["dati_demo"] = parametri().get("dati_demo") == "1"
            # Banner comunicazioni lato farmacia: le comunicazioni attive che QUESTA farmacia non
            # ha ancora letto/chiuso. Query leggera (una sola, indicizzata) e MAI nelle pagine /proprietario.
            if not (request.path or "").startswith("/proprietario"):
                out["comunicazioni_banner"] = db.q(
                    "SELECT id, titolo, testo, richiedi_conferma FROM comunicazioni c WHERE c.attiva=1 "
                    "AND NOT EXISTS (SELECT 1 FROM comunicazioni_lette l WHERE l.comunicazione_id=c.id AND l.farmacia_id=?) "
                    "ORDER BY c.id DESC", (g.user["farmacia_id"],))
        return out

    @app.errorhandler(404)
    def not_found(_e):
        if request.path.startswith("/api/"):
            return jsonify({"errore": "Non trovato"}), 404
        return render_template("errore.html", codice=404, messaggio="Pagina non trovata"), 404

    @app.errorhandler(400)
    def bad_request(e):
        if request.path.startswith("/api/"):
            return jsonify({"errore": str(getattr(e, "description", e))}), 400
        return render_template("errore.html", codice=400, messaggio=getattr(e, "description", "Richiesta non valida")), 400

    @app.errorhandler(403)
    def forbidden(e):
        if request.path.startswith("/api/"):
            return jsonify({"errore": str(getattr(e, "description", e))}), 403
        return render_template("errore.html", codice=403, messaggio=getattr(e, "description", "Accesso negato")), 403

    @app.errorhandler(OverflowError)
    def numero_fuori_scala(_e):
        # id/numeri enormi da URL o input (es. /api/fogli/99999999999999999999999/stato): richiesta non valida, non un 500
        if request.path.startswith("/api/"):
            return jsonify({"errore": "Numero fuori scala"}), 400
        return render_template("errore.html", codice=400, messaggio="Numero fuori scala"), 400

    # ----------------------------------------------------------- pubblico
    @app.get("/")
    def landing():
        path = os.path.join(BASE, "templates", "landing.html")
        if os.path.exists(path):
            return send_file(path)
        return redirect(url_for("accedi"))

    @app.get("/salute")
    def salute():
        return jsonify({"ok": True, "ai": ext.ai_enabled(), "stripe": ext.stripe_enabled()})

    @app.route("/accedi", methods=["GET", "POST"])
    def accedi():
        if g.user:
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            email = (request.form.get("email") or "").strip().lower()
            key = f"{request.remote_addr}|{email}"
            now = time.time()
            tent = [t for t in login_attempts.get(key, []) if now - t < 600]
            if len(tent) >= 8:
                flash("Troppi tentativi. Riprova tra qualche minuto.", "errore")
                return render_template("auth/accedi.html", email=email), 429
            u = db.q("SELECT * FROM utenti WHERE email=? AND attivo=1", (email,), one=True)
            if u and check_password_hash(u["password_hash"], request.form.get("password") or ""):
                login_attempts.pop(key, None)
                session.clear()
                session.permanent = True
                session["uid"] = u["id"]
                db.ex("UPDATE utenti SET last_login=? WHERE id=?", (db.now_iso(), u["id"]))
                db.audit(u["farmacia_id"], u["id"], "accesso")
                nxt = request.args.get("next") or ""
                return redirect(nxt if nxt.startswith("/app") else url_for("dashboard"))
            login_attempts[key] = tent + [now]
            flash("Email o password non corretti.", "errore")
            return render_template("auth/accedi.html", email=email), 401
        return render_template("auth/accedi.html")

    @app.route("/registrati", methods=["GET", "POST"])
    def registrati():
        if g.user:
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            f = request.form
            nome_f = (f.get("farmacia") or "").strip()
            nome_u = (f.get("nome") or "").strip()
            email = (f.get("email") or "").strip().lower()
            pwd = f.get("password") or ""
            errori = []
            if len(nome_f) < 2:
                errori.append("Inserisci il nome della farmacia.")
            if len(nome_u) < 2:
                errori.append("Inserisci il tuo nome.")
            if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
                errori.append("Email non valida.")
            if len(pwd) < 10 or not re.search(r"\d", pwd) or not re.search(r"[A-Za-z]", pwd):
                errori.append("La password deve avere almeno 10 caratteri, con lettere e numeri.")
            if not f.get("privacy"):
                errori.append("Accetta termini e informativa privacy per continuare.")
            if db.q("SELECT 1 FROM utenti WHERE email=?", (email,), one=True):
                errori.append("Esiste già un account con questa email.")
            if errori:
                for e in errori:
                    flash(e, "errore")
                return render_template("auth/registrati.html", form=f), 400
            u = crea_farmacia(nome_f, nome_u, email, pwd, f.get("citta"))
            session.clear()
            session.permanent = True
            session["uid"] = u
            flash("Benvenuto in Forma. La tua prova gratuita di 30 giorni è attiva.", "ok")
            return redirect(url_for("dashboard", benvenuto=1))
        return render_template("auth/registrati.html", form={})

    def notifica_nuovo_lead(lead_id, nome, farmacia, citta, telefono, email, messaggio) -> None:
        """Avvisa il proprietario via email di una nuova richiesta di demo.

        Sicura per costruzione: se l'email non è configurata o fallisce, il lead resta
        comunque salvato e visibile in /proprietario/richieste. L'esito finisce nei log.
        """
        try:
            dest = ext.mail_lead_to()
            if not dest or not ext.email_enabled():
                app.logger.info("lead #%s salvato; notifica email non configurata", lead_id)
                return
            try:
                link = url_for("proprietario_richieste", _external=True)
            except Exception:
                link = (request.host_url.rstrip("/") + "/proprietario/richieste")
            esc = lambda s: (s or "—").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            righe = [("Nome", nome), ("Farmacia", farmacia), ("Città", citta),
                     ("Telefono", telefono), ("Email", email), ("Messaggio", messaggio)]
            trs = "".join(
                f"<tr><td style='padding:4px 12px 4px 0;color:#66756C'>{k}</td>"
                f"<td style='padding:4px 0;font-weight:600;color:#17261E'>{esc(v)}</td></tr>"
                for k, v in righe)
            html = (
                "<div style='font-family:Inter,Arial,sans-serif;max-width:520px;margin:0 auto;"
                "border:1px solid #E7E1D3;border-radius:14px;overflow:hidden'>"
                "<div style='background:#0F3B2C;color:#F4EEDF;padding:18px 22px'>"
                "<div style='font-size:12px;letter-spacing:.16em;text-transform:uppercase;opacity:.75'>Giulbe Galenica</div>"
                "<div style='font-size:20px;margin-top:4px'>Nuova richiesta di demo</div></div>"
                f"<div style='padding:20px 22px'><table style='border-collapse:collapse;font-size:14px'>{trs}</table>"
                f"<div style='margin-top:20px'><a href='{link}' style='display:inline-block;background:#1B5E45;"
                "color:#F4EEDF;text-decoration:none;padding:10px 18px;border-radius:10px;font-size:14px'>"
                "Apri le richieste</a></div></div></div>")
            testo = "Nuova richiesta di demo su Giulbe:\n" + "\n".join(
                f"- {k}: {v or '—'}" for k, v in righe) + f"\n\nGestiscila qui: {link}"
            ok, info = ext.invia_email(f"Nuova richiesta demo — {nome}", html, to=dest, text=testo)
            app.logger.warning("notifica lead #%s -> %s: %s", lead_id, dest, info)
        except Exception:  # noqa: BLE001 — la notifica non deve mai rompere la raccolta del lead
            app.logger.exception("notifica lead #%s fallita", lead_id)

    @app.route("/richiedi-demo", methods=["GET", "POST"])
    def richiedi_demo():
        """Lead commerciale dalla landing: la farmacia lascia i contatti e viene
        ricontattata per l'accesso alla demo. Non crea alcun account."""
        if request.method == "POST":
            f = request.form
            # honeypot anti-bot: campo nascosto che un umano non compila mai
            if (f.get("azienda") or "").strip():
                return render_template("auth/richiesta_ok.html", nome="")
            nome = (f.get("nome") or "").strip()
            farmacia = (f.get("farmacia") or "").strip()
            citta = (f.get("citta") or "").strip()
            telefono = (f.get("telefono") or "").strip()
            email = (f.get("email") or "").strip().lower()
            messaggio = (f.get("messaggio") or "").strip()
            errori = []
            if len(nome) < 2:
                errori.append("Inserisci il tuo nome e cognome.")
            if len(re.sub(r"\D", "", telefono)) < 6:
                errori.append("Inserisci un numero di telefono valido.")
            if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
                errori.append("Inserisci un'email valida.")
            if not f.get("privacy"):
                errori.append("Accetta l'informativa privacy per continuare.")
            if not errori:
                recenti = db.q("SELECT COUNT(*) c FROM lead_demo WHERE ip=? "
                               "AND created_at > datetime('now','-1 hour')",
                               (request.remote_addr,), one=True)
                if recenti and recenti["c"] >= 5:
                    errori.append("Abbiamo già ricevuto la tua richiesta. Ti ricontattiamo a breve.")
            if errori:
                for e in errori:
                    flash(e, "errore")
                return render_template("auth/richiedi_demo.html", form=f), 400
            lead_id = db.ex("INSERT INTO lead_demo (nome, farmacia, citta, telefono, email, messaggio, ip) "
                            "VALUES (?,?,?,?,?,?,?)",
                            (nome, farmacia or None, citta or None, telefono, email, messaggio or None,
                             request.remote_addr))
            notifica_nuovo_lead(lead_id, nome, farmacia, citta, telefono, email, messaggio)
            return render_template("auth/richiesta_ok.html", nome=nome)
        return render_template("auth/richiedi_demo.html", form={})

    def crea_farmacia(nome_f, nome_u, email, pwd, citta=None, demo=False) -> int:
        prova = (date.today() + timedelta(days=ext.GIORNI_PROVA)).isoformat()
        fid_ = db.ex("INSERT INTO farmacie (nome, citta, email, direttore, prova_fino) VALUES (?,?,?,?,?)",
                     (nome_f, citta, email, f"Dott. {nome_u}" if not nome_u.lower().startswith("dott") else nome_u, prova))
        ini = "".join(p[0] for p in nome_u.split()[:2]).upper()
        uid = db.ex("INSERT INTO utenti (farmacia_id, nome, email, password_hash, ruolo, iniziali) VALUES (?,?,?,?,?,?)",
                    (fid_, nome_u, email, generate_password_hash(pwd), "titolare", ini))
        db.seed_farmacia(fid_)
        db.audit(fid_, uid, "registrazione farmacia", "farmacia", fid_)
        return uid

    @app.get("/favicon.ico")
    def favicon():
        svg = ("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><rect width='32' height='32' rx='8' fill='#15171C'/>"
               "<path d='M13 7h6v6h6v6h-6v6h-6v-6H7v-6h6z' fill='#0FA968'/></svg>")
        return Response(svg, mimetype="image/svg+xml", headers={"Cache-Control": "max-age=86400"})

    @app.route("/demo", methods=["GET", "POST"])
    def demo():
        if request.method == "GET":
            return render_template("auth/demo.html")
        """Crea una farmacia dimostrativa con dati di esempio e accede."""
        email = f"demo-{secrets.token_hex(4)}@forma.demo"
        uid = crea_farmacia("Farmacia Esempio", "Giulia Bianchi", email, secrets.token_urlsafe(16), "Bologna", demo=True)
        session.clear()
        session["uid"] = uid
        g.user = db.q("SELECT * FROM utenti WHERE id=?", (uid,), one=True)
        db.ex("UPDATE farmacie SET indirizzo=?, cap=?, provincia=?, telefono=? WHERE id=?",
              ("Via dell'Esempio 12", "40100", "BO", "051 000 0000", fid()))
        popola_demo()
        flash("Sei nella farmacia demo: i dati sono fittizi e puoi modificarli liberamente.", "ok")
        return redirect(url_for("dashboard"))

    def popola_demo():
        formule = db.q("SELECT * FROM formulario WHERE farmacia_id=?", (fid(),))
        pazienti = ["M. Rossi", "L. Verdi", "A. Neri", "S. Gallo", "F. Costa"]
        for i, fr in enumerate(list(formule) * 2):
            payload = {"tipo": "magistrale", "nome": fr["nome"], "forma_id": fr["forma_id"], "quantita": fr["quantita"],
                       "unita": fr["unita"], "componenti": json.loads(fr["componenti_json"]), "paziente": pazienti[i % 5],
                       "medico": "Dott. Medico Esempio", "posologia": fr["posologia"], "avvertenze": fr["avvertenze"],
                       "conservazione": fr["conservazione"], "uso": "esterno", "validita_giorni": fr["validita_giorni"],
                       "data_preparazione": (date.today() - timedelta(days=(5 - i) * 2)).isoformat()}
            crea_preparazione(payload)

    @app.get("/esci")
    def esci():
        if g.user:
            db.audit(g.user["farmacia_id"], g.user["id"], "uscita")
        session.clear()
        return redirect(url_for("accedi"))

    @app.get("/termini")
    def termini():
        return render_template("legale.html")

    # ----------------------------------------------------------- dashboard
    @app.get("/app")
    @login_required
    def dashboard():
        anno = date.today().year
        oggi = date.today().isoformat()
        stats = {
            "oggi": db.q("SELECT COUNT(*) c FROM preparazioni WHERE farmacia_id=? AND date(data_preparazione)=date(?) AND stato NOT IN ('annullata','bozza')", (fid(), oggi), one=True)["c"],
            "anno": db.q("SELECT COUNT(*) c FROM preparazioni WHERE farmacia_id=? AND anno=? AND stato NOT IN ('annullata','bozza')", (fid(), anno), one=True)["c"],
            "incasso": db.q("SELECT COALESCE(SUM(prezzo_totale),0) s FROM preparazioni WHERE farmacia_id=? AND anno=? AND stato NOT IN ('annullata','bozza') AND strftime('%m',data_preparazione)=strftime('%m','now')", (fid(), anno), one=True)["s"],
            "ristampe": db.q("SELECT COUNT(*) c FROM stampe WHERE farmacia_id=? AND tipo='etichetta' AND motivo!='Prima stampa' AND date(created_at)>=date('now','-30 day')", (fid(),), one=True)["c"],
        }
        recenti = db.q("SELECT p.*, u.nome AS operatore FROM preparazioni p LEFT JOIN utenti u ON u.id=p.operatore_id "
                       "WHERE p.farmacia_id=? ORDER BY p.created_at DESC, p.id DESC LIMIT 8", (fid(),))
        scadenze = db.q("SELECT l.*, s.nome FROM lotti l JOIN sostanze s ON s.id=l.sostanza_id WHERE l.farmacia_id=? "
                        "AND l.quantita_residua>0 AND l.scadenza <= date('now','+60 day') ORDER BY l.scadenza LIMIT 6", (fid(),))
        scorte = db.q("SELECT s.id, s.nome, s.unita, s.scorta_minima, COALESCE(SUM(l.quantita_residua),0) AS giacenza FROM sostanze s "
                      "LEFT JOIN lotti l ON l.sostanza_id=s.id AND COALESCE(l.stato,'A')='A' AND (l.scadenza IS NULL OR l.scadenza>=date('now')) "
                      "WHERE s.farmacia_id=? AND s.attiva=1 GROUP BY s.id HAVING giacenza>0 AND giacenza < s.scorta_minima "
                      "ORDER BY s.nome LIMIT 6", (fid(),))
        settimana = []
        for i in range(13, -1, -1):
            d = (date.today() - timedelta(days=i)).isoformat()
            c = db.q("SELECT COUNT(*) c FROM preparazioni WHERE farmacia_id=? AND date(data_preparazione)=? AND stato NOT IN ('annullata','bozza')", (fid(), d), one=True)["c"]
            settimana.append({"d": d, "c": c})
        formule = db.q("SELECT * FROM formulario WHERE farmacia_id=? ORDER BY utilizzi DESC, nome LIMIT 4", (fid(),))
        return render_template("app/dashboard.html", stats=stats, recenti=recenti, scadenze=scadenze, scorte=scorte,
                               settimana=settimana, formule=formule, benvenuto=request.args.get("benvenuto"))

    # ----------------------------------------------------------- preparazioni
    @app.get("/app/preparazioni")
    @login_required
    def preparazioni():
        qtxt = (request.args.get("q") or "").strip()
        anno = request.args.get("anno") or ""
        stato = request.args.get("stato") or ""
        page = max(parse_int(request.args.get("p"), 1), 1)
        where = ["p.farmacia_id=?"]
        args: list = [fid()]
        if qtxt:
            where.append("(p.nome LIKE ? OR p.paziente LIKE ? OR p.medico LIKE ? OR CAST(p.numero AS TEXT)=? OR EXISTS "
                         "(SELECT 1 FROM componenti c WHERE c.preparazione_id=p.id AND c.nome LIKE ?))")
            like = f"%{qtxt}%"
            args += [like, like, like, qtxt.split("/")[0].lstrip("0") or "0", like]
        if parse_int(anno):
            where.append("p.anno=?")
            args.append(parse_int(anno))
        if stato:
            where.append("p.stato=?")
            args.append(stato)
        else:  # le bozze (simulazioni non registrate) si vedono solo con il filtro «Bozze»
            where.append("p.stato!='bozza'")
        # filtri avanzati come nel registro di Magistra (medico, paziente, forma, uso, sostanza, date)
        filtri = {k: (request.args.get(k) or "").strip() for k in
                  ("medico", "paziente", "forma_id", "uso", "sostanza", "tipo", "ins_da", "ins_a", "entro_da", "entro_a")}
        if filtri["medico"]:
            where.append("p.medico LIKE ?")
            args.append(f"%{filtri['medico']}%")
        if filtri["paziente"]:
            where.append("p.paziente LIKE ?")
            args.append(f"%{filtri['paziente']}%")
        if parse_int(filtri["forma_id"]):
            where.append("p.forma_id=?")
            args.append(parse_int(filtri["forma_id"]))
        if filtri["uso"]:
            where.append("p.uso=?")
            args.append(filtri["uso"])
        if filtri["tipo"] in ("magistrale", "officinale"):
            where.append("p.tipo=?")
            args.append(filtri["tipo"])
        if filtri["sostanza"]:
            where.append("EXISTS (SELECT 1 FROM componenti c2 WHERE c2.preparazione_id=p.id AND c2.nome LIKE ?)")
            args.append(f"%{filtri['sostanza']}%")
        for k, col, op in (("ins_da", "date(p.data_preparazione)", ">="), ("ins_a", "date(p.data_preparazione)", "<="),
                           ("entro_da", "p.scadenza", ">="), ("entro_a", "p.scadenza", "<=")):
            if parse_iso_date(filtri[k]):
                where.append(f"{col}{op}?")
                args.append(parse_iso_date(filtri[k]))
        w = " AND ".join(where)
        tot = db.q(f"SELECT COUNT(*) c FROM preparazioni p WHERE {w}", args, one=True)["c"]
        rows = db.q(f"SELECT p.*, u.nome AS operatore, (SELECT COUNT(*) FROM etichette e WHERE e.preparazione_id=p.id) AS revisioni "
                    f"FROM preparazioni p LEFT JOIN utenti u ON u.id=p.operatore_id WHERE {w} "
                    f"ORDER BY p.anno DESC, p.numero DESC LIMIT 40 OFFSET ?", args + [(page - 1) * 40])
        anni = [r["anno"] for r in db.q("SELECT DISTINCT anno FROM preparazioni WHERE farmacia_id=? ORDER BY anno DESC", (fid(),))]
        forme_f = db.q("SELECT id, nome FROM forme WHERE farmacia_id=? ORDER BY nome", (fid(),))
        return render_template("app/preparazioni.html", rows=rows, tot=tot, page=page, pages=max(math.ceil(tot / 40), 1),
                               qtxt=qtxt, anno=anno, stato=stato, anni=anni, filtri=filtri, forme_f=forme_f,
                               filtri_attivi=any(filtri.values()))

    @app.get("/app/preparazioni.csv")
    @login_required
    def preparazioni_csv():
        out = io.StringIO()
        w = csv.writer(out, delimiter=";")
        w.writerow(["Numero", "Anno", "Data", "Tipo", "Nome", "Forma", "Quantità", "Unità", "Composizione", "Paziente",
                    "Medico", "Posologia", "Scadenza", "Prezzo", "Stato", "Operatore", "Origine"])
        for p in db.q("SELECT p.*, u.nome operatore FROM preparazioni p LEFT JOIN utenti u ON u.id=p.operatore_id "
                      "WHERE p.farmacia_id=? AND p.stato!='bozza' ORDER BY anno, numero", (fid(),)):
            comp = "; ".join(f"{r['nome']} {r['quantita']}" for r in composizione_righe(comps_of(p["id"]), p["quantita"], p["unita"]))
            w.writerow([p["numero"], p["anno"], fmt_data(p["data_preparazione"]), p["tipo"], p["nome"], p["forma_nome"],
                        fmt_num(p["quantita"]), p["unita"], comp, p["paziente"], p["medico"], p["posologia"],
                        fmt_data(p["scadenza"]), fmt_num(p["prezzo_totale"]), p["stato"], p["operatore"], p["origine"]])
        db.audit(fid(), g.user["id"], "esportazione registro CSV")
        return Response("﻿" + out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=registro-preparazioni-{date.today()}.csv"})

    @app.get("/app/preparazioni/nuova")
    @login_required
    def nuova_preparazione():
        iniziale = None
        da = request.args.get("da", type=int)
        formula = request.args.get("formula", type=int)
        if da:
            p = get_prep(da)
            iniziale = dict(p)
            iniziale["componenti"] = [{"nome": c["nome"], "sostanza_id": c["sostanza_id"], "quantita": c["quantita"],
                                       "unita": c["unita"], "qb": c["qb"], "perdita": c.get("perdita") or 0} for c in comps_of(p["id"])]
            iniziale["supplementi_manuali"] = json.loads(p["supplementi_manuali"] or "[]")
            for k in ("id", "numero", "data_preparazione", "scadenza", "stato", "created_at", "updated_at", "prezzo_json",
                      "data_ricetta", "data_consegna"):
                iniziale.pop(k, None)
            iniziale["origine_txt"] = f"Duplicata da n. {numero_txt(p)}"
        elif formula:
            fr = db.q("SELECT * FROM formulario WHERE id=? AND farmacia_id=?", (formula, fid()), one=True)
            if fr:
                iniziale = {k: fr[k] for k in ("nome", "tipo", "forma_id", "quantita", "unita", "posologia", "modo_uso",
                                               "avvertenze", "conservazione", "uso", "validita_giorni")}
                iniziale["componenti"] = json.loads(fr["componenti_json"])
                iniziale["origine_txt"] = f"Dal formulario: {fr['nome']}"
        return render_template("app/editor.html", iniziale=iniziale, prep=None,
                               tn2017=(parametri().get("motore_tariffa", "tn2017") != "classico"),
                               prossimo=f"{next_numero(date.today().year):04d}/{date.today().year}")

    @app.get("/app/preparazioni/<int:pid>/modifica")
    @login_required
    def modifica_preparazione(pid):
        p = get_prep(pid)
        iniziale = dict(p)
        iniziale["componenti"] = [{"nome": c["nome"], "sostanza_id": c["sostanza_id"], "quantita": c["quantita"],
                                   "unita": c["unita"], "qb": c["qb"], "lotto": c["lotto_txt"], "perdita": c.get("perdita") or 0}
                                  for c in comps_of(pid)]
        iniziale["supplementi_manuali"] = json.loads(p["supplementi_manuali"] or "[]")
        return render_template("app/editor.html", iniziale=iniziale, prep=p, prossimo=numero_txt(p),
                               tn2017=(parametri().get("motore_tariffa", "tn2017") != "classico"))

    @app.get("/app/preparazioni/<int:pid>")
    @login_required
    def dettaglio(pid):
        p = get_prep(pid)
        comps = comps_of(pid)
        etichette = db.q("SELECT e.*, u.nome operatore FROM etichette e LEFT JOIN utenti u ON u.id=e.operatore_id "
                         "WHERE e.preparazione_id=? ORDER BY revisione DESC", (pid,))
        stampe = db.q("SELECT s.*, u.nome operatore FROM stampe s LEFT JOIN utenti u ON u.id=s.operatore_id "
                      "WHERE s.preparazione_id=? ORDER BY s.created_at DESC, s.id DESC", (pid,))
        storia = db.q("SELECT a.*, u.nome operatore FROM audit a LEFT JOIN utenti u ON u.id=a.utente_id "
                      "WHERE a.farmacia_id=? AND a.entita='preparazione' AND a.entita_id=? ORDER BY a.id DESC", (fid(), pid))
        operatore = db.q("SELECT nome FROM utenti WHERE id=?", (p["operatore_id"],), one=True) if p["operatore_id"] else None
        return render_template("app/dettaglio.html", p=p, comps=comps, prezzo=json.loads(p["prezzo_json"] or "{}"),
                               etichette=etichette, stampe=stampe, storia=storia, operatore=operatore,
                               templates=template_per_utente(),
                               n_stampe=sum(1 for s in stampe if s["tipo"] == "etichetta"),
                               ultima=json.loads(etichette[0]["dati_json"]) if etichette else None)

    @app.post("/app/preparazioni/<int:pid>/stato")
    @login_required
    def cambia_stato(pid):
        p = get_prep(pid)
        nuovo = request.form.get("stato")
        if nuovo not in ("allestita", "consegnata", "annullata"):
            abort(400)
        motivo = (request.form.get("motivo") or "").strip()
        if nuovo == "annullata" and not motivo:
            flash("Indica il motivo dell'annullamento.", "errore")
            return redirect(url_for("dettaglio", pid=pid))
        if p["stato"] == "annullata" and nuovo != "annullata":
            # l'annullamento ha già restituito le giacenze: riattivare lascerebbe la preparazione senza scarico
            flash("Una preparazione annullata non si può riattivare: duplicala per rifarla.", "errore")
            return redirect(url_for("dettaglio", pid=pid))
        conn = db.get_db()
        if nuovo == "annullata" and p["stato"] != "annullata":
            ripristina_scarichi(conn, pid)
            conn.execute("UPDATE componenti SET scarichi_json='[]' WHERE preparazione_id=?", (pid,))
        conn.execute("UPDATE preparazioni SET stato=?, updated_at=? WHERE id=?", (nuovo, db.now_iso(), pid))
        conn.commit()
        db.audit(fid(), g.user["id"], f"stato: {nuovo}", "preparazione", pid, {"motivo": motivo} if motivo else None)
        flash({"consegnata": "Segnata come consegnata.", "annullata": "Preparazione annullata: giacenze ripristinate.",
               "allestita": "Stato aggiornato."}[nuovo], "ok")
        return redirect(url_for("dettaglio", pid=pid))

    def avvertenze_auto_prep(conn, p) -> list:
        """Avvertenze obbligatorie automatiche per una preparazione: doping (se contiene una
        sostanza dopante) + Tabella 1.9 per categoria delle sostanze presenti."""
        import schema_avvisi_stampa as SA
        cats, dop = [], False
        for c in comps_of(p["id"]):
            if not c.get("sostanza_id"):
                continue
            s = conn.execute("SELECT dopante, avvertenza_cat FROM sostanze WHERE id=? AND farmacia_id=?",
                             (c["sostanza_id"], p["farmacia_id"])).fetchone()
            if not s:
                continue
            if s["dopante"]:
                dop = True
            cat = (s["avvertenza_cat"] or "").strip()
            if cat and cat not in cats:
                cats.append(cat)
        out = []
        if dop or p.get("doping_manuale"):
            fr = conn.execute("SELECT valore FROM parametri WHERE farmacia_id=? AND chiave='frase_doping'",
                              (p["farmacia_id"],)).fetchone()
            out.append(fr["valore"] if fr and fr["valore"] else SA.FRASE_DOPING_DEFAULT)
        for cat in cats:
            if cat in SA.AVVERTENZE_TAB19:
                out.append(SA.AVVERTENZE_TAB19[cat][1])
        return out

    @app.get("/app/preparazioni/<int:pid>/etichetta")
    @login_required
    def editor_etichetta(pid):
        p = dict(get_prep(pid))
        auto = avvertenze_auto_prep(db.get_db(), p)
        if auto:
            p["avvertenze"] = "\n".join(x for x in ([p.get("avvertenze")] + auto) if x)
        etichette = db.q("SELECT e.*, u.nome operatore FROM etichette e LEFT JOIN utenti u ON u.id=e.operatore_id "
                         "WHERE e.preparazione_id=? ORDER BY revisione DESC", (pid,))
        return render_template("app/etichetta.html", p=p, etichette=[dict(e) for e in etichette],
                               templates=[dict(t) for t in template_per_utente()])

    @app.get("/app/preparazioni/<int:pid>/stampa")
    @login_required
    def stampa(pid):
        p = get_prep(pid)
        rev = request.args.get("rev", type=int)
        e = db.q("SELECT * FROM etichette WHERE preparazione_id=? " + ("AND revisione=?" if rev else "") +
                 " ORDER BY revisione DESC LIMIT 1", (pid, rev) if rev else (pid,), one=True)
        if not e:
            abort(404)
        tid = request.args.get("template") or e["template_id"]
        t = db.q("SELECT * FROM template_etichette WHERE id=? AND farmacia_id=?", (tid, fid()), one=True) \
            or template_per_utente()[0]
        copie = min(max(parse_int(request.args.get("copie"), 1), 1), 50)
        return render_template("app/stampa.html", p=p, e=e, t=t, copie=copie, motivo=request.args.get("motivo") or "Prima stampa",
                               dati=json.loads(e["dati_json"]), config=json.loads(t["config_json"]))

    @app.get("/app/preparazioni/<int:pid>/foglio")
    @login_required
    def foglio(pid):
        p = get_prep(pid)
        operatore = db.q("SELECT nome FROM utenti WHERE id=?", (p["operatore_id"],), one=True) if p["operatore_id"] else None
        return render_template("app/foglio.html", p=p, comps=comps_of(pid), prezzo=json.loads(p["prezzo_json"] or "{}"),
                               operatore=operatore)

    # ----------------------------------------------------------- API preparazioni
    @app.get("/api/bootstrap")
    @login_required
    def api_bootstrap():
        sost = [dict(r) for r in db.q("SELECT id, nome, cas, prezzo_grammo, unita, densita, pericolosa, stupefacente, dopante, ruolo_tipico "
                                       "FROM sostanze WHERE farmacia_id=? AND attiva=1 ORDER BY nome", (fid(),))]
        giac = {r["sostanza_id"]: r["g"] for r in db.q(
            "SELECT sostanza_id, SUM(quantita_residua) g FROM lotti WHERE farmacia_id=? AND COALESCE(stato,'A')='A' AND (scadenza IS NULL OR scadenza>=date('now')) "
            "GROUP BY sostanza_id", (fid(),))}
        for s in sost:
            s["giacenza"] = giac.get(s["id"], 0)
        # lotti disponibili (attivi, accettati, non scaduti) per sostanza, in ordine FIFO:
        # servono al selettore del lotto per componente nell'editor.
        lotti_per_sost: dict = {}
        for r in db.q("SELECT id, sostanza_id, numero_interno, anno, scadenza, quantita_residua, data_arrivo "
                      "FROM lotti WHERE farmacia_id=? AND IFNULL(stato,'A')='A' AND IFNULL(esito,'conforme')='conforme' "
                      "AND quantita_residua>0 AND (IFNULL(non_scade,0)=1 OR scadenza IS NULL OR scadenza='' OR scadenza>=date('now')) "
                      "ORDER BY (scadenza IS NULL OR scadenza=''), scadenza, id", (fid(),)):
            lotti_per_sost.setdefault(r["sostanza_id"], []).append(dict(r))
        farm = farmacia_row()
        return jsonify({
            "sostanze": sost,
            "lotti": lotti_per_sost,
            "forme": [dict(r) for r in db.q("SELECT * FROM forme WHERE farmacia_id=? ORDER BY nome", (fid(),))],
            "supplementi": [dict(r) for r in db.q("SELECT * FROM supplementi WHERE farmacia_id=?", (fid(),))],
            "templates": [dict(r) for r in template_per_utente()],
            "farmacia": {k: farm[k] for k in ("nome", "indirizzo", "cap", "citta", "provincia", "telefono", "direttore")},
            "operatore": g.user["nome"], "ai": ext.ai_enabled(), "parametri": parametri(),
            "frasi_rapide": _frasi_rapide_cat(parametri()),
        })

    @app.post("/api/frasi-rapide")
    @login_required
    def api_frasi_rapide():
        testo = ((request.get_json(silent=True) or {}).get("testo") or "").strip()[:200]
        if not testo:
            return jsonify({"errore": "Frase vuota"}), 400
        try:
            extra = json.loads(parametri().get("frasi_rapide") or "[]") or []
        except (TypeError, ValueError):
            extra = []
        if testo not in extra and testo not in FRASI_RAPIDE_DEFAULT:
            extra.append(testo)
        conn = db.get_db()
        conn.execute("INSERT INTO parametri (farmacia_id, chiave, valore) VALUES (?,?,?) "
                     "ON CONFLICT(farmacia_id, chiave) DO UPDATE SET valore=excluded.valore",
                     (fid(), "frasi_rapide", json.dumps(extra)))
        conn.commit()
        return jsonify({"ok": True, "frasi": [{"t": f, "cat": _cat_frase(f)} for f in FRASI_RAPIDE_DEFAULT + extra]})

    @app.post("/api/prezzo")
    @login_required
    def api_prezzo():
        payload = request.get_json(force=True, silent=True)
        if not isinstance(payload, dict):
            return jsonify({"errore": "Dati non validi"}), 400
        res, _ = calcola_prezzo(payload)
        return jsonify(res.to_dict())

    def valida_payload(payload: dict) -> list[str]:
        err = []
        # campi di testo come stringhe: un numero/lista/oggetto dal client non deve dare 500 (strip, binding SQLite)
        for k in ("tipo", "nome", "forma_nome", "unita", "paziente", "medico", "ricetta", "posologia", "modo_uso", "avvertenze",
                  "conservazione", "uso", "controllore", "note", "data_preparazione", "scadenza"):
            if payload.get(k) is not None and not isinstance(payload[k], str):
                payload[k] = json.dumps(payload[k]) if isinstance(payload[k], (list, dict)) else str(payload[k])
        payload["componenti"] = componenti_validi(payload)
        for c in payload["componenti"]:
            for k in ("nome", "unita", "lotto"):
                if c.get(k) is not None and not isinstance(c[k], str):
                    c[k] = str(c[k])
        if not (payload.get("nome") or "").strip():
            err.append("Dai un nome alla preparazione.")
        if not [c for c in payload.get("componenti", []) if (c.get("nome") or "").strip()]:
            err.append("Inserisci almeno un componente.")
        if payload.get("tipo") not in ("magistrale", "officinale"):
            err.append("Tipo non valido.")
        for c in payload.get("componenti", []):
            if (c.get("nome") or "").strip() and not c.get("qb") and parse_float(c.get("quantita")) in (None, 0):
                err.append(f"Quantità mancante per {c['nome']} (oppure segna q.b.).")
        for k, nome in (("data_preparazione", "Data di preparazione"), ("scadenza", "Data limite di utilizzo")):
            if payload.get(k) and not parse_iso_date(payload[k]):
                err.append(f"{nome} non valida.")
        if payload.get("quantita") not in (None, "") and parse_float(payload.get("quantita")) is None:
            err.append("Quantità totale non valida.")
        if payload.get("validita_giorni") not in (None, "") and parse_int(payload.get("validita_giorni")) is None:
            err.append("Validità (giorni) non valida.")
        if payload.get("template_id") and not db.q("SELECT 1 FROM template_etichette WHERE id=? AND farmacia_id=? "
                                                   "AND (utente_id IS NULL OR utente_id=?)",
                                                   (payload["template_id"], fid(), g.user["id"]), one=True):
            err.append("Modello di etichetta non valido.")
        return err

    def crea_preparazione(payload: dict) -> tuple[int, list[str]]:
        res, forma = calcola_prezzo(payload)
        manuale = (payload.get("tariffa_modo") == "manuale")
        if manuale:
            par = parametri()
            res = tariffa.risultato_manuale(payload.get("tariffa_manuale") or {}, res.n_confezioni,
                                            parse_float(par.get("iva")) or 10.0,
                                            str(par.get("iva_inclusa", "1")) == "1")
        dprep = parse_iso_date(payload.get("data_preparazione")) or date.today().isoformat()
        anno = int(dprep[:4])
        scad = parse_iso_date(payload.get("scadenza"))
        if not scad and parse_int(payload.get("validita_giorni")):
            scad = (date.fromisoformat(dprep) + timedelta(days=parse_int(payload["validita_giorni"]))).isoformat()
        elif not scad and forma and forma.get("validita_giorni"):
            scad = (date.fromisoformat(dprep) + timedelta(days=int(forma["validita_giorni"]))).isoformat()
        conn = db.get_db()
        # Regola NBP sulla stabilità (Manuale preparazioni galeniche, cap. 10): la data limite non può
        # superare il 25% della scadenza più breve delle materie prime (max 6 mesi) per formulazioni
        # solide / non acquose / alcol ≥25%; per le acquose il limite è 30 giorni.
        scad, _validita_limitata = _cap_scadenza_nbp(conn, fid(), dprep, scad,
                                                     payload.get("componenti"), bool(payload.get("acquosa")))
        # simulazione lavorazione: «Copia registro» tolta = bozza con numero provvisorio negativo (fuori registro)
        def _si(k):
            return payload.get(k, True) not in (False, 0, "0", "false", "no")
        registra = _si("registra")
        if registra:
            numero = next_numero(anno)
        else:
            m = conn.execute("SELECT MIN(numero) m FROM preparazioni WHERE farmacia_id=? AND anno=? AND numero<0", (fid(), anno)).fetchone()
            numero = min(m["m"] or 0, 0) - 1
        cur = conn.execute(
            "INSERT INTO preparazioni (farmacia_id, numero, anno, tipo, nome, forma_id, forma_nome, quantita, unita, paziente, medico, ricetta, "
            "posologia, modo_uso, avvertenze, conservazione, uso, data_preparazione, scadenza, prezzo_json, prezzo_totale, supplementi_manuali, "
            "operatore_id, controllore, note, stato, scarico_magazzino, scarico_contenitori, tn_operazioni, tariffa_manuale, doping_manuale, n_confezioni, acquosa) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid(), numero, anno, payload.get("tipo", "magistrale"), payload["nome"].strip(), forma["id"] if forma else None,
             forma["nome"] if forma else payload.get("forma_nome"), parse_float(payload.get("quantita")), payload.get("unita"),
             payload.get("paziente"), payload.get("medico"), payload.get("ricetta"), payload.get("posologia"), payload.get("modo_uso"),
             payload.get("avvertenze"), payload.get("conservazione"), payload.get("uso") or "esterno", dprep, scad,
             json.dumps(res.to_dict()), res.totale, json.dumps(payload.get("supplementi_manuali") or []), g.user["id"],
             payload.get("controllore"), payload.get("note"), "allestita" if registra else "bozza",
             1 if _si("scarica_magazzino") else 0, 1 if _si("scarica_contenitori") else 0,
             max(0, parse_int(payload.get("tn_operazioni")) or 0), 1 if manuale else 0,
             1 if payload.get("doping_manuale") else 0, max(1, parse_int(payload.get("n_confezioni")) or 1),
             1 if payload.get("acquosa") else 0))
        pid = cur.lastrowid
        avvisi = salva_componenti(conn, pid, payload, sostanze_index(), scarico=True)
        try:
            import lavorazione  # controlli e pulizie del foglio di lavorazione (riga 1:1)
            lavorazione.salva_lavorazione(conn, pid, fid(), payload)
        except ModuleNotFoundError as e:
            if e.name != "lavorazione":
                raise
        conn.commit()
        p = get_prep(pid)
        dati = build_label_data(p, comps_of(pid), farmacia_row(), g.user["nome"])
        tpl = payload.get("template_id") or template_per_utente()[0]["id"]
        db.ex("INSERT INTO etichette (preparazione_id, revisione, template_id, dati_json, motivo, operatore_id) VALUES (?,?,?,?,?,?)",
              (pid, 1, tpl, json.dumps(dati, ensure_ascii=False), "Prima versione", g.user["id"]))
        db.audit(fid(), g.user["id"], "creazione" if registra else "bozza (simulazione)", "preparazione", pid,
                 {"numero": numero_txt(p), "prezzo": res.totale})
        if payload.get("formula_id"):
            db.ex("UPDATE formulario SET utilizzi=utilizzi+1 WHERE id=? AND farmacia_id=?", (payload["formula_id"], fid()))
        return pid, avvisi

    @app.post("/api/preparazioni")
    @login_required
    def api_crea():
        if not stato_abbonamento(farmacia_row())["attivo"]:
            return jsonify({"errore": "La prova gratuita è terminata: scegli un piano in Abbonamento per allestire nuove preparazioni. "
                                      "Registro, ristampe ed export restano disponibili."}), 402
        payload = request.get_json(force=True, silent=True)
        if not isinstance(payload, dict):
            return jsonify({"errore": "Dati non validi"}), 400
        err = valida_payload(payload)
        if err:
            return jsonify({"errore": " ".join(err), "errori": err}), 422
        import avvisi_stampa  # avvisi gravi bloccanti: verificati anche lato server, non si aggirano dal browser
        bl = avvisi_stampa.blocchi(payload, "salvataggio")
        if bl:
            return avvisi_stampa.risposta_blocco(bl)
        pid, avvisi = crea_preparazione(payload)
        avvisi_stampa.audit_conferma(pid, "salvataggio", payload.get("avvisi_confermati"))
        p_ = get_prep(pid)
        return jsonify({"id": pid, "numero": numero_txt(p_), "avvisi": avvisi, "bozza": p_["stato"] == "bozza",
                        "url": url_for("dettaglio", pid=pid)})

    @app.put("/api/preparazioni/<int:pid>")
    @login_required
    def api_modifica(pid):
        p = get_prep(pid)
        payload = request.get_json(force=True, silent=True)
        if not isinstance(payload, dict):
            return jsonify({"errore": "Dati non validi"}), 400
        motivo = (payload.get("motivo") or "").strip()
        if not motivo:
            return jsonify({"errore": "Indica il motivo della correzione: resta nello storico."}), 422
        err = valida_payload(payload)
        if err:
            return jsonify({"errore": " ".join(err), "errori": err}), 422
        import avvisi_stampa  # avvisi gravi bloccanti anche lato server
        bl = avvisi_stampa.blocchi(payload, "salvataggio", pid)
        if bl:
            return avvisi_stampa.risposta_blocco(bl)
        avvisi_stampa.audit_conferma(pid, "correzione", payload.get("avvisi_confermati"))
        res, forma = calcola_prezzo(payload)
        prima = {"nome": p["nome"], "quantita": p["quantita"], "prezzo": p["prezzo_totale"],
                 "componenti": [f"{c['nome']} {c['quantita']}" for c in comps_of(pid)]}
        conn = db.get_db()
        ripristina_scarichi(conn, pid)
        # data limite con regola NBP (come nella creazione)
        _dprep = parse_iso_date(payload.get("data_preparazione")) or p["data_preparazione"][:10]
        scad, _ = _cap_scadenza_nbp(conn, fid(), _dprep, parse_iso_date(payload.get("scadenza")) or p["scadenza"],
                                    payload.get("componenti"), bool(payload.get("acquosa")))
        conn.execute(
            "UPDATE preparazioni SET tipo=?, nome=?, forma_id=?, forma_nome=?, quantita=?, unita=?, paziente=?, medico=?, ricetta=?, "
            "posologia=?, modo_uso=?, avvertenze=?, conservazione=?, uso=?, data_preparazione=?, scadenza=?, prezzo_json=?, prezzo_totale=?, "
            "supplementi_manuali=?, controllore=?, note=?, doping_manuale=?, n_confezioni=?, acquosa=?, updated_at=? WHERE id=?",
            (payload.get("tipo", "magistrale"), payload["nome"].strip(), forma["id"] if forma else None,
             forma["nome"] if forma else p["forma_nome"], parse_float(payload.get("quantita")), payload.get("unita"),
             payload.get("paziente"), payload.get("medico"), payload.get("ricetta"), payload.get("posologia"), payload.get("modo_uso"),
             payload.get("avvertenze"), payload.get("conservazione"), payload.get("uso") or "esterno",
             parse_iso_date(payload.get("data_preparazione")) or p["data_preparazione"][:10],
             scad or parse_iso_date(payload.get("scadenza")) or p["scadenza"],
             json.dumps(res.to_dict()), res.totale, json.dumps(payload.get("supplementi_manuali") or []),
             payload.get("controllore"), payload.get("note"), 1 if payload.get("doping_manuale") else 0,
             max(1, parse_int(payload.get("n_confezioni")) or 1), 1 if payload.get("acquosa") else 0, db.now_iso(), pid))
        avvisi = salva_componenti(conn, pid, payload, sostanze_index(), scarico=p["stato"] != "annullata")
        conn.commit()
        p2 = get_prep(pid)
        ultima = db.q("SELECT * FROM etichette WHERE preparazione_id=? ORDER BY revisione DESC LIMIT 1", (pid,), one=True)
        rev = (ultima["revisione"] if ultima else 0) + 1
        operatore = db.q("SELECT nome FROM utenti WHERE id=?", (p2["operatore_id"],), one=True)
        dati = build_label_data(p2, comps_of(pid), farmacia_row(), operatore["nome"] if operatore else g.user["nome"])
        db.ex("INSERT INTO etichette (preparazione_id, revisione, template_id, dati_json, motivo, operatore_id) VALUES (?,?,?,?,?,?)",
              (pid, rev, ultima["template_id"] if ultima else None, json.dumps(dati, ensure_ascii=False),
               f"Correzione dati: {motivo}", g.user["id"]))
        db.audit(fid(), g.user["id"], "correzione", "preparazione", pid,
                 {"motivo": motivo, "prima": prima, "dopo": {"nome": p2["nome"], "quantita": p2["quantita"], "prezzo": res.totale}})
        return jsonify({"id": pid, "revisione": rev, "avvisi": avvisi, "url": url_for("dettaglio", pid=pid)})

    @app.post("/api/preparazioni/<int:pid>/etichetta")
    @login_required
    def api_salva_etichetta(pid):
        p = get_prep(pid)
        payload = request.get_json(force=True) or {}
        motivo = (payload.get("motivo") or "").strip()
        if not motivo:
            return jsonify({"errore": "Indica il motivo della modifica dell'etichetta."}), 422
        dati = payload.get("dati")
        if not isinstance(dati, dict):
            return jsonify({"errore": "Dati etichetta mancanti"}), 400
        tpl = payload.get("template_id")
        if tpl and not db.q("SELECT 1 FROM template_etichette WHERE id=? AND farmacia_id=?", (tpl, fid()), one=True):
            return jsonify({"errore": "Template non valido"}), 400
        dati = pulisci_dati_etichetta(dati, p)
        ultima = db.q("SELECT revisione FROM etichette WHERE preparazione_id=? ORDER BY revisione DESC LIMIT 1", (pid,), one=True)
        rev = (ultima["revisione"] if ultima else 0) + 1
        db.ex("INSERT INTO etichette (preparazione_id, revisione, template_id, dati_json, motivo, operatore_id) VALUES (?,?,?,?,?,?)",
              (pid, rev, tpl, json.dumps(dati, ensure_ascii=False), motivo, g.user["id"]))
        db.audit(fid(), g.user["id"], f"etichetta rev. {rev}", "preparazione", pid, {"motivo": motivo})
        return jsonify({"revisione": rev})

    def pulisci_dati_etichetta(dati: dict, p) -> dict:
        """Tiene solo i campi noti dell'etichetta, come testo; numero e prezzo restano quelli del registro."""
        base = build_label_data(p, comps_of(p["id"]), farmacia_row(), None)
        ultima = db.q("SELECT dati_json FROM etichette WHERE preparazione_id=? ORDER BY revisione DESC LIMIT 1", (p["id"],), one=True)
        prec = json.loads(ultima["dati_json"]) if ultima else {}
        out = {}
        for k, v0 in base.items():
            if k not in ("numero", "prezzo") and type(prec.get(k)) is type(v0):
                v0 = prec[k]  # campi non inviati: restano come nell'ultima revisione
            v = dati.get(k, v0)
            if k in ("numero", "prezzo"):
                out[k] = v0  # si cambiano solo con «Correggi dati», coerenti con il registro
            elif k == "composizione":
                out[k] = [{"nome": str(r.get("nome") or ""), "quantita": str(r.get("quantita") or "")}
                          for r in (v if isinstance(v, list) else v0) if isinstance(r, dict)][:60]
            elif isinstance(v0, dict):
                v = v if isinstance(v, dict) else {}
                out[k] = {kk: "" if v.get(kk, vv) is None else str(v.get(kk, vv))[:500] for kk, vv in v0.items()}
            else:
                out[k] = "" if v is None else str(v)[:2000]
        return out

    @app.post("/api/stampe")
    @login_required
    def api_stampa():
        payload = request.get_json(force=True) or {}
        pid = parse_int(payload.get("preparazione_id"), 0)
        get_prep(pid)
        motivo = (payload.get("motivo") or "Prima stampa").strip()[:200]
        tipo = payload.get("tipo") if payload.get("tipo") in ("etichetta", "foglio") else "etichetta"
        rev = payload.get("revisione")
        e = db.q("SELECT id, revisione FROM etichette WHERE preparazione_id=? AND revisione=?", (pid, rev), one=True) if rev else None
        if tipo == "etichetta":
            import avvisi_stampa  # niente stampa dell'etichetta con avvisi gravi bloccanti (es. frase doping mancante)
            bl = avvisi_stampa.blocchi_stampa(pid, rev)
            if bl:
                return avvisi_stampa.risposta_blocco(bl)
        if tipo == "etichetta" and motivo == "Prima stampa" and db.q(
                "SELECT 1 FROM stampe WHERE preparazione_id=? AND tipo='etichetta'", (pid,), one=True):
            motivo = "Ristampa"
        sid = db.ex("INSERT INTO stampe (farmacia_id, preparazione_id, etichetta_id, revisione, copie, tipo, motivo, operatore_id) "
                    "VALUES (?,?,?,?,?,?,?,?)", (fid(), pid, e["id"] if e else None, rev, min(max(parse_int(payload.get("copie"), 1), 1), 50),
                                                  tipo, motivo, g.user["id"]))
        db.audit(fid(), g.user["id"], f"stampa {tipo}", "preparazione", pid, {"motivo": motivo, "revisione": rev,
                                                                                 "copie": payload.get("copie")})
        return jsonify({"id": sid, "motivo": motivo})

    @app.post("/api/formulario")
    @login_required
    def api_formulario():
        p = request.get_json(force=True) or {}
        if not (p.get("nome") or "").strip():
            return jsonify({"errore": "Nome mancante"}), 422
        comps = [{"nome": c.get("nome"), "quantita": parse_float(c.get("quantita")), "unita": c.get("unita") or "g",
                  "qb": 1 if c.get("qb") else 0} for c in p.get("componenti", []) if (c.get("nome") or "").strip()]
        forma_id = parse_int(p.get("forma_id"))
        if forma_id and not db.q("SELECT 1 FROM forme WHERE id=? AND farmacia_id=?", (forma_id, fid()), one=True):
            forma_id = None
        fid_ = db.ex("INSERT INTO formulario (farmacia_id, nome, tipo, forma_id, quantita, unita, componenti_json, posologia, modo_uso, "
                     "avvertenze, conservazione, validita_giorni, uso) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (fid(), p["nome"].strip(), p.get("tipo") or "magistrale", forma_id, parse_float(p.get("quantita")),
                      p.get("unita"), json.dumps(comps), p.get("posologia"), p.get("modo_uso"), p.get("avvertenze"),
                      p.get("conservazione"), parse_int(p.get("validita_giorni")), p.get("uso") or "esterno"))
        db.audit(fid(), g.user["id"], "formula salvata", "formula", fid_)
        return jsonify({"id": fid_})

    # ----------------------------------------------------------- AI
    @app.post("/api/ai/suggerisci")
    @login_required
    def api_ai_suggerisci():
        return jsonify(ext.ai_suggerisci(request.get_json(force=True) or {}))

    @app.post("/api/ai/controlla")
    @login_required
    def api_ai_controlla():
        payload = request.get_json(force=True) or {}
        idx = sostanze_index()
        info = []
        for c in payload.get("componenti", []):
            s = idx.get(parse_int(c["sostanza_id"])) if c.get("sostanza_id") else idx.get((c.get("nome") or "").lower())
            if s:
                info.append(s)
        return jsonify(ext.ai_controlla(payload, info))

    # ----------------------------------------------------------- formulario
    @app.get("/app/formulario")
    @login_required
    def formulario():
        rows = db.q("SELECT fr.*, fo.nome forma FROM formulario fr LEFT JOIN forme fo ON fo.id=fr.forma_id "
                    "WHERE fr.farmacia_id=? ORDER BY fr.utilizzi DESC, fr.nome", (fid(),))
        return render_template("app/formulario.html", rows=[dict(r, comps=json.loads(r["componenti_json"])) for r in rows])

    @app.post("/app/formulario/<int:frid>/elimina")
    @login_required
    def elimina_formula(frid):
        db.ex("DELETE FROM formulario WHERE id=? AND farmacia_id=?", (frid, fid()))
        db.audit(fid(), g.user["id"], "formula eliminata", "formula", frid)
        flash("Formula eliminata dal formulario.", "ok")
        return redirect(url_for("formulario"))

    # ----------------------------------------------------------- sostanze e lotti
    @app.get("/app/sostanze")
    @login_required
    def sostanze():
        qtxt = (request.args.get("q") or "").strip()
        filtro = request.args.get("filtro") or ""
        rows = db.q(
            "SELECT s.*, COALESCE(SUM(CASE WHEN COALESCE(l.stato,'A')='A' AND (l.scadenza IS NULL OR l.scadenza>=date('now')) THEN l.quantita_residua END),0) giacenza, "
            "MIN(CASE WHEN l.quantita_residua>0 THEN l.scadenza END) prossima_scadenza, COUNT(l.id) n_lotti "
            "FROM sostanze s LEFT JOIN lotti l ON l.sostanza_id=s.id WHERE s.farmacia_id=? AND (s.nome LIKE ? OR IFNULL(s.cas,'') LIKE ?) "
            "GROUP BY s.id ORDER BY s.nome", (fid(), f"%{qtxt}%", f"%{qtxt}%"))
        rows = [dict(r) for r in rows]
        lim = (date.today() + timedelta(days=60)).isoformat()
        if filtro == "giacenza":
            rows = [r for r in rows if (r["giacenza"] or 0) > 0]
        elif filtro == "scorta":
            rows = [r for r in rows if r["giacenza"] < (r["scorta_minima"] or 0)]
        elif filtro == "scadenza":
            rows = [r for r in rows if r["prossima_scadenza"] and r["prossima_scadenza"] <= lim]
        elif filtro == "pericolose":
            rows = [r for r in rows if r["pericolosa"] or r["stupefacente"]]
        return render_template("app/sostanze.html", rows=rows, qtxt=qtxt, filtro=filtro, lim=lim)

    def salva_sostanza_form(sid=None):
        f = request.form
        nome = (f.get("nome") or "").strip()
        if not nome:
            flash("Il nome è obbligatorio.", "errore")
            return None
        import schema_avvisi_stampa as _SA
        cat_av = (f.get("avvertenza_cat") or "").strip()
        if cat_av not in _SA.AVVERTENZE_TAB19:
            cat_av = ""   # categoria non valida → nessuna avvertenza per categoria
        vals = (nome, f.get("cas") or None, parse_float(f.get("prezzo_grammo"), 0), f.get("unita") if f.get("unita") in ("g", "ml") else "g",
                parse_float(f.get("densita"), 1) or 1, 1 if f.get("pericolosa") else 0, f.get("stupefacente") or None,
                1 if f.get("dopante") else 0, parse_float(f.get("scorta_minima"), 0), f.get("ruolo_tipico") or "attivo",
                f.get("note") or None, cat_av)
        if sid and g.user["ruolo"] != "titolare":
            # la lista dopanti (che blocca la stampa senza frase doping) la gestisce solo il titolare (Avvisi):
            # gli altri ruoli possono segnare una sostanza come dopante, non togliere il segno
            prima = db.q("SELECT dopante FROM sostanze WHERE id=? AND farmacia_id=?", (sid, fid()), one=True)
            if prima and prima["dopante"] and not vals[7]:
                vals = vals[:7] + (1,) + vals[8:]
                flash("Solo il titolare può togliere una sostanza dalla lista dei dopanti.", "errore")
        if sid:
            db.ex("UPDATE sostanze SET nome=?, cas=?, prezzo_grammo=?, unita=?, densita=?, pericolosa=?, stupefacente=?, dopante=?, "
                  "scorta_minima=?, ruolo_tipico=?, note=?, avvertenza_cat=?, fonte='manuale', updated_at=? WHERE id=? AND farmacia_id=?",
                  vals + (db.now_iso(), sid, fid()))
            db.audit(fid(), g.user["id"], "sostanza modificata", "sostanza", sid, {"nome": nome, "prezzo": vals[2]})
            return sid
        sid = db.ex("INSERT INTO sostanze (nome, cas, prezzo_grammo, unita, densita, pericolosa, stupefacente, dopante, scorta_minima, "
                    "ruolo_tipico, note, avvertenza_cat, fonte, farmacia_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'manuale',?)", vals + (fid(),))
        # nuova sostanza manuale: il suo nome entra nel catalogo nazionale (community, senza prezzo privato).
        # Prima dell'audit, così il commit dell'audit rende persistente anche l'upsert del catalogo.
        catalogo_upsert(nome, fonte="community")
        db.audit(fid(), g.user["id"], "sostanza creata", "sostanza", sid, {"nome": nome})
        return sid

    @app.route("/app/sostanze/nuova", methods=["GET", "POST"])
    @login_required
    def nuova_sostanza():
        if request.method == "POST":
            sid = salva_sostanza_form()
            if sid:
                flash("Sostanza aggiunta.", "ok")
                return redirect(url_for("sostanza", sid=sid))
        import schema_avvisi_stampa as _SA
        cat_av = [(k, v[0]) for k, v in _SA.AVVERTENZE_TAB19.items()]
        return render_template("app/sostanza.html", s=None, lotti=[], movimenti=[], cat_avvertenze=cat_av)

    @app.route("/app/sostanze/<int:sid>", methods=["GET", "POST"])
    @login_required
    def sostanza(sid):
        s = db.q("SELECT * FROM sostanze WHERE id=? AND farmacia_id=?", (sid, fid()), one=True)
        if not s:
            abort(404)
        if request.method == "POST":
            if salva_sostanza_form(sid):
                flash("Sostanza aggiornata.", "ok")
            return redirect(url_for("sostanza", sid=sid))
        lotti = db.q("SELECT * FROM lotti WHERE sostanza_id=? ORDER BY scadenza IS NULL, scadenza", (sid,))
        movimenti = db.q("SELECT c.*, p.numero, p.anno, p.nome pnome, p.data_preparazione, p.id pid FROM componenti c "
                         "JOIN preparazioni p ON p.id=c.preparazione_id WHERE c.sostanza_id=? AND p.farmacia_id=? "
                         "ORDER BY p.data_preparazione DESC LIMIT 30", (sid, fid()))
        import schema_avvisi_stampa as _SA
        cat_av = [(k, v[0]) for k, v in _SA.AVVERTENZE_TAB19.items()]
        return render_template("app/sostanza.html", s=s, lotti=lotti, movimenti=movimenti, cat_avvertenze=cat_av)

    @app.post("/app/sostanze/<int:sid>/lotti")
    @login_required
    def carica_lotto(sid):
        s = db.q("SELECT * FROM sostanze WHERE id=? AND farmacia_id=?", (sid, fid()), one=True)
        if not s:
            abort(404)
        f = request.form
        q_ = parse_float(f.get("quantita"))
        if not (f.get("lotto") or "").strip() or not q_ or q_ <= 0:
            flash("Lotto e quantità sono obbligatori.", "errore")
            return redirect(url_for("sostanza", sid=sid))
        lid = db.ex("INSERT INTO lotti (farmacia_id, sostanza_id, lotto, fornitore, scadenza, quantita_iniziale, quantita_residua, "
                    "prezzo_acquisto, certificato) VALUES (?,?,?,?,?,?,?,?,?)",
                    (fid(), sid, f["lotto"].strip(), f.get("fornitore") or None, f.get("scadenza") or None, q_, q_,
                     parse_float(f.get("prezzo_acquisto")), f.get("certificato") or None))
        if f.get("aggiorna_prezzo") and parse_float(f.get("prezzo_acquisto")):
            db.ex("UPDATE sostanze SET prezzo_grammo=?, updated_at=? WHERE id=?",
                  (round(parse_float(f.get("prezzo_acquisto")) / q_, 5), db.now_iso(), sid))
        db.audit(fid(), g.user["id"], "carico lotto", "sostanza", sid, {"lotto": f["lotto"], "quantita": q_, "lotto_id": lid})
        flash(f"Lotto {f['lotto']} caricato: {fmt_num(q_)} {s['unita']}.", "ok")
        return redirect(url_for("sostanza", sid=sid))

    @app.get("/app/lotti/<int:lid>/etichetta")
    @login_required
    def etichetta_lotto(lid):
        l = db.q("SELECT l.*, s.nome, s.cas, s.unita, s.pericolosa, s.stupefacente FROM lotti l JOIN sostanze s ON s.id=l.sostanza_id "
                 "WHERE l.id=? AND l.farmacia_id=?", (lid, fid()), one=True)
        if not l:
            abort(404)
        return render_template("app/etichetta_lotto.html", l=l)

    # ----------------------------------------------------------- catalogo nazionale (globale)
    def _nomi_norm_farmacia() -> set:
        """Insieme dei nomi normalizzati delle sostanze della farmacia corrente (per gia_presente / dedup)."""
        return {schema_catalogo.norm(r["nome"]) for r in db.q("SELECT nome FROM sostanze WHERE farmacia_id=?", (fid(),))}

    @app.get("/api/catalogo")
    @login_required
    def api_catalogo():
        qtxt = (request.args.get("q") or "").strip()
        if len(qtxt) < 2:
            return jsonify({"risultati": []})
        # i metacaratteri LIKE (%, _, \) nel testo digitato vanno trattati come lettere, non come jolly
        safe = schema_catalogo.norm(qtxt).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{safe}%"
        voci = db.q("SELECT id, nome, prezzo_ufficiale, fonte FROM catalogo_sostanze WHERE nome_norm LIKE ? ESCAPE '\\' "
                    "ORDER BY (fonte='ufficiale') DESC, nome_norm LIMIT 30", (like,))
        presenti = _nomi_norm_farmacia()
        out = [{"id": v["id"], "nome": v["nome"], "prezzo_ufficiale": v["prezzo_ufficiale"], "fonte": v["fonte"],
                "gia_presente": schema_catalogo.norm(v["nome"]) in presenti} for v in voci]
        return jsonify({"risultati": out})

    @app.post("/api/catalogo/aggiungi")
    @role_required("titolare", "farmacista")
    def api_catalogo_aggiungi():
        payload = request.get_json(force=True, silent=True) or {}
        try:
            cid = int(payload.get("catalogo_id"))
        except (TypeError, ValueError):
            return jsonify({"errore": "Voce di catalogo non valida"}), 400
        voce = db.q("SELECT id, nome, prezzo_ufficiale, fonte FROM catalogo_sostanze WHERE id=?", (cid,), one=True)
        if not voce:
            return jsonify({"errore": "Voce di catalogo non trovata"}), 404
        nn = schema_catalogo.norm(voce["nome"])
        if nn in _nomi_norm_farmacia():
            return jsonify({"gia_presente": True, "messaggio": f"«{voce['nome']}» è già in archivio."}), 200
        prezzo = voce["prezzo_ufficiale"] if voce["prezzo_ufficiale"] is not None else 0
        # il prezzo del catalogo è un riferimento, non il prezzo reale della farmacia: resta «esempio» da verificare
        sid = db.ex("INSERT INTO sostanze (farmacia_id, nome, prezzo_grammo, unita, fonte, prezzo_stato, prezzo_conferma) "
                    "VALUES (?,?,?,?, 'catalogo', 'esempio', NULL)", (fid(), voce["nome"], prezzo, "g"))
        db.audit(fid(), g.user["id"], "sostanza da catalogo", "sostanza", sid,
                 {"nome": voce["nome"], "catalogo_id": cid, "prezzo_riferimento": prezzo, "fonte": voce["fonte"]})
        return jsonify({"ok": True, "id": sid, "nome": voce["nome"], "prezzo_grammo": prezzo,
                        "da_verificare": True, "messaggio": f"«{voce['nome']}» aggiunta all'archivio."}), 200

    # ----------------------------------------------------------- tariffa
    @app.route("/app/tariffa", methods=["GET", "POST"])
    @login_required
    def tariffa_view():
        if request.method == "POST":
            if g.user["ruolo"] != "titolare":
                flash("Solo il titolare può modificare la tariffa.", "errore")
                return redirect(url_for("tariffa_view"))
            f = request.form
            snap = {"forme": [dict(r) for r in db.q("SELECT * FROM forme WHERE farmacia_id=?", (fid(),))],
                    "supplementi": [dict(r) for r in db.q("SELECT * FROM supplementi WHERE farmacia_id=?", (fid(),))],
                    "parametri": parametri()}
            conn = db.get_db()
            for r in db.q("SELECT id FROM forme WHERE farmacia_id=?", (fid(),)):
                i = r["id"]
                if f.get(f"f{i}_nome") is None:
                    continue
                conn.execute("UPDATE forme SET nome=?, unita=?, quantita_base=?, onorario_base=?, quantita_incremento=?, incremento=?, "
                             "recipiente=?, validita_giorni=? WHERE id=? AND farmacia_id=?",
                             (f[f"f{i}_nome"], f.get(f"f{i}_unita") or "g", parse_float(f.get(f"f{i}_qb"), 0),
                              parse_float(f.get(f"f{i}_ob"), 0), parse_float(f.get(f"f{i}_qi"), 0), parse_float(f.get(f"f{i}_inc"), 0),
                              parse_float(f.get(f"f{i}_rec"), 0), int(parse_float(f.get(f"f{i}_val"), 30)), i, fid()))
            if (f.get("nuova_nome") or "").strip():
                conn.execute("INSERT INTO forme (farmacia_id, codice, nome, unita, quantita_base, onorario_base, quantita_incremento, incremento, recipiente) "
                             "VALUES (?,?,?,?,?,?,?,?,?)", (fid(), (f.get("nuova_codice") or f["nuova_nome"][:3]).upper(), f["nuova_nome"].strip(),
                                                            f.get("nuova_unita") or "g", parse_float(f.get("nuova_qb"), 100),
                                                            parse_float(f.get("nuova_ob"), 0), parse_float(f.get("nuova_qi"), 0),
                                                            parse_float(f.get("nuova_inc"), 0), parse_float(f.get("nuova_rec"), 0)))
            for r in db.q("SELECT id FROM supplementi WHERE farmacia_id=?", (fid(),)):
                i = r["id"]
                if f.get(f"s{i}_imp") is not None:
                    conn.execute("UPDATE supplementi SET descrizione=?, importo=? WHERE id=? AND farmacia_id=?",
                                 (f.get(f"s{i}_desc"), parse_float(f.get(f"s{i}_imp"), 0), i, fid()))
            for k in ("iva", "iva_inclusa", "arrotondamento", "ricarico_sostanze", "numero_iniziale", "motore_tariffa"):
                if k in f:
                    val = f.get(k)
                    if k == "motore_tariffa" and val not in ("classico", "tn2017"):
                        val = "classico"
                    conn.execute("INSERT INTO parametri (farmacia_id, chiave, valore) VALUES (?,?,?) "
                                 "ON CONFLICT(farmacia_id, chiave) DO UPDATE SET valore=excluded.valore", (fid(), k, val))
            if f.get("verificata"):
                conn.execute("UPDATE parametri SET valore='0' WHERE farmacia_id=? AND chiave='dati_demo'", (fid(),))
                # «Ho verificato i valori»: onorari e supplementi non sono più di esempio (Configurazione prezzi)
                for tab in ("forme", "supplementi"):
                    conn.execute(f"UPDATE {tab} SET prezzo_stato='confermato', prezzo_conferma=? WHERE farmacia_id=? "
                                 "AND prezzo_stato='esempio'", (db.now_iso(), fid()))
            conn.execute("INSERT INTO versioni_dati (farmacia_id, tipo, versione, fonte, note, snapshot_json, operatore_id) VALUES (?,?,?,?,?,?,?)",
                         (fid(), "tariffa", datetime.now().strftime("%Y.%m.%d-%H%M"), "Modifica manuale", f.get("nota_versione") or None,
                          json.dumps(snap), g.user["id"]))
            conn.commit()
            db.audit(fid(), g.user["id"], "tariffa aggiornata", "tariffa")
            flash("Tariffa salvata. La versione precedente è nello storico.", "ok")
            return redirect(url_for("tariffa_view"))
        forme_rows = db.q("SELECT * FROM forme WHERE farmacia_id=? ORDER BY nome", (fid(),))
        supp_rows = db.q("SELECT * FROM supplementi WHERE farmacia_id=?", (fid(),))
        return render_template("app/tariffa.html", forme=forme_rows, supplementi=supp_rows, par=parametri(),
                               n_esempio_tariffa=sum(1 for r in list(forme_rows) + list(supp_rows) if r.get("prezzo_stato") == "esempio"),
                               versioni=db.q("SELECT v.*, u.nome operatore FROM versioni_dati v LEFT JOIN utenti u ON u.id=v.operatore_id "
                                             "WHERE v.farmacia_id=? ORDER BY v.id DESC LIMIT 20", (fid(),)))

    @app.post("/app/versioni/<int:vid>/ripristina")
    @role_required("titolare")
    def ripristina_versione(vid):
        v = db.q("SELECT * FROM versioni_dati WHERE id=? AND farmacia_id=?", (vid, fid()), one=True)
        if not v or not v["snapshot_json"]:
            abort(404)
        snap = json.loads(v["snapshot_json"])
        conn = db.get_db()
        if v["tipo"] == "tariffa":
            for fr in snap.get("forme", []):
                conn.execute("UPDATE forme SET nome=?, unita=?, quantita_base=?, onorario_base=?, quantita_incremento=?, incremento=?, recipiente=?, "
                             "validita_giorni=? WHERE id=? AND farmacia_id=?", (fr["nome"], fr["unita"], fr["quantita_base"], fr["onorario_base"],
                                                                              fr["quantita_incremento"], fr["incremento"], fr["recipiente"],
                                                                              fr["validita_giorni"], fr["id"], fid()))
            for s in snap.get("supplementi", []):
                conn.execute("UPDATE supplementi SET descrizione=?, importo=? WHERE id=? AND farmacia_id=?",
                             (s["descrizione"], s["importo"], s["id"], fid()))
            for k, val in snap.get("parametri", {}).items():
                conn.execute("INSERT INTO parametri (farmacia_id, chiave, valore) VALUES (?,?,?) ON CONFLICT(farmacia_id, chiave) "
                             "DO UPDATE SET valore=excluded.valore", (fid(), k, val))
        elif v["tipo"] == "sostanze":
            for s in snap.get("sostanze", []):
                conn.execute("UPDATE sostanze SET prezzo_grammo=?, pericolosa=?, stupefacente=? WHERE id=? AND farmacia_id=?",
                             (s["prezzo_grammo"], s["pericolosa"], s["stupefacente"], s["id"], fid()))
        elif v["tipo"] == "bundle":
            # annulla un'importazione da pacchetto: rimuove le righe inserite (id oltre il massimo prima dell'import)
            mx = snap.get("max", {})
            for tab in ("preparazioni", "lotti", "contenitori", "pazienti", "medici", "forme", "sostanze"):
                conn.execute(f"DELETE FROM {tab} WHERE farmacia_id=? AND id>?", (fid(), mx.get(tab, 0)))
            if "dati_demo" in snap:
                conn.execute("INSERT INTO parametri (farmacia_id, chiave, valore) VALUES (?, 'dati_demo', ?) "
                             "ON CONFLICT(farmacia_id, chiave) DO UPDATE SET valore=excluded.valore", (fid(), snap["dati_demo"]))
        conn.commit()
        db.audit(fid(), g.user["id"], "ripristino versione", v["tipo"], vid, {"versione": v["versione"]})
        flash(f"Ripristinata la versione {v['versione']}.", "ok")
        return redirect(request.referrer or url_for("tariffa_view"))

    # ----------------------------------------------------------- import / aggiornamenti
    @app.get("/app/import")
    @login_required
    def import_view():
        jobs = db.q("SELECT j.*, u.nome operatore FROM import_jobs j LEFT JOIN utenti u ON u.id=j.operatore_id "
                    "WHERE j.farmacia_id=? ORDER BY j.id DESC LIMIT 10", (fid(),))
        return render_template("app/import.html", jobs=jobs, campi=importer.TARGET_FIELDS, required=importer.REQUIRED,
                               modo=request.args.get("modo") or "preparazioni")

    @app.get("/app/import/strumento-migrazione.zip")
    @login_required
    def strumento_migrazione():
        # Strumento di migrazione (BETA, in validazione): dumper Firebird→zip di CSV da eseguire sul PC del gestionale.
        root = os.path.dirname(os.path.abspath(__file__))
        # Se è presente l'eseguibile Windows compilato, servilo (doppio clic, nessuna installazione).
        exe = os.path.join(root, "static", "download", "migrazione-giulbe.exe")
        if os.path.exists(exe):
            with open(exe, "rb") as fh:
                data = fh.read()
            return Response(data, mimetype="application/vnd.microsoft.portable-executable",
                            headers={"Content-Disposition": "attachment; filename=migrazione-giulbe.exe"})
        base = os.path.join(root, "strumento-migrazione")
        wanted = ["dump_magistra.py", "README-cliente.txt", "COME-COSTRUIRE-EXE.md"]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name in wanted:
                p = os.path.join(base, name)
                if os.path.exists(p):
                    with open(p, "rb") as fh:
                        z.writestr(f"strumento-migrazione-giulbe/{name}", fh.read())
        return Response(buf.getvalue(), mimetype="application/zip",
                        headers={"Content-Disposition": "attachment; filename=strumento-migrazione-giulbe.zip"})

    @app.get("/app/aggiornamenti")
    @login_required
    def aggiornamenti():
        versioni = db.q("SELECT v.*, u.nome operatore FROM versioni_dati v LEFT JOIN utenti u ON u.id=v.operatore_id "
                        "WHERE v.farmacia_id=? ORDER BY v.id DESC LIMIT 30", (fid(),))
        return render_template("app/aggiornamenti.html", versioni=versioni, par=parametri())

    @app.get("/app/aggiornamenti/modello.csv")
    @login_required
    def modello_listino():
        out = io.StringIO()
        w = csv.writer(out, delimiter=";")
        w.writerow(["Nome sostanza", "CAS", "Prezzo €/g", "Unità", "Fornitore", "Pericolosa (sì/no)", "Tabella stupefacenti"])
        for s in db.q("SELECT * FROM sostanze WHERE farmacia_id=? ORDER BY nome", (fid(),)):
            w.writerow([s["nome"], s["cas"] or "", fmt_num(s["prezzo_grammo"]), s["unita"], "", "sì" if s["pericolosa"] else "no",
                        s["stupefacente"] or ""])
        return Response("﻿" + out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=listino-sostanze.csv"})

    @app.post("/api/import/analizza")
    @login_required
    def api_import_analizza():
        f = request.files.get("file")
        kind = request.form.get("kind") or "preparazioni"
        if kind not in importer.TARGET_FIELDS:
            return jsonify({"errore": "Tipo di import non valido"}), 400
        if not f or not f.filename:
            return jsonify({"errore": "Seleziona un file CSV o Excel"}), 400
        data = f.read()
        try:
            headers, rows = importer.read_table(data, f.filename)
        except ValueError as e:
            return jsonify({"errore": str(e)}), 422
        if not headers:
            return jsonify({"errore": "Il file non contiene intestazioni di colonna"}), 422
        token = uuid.uuid4().hex
        with open(os.path.join(app.config["TMP_DIR"], f"{fid()}_{token}.bin"), "wb") as out:
            out.write(data)
        # il cookie di sessione ha un limite (~4 KB): si tengono solo gli ultimi file analizzati
        session["imports"] = dict(list({**session.get("imports", {}), token: f.filename[:120]}.items())[-5:])
        return jsonify({"token": token, "filename": f.filename, "headers": headers, "totale": len(rows),
                        "anteprima": rows[:8], "sorgente": importer.detect_source(headers),
                        "mapping": importer.suggest_mapping(headers, kind), "kind": kind})

    def _carica_import(token: str):
        if not re.fullmatch(r"[0-9a-f]{32}", token or "") or token not in session.get("imports", {}):
            return None, None
        path = os.path.join(app.config["TMP_DIR"], f"{fid()}_{token}.bin")
        if not os.path.exists(path):
            return None, None
        with open(path, "rb") as fh:
            return fh.read(), session["imports"][token]

    @app.post("/api/import/anteprima")
    @login_required
    def api_import_anteprima():
        p = request.get_json(force=True) or {}
        data, filename = _carica_import(p.get("token"))
        if data is None:
            return jsonify({"errore": "File scaduto: ricaricalo"}), 410
        kind = p.get("kind") or "preparazioni"
        if kind not in importer.TARGET_FIELDS:
            return jsonify({"errore": "Tipo di import non valido"}), 400
        _, rows = importer.read_table(data, filename)
        norm = importer.normalize(rows, p.get("mapping") or {}, kind)
        esistenti = chiavi_esistenti(kind)
        dup = sum(1 for r in norm["rows"] if importer.dedupe_key(r, kind) in esistenti)
        return jsonify({"righe": norm["rows"][:12], "errori": norm["errors"][:50], "n_errori": len(norm["errors"]),
                        "scartate": norm["skipped"], "valide": len(norm["rows"]), "duplicati": dup})

    def chiavi_esistenti(kind: str) -> set:
        if kind == "preparazioni":
            # le preparazioni già nel registro si confrontano per data+nome+paziente, non per numero:
            # una riga importata con lo stesso numero è un'altra preparazione e va rinumerata, non scartata
            return {importer.dedupe_key({"anno": None, "numero": None, "data": r["data_preparazione"], "nome": r["nome"],
                                         "paziente": r["paziente"]}, kind)
                    for r in db.q("SELECT anno, numero, data_preparazione, nome, paziente FROM preparazioni WHERE farmacia_id=?", (fid(),))} | \
                {r["chiave_import"] for r in db.q("SELECT chiave_import FROM preparazioni WHERE farmacia_id=? AND chiave_import IS NOT NULL", (fid(),))}
        if kind == "onorari":
            return {importer.dedupe_key({"codice": r["codice"], "nome": r["nome"]}, kind)
                    for r in db.q("SELECT codice, nome FROM forme WHERE farmacia_id=?", (fid(),))}
        if kind == "contenitori":
            return {importer.dedupe_key({"nome": r["nome"], "capienza": r["capacita"]}, kind)
                    for r in db.q("SELECT nome, capacita FROM contenitori WHERE farmacia_id=?", (fid(),))}
        if kind == "pazienti":
            return {importer.dedupe_key({"codice_fiscale": r["codice_fiscale"], "nome": r["nome"]}, kind)
                    for r in db.q("SELECT nome, codice_fiscale FROM pazienti WHERE farmacia_id=?", (fid(),))}
        if kind == "medici":
            return {importer.dedupe_key({"albo": r["iscrizione"], "nome": r["nome"]}, kind)
                    for r in db.q("SELECT nome, iscrizione FROM medici WHERE farmacia_id=?", (fid(),))}
        if kind == "lotti":
            keys = set()
            for r in db.q("SELECT s.nome, s.cas, l.lotto FROM lotti l JOIN sostanze s ON s.id=l.sostanza_id WHERE l.farmacia_id=?", (fid(),)):
                keys.add(importer.dedupe_key({"sostanza": r["nome"], "lotto": r["lotto"]}, kind))
                if r["cas"]:
                    keys.add(importer.dedupe_key({"sostanza": r["cas"], "lotto": r["lotto"]}, kind))
            return keys
        keys = set()
        for r in db.q("SELECT s.nome, s.cas, l.lotto FROM sostanze s LEFT JOIN lotti l ON l.sostanza_id=s.id WHERE s.farmacia_id=?", (fid(),)):
            keys.add(importer.dedupe_key({"nome": r["nome"], "cas": r["cas"], "lotto": r["lotto"]}, kind))
            keys.add(importer.dedupe_key({"nome": r["nome"], "cas": r["cas"], "lotto": None}, kind))
        return keys

    @app.post("/api/import/esegui")
    @login_required
    def api_import_esegui():
        p = request.get_json(force=True) or {}
        data, filename = _carica_import(p.get("token"))
        if data is None:
            return jsonify({"errore": "File scaduto: ricaricalo"}), 410
        kind = p.get("kind") or "preparazioni"
        if kind not in importer.TARGET_FIELDS:
            return jsonify({"errore": "Tipo di import non valido"}), 400
        if g.user["ruolo"] not in RUOLI_IMPORT[kind]:
            return jsonify({"errore": "Questo tipo di dati può importarlo solo il titolare"}), 403
        mapping = p.get("mapping") or {}
        for req in importer.REQUIRED[kind]:
            if not mapping.get(req):
                return jsonify({"errore": f"Associa una colonna al campo obbligatorio «{req}»"}), 422
        _, rows = importer.read_table(data, filename)
        norm = importer.normalize(rows, mapping, kind)
        sorgente = p.get("sorgente") or "generico"
        modalita = p.get("modalita") or "listino"
        if kind == "preparazioni":
            res = importa_preparazioni(norm["rows"], sorgente)
        elif kind == "sostanze":
            res = importa_sostanze(norm["rows"], modalita, filename)
        else:
            res = IMPORT_EXECUTORS[kind](norm["rows"], sorgente)
        db.ex("INSERT INTO import_jobs (farmacia_id, tipo, sorgente, filename, righe, importate, duplicati, scartate, operatore_id) "
              "VALUES (?,?,?,?,?,?,?,?,?)", (fid(), kind, sorgente, filename, len(rows), res["importate"], res["duplicati"],
                                             norm["skipped"], g.user["id"]))
        db.audit(fid(), g.user["id"], f"import {kind}", "import", None, {"file": filename, **res})
        try:
            os.remove(os.path.join(app.config["TMP_DIR"], f"{fid()}_{p['token']}.bin"))
        except OSError:
            pass
        session["imports"] = {k: v for k, v in session.get("imports", {}).items() if k != p["token"]}
        return jsonify({**res, "scartate": norm["skipped"]})

    def importa_preparazioni(rows: list[dict], sorgente: str) -> dict:
        conn = db.get_db()
        idx = sostanze_index()
        forme = {r["nome"].lower(): dict(r) for r in db.q("SELECT * FROM forme WHERE farmacia_id=?", (fid(),))}
        esistenti = chiavi_esistenti("preparazioni")
        imp = dup = 0
        senza_numero = 0
        for r in rows:
            key = importer.dedupe_key(r, "preparazioni")
            if key in esistenti:
                dup += 1
                continue
            esistenti.add(key)
            dprep = r.get("data") or date.today().isoformat()
            anno = int(r.get("anno") or dprep[:4])
            numero = r.get("numero")
            note = r.get("note") or ""
            if not isinstance(numero, int) or conn.execute(
                    "SELECT 1 FROM preparazioni WHERE farmacia_id=? AND anno=? AND numero=?", (fid(), anno, numero)).fetchone():
                if numero not in (None, ""):
                    note = (note + f" · N. originale: {numero}").strip(" ·")
                r_ = conn.execute("SELECT MAX(numero) m FROM preparazioni WHERE farmacia_id=? AND anno=?", (fid(), anno)).fetchone()
                numero = (r_["m"] or 0) + 1
                senza_numero += 1
            forma_txt = (r.get("forma") or "").strip()
            forma = forme.get(forma_txt.lower()) or next((v for k, v in forme.items() if forma_txt and forma_txt.lower() in k), None)
            prezzo = r.get("prezzo")
            cur = conn.execute(
                "INSERT INTO preparazioni (farmacia_id, numero, anno, tipo, nome, forma_id, forma_nome, quantita, unita, paziente, medico, "
                "posologia, data_preparazione, scadenza, prezzo_json, prezzo_totale, operatore_id, note, origine, chiave_import, stato) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'consegnata')",
                (fid(), numero, anno, r.get("tipo") or "magistrale", r["nome"], forma["id"] if forma else None,
                 forma["nome"] if forma else forma_txt or None, r.get("quantita"), r.get("unita"), r.get("paziente"), r.get("medico"),
                 r.get("posologia"), dprep, r.get("scadenza"), json.dumps({"totale": prezzo, "importato": True}), prezzo,
                 g.user["id"], note or None, f"import:{sorgente}", key))
            pid = cur.lastrowid
            for i, c in enumerate(r.get("componenti") or []):
                s = idx.get((c.get("sostanza") or "").lower())
                conn.execute("INSERT INTO componenti (preparazione_id, sostanza_id, nome, quantita, unita, qb, ordine, scarichi_json) "
                             "VALUES (?,?,?,?,?,?,?, '[]')", (pid, s["id"] if s else None, c.get("sostanza"),
                                                              None if c.get("qb") else c.get("quantita"), c.get("unita") or "g",
                                                              1 if c.get("qb") else 0, i))
            p = conn.execute("SELECT * FROM preparazioni WHERE id=?", (pid,)).fetchone()
            dati = build_label_data(p, [dict(x) for x in conn.execute("SELECT * FROM componenti WHERE preparazione_id=? ORDER BY ordine", (pid,))],
                                    farmacia_row(), None)
            conn.execute("INSERT INTO etichette (preparazione_id, revisione, template_id, dati_json, motivo, operatore_id) VALUES (?,?,?,?,?,?)",
                         (pid, 1, template_per_utente()[0]["id"], json.dumps(dati, ensure_ascii=False),
                          f"Importata da {sorgente}", g.user["id"]))
            imp += 1
        conn.commit()
        return {"importate": imp, "duplicati": dup, "rinumerate": senza_numero}

    def importa_sostanze(rows: list[dict], modalita: str, filename: str, fonte: str | None = None) -> dict:
        conn = db.get_db()
        fonte_val = fonte or f"listino:{filename}"
        snap = {"sostanze": [dict(r) for r in db.q("SELECT id, prezzo_grammo, pericolosa, stupefacente FROM sostanze WHERE farmacia_id=?", (fid(),))]}
        by_name = {r["nome"].lower(): dict(r) for r in db.q("SELECT * FROM sostanze WHERE farmacia_id=?", (fid(),))}
        by_cas = {r["cas"]: dict(r) for r in db.q("SELECT * FROM sostanze WHERE farmacia_id=? AND cas IS NOT NULL", (fid(),))}
        nuove = agg = dup = lotti = 0
        for r in rows:
            # il catalogo nazionale cresce: entra solo il NOME (fonte community, senza prezzo privato)
            catalogo_upsert(r.get("nome") or "", fonte="community")
            s = (by_cas.get(r.get("cas")) if r.get("cas") else None) or by_name.get(r["nome"].lower())
            if s:
                changes = {}
                if r.get("prezzo_grammo") is not None and abs((s["prezzo_grammo"] or 0) - r["prezzo_grammo"]) > 1e-9:
                    changes["prezzo_grammo"] = r["prezzo_grammo"]
                if r.get("densita") is not None and abs((s["densita"] if s.get("densita") is not None else 1) - r["densita"]) > 1e-9:
                    changes["densita"] = r["densita"]
                if r.get("pericolosa") is not None and bool(s["pericolosa"]) != bool(r["pericolosa"]):
                    changes["pericolosa"] = 1 if r["pericolosa"] else 0
                if r.get("stupefacente"):
                    changes["stupefacente"] = r["stupefacente"]
                if r.get("cas") and not s["cas"]:
                    changes["cas"] = r["cas"]
                # un prezzo importato è un prezzo reale della farmacia: non più «esempio»
                prezzo_reale = r.get("prezzo_grammo") is not None
                if changes or prezzo_reale:
                    sets = [f"{k}=?" for k in changes]
                    params = list(changes.values())
                    if prezzo_reale:
                        sets += ["prezzo_stato='confermato'", "prezzo_conferma=?"]
                        params.append(db.now_iso())
                    conn.execute(f"UPDATE sostanze SET {', '.join(sets)}, fonte=?, updated_at=? WHERE id=?",
                                 params + [fonte_val, db.now_iso(), s["id"]])
                    if changes:
                        agg += 1
                    else:
                        dup += 1
                else:
                    dup += 1
                sid = s["id"]
            else:
                cur = conn.execute("INSERT INTO sostanze (farmacia_id, nome, cas, prezzo_grammo, unita, densita, pericolosa, stupefacente, fonte, prezzo_stato, prezzo_conferma) "
                                   "VALUES (?,?,?,?,?,?,?,?,?,'confermato',?)", (fid(), r["nome"], r.get("cas"), r.get("prezzo_grammo") or 0,
                                                                r.get("unita") or "g", r.get("densita") if r.get("densita") is not None else 1,
                                                                1 if r.get("pericolosa") else 0, r.get("stupefacente"), fonte_val, db.now_iso()))
                sid = cur.lastrowid
                by_name[r["nome"].lower()] = {"id": sid, "nome": r["nome"], "cas": r.get("cas"), "prezzo_grammo": r.get("prezzo_grammo") or 0,
                                              "pericolosa": 0}
                nuove += 1
            if modalita == "magazzino" and r.get("lotto") and r.get("quantita"):
                if not conn.execute("SELECT 1 FROM lotti WHERE sostanza_id=? AND lotto=?", (sid, r["lotto"])).fetchone():
                    # come il carico manuale: importato da un farmacista = accettato; da un collaboratore resta in quarantena
                    # (altrimenti il lotto sarebbe subito scaricabile senza accettazione)
                    farmacista = g.user["ruolo"] in ("titolare", "farmacista")
                    conn.execute("INSERT INTO lotti (farmacia_id, sostanza_id, lotto, fornitore, scadenza, quantita_iniziale, quantita_residua, "
                                 "stato, esito, controlli, data_accettazione, operatore_accettazione) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (fid(), sid, r["lotto"], r.get("fornitore"), r.get("scadenza_lotto"), r["quantita"], r["quantita"],
                                  "A" if farmacista else "Q", "conforme" if farmacista else None,
                                  f"Importato da {filename}" if farmacista else None,
                                  date.today().isoformat() if farmacista else None, g.user["nome"] if farmacista else None))
                    lotti += 1
        conn.execute("INSERT INTO versioni_dati (farmacia_id, tipo, versione, fonte, righe, nuove, aggiornate, snapshot_json, operatore_id) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", (fid(), "sostanze", datetime.now().strftime("%Y.%m.%d-%H%M"), filename, len(rows),
                                                    nuove, agg, json.dumps(snap), g.user["id"]))
        conn.commit()
        return {"importate": nuove + agg, "nuove": nuove, "aggiornate": agg, "duplicati": dup, "lotti": lotti}

    def importa_onorari(rows: list[dict], sorgente: str) -> dict:
        conn = db.get_db()
        snap = {"forme": [dict(r) for r in db.q("SELECT id, nome, unita, quantita_base, onorario_base, quantita_incremento, "
                                                "incremento, recipiente, validita_giorni FROM forme WHERE farmacia_id=?", (fid(),))],
                "parametri": {"dati_demo": parametri().get("dati_demo", "1")}}
        by_cod, by_nome = {}, {}
        for r in db.q("SELECT * FROM forme WHERE farmacia_id=?", (fid(),)):
            if r["codice"]:
                by_cod[r["codice"].upper()] = dict(r)
            by_nome[r["nome"].lower()] = dict(r)
        nuove = agg = dup = 0
        seen: set = set()
        for r in rows:
            key = importer.dedupe_key(r, "onorari")
            if key in seen:
                dup += 1
                continue
            seen.add(key)
            nome = r["nome"]
            codice = (r.get("codice") or "").strip().upper() or nome[:3].upper()
            vals = (nome, r.get("unita") or "g",
                    r.get("quantita_base") if r.get("quantita_base") is not None else 100,
                    r.get("onorario_base") or 0, r.get("quantita_incremento") or 0, r.get("incremento") or 0,
                    r.get("recipiente") or 0, int(r["validita_giorni"]) if r.get("validita_giorni") is not None else 30,
                    r.get("uso") or "esterno")
            existing = by_cod.get(codice) or by_nome.get(nome.lower())
            if existing:
                conn.execute("UPDATE forme SET nome=?, unita=?, quantita_base=?, onorario_base=?, quantita_incremento=?, incremento=?, "
                             "recipiente=?, validita_giorni=?, uso=?, prezzo_stato='confermato', prezzo_conferma=? WHERE id=? AND farmacia_id=?",
                             vals + (db.now_iso(), existing["id"], fid()))
                agg += 1
            else:
                cur = conn.execute("INSERT INTO forme (farmacia_id, codice, nome, unita, quantita_base, onorario_base, quantita_incremento, "
                                   "incremento, recipiente, validita_giorni, uso, prezzo_stato, prezzo_conferma) "
                                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,'confermato',?)", (fid(), codice) + vals + (db.now_iso(),))
                by_cod[codice] = by_nome[nome.lower()] = {"id": cur.lastrowid}
                nuove += 1
        # onorari reali del titolare: la tariffa non è più dimostrativa (toglie il banner «valori di esempio»)
        conn.execute("INSERT INTO parametri (farmacia_id, chiave, valore) VALUES (?, 'dati_demo', '0') "
                     "ON CONFLICT(farmacia_id, chiave) DO UPDATE SET valore='0'", (fid(),))
        conn.execute("INSERT INTO versioni_dati (farmacia_id, tipo, versione, fonte, righe, nuove, aggiornate, snapshot_json, operatore_id) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", (fid(), "tariffa", datetime.now().strftime("%Y.%m.%d-%H%M"), f"import:{sorgente}",
                                                    len(rows), nuove, agg, json.dumps(snap), g.user["id"]))
        conn.commit()
        return {"importate": nuove + agg, "nuove": nuove, "aggiornate": agg, "duplicati": dup}

    def importa_contenitori(rows: list[dict], sorgente: str) -> dict:
        conn = db.get_db()
        esistenti = {importer.dedupe_key({"nome": r["nome"], "capienza": r["capacita"]}, "contenitori"): dict(r)
                     for r in db.q("SELECT * FROM contenitori WHERE farmacia_id=?", (fid(),))}
        nuove = agg = dup = 0
        seen: set = set()
        for r in rows:
            key = importer.dedupe_key(r, "contenitori")
            if key in seen:
                dup += 1
                continue
            seen.add(key)
            prezzo = r.get("prezzo")
            existing = esistenti.get(key)
            if existing:
                if prezzo is not None:
                    conn.execute("UPDATE contenitori SET tipo=?, capacita=?, unita_capacita=?, prezzo=?, "
                                 "fornitore=COALESCE(?, fornitore), prezzo_stato='confermato', prezzo_conferma=? WHERE id=? AND farmacia_id=?",
                                 (r.get("tipo") or existing["tipo"], r.get("capienza"), r.get("unita") or existing["unita_capacita"],
                                  prezzo, r.get("fornitore"), db.now_iso(), existing["id"], fid()))
                    agg += 1
                else:
                    dup += 1
            else:
                cur = conn.execute("INSERT INTO contenitori (farmacia_id, nome, tipo, capacita, unita_capacita, prezzo, fornitore, "
                                   "prezzo_stato, prezzo_conferma) VALUES (?,?,?,?,?,?,?,'confermato',?)",
                                   (fid(), r["nome"], r.get("tipo") or "vasetto", r.get("capienza"), r.get("unita") or "ml",
                                    prezzo or 0, r.get("fornitore"), db.now_iso()))
                esistenti[key] = {"id": cur.lastrowid, "tipo": r.get("tipo") or "vasetto", "unita_capacita": r.get("unita") or "ml"}
                nuove += 1
        conn.commit()
        return {"importate": nuove + agg, "nuove": nuove, "aggiornate": agg, "duplicati": dup}

    def importa_pazienti(rows: list[dict], sorgente: str) -> dict:
        conn = db.get_db()
        esistenti = {importer.dedupe_key({"codice_fiscale": r["codice_fiscale"], "nome": r["nome"]}, "pazienti")
                     for r in db.q("SELECT nome, codice_fiscale FROM pazienti WHERE farmacia_id=?", (fid(),))}
        nuove = dup = 0
        for r in rows:
            key = importer.dedupe_key(r, "pazienti")
            if key in esistenti:
                dup += 1
                continue
            esistenti.add(key)
            conn.execute("INSERT INTO pazienti (farmacia_id, nome, codice_fiscale, telefono, email, note) VALUES (?,?,?,?,?,?)",
                         (fid(), r["nome"], r.get("codice_fiscale"), r.get("telefono"), r.get("email"), r.get("note")))
            nuove += 1
        conn.commit()
        return {"importate": nuove, "nuove": nuove, "aggiornate": 0, "duplicati": dup}

    def importa_medici(rows: list[dict], sorgente: str) -> dict:
        conn = db.get_db()
        esistenti = {importer.dedupe_key({"albo": r["iscrizione"], "nome": r["nome"]}, "medici")
                     for r in db.q("SELECT nome, iscrizione FROM medici WHERE farmacia_id=?", (fid(),))}
        nuove = dup = 0
        for r in rows:
            key = importer.dedupe_key(r, "medici")
            if key in esistenti:
                dup += 1
                continue
            esistenti.add(key)
            conn.execute("INSERT INTO medici (farmacia_id, nome, specializzazione, iscrizione, telefono, email) VALUES (?,?,?,?,?,?)",
                         (fid(), r["nome"], r.get("specializzazione"), r.get("albo"), r.get("telefono"), r.get("email")))
            nuove += 1
        conn.commit()
        return {"importate": nuove, "nuove": nuove, "aggiornate": 0, "duplicati": dup}

    def importa_lotti(rows: list[dict], sorgente: str) -> dict:
        conn = db.get_db()
        by_name = {r["nome"].lower(): dict(r) for r in db.q("SELECT * FROM sostanze WHERE farmacia_id=?", (fid(),))}
        by_cas = {r["cas"]: dict(r) for r in db.q("SELECT * FROM sostanze WHERE farmacia_id=? AND cas IS NOT NULL", (fid(),))}
        esistenti = chiavi_esistenti("lotti")
        farmacista = g.user["ruolo"] in ("titolare", "farmacista")
        nuove = dup = senza_sostanza = 0
        mancanti: list = []
        seen: set = set()
        for r in rows:
            ident = (r.get("sostanza") or "").strip()
            s = (by_cas.get(ident) if ident else None) or by_name.get(ident.lower())
            if not s:
                senza_sostanza += 1
                if ident and ident not in mancanti:
                    mancanti.append(ident)
                continue
            key = importer.dedupe_key(r, "lotti")
            if key in esistenti or key in seen:
                dup += 1
                continue
            seen.add(key)
            qta = r.get("quantita") or 0
            conn.execute("INSERT INTO lotti (farmacia_id, sostanza_id, lotto, fornitore, scadenza, quantita_iniziale, quantita_residua, "
                         "stato, esito, controlli, data_accettazione, operatore_accettazione) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (fid(), s["id"], r["lotto"], r.get("fornitore"), r.get("scadenza"), qta, qta,
                          "A" if farmacista else "Q", "conforme" if farmacista else None,
                          f"Importato da {sorgente}" if farmacista else None,
                          date.today().isoformat() if farmacista else None, g.user["nome"] if farmacista else None))
            nuove += 1
        if nuove:
            import schema_magazzino as _sm
            _sm.numera_lotti(conn, fid())
            _sm.aggiorna_stati(conn, fid())
        conn.commit()
        return {"importate": nuove, "nuove": nuove, "aggiornate": 0, "duplicati": dup,
                "senza_sostanza": senza_sostanza, "mancanti": mancanti[:20]}

    # ruoli ammessi per tipo: prezzi/onorari/contenitori solo titolare; anagrafiche/registro anche farmacista
    RUOLI_IMPORT = {"preparazioni": ("titolare", "farmacista"), "pazienti": ("titolare", "farmacista"),
                    "medici": ("titolare", "farmacista"), "lotti": ("titolare", "farmacista"),
                    "sostanze": ("titolare", "farmacista", "collaboratore"), "onorari": ("titolare",),
                    "contenitori": ("titolare",)}
    IMPORT_EXECUTORS = {"onorari": importa_onorari, "contenitori": importa_contenitori, "pazienti": importa_pazienti,
                        "medici": importa_medici, "lotti": importa_lotti}
    # ordine di importazione del pacchetto: prima le sostanze (i lotti vi si agganciano), poi tariffa e anagrafiche
    BUNDLE_ORDINE = ["sostanze", "lotti", "onorari", "contenitori", "pazienti", "medici", "preparazioni"]
    BUNDLE_TABELLE = {"sostanze": "sostanze", "lotti": "lotti", "onorari": "forme", "contenitori": "contenitori",
                      "pazienti": "pazienti", "medici": "medici", "preparazioni": "preparazioni"}

    def _esegui_kind(kind: str, rows: list[dict], sorgente: str, filename: str, modalita: str = "listino") -> dict:
        if kind == "preparazioni":
            return importa_preparazioni(rows, sorgente)
        if kind == "sostanze":
            return importa_sostanze(rows, modalita, filename, fonte=f"import:{sorgente}")
        return IMPORT_EXECUTORS[kind](rows, sorgente)

    @app.post("/api/import/bundle/analizza")
    @role_required("titolare")
    def api_import_bundle_analizza():
        f = request.files.get("file")
        if not f or not f.filename:
            return jsonify({"errore": "Seleziona il pacchetto migrazione-giulbe.zip"}), 400
        data = f.read()
        try:
            entries = importer.read_bundle(data)
        except ValueError as e:
            return jsonify({"errore": str(e)}), 422
        token = uuid.uuid4().hex
        with open(os.path.join(app.config["TMP_DIR"], f"{fid()}_{token}.bin"), "wb") as out:
            out.write(data)
        session["imports"] = dict(list({**session.get("imports", {}), token: f.filename[:120]}.items())[-5:])
        files, totali = [], {}
        for e in entries:
            info = {"filename": e["filename"], "kind": e["kind"], "errore": e["errore"], "totale": len(e["rows"]),
                    "valide": 0, "scartate": 0, "duplicati": 0, "nuove": 0}
            if e["kind"]:
                norm = importer.normalize(e["rows"], e["mapping"], e["kind"])
                esist = chiavi_esistenti(e["kind"])
                dup = sum(1 for r in norm["rows"] if importer.dedupe_key(r, e["kind"]) in esist)
                info.update(valide=len(norm["rows"]), scartate=norm["skipped"], duplicati=dup, nuove=len(norm["rows"]) - dup)
                totali[e["kind"]] = totali.get(e["kind"], 0) + info["nuove"]
            files.append(info)
        return jsonify({"token": token, "filename": f.filename, "files": files, "totali": totali})

    @app.post("/api/import/bundle/esegui")
    @role_required("titolare")
    def api_import_bundle_esegui():
        p = request.get_json(force=True) or {}
        data, filename = _carica_import(p.get("token"))
        if data is None:
            return jsonify({"errore": "Pacchetto scaduto: ricaricalo"}), 410
        try:
            entries = importer.read_bundle(data)
        except ValueError as e:
            return jsonify({"errore": str(e)}), 422
        conn = db.get_db()
        snap = {"max": {}, "dati_demo": parametri().get("dati_demo", "1")}
        for tab in set(BUNDLE_TABELLE.values()):
            row = conn.execute(f"SELECT MAX(id) m FROM {tab} WHERE farmacia_id=?", (fid(),)).fetchone()
            snap["max"][tab] = (row["m"] if row and row["m"] is not None else 0)
        per_kind = {}
        for e in entries:
            if e["kind"]:
                per_kind.setdefault(e["kind"], []).append(e)
        riepilogo, dettaglio = {}, []
        for kind in BUNDLE_ORDINE:
            for e in per_kind.get(kind, []):
                norm = importer.normalize(e["rows"], e["mapping"], kind)
                res = _esegui_kind(kind, norm["rows"], e["sorgente"] or "generico", e["filename"])
                res["scartate"] = norm["skipped"]
                dettaglio.append({"filename": e["filename"], "kind": kind, **res})
                agg = riepilogo.setdefault(kind, {"nuove": 0, "aggiornate": 0, "duplicati": 0})
                agg["nuove"] += res.get("nuove", 0)
                agg["aggiornate"] += res.get("aggiornate", 0)
                agg["duplicati"] += res.get("duplicati", 0)
        tot_nuove = sum(a["nuove"] for a in riepilogo.values())
        vid = db.ex("INSERT INTO versioni_dati (farmacia_id, tipo, versione, fonte, righe, nuove, aggiornate, snapshot_json, operatore_id) "
                    "VALUES (?,?,?,?,?,?,?,?,?)", (fid(), "bundle", datetime.now().strftime("%Y.%m.%d-%H%M"), f"pacchetto:{filename}",
                                                   sum(len(e["rows"]) for e in entries), tot_nuove,
                                                   sum(a["aggiornate"] for a in riepilogo.values()), json.dumps(snap), g.user["id"]))
        db.ex("INSERT INTO import_jobs (farmacia_id, tipo, sorgente, filename, righe, importate, duplicati, scartate, operatore_id) "
              "VALUES (?,?,?,?,?,?,?,?,?)", (fid(), "bundle", "pacchetto", filename, sum(len(e["rows"]) for e in entries), tot_nuove,
                                            sum(a["duplicati"] for a in riepilogo.values()), sum(d.get("scartate", 0) for d in dettaglio), g.user["id"]))
        db.audit(fid(), g.user["id"], "import pacchetto", "import", vid, {"file": filename, "riepilogo": riepilogo})
        try:
            os.remove(os.path.join(app.config["TMP_DIR"], f"{fid()}_{p['token']}.bin"))
        except OSError:
            pass
        session["imports"] = {k: v for k, v in session.get("imports", {}).items() if k != p["token"]}
        return jsonify({"riepilogo": riepilogo, "dettaglio": dettaglio, "versione_id": vid,
                        "non_riconosciuti": [e["filename"] for e in entries if not e["kind"]]})

    # ----------------------------------------------------------- template etichette
    @app.get("/app/etichette")
    @login_required
    def templates_view():
        return render_template("app/templates.html", templates=[dict(t, cfg=json.loads(t["config_json"])) for t in template_per_utente()],
                               campi=CAMPI_ETICHETTA)

    @app.post("/app/etichette/salva")
    @login_required
    def salva_template():
        f = request.form
        tid = f.get("id")
        campi = {k: bool(f.get(f"c_{k}")) for k, _ in CAMPI_ETICHETTA}
        cfg = {"campi": campi, "font_pt": parse_float(f.get("font_pt"), 7.5), "titolo_pt": parse_float(f.get("titolo_pt"), 11),
               "margine_mm": parse_float(f.get("margine_mm"), 3), "colonne": 2 if f.get("colonne") == "2" else 1,
               "accento": f.get("accento") if re.fullmatch(r"#[0-9a-fA-F]{6}", f.get("accento") or "") else "#15171C",
               "bordo": bool(f.get("bordo")), "testo_bambini": (f.get("testo_bambini") or "")[:160] or db.DEFAULT_LABEL_CONFIG["testo_bambini"]}
        prec = None
        if tid:
            r0 = db.q("SELECT config_json FROM template_etichette WHERE id=? AND farmacia_id=?", (tid, fid()), one=True)
            prec = json.loads(r0["config_json"]) if r0 else None
        errore_logo = _stile_etichetta(f, cfg, prec)
        if errore_logo:
            flash(errore_logo, "errore")
        w = min(max(parse_float(f.get("larghezza_mm"), 90), 30), 210)
        h = min(max(parse_float(f.get("altezza_mm"), 60), 20), 297)
        nome = (f.get("nome") or "Etichetta").strip()[:80]
        personale = bool(f.get("personale"))
        if personale and not tid:
            uid = g.user["id"]
        else:
            uid = None
        if tid:
            t = db.q("SELECT * FROM template_etichette WHERE id=? AND farmacia_id=?", (tid, fid()), one=True)
            if not t:
                abort(404)
            if t["utente_id"] is not None and t["utente_id"] != g.user["id"]:
                abort(404)
            uid = t["utente_id"]
            if t["utente_id"] is None and g.user["ruolo"] == "collaboratore":
                flash("Puoi modificare solo i tuoi template personali: salvane una copia.", "errore")
                return redirect(url_for("templates_view"))
            db.ex("UPDATE template_etichette SET nome=?, larghezza_mm=?, altezza_mm=?, config_json=? WHERE id=?",
                  (nome, w, h, json.dumps(cfg), tid))
        else:
            tid = db.ex("INSERT INTO template_etichette (farmacia_id, utente_id, nome, larghezza_mm, altezza_mm, config_json) VALUES (?,?,?,?,?,?)",
                        (fid(), uid, nome, w, h, json.dumps(cfg)))
        if f.get("predefinito") and uid is None:
            db.ex("UPDATE template_etichette SET predefinito=(id=?) WHERE farmacia_id=? AND utente_id IS NULL", (tid, fid()))
        db.audit(fid(), g.user["id"], "template etichetta salvato", "template", int(tid))
        flash("Template salvato.", "ok")
        return redirect(url_for("templates_view", t=tid))

    @app.post("/api/etichette/<int:tid>/posizione")
    @login_required
    def salva_posizione_etichetta(tid):
        # salva formato foglio e offset di posizionamento dell'etichetta sul template (default per le stampe)
        t = db.q("SELECT * FROM template_etichette WHERE id=? AND farmacia_id=?", (tid, fid()), one=True)
        if not t or t["utente_id"] not in (None, g.user["id"]):
            abort(404)
        body = request.get_json(silent=True) or {}
        cfg = json.loads(t["config_json"] or "{}")
        fmt = str(body.get("pagina_formato") or "etichetta").lower()
        cfg["pagina_formato"] = fmt if fmt in ("etichetta", "a4", "a5", "a6") else "etichetta"
        cfg["offset_x_mm"] = round(min(max(parse_float(body.get("offset_x_mm"), 0), 0), 300), 1)
        cfg["offset_y_mm"] = round(min(max(parse_float(body.get("offset_y_mm"), 0), 0), 400), 1)
        db.ex("UPDATE template_etichette SET config_json=? WHERE id=?", (json.dumps(cfg), tid))
        return jsonify({"ok": True, "pagina_formato": cfg["pagina_formato"],
                        "offset_x_mm": cfg["offset_x_mm"], "offset_y_mm": cfg["offset_y_mm"]})

    @app.post("/app/etichette/<int:tid>/duplica")
    @login_required
    def duplica_template(tid):
        t = db.q("SELECT * FROM template_etichette WHERE id=? AND farmacia_id=?", (tid, fid()), one=True)
        if not t or t["utente_id"] not in (None, g.user["id"]):
            abort(404)
        # il collaboratore duplica come modello personale; il titolare/farmacista mantiene la stessa visibilità
        uid = g.user["id"] if (t["utente_id"] is not None or g.user["ruolo"] == "collaboratore") else None
        nuovo = db.ex("INSERT INTO template_etichette (farmacia_id, utente_id, nome, larghezza_mm, altezza_mm, config_json) VALUES (?,?,?,?,?,?)",
                      (fid(), uid, ("Copia di " + t["nome"])[:80], t["larghezza_mm"], t["altezza_mm"], t["config_json"]))
        db.audit(fid(), g.user["id"], "template etichetta duplicato", "template", int(nuovo))
        flash("Modello duplicato: modificalo e salvalo.", "ok")
        return redirect(url_for("templates_view", t=nuovo))

    @app.post("/app/etichette/esempi")
    @login_required
    def esempi_template():
        if g.user["ruolo"] != "titolare":
            flash("Solo il titolare può aggiungere i modelli d'esempio.", "errore")
            return redirect(url_for("templates_view"))
        conn = db.get_db()
        n = db.seed_modelli_stile(conn, fid())
        conn.commit()
        db.audit(fid(), g.user["id"], "modelli etichetta d'esempio aggiunti", "template", None)
        flash(f"Aggiunti {n} modelli d'esempio a colori." if n else "I modelli d'esempio sono già presenti.", "ok")
        return redirect(url_for("templates_view"))

    @app.post("/app/etichette/<int:tid>/elimina")
    @login_required
    def elimina_template(tid):
        t = db.q("SELECT * FROM template_etichette WHERE id=? AND farmacia_id=?", (tid, fid()), one=True)
        if not t:
            abort(404)
        if t["utente_id"] not in (None, g.user["id"]) or (t["utente_id"] is None and g.user["ruolo"] != "titolare"):
            flash("Non puoi eliminare questo template.", "errore")
        elif db.q("SELECT COUNT(*) c FROM template_etichette WHERE farmacia_id=? AND utente_id IS NULL", (fid(),), one=True)["c"] <= 1 and t["utente_id"] is None:
            flash("Serve almeno un template di farmacia.", "errore")
        else:
            db.ex("UPDATE etichette SET template_id=NULL WHERE template_id=?", (tid,))
            db.ex("DELETE FROM template_etichette WHERE id=?", (tid,))
            flash("Template eliminato.", "ok")
        return redirect(url_for("templates_view"))

    # ----------------------------------------------------------- impostazioni / operatori
    @app.route("/app/impostazioni", methods=["GET", "POST"])
    @login_required
    def impostazioni():
        if request.method == "POST":
            if g.user["ruolo"] != "titolare":
                flash("Solo il titolare può modificare i dati della farmacia.", "errore")
                return redirect(url_for("impostazioni"))
            f = request.form
            campi = ("nome", "ragione_sociale", "indirizzo", "cap", "citta", "provincia", "telefono", "email", "piva", "direttore", "codice_asl")
            db.ex(f"UPDATE farmacie SET {', '.join(c + '=?' for c in campi)} WHERE id=?",
                  [(f.get(c) or "").strip() or None for c in campi] + [fid()])
            db.audit(fid(), g.user["id"], "dati farmacia aggiornati", "farmacia", fid())
            flash("Dati della farmacia salvati: compariranno nelle nuove etichette.", "ok")
            return redirect(url_for("impostazioni"))
        return render_template("app/impostazioni.html",
                               utenti=db.q("SELECT * FROM utenti WHERE farmacia_id=? ORDER BY attivo DESC, nome", (fid(),)))

    @app.post("/app/operatori")
    @role_required("titolare")
    def aggiungi_operatore():
        f = request.form
        email = (f.get("email") or "").strip().lower()
        nome = (f.get("nome") or "").strip()
        ruolo = f.get("ruolo") if f.get("ruolo") in ("titolare", "farmacista", "collaboratore") else "farmacista"
        farm = farmacia_row()
        attivi = db.q("SELECT COUNT(*) c FROM utenti WHERE farmacia_id=? AND attivo=1", (fid(),), one=True)["c"]
        limite = ext.PIANI.get(farm["piano"], {}).get("max_operatori", 999)
        if farm["piano"] in ext.PIANI and attivi >= limite:
            flash(f"Il piano {ext.PIANI[farm['piano']]['nome']} include {limite} operatori: passa a Laboratorio per aggiungerne altri.", "errore")
            return redirect(url_for("impostazioni"))
        if not nome or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            flash("Nome ed email validi sono obbligatori.", "errore")
            return redirect(url_for("impostazioni"))
        if db.q("SELECT 1 FROM utenti WHERE email=?", (email,), one=True):
            flash("Questa email è già usata.", "errore")
            return redirect(url_for("impostazioni"))
        pwd = secrets.token_urlsafe(9)
        uid = db.ex("INSERT INTO utenti (farmacia_id, nome, email, password_hash, ruolo, iniziali) VALUES (?,?,?,?,?,?)",
                    (fid(), nome, email, generate_password_hash(pwd), ruolo, "".join(p[0] for p in nome.split()[:2]).upper()))
        db.audit(fid(), g.user["id"], "operatore aggiunto", "utente", uid, {"email": email, "ruolo": ruolo})
        flash(f"Operatore creato. Password temporanea da comunicare: {pwd} (va cambiata al primo accesso dal profilo).", "ok")
        return redirect(url_for("impostazioni"))

    @app.post("/app/operatori/<int:uid>")
    @role_required("titolare")
    def modifica_operatore(uid):
        u = db.q("SELECT * FROM utenti WHERE id=? AND farmacia_id=?", (uid, fid()), one=True)
        if not u:
            abort(404)
        azione = request.form.get("azione")
        if uid == g.user["id"] and azione in ("disattiva", "ruolo"):
            flash("Non puoi disattivare o declassare te stesso.", "errore")
            return redirect(url_for("impostazioni"))
        if azione == "disattiva":
            db.ex("UPDATE utenti SET attivo=0 WHERE id=?", (uid,))
        elif azione == "riattiva":
            farm = farmacia_row()
            attivi = db.q("SELECT COUNT(*) c FROM utenti WHERE farmacia_id=? AND attivo=1", (fid(),), one=True)["c"]
            limite = ext.PIANI.get(farm["piano"], {}).get("max_operatori", 999)
            if not u["attivo"] and farm["piano"] in ext.PIANI and attivi >= limite:
                flash(f"Il piano {ext.PIANI[farm['piano']]['nome']} include {limite} operatori.", "errore")
                return redirect(url_for("impostazioni"))
            db.ex("UPDATE utenti SET attivo=1 WHERE id=?", (uid,))
        elif azione == "ruolo" and request.form.get("ruolo") in ("titolare", "farmacista", "collaboratore"):
            db.ex("UPDATE utenti SET ruolo=? WHERE id=?", (request.form["ruolo"], uid))
        db.audit(fid(), g.user["id"], f"operatore: {azione}", "utente", uid)
        flash("Operatore aggiornato.", "ok")
        return redirect(url_for("impostazioni"))

    @app.route("/app/profilo", methods=["GET", "POST"])
    @login_required
    def profilo():
        if request.method == "POST":
            f = request.form
            if not check_password_hash(g.user["password_hash"], f.get("attuale") or ""):
                flash("La password attuale non è corretta.", "errore")
            elif len(f.get("nuova") or "") < 10 or not re.search(r"\d", f.get("nuova")) or not re.search(r"[A-Za-z]", f.get("nuova")):
                flash("La nuova password deve avere almeno 10 caratteri, con lettere e numeri.", "errore")
            elif f.get("nuova") != f.get("conferma"):
                flash("Le due password non coincidono.", "errore")
            else:
                db.ex("UPDATE utenti SET password_hash=? WHERE id=?", (generate_password_hash(f["nuova"]), g.user["id"]))
                db.audit(fid(), g.user["id"], "password cambiata", "utente", g.user["id"])
                flash("Password aggiornata.", "ok")
            return redirect(url_for("profilo"))
        return render_template("app/profilo.html")

    @app.get("/app/attivita")
    @role_required("titolare")
    def attivita():
        rows = db.q("SELECT a.*, u.nome operatore FROM audit a LEFT JOIN utenti u ON u.id=a.utente_id WHERE a.farmacia_id=? "
                    "ORDER BY a.id DESC LIMIT 300", (fid(),))
        return render_template("app/attivita.html", rows=rows)

    # ----------------------------------------------------------- abbonamento
    @app.get("/app/abbonamento")
    @login_required
    def abbonamento():
        return render_template("app/abbonamento.html", esito=request.args.get("esito"))

    @app.post("/app/abbonamento/checkout")
    @role_required("titolare")
    def checkout():
        piano = request.form.get("piano")
        if piano not in ext.PIANI or ext.PIANI[piano].get("interno"):
            abort(400)
        farm = farmacia_row()
        if not ext.stripe_enabled():
            db.ex("UPDATE farmacie SET piano=?, stato_abbonamento='active' WHERE id=?", (piano, fid()))
            db.audit(fid(), g.user["id"], "abbonamento demo attivato", "farmacia", fid(), {"piano": piano})
            flash(f"Modalità demo: piano {ext.PIANI[piano]['nome']} attivato senza pagamento. Configura Stripe per i pagamenti reali.", "ok")
            return redirect(url_for("abbonamento"))
        try:
            url = ext.stripe_checkout(dict(farm), piano, g.user["email"],
                                      url_for("abbonamento", esito="ok", _external=True),
                                      url_for("abbonamento", esito="annullato", _external=True))
        except RuntimeError as e:
            flash(str(e), "errore")
            return redirect(url_for("abbonamento"))
        return redirect(url, 303)

    @app.post("/app/abbonamento/portale")
    @role_required("titolare")
    def portale():
        farm = farmacia_row()
        if not ext.stripe_enabled() or not farm["stripe_customer_id"]:
            flash("Il portale di fatturazione sarà disponibile dopo il primo pagamento con Stripe.", "errore")
            return redirect(url_for("abbonamento"))
        try:
            return redirect(ext.stripe_portal(farm["stripe_customer_id"], url_for("abbonamento", _external=True)), 303)
        except RuntimeError as e:
            flash(str(e), "errore")
            return redirect(url_for("abbonamento"))

    @app.post("/stripe/webhook")
    def stripe_webhook():
        secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
        try:
            evento = ext.verifica_webhook(request.get_data(), request.headers.get("Stripe-Signature", ""), secret)
        except ValueError as e:
            return jsonify({"errore": str(e)}), 400
        if db.q("SELECT 1 FROM stripe_eventi WHERE id=?", (evento.get("id"),), one=True):
            return jsonify({"ok": True, "duplicato": True})
        obj = evento.get("data", {}).get("object", {})
        tipo = evento.get("type")
        meta = obj.get("metadata") or {}
        farm_id = meta.get("farmacia_id") or obj.get("client_reference_id")
        if tipo == "checkout.session.completed" and farm_id:
            db.ex("UPDATE farmacie SET stripe_customer_id=?, stripe_subscription_id=?, piano=?, stato_abbonamento='active' WHERE id=?",
                  (obj.get("customer"), obj.get("subscription"), meta.get("piano") or "solo", int(farm_id)))
        elif tipo in ("customer.subscription.updated", "customer.subscription.created", "customer.subscription.deleted"):
            stato = "canceled" if tipo.endswith("deleted") else obj.get("status", "active")
            if farm_id:
                db.ex("UPDATE farmacie SET stato_abbonamento=?, stripe_subscription_id=?, piano=COALESCE(?, piano) WHERE id=?",
                      (stato, obj.get("id"), meta.get("piano"), int(farm_id)))
            else:
                db.ex("UPDATE farmacie SET stato_abbonamento=? WHERE stripe_subscription_id=?", (stato, obj.get("id")))
        elif tipo == "invoice.payment_failed" and obj.get("subscription"):
            db.ex("UPDATE farmacie SET stato_abbonamento='past_due' WHERE stripe_subscription_id=?", (obj.get("subscription"),))
        elif tipo == "invoice.paid" and obj.get("subscription"):
            db.ex("UPDATE farmacie SET stato_abbonamento='active' WHERE stripe_subscription_id=?", (obj.get("subscription"),))
        db.ex("INSERT OR IGNORE INTO stripe_eventi (id, tipo) VALUES (?,?)", (evento.get("id"), evento.get("type")))
        return jsonify({"ok": True})

    # ======================================================= Account Proprietario (v7)
    # «Padrone del palazzo»: governa SOLO i dati condivisi/globali (catalogo nazionale,
    # comunicazioni). Non modifica mai i dati privati delle farmacie. Ogni rotta è riservata.

    def log_prop(azione: str, dettagli=None) -> None:
        """Registra un'azione nel registro globale del proprietario (attivita_proprietario)."""
        if isinstance(dettagli, dict):
            dettagli = json.dumps(dettagli, ensure_ascii=False)
        db.ex("INSERT INTO attivita_proprietario (utente_id, azione, dettagli) VALUES (?,?,?)",
              (g.user["id"], azione, dettagli))

    @app.get("/proprietario")
    @login_required
    @proprietario_required
    def proprietario_palazzo():
        farmacie = db.q(
            "SELECT f.id, f.nome, f.citta, f.piano, f.stato_abbonamento, f.created_at, "
            "(SELECT COUNT(*) FROM utenti u WHERE u.farmacia_id=f.id) n_utenti, "
            "(SELECT COUNT(*) FROM sostanze s WHERE s.farmacia_id=f.id) n_sostanze, "
            "(SELECT COUNT(*) FROM preparazioni p WHERE p.farmacia_id=f.id) n_prep, "
            "(SELECT MAX(u.last_login) FROM utenti u WHERE u.farmacia_id=f.id) ultimo_accesso "
            "FROM farmacie f ORDER BY f.id")
        tot = {
            "farmacie": len(farmacie),
            "utenti": sum(f["n_utenti"] for f in farmacie),
            "sostanze": sum(f["n_sostanze"] for f in farmacie),
            "preparazioni": sum(f["n_prep"] for f in farmacie),
        }
        return render_template("app/proprietario_palazzo.html", farmacie=farmacie, tot=tot)

    @app.route("/proprietario/catalogo", methods=["GET", "POST"])
    @login_required
    @proprietario_required
    def proprietario_catalogo():
        if request.method == "POST":
            azione = request.form.get("azione")
            nome = (request.form.get("nome") or "").strip()
            fonte = request.form.get("fonte") or "ufficiale"
            if fonte not in ("ufficiale", "community"):
                fonte = "ufficiale"
            prezzo = parse_float(request.form.get("prezzo_ufficiale"))
            if azione == "elimina":
                cid = parse_int(request.form.get("id"))
                voce = db.q("SELECT * FROM catalogo_sostanze WHERE id=?", (cid,), one=True) if cid else None
                if not voce:
                    flash("Voce di catalogo non trovata.", "errore")
                else:
                    db.ex("DELETE FROM catalogo_sostanze WHERE id=?", (cid,))
                    log_prop("catalogo: eliminata voce", {"id": cid, "nome": voce["nome"], "fonte": voce["fonte"]})
                    flash(f"Voce «{voce['nome']}» eliminata dal catalogo nazionale.", "ok")
            elif azione == "modifica":
                cid = parse_int(request.form.get("id"))
                voce = db.q("SELECT * FROM catalogo_sostanze WHERE id=?", (cid,), one=True) if cid else None
                if not voce or not nome:
                    flash("Dati non validi per la modifica.", "errore")
                else:
                    nn = schema_catalogo.norm(nome)
                    clash = db.q("SELECT id FROM catalogo_sostanze WHERE nome_norm=? AND id<>?", (nn, cid), one=True)
                    if clash:
                        flash(f"Esiste già una voce di catalogo «{nome}».", "errore")
                    else:
                        db.ex("UPDATE catalogo_sostanze SET nome=?, nome_norm=?, prezzo_ufficiale=?, fonte=? WHERE id=?",
                              (nome, nn, prezzo, fonte, cid))
                        log_prop("catalogo: modificata voce", {"id": cid, "nome": nome, "prezzo_ufficiale": prezzo, "fonte": fonte})
                        flash(f"Voce «{nome}» aggiornata (modifica globale).", "ok")
            else:  # aggiungi
                if not nome:
                    flash("Inserisci il nome della sostanza.", "errore")
                else:
                    nn = schema_catalogo.norm(nome)
                    if db.q("SELECT id FROM catalogo_sostanze WHERE nome_norm=?", (nn,), one=True):
                        flash(f"La sostanza «{nome}» è già nel catalogo nazionale.", "errore")
                    else:
                        cid = db.ex("INSERT INTO catalogo_sostanze (nome, nome_norm, prezzo_ufficiale, fonte) VALUES (?,?,?,?)",
                                    (nome, nn, prezzo if fonte == "ufficiale" else None, fonte))
                        log_prop("catalogo: aggiunta voce", {"id": cid, "nome": nome, "prezzo_ufficiale": prezzo, "fonte": fonte})
                        flash(f"Voce «{nome}» aggiunta al catalogo nazionale (vale per tutte le farmacie).", "ok")
            return redirect(url_for("proprietario_catalogo", q=request.form.get("q") or None))
        qtxt = (request.args.get("q") or "").strip()
        if qtxt:
            safe = schema_catalogo.norm(qtxt).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            voci = db.q("SELECT * FROM catalogo_sostanze WHERE nome_norm LIKE ? ESCAPE '\\' "
                        "ORDER BY (fonte='ufficiale') DESC, nome LIMIT 200", (f"%{safe}%",))
        else:
            voci = db.q("SELECT * FROM catalogo_sostanze ORDER BY (fonte='ufficiale') DESC, nome LIMIT 200")
        totale = db.q("SELECT COUNT(*) c FROM catalogo_sostanze", one=True)["c"]
        return render_template("app/proprietario_catalogo.html", voci=voci, q=qtxt, totale=totale)

    @app.route("/proprietario/comunicazioni", methods=["GET", "POST"])
    @login_required
    @proprietario_required
    def proprietario_comunicazioni():
        if request.method == "POST":
            azione = request.form.get("azione")
            if azione == "disattiva":
                cid = parse_int(request.form.get("id"))
                c = db.q("SELECT * FROM comunicazioni WHERE id=?", (cid,), one=True) if cid else None
                if c:
                    db.ex("UPDATE comunicazioni SET attiva=0 WHERE id=?", (cid,))
                    log_prop("comunicazione: disattivata", {"id": cid, "titolo": c["titolo"]})
                    flash("Comunicazione disattivata.", "ok")
            else:  # crea
                titolo = (request.form.get("titolo") or "").strip()
                testo = (request.form.get("testo") or "").strip()
                conferma = 1 if request.form.get("richiedi_conferma") else 0
                if len(titolo) < 2 or len(testo) < 2:
                    flash("Titolo e testo sono obbligatori.", "errore")
                else:
                    cid = db.ex("INSERT INTO comunicazioni (titolo, testo, richiedi_conferma, autore_utente_id) VALUES (?,?,?,?)",
                                (titolo, testo, conferma, g.user["id"]))
                    log_prop("comunicazione: creata", {"id": cid, "titolo": titolo, "richiedi_conferma": conferma})
                    flash("Comunicazione inviata a tutte le farmacie.", "ok")
            return redirect(url_for("proprietario_comunicazioni"))
        n_farmacie = db.q("SELECT COUNT(*) c FROM farmacie", one=True)["c"]
        righe = db.q("SELECT * FROM comunicazioni ORDER BY id DESC")
        comunicazioni = []
        for c in righe:
            lette = db.q("SELECT l.farmacia_id, l.letta_at, f.nome FROM comunicazioni_lette l "
                         "JOIN farmacie f ON f.id=l.farmacia_id WHERE l.comunicazione_id=? ORDER BY l.letta_at", (c["id"],))
            lette_ids = {r["farmacia_id"] for r in lette}
            mancanti = db.q("SELECT id, nome FROM farmacie WHERE id NOT IN (%s) ORDER BY nome" %
                            (",".join(str(i) for i in lette_ids) if lette_ids else "0"))
            d = dict(c)
            d["n_lette"] = len(lette)
            d["n_farmacie"] = n_farmacie
            d["lette"] = lette
            d["mancanti"] = mancanti
            comunicazioni.append(d)
        return render_template("app/proprietario_comunicazioni.html", comunicazioni=comunicazioni, n_farmacie=n_farmacie)

    @app.route("/proprietario/richieste", methods=["GET", "POST"])
    @login_required
    @proprietario_required
    def proprietario_richieste():
        STATI = ("nuovo", "contattato", "demo", "cliente", "archiviato")
        if request.method == "POST":
            azione = request.form.get("azione")
            if azione == "test_email":
                dest = ext.mail_lead_to()
                if not ext.email_enabled():
                    flash("Email non ancora configurata: manca la chiave di invio.", "errore")
                elif not dest:
                    flash("Manca l'indirizzo destinatario (MAIL_LEAD_TO).", "errore")
                else:
                    ok, info = ext.invia_email(
                        "Email di prova — Giulbe",
                        "<p style='font-family:Inter,Arial,sans-serif'>Se leggi questo messaggio, "
                        "le notifiche delle richieste di demo funzionano. &#9989;</p>",
                        to=dest, text="Le notifiche delle richieste di demo funzionano.")
                    flash(f"Email di prova inviata a {dest}." if ok else f"Invio non riuscito: {info}",
                          "ok" if ok else "errore")
                return redirect(url_for("proprietario_richieste"))
            lid = parse_int(request.form.get("id"))
            lead = db.q("SELECT * FROM lead_demo WHERE id=?", (lid,), one=True) if lid else None
            if not lead:
                flash("Richiesta non trovata.", "errore")
            elif azione == "elimina":
                db.ex("DELETE FROM lead_demo WHERE id=?", (lid,))
                log_prop("lead: eliminato", {"id": lid, "nome": lead["nome"]})
                flash(f"Richiesta di «{lead['nome']}» eliminata.", "ok")
            elif azione == "stato":
                nuovo = request.form.get("stato")
                note = (request.form.get("note") or "").strip()
                if nuovo not in STATI:
                    nuovo = lead["stato"]
                db.ex("UPDATE lead_demo SET stato=?, note=? WHERE id=?", (nuovo, note or None, lid))
                log_prop("lead: aggiornato", {"id": lid, "stato": nuovo})
                flash("Richiesta aggiornata.", "ok")
            return redirect(url_for("proprietario_richieste"))
        leads = db.q("SELECT * FROM lead_demo ORDER BY (stato='nuovo') DESC, id DESC")
        conteggi = {s: 0 for s in STATI}
        for l in leads:
            conteggi[l["stato"]] = conteggi.get(l["stato"], 0) + 1
        return render_template("app/proprietario_richieste.html", leads=leads, conteggi=conteggi,
                               stati=STATI, n_nuovi=conteggi.get("nuovo", 0),
                               email_on=ext.email_enabled(), email_to=ext.mail_lead_to())

    @app.get("/proprietario/registro")
    @login_required
    @proprietario_required
    def proprietario_registro():
        rows = db.q("SELECT a.*, u.nome operatore FROM attivita_proprietario a "
                    "LEFT JOIN utenti u ON u.id=a.utente_id ORDER BY a.id DESC LIMIT 500")
        return render_template("app/proprietario_registro.html", rows=rows)

    @app.post("/api/comunicazioni/<int:cid>/letta")
    @login_required
    def api_comunicazione_letta(cid):
        """Lato farmacia: registra che QUESTA farmacia ha letto/chiuso la comunicazione.

        Vale sia per «Ho letto» (richiedi_conferma=1) sia per «Chiudi» (richiedi_conferma=0):
        in entrambi i casi scrive una riga in comunicazioni_lette, così il banner non riappare.
        """
        c = db.q("SELECT id FROM comunicazioni WHERE id=?", (cid,), one=True)
        if not c:
            return jsonify({"errore": "Comunicazione non trovata"}), 404
        db.ex("INSERT OR IGNORE INTO comunicazioni_lette (comunicazione_id, farmacia_id, utente_id) VALUES (?,?,?)",
              (cid, fid(), g.user["id"]))
        return jsonify({"ok": True})


# v4 · etichette a colori: whitelist delle chiavi nuove del config del modello
STILI_ETICHETTA = ("classico", "fascia", "bicolore", "cornice", "minimal")
PALETTE_ETICHETTA = ("salvia", "bosco", "ambra", "terracotta", "ottanio", "lavanda", "bn", "personalizzata")
PITTOGRAMMI_ETICHETTA = ("mortaio", "foglia", "goccia", "capsula", "crema")
COLORI_ETICHETTA = ("colore_principale", "colore_secondario", "colore_testo_fascia", "colore_testo", "colore_sfondo", "colore_avviso")
LOGO_MAX_BYTES = 150 * 1024
_SVG_VIETATO = re.compile(r"<\s*script|<\s*foreignObject|<\s*iframe|<\s*embed|<\s*object|\bon[a-z]+\s*=|javascript:|data:text|"
                          r"<!ENTITY|(?:xlink:)?href\s*=\s*[\"']\s*(?!#)|@import|url\(\s*[\"']?\s*(?!#)", re.I)


def valida_logo(v: str) -> tuple[str, str | None]:
    """Logo del modello come data URL base64: solo png/jpeg/svg, max 150 KB; gli SVG con script o riferimenti esterni sono rifiutati."""
    import base64
    import binascii
    v = (v or "").strip()
    if not v:
        return "", None
    m = re.fullmatch(r"data:image/(png|jpeg|svg\+xml);base64,([A-Za-z0-9+/=\s]+)", v)
    if not m:
        return "", "Logo non valido: sono ammessi solo PNG, JPEG o SVG."
    try:
        raw = base64.b64decode(re.sub(r"\s", "", m.group(2)), validate=True)
    except (binascii.Error, ValueError):
        return "", "Logo non valido: file danneggiato."
    if len(raw) > LOGO_MAX_BYTES:
        return "", "Logo troppo grande: massimo 150 KB."
    tipo = m.group(1)
    if tipo == "png" and not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "", "Logo non valido: il file non è un PNG."
    if tipo == "jpeg" and not raw.startswith(b"\xff\xd8"):
        return "", "Logo non valido: il file non è un JPEG."
    if tipo == "svg+xml":
        try:
            txt = raw.decode("utf-8")
        except UnicodeDecodeError:
            return "", "Logo non valido: SVG non leggibile."
        if "<svg" not in txt.lower() or _SVG_VIETATO.search(txt):
            return "", "Logo SVG rifiutato: contiene script, eventi o riferimenti esterni."
    return f"data:image/{tipo};base64," + base64.b64encode(raw).decode("ascii"), None


def _stile_etichetta(f, cfg: dict, prec: dict | None) -> str | None:
    """Aggiunge a cfg le chiavi v4 validate (whitelist, colori #rrggbb). Restituisce un eventuale errore sul logo."""
    d = db.DEFAULT_LABEL_CONFIG
    prec = prec or {}
    cfg["stile"] = f.get("stile") if f.get("stile") in STILI_ETICHETTA else "classico"
    cfg["palette"] = f.get("palette") if f.get("palette") in PALETTE_ETICHETTA else d["palette"]
    for k in COLORI_ETICHETTA:
        v = (f.get(k) or "").strip()
        cfg[k] = v.upper() if re.fullmatch(r"#[0-9a-fA-F]{6}", v) else (prec.get(k) if re.fullmatch(r"#[0-9a-fA-F]{6}", str(prec.get(k) or "")) else d[k])
    cfg["testo_banda"] = re.sub(r"[\x00-\x1f<>]", "", f.get("testo_banda") or "").strip()[:40]
    cfg["pittogramma"] = f.get("pittogramma") if f.get("pittogramma") in PITTOGRAMMI_ETICHETTA else ""
    errore = None
    if f.get("logo_rimuovi"):
        cfg["logo"] = ""
    elif "logo" in f:
        cfg["logo"], errore = valida_logo(f.get("logo"))
        if errore:
            cfg["logo"] = prec.get("logo", "") if valida_logo(prec.get("logo", ""))[1] is None else ""
    else:
        cfg["logo"] = prec.get("logo", "") if valida_logo(prec.get("logo", ""))[1] is None else ""
    return errore


CAMPI_ETICHETTA = [
    ("intestazione", "Intestazione farmacia"), ("numero", "N. progressivo"), ("data", "Data di preparazione"),
    ("nome", "Nome preparazione"), ("composizione", "Composizione quali-quantitativa"), ("eccipienti", "Eccipienti"),
    ("quantita", "Quantità totale"), ("uso", "Via di somministrazione"), ("posologia", "Posologia"), ("modo_uso", "Modalità d'uso"),
    ("avvertenze", "Avvertenze"), ("conservazione", "Conservazione"), ("scadenza", "Data limite di utilizzo"),
    ("paziente", "Paziente"), ("medico", "Medico prescrittore"), ("prezzo", "Prezzo"), ("prezzo_dettaglio", "Prezzo scomposto"),
    ("farmacista", "Farmacista preparatore"), ("bambini", "Avviso bambini"), ("qr", "Codice di verifica"),
]


app = create_app()

if __name__ == "__main__":
    app.run(host=os.environ.get("FORMA_HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 5050)),
            debug=os.environ.get("FORMA_DEBUG") == "1")
