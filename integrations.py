"""Integrazioni esterne predisposte: Stripe (abbonamenti) e AI (assistente).

Nessuna chiave è inclusa. Se le variabili d'ambiente mancano, Forma funziona
in "modalità demo": i pagamenti si simulano in locale e l'assistente usa regole
deterministiche al posto del modello AI. Nessuna funzione blocca l'app.

Variabili d'ambiente:
  STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, STRIPE_PRICE_SOLO, STRIPE_PRICE_LABORATORIO
  ANTHROPIC_API_KEY, FORMA_AI_MODEL (default: claude-sonnet-5-5)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

# ------------------------------------------------------------------ Stripe

PIANI = {
    "solo": {"nome": "Solo", "prezzo": 39, "env": "STRIPE_PRICE_SOLO",
             "descrizione": "1 farmacia, fino a 2 operatori, tutte le funzioni di laboratorio", "max_operatori": 2},
    "laboratorio": {"nome": "Laboratorio", "prezzo": 79, "env": "STRIPE_PRICE_LABORATORIO",
                    "descrizione": "Operatori illimitati, import assistito, assistente AI", "max_operatori": 999},
    # Piano interno (account del titolare del software / omaggio): mai in vendita, nessuna scadenza
    "illimitato": {"nome": "Illimitato", "prezzo": 0, "env": "", "interno": True,
                   "descrizione": "Tutte le funzioni, operatori illimitati, nessuna scadenza", "max_operatori": 999},
}
GIORNI_PROVA = 30


# ----------------------------------------------------------------- Email
# Invio email transazionale. Due backend possibili, scelti via variabili d'ambiente:
#   1) Resend  — RESEND_API_KEY (POST HTTPS, nessun server SMTP da gestire)
#   2) SMTP    — SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD (es. Gmail con app password)
# Se nessuno dei due è configurato, invia_email() non fa nulla e lo segnala, senza mai
# sollevare eccezioni: la raccolta del lead non deve dipendere dall'email.
def email_enabled() -> bool:
    return bool(os.environ.get("RESEND_API_KEY", "").strip()
                or os.environ.get("SMTP_HOST", "").strip())


def mail_from() -> str:
    return os.environ.get("MAIL_FROM", "Giulbe Galenica <onboarding@resend.dev>").strip()


def mail_lead_to() -> str:
    return os.environ.get("MAIL_LEAD_TO", "").strip()


def invia_email(subject: str, html: str, to: str | None = None, text: str | None = None) -> tuple[bool, str]:
    """Invia un'email. Ritorna (ok, info). Non solleva mai: ogni errore è catturato."""
    dest = (to or mail_lead_to()).strip()
    if not dest:
        return False, "nessun destinatario configurato (MAIL_LEAD_TO)"
    # Se è configurato un server SMTP (es. Gmail), ha la precedenza su Resend.
    key = os.environ.get("RESEND_API_KEY", "").strip()
    if os.environ.get("SMTP_HOST", "").strip():
        key = ""
    try:
        if key:
            body = json.dumps({
                "from": mail_from(), "to": [dest], "subject": subject,
                "html": html, **({"text": text} if text else {}),
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://api.resend.com/emails", data=body, method="POST",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=12) as r:
                    r.read()
                return True, "inviata via Resend"
            except urllib.error.HTTPError as he:
                try:
                    dett = he.read().decode("utf-8", "replace")[:400]
                except Exception:
                    dett = ""
                return False, f"Resend HTTP {he.code} (from={mail_from()} to={dest}): {dett}"
        host = os.environ.get("SMTP_HOST", "").strip()
        if host:
            import smtplib
            from email.message import EmailMessage
            port = int(os.environ.get("SMTP_PORT", "587"))
            user = os.environ.get("SMTP_USER", "").strip()
            pwd = os.environ.get("SMTP_PASSWORD", "").strip()
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = mail_from()
            msg["To"] = dest
            msg.set_content(text or re.sub(r"<[^>]+>", "", html))
            msg.add_alternative(html, subtype="html")
            if port == 465:
                with smtplib.SMTP_SSL(host, port, timeout=15) as s:
                    if user:
                        s.login(user, pwd)
                    s.send_message(msg)
            else:
                with smtplib.SMTP(host, port, timeout=15) as s:
                    s.starttls()
                    if user:
                        s.login(user, pwd)
                    s.send_message(msg)
            return True, "inviata via SMTP"
        return False, "nessun backend email configurato"
    except Exception as e:  # noqa: BLE001 — l'email non deve mai interrompere il flusso
        return False, f"errore invio: {e.__class__.__name__}: {e}"


def stripe_enabled() -> bool:
    return bool(os.environ.get("STRIPE_SECRET_KEY", "").strip())


def _flatten(params: dict, prefix: str = "") -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for k, v in params.items():
        key = f"{prefix}[{k}]" if prefix else str(k)
        if isinstance(v, dict):
            out += _flatten(v, key)
        elif isinstance(v, list):
            for i, item in enumerate(v):
                if isinstance(item, dict):
                    out += _flatten(item, f"{key}[{i}]")
                else:
                    out.append((f"{key}[{i}]", str(item)))
        elif v is not None:
            out.append((key, str(v).lower() if isinstance(v, bool) else str(v)))
    return out


def stripe_request(method: str, path: str, params: dict | None = None) -> dict:
    """Chiamata REST a Stripe senza SDK. Solleva RuntimeError con messaggio leggibile."""
    key = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    if not key:
        raise RuntimeError("Stripe non configurato (manca STRIPE_SECRET_KEY)")
    data = urllib.parse.urlencode(_flatten(params or {})).encode() if params else None
    req = urllib.request.Request("https://api.stripe.com/v1/" + path.lstrip("/"), data=data, method=method)
    req.add_header("Authorization", "Bearer " + key)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("error", {}).get("message", str(e))
        except Exception:  # noqa: BLE001
            msg = str(e)
        raise RuntimeError(f"Errore Stripe: {msg}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Stripe non raggiungibile: {e.reason}") from e


def stripe_checkout(farmacia: dict, piano: str, email: str, success_url: str, cancel_url: str) -> str:
    info = PIANI[piano]
    price = os.environ.get(info["env"], "").strip()
    if not price:
        raise RuntimeError(f"Manca il prezzo Stripe per il piano {info['nome']} ({info['env']})")
    params = {
        "mode": "subscription",
        "line_items": [{"price": price, "quantity": 1}],
        "success_url": success_url, "cancel_url": cancel_url,
        "client_reference_id": str(farmacia["id"]),
        "metadata": {"farmacia_id": farmacia["id"], "piano": piano},
        "subscription_data": {"metadata": {"farmacia_id": farmacia["id"], "piano": piano}},
        "allow_promotion_codes": True,
        "locale": "it",
        "tax_id_collection": {"enabled": True},
    }
    if farmacia.get("stripe_customer_id"):
        params["customer"] = farmacia["stripe_customer_id"]
    else:
        params["customer_email"] = email
    return stripe_request("POST", "checkout/sessions", params)["url"]


def stripe_portal(customer_id: str, return_url: str) -> str:
    return stripe_request("POST", "billing_portal/sessions", {"customer": customer_id, "return_url": return_url})["url"]


def verifica_webhook(payload: bytes, sig_header: str, secret: str, tolleranza: int = 300) -> dict:
    """Verifica la firma Stripe-Signature (schema v1, HMAC-SHA256)."""
    if not secret:
        raise ValueError("STRIPE_WEBHOOK_SECRET non configurato")
    parti = dict(p.split("=", 1) for p in (sig_header or "").split(",") if "=" in p)
    firme = [p.split("=", 1)[1] for p in (sig_header or "").split(",") if p.startswith("v1=")]
    ts = parti.get("t")
    if not ts or not firme:
        raise ValueError("Firma mancante")
    if abs(time.time() - int(ts)) > tolleranza:
        raise ValueError("Firma scaduta")
    atteso = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(atteso, f) for f in firme):
        raise ValueError("Firma non valida")
    return json.loads(payload.decode())


# ---------------------------------------------------------------------- AI

def ai_enabled() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def ai_model() -> str:
    return os.environ.get("FORMA_AI_MODEL", "claude-sonnet-5-5")


SYSTEM_AI = (
    "Sei l'assistente di laboratorio di una farmacia italiana. Aiuti il farmacista preparatore con le "
    "preparazioni galeniche secondo FUI e Norme di Buona Preparazione. Rispondi in italiano, in modo "
    "prudente: segnala sempre che la decisione finale e la verifica spettano al farmacista. "
    "Rispondi SOLO con JSON valido, senza testo fuori dal JSON."
)


def _ai_call(user_content: list | str, max_tokens: int = 900) -> dict:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    body = {"model": ai_model(), "max_tokens": max_tokens, "system": SYSTEM_AI,
            "messages": [{"role": "user", "content": user_content}]}
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(), method="POST")
    req.add_header("x-api-key", key)
    req.add_header("anthropic-version", "2023-06-01")
    req.add_header("content-type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        out = json.loads(resp.read().decode())
    text = "".join(b.get("text", "") for b in out.get("content", []) if b.get("type") == "text")
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


def _descrivi(prep: dict) -> str:
    comps = "; ".join(
        f"{c.get('nome')} {'q.b.' if c.get('qb') else (c.get('quantita') or '')} {c.get('unita') or ''}".strip()
        for c in prep.get("componenti", []) if c.get("nome"))
    return (f"Preparazione: {prep.get('nome') or '-'}; tipo: {prep.get('tipo')}; forma: {prep.get('forma_nome') or '-'}; "
            f"quantità totale: {prep.get('quantita') or '-'} {prep.get('unita') or ''}; uso: {prep.get('uso') or '-'}; "
            f"componenti: {comps or '-'}")


def _regole_suggerimenti(prep: dict) -> dict:
    """Suggerimenti deterministici usati quando l'AI non è configurata."""
    nomi = " ".join((c.get("nome") or "").lower() for c in prep.get("componenti", []))
    forma = (prep.get("forma_nome") or "").lower()
    uso = (prep.get("uso") or "esterno").lower()
    avv: list[str] = []
    cons: list[str] = []
    giorni = None
    if uso == "esterno":
        avv.append("Solo per uso esterno.")
        avv.append("Evitare il contatto con occhi e mucose.")
    elif uso == "interno":
        avv.append("Non superare la dose prescritta.")
    if "etanolo" in nomi or "alcol" in nomi:
        avv.append("Infiammabile: tenere lontano da fiamme e fonti di calore.")
        cons.append("Conservare ben chiuso")
    if any(k in nomi for k in ("cortison", "betametasone", "clobetasolo")):
        avv.append("Non usare su ampie superfici o per periodi prolungati senza indicazione medica.")
    if "acido salicilico" in nomi:
        avv.append("Non applicare su cute lesa.")
    if "minoxidil" in nomi:
        avv.append("Lavare accuratamente le mani dopo l'applicazione.")
    if any(k in forma for k in ("crema", "gel", "soluzione orale", "sospensione", "sciroppo")) or "acqua" in nomi:
        cons.append("Conservare in frigorifero (2-8 °C)")
        giorni = 30 if "crema" in forma or "gel" in forma else 14
    elif any(k in forma for k in ("unguento", "pasta", "capsule", "cartine", "supposte")):
        cons.append("Conservare a temperatura inferiore a 25 °C, al riparo dalla luce e dall'umidità")
        giorni = 90
    if "sospensione" in forma:
        avv.append("Agitare prima dell'uso.")
    if not cons:
        cons.append("Conservare a temperatura ambiente, al riparo dalla luce")
    return {"avvertenze": " ".join(dict.fromkeys(avv)), "conservazione": ". ".join(dict.fromkeys(cons)),
            "validita_giorni": giorni, "note": "Suggerimenti da regole interne: verificare sempre su FUI/NBP e letteratura.",
            "fonte": "regole"}


def ai_suggerisci(prep: dict) -> dict:
    if not ai_enabled():
        return _regole_suggerimenti(prep)
    try:
        res = _ai_call(
            "Proponi i testi per l'etichetta di questa preparazione. JSON con chiavi: avvertenze (stringa), "
            "conservazione (stringa), validita_giorni (intero o null), note (stringa breve con cautele).\n" + _descrivi(prep))
        res["fonte"] = "ai"
        return res
    except Exception as e:  # noqa: BLE001 — l'AI non deve mai bloccare il lavoro
        out = _regole_suggerimenti(prep)
        out["note"] = f"AI non disponibile ({e.__class__.__name__}): suggerimenti da regole interne."
        return out


def _regole_controllo(prep: dict, sostanze_info: list[dict]) -> dict:
    avvisi: list[dict] = []
    comps = [c for c in prep.get("componenti", []) if c.get("nome")]
    if not comps:
        avvisi.append({"livello": "errore", "testo": "Nessun componente inserito."})
    qb = [c for c in comps if c.get("qb")]
    if len(qb) > 1:
        avvisi.append({"livello": "attenzione", "testo": "Più di un componente 'q.b.': il costo del resto viene attribuito a ciascuno."})
    if qb and not prep.get("quantita"):
        avvisi.append({"livello": "errore", "testo": "Componente q.b. senza quantità totale della preparazione."})
    tot = 0.0
    for c in comps:
        if not c.get("qb") and (c.get("unita") or "g") == (prep.get("unita") or "g"):
            try:
                tot += float(c.get("quantita") or 0)
            except (TypeError, ValueError):
                pass
    try:
        q = float(prep.get("quantita") or 0)
    except (TypeError, ValueError):
        q = 0
    if q and tot > q * 1.001:
        avvisi.append({"livello": "errore", "testo": f"La somma dei componenti ({tot:g}) supera la quantità totale ({q:g})."})
    for s in sostanze_info:
        if s.get("stupefacente"):
            avvisi.append({"livello": "attenzione", "testo": f"{s['nome']}: sostanza stupefacente, verificare ricetta e registro entrata/uscita."})
        if s.get("dopante"):
            avvisi.append({"livello": "attenzione", "testo": f"{s['nome']}: sostanza dopante, verificare gli adempimenti previsti."})
    if (prep.get("forma_nome") or "").lower().startswith("colliro"):
        avvisi.append({"livello": "errore", "testo": "Preparazione oftalmica: richiede allestimento sterile secondo NBP integrali."})
    if not avvisi:
        avvisi.append({"livello": "ok", "testo": "Nessuna anomalia formale rilevata dai controlli automatici."})
    return {"avvisi": avvisi, "fonte": "regole"}


def ai_controlla(prep: dict, sostanze_info: list[dict]) -> dict:
    base = _regole_controllo(prep, sostanze_info)
    if not ai_enabled():
        return base
    try:
        res = _ai_call(
            "Controlla questa formula per possibili problemi (incompatibilità note, dosaggi insoliti, stabilità, "
            "forma farmaceutica adatta). JSON: {\"avvisi\": [{\"livello\": \"ok|attenzione|errore\", \"testo\": \"...\"}]}. "
            "Massimo 5 avvisi, brevi.\n" + _descrivi(prep))
        base["avvisi"] = [a for a in base["avvisi"] if a["livello"] != "ok"] + res.get("avvisi", [])
        base["fonte"] = "ai+regole"
    except Exception as e:  # noqa: BLE001
        base["avvisi"].append({"livello": "attenzione", "testo": f"AI non disponibile ({e.__class__.__name__}): solo controlli formali."})
    return base


def ai_leggi_ricetta(image_bytes: bytes, media_type: str) -> dict:
    """Estrae i dati da una foto di ricetta. Senza chiave restituisce un esito non disponibile."""
    if not ai_enabled():
        return {"disponibile": False,
                "messaggio": "Lettura ricetta da foto disponibile quando configuri ANTHROPIC_API_KEY."}
    try:
        res = _ai_call([
            {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                          "data": base64.b64encode(image_bytes).decode()}},
            {"type": "text", "text": "Estrai dalla ricetta galenica: JSON con nome (stringa), forma (stringa), quantita (numero), "
                                     "unita, componenti [{nome, quantita, unita, qb}], posologia, medico, paziente_iniziali. "
                                     "Usa null se un dato non è leggibile. Non inventare."},
        ], max_tokens=1200)
        res["disponibile"] = True
        return res
    except Exception as e:  # noqa: BLE001
        return {"disponibile": False, "messaggio": f"Lettura non riuscita: {e.__class__.__name__}"}
