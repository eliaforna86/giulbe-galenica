"""Percorso completo nel browser reale (Playwright + Chrome). Uso: python3 tests/e2e_browser.py [base_url]"""
import sys, os
from playwright.sync_api import sync_playwright, expect

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5050"
OUT = os.path.join(os.path.dirname(__file__), "screens")
errors = []

with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox", "--explicitly-allowed-ports=5061,5071,5072,5073,5080"])
    ctx = b.new_context(viewport={"width": 1440, "height": 900})
    pg = ctx.new_page()
    pg.on("console", lambda m: errors.append(f"console {m.type}: {m.text}") if m.type == "error" and "fonts.g" not in m.text else None)
    pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    def clk(sel):
        pg.click(sel)
        try:
            pg.wait_for_selector("dialog[open] #av-ok", timeout=1200); pg.click("dialog[open] #av-ok")
        except Exception:
            pass

    # registrazione reale
    pg.goto(BASE + "/registrati")
    pg.fill("input[name=farmacia]", "Farmacia San Marco")
    pg.fill("input[name=nome]", "Elia Rossi")
    pg.fill("input[name=citta]", "Bologna")
    pg.fill("input[name=email]", "elia@sanmarco.test")
    pg.fill("input[name=password]", "Laboratorio2026")
    pg.check("input[name=privacy]")
    pg.screenshot(path=f"{OUT}/01_registrazione.png")
    clk("button[type=submit]")
    pg.wait_for_url("**/app?benvenuto=1")
    pg.screenshot(path=f"{OUT}/02_dashboard_vuota.png", full_page=True)

    # dati farmacia
    pg.goto(BASE + "/app/impostazioni")
    pg.fill("input[name=indirizzo]", "Via Indipendenza 21"); pg.fill("input[name=cap]", "40121"); pg.fill("input[name=provincia]", "BO"); pg.fill("input[name=telefono]", "051 123 4567")
    clk("form button.btn-ink"); pg.wait_for_load_state()

    # nuova preparazione con autocomplete
    pg.goto(BASE + "/app/preparazioni/nuova")
    pg.wait_for_selector("#forma option:nth-child(3)", state="attached")
    pg.fill("#nome", "Unguento salicilico 5%")
    pg.select_option("#forma", label="Unguento / pomata")
    pg.fill("#quantita", "100")
    n = pg.locator("#comps tr").nth(0).locator(".c-nome")
    n.fill("salic"); pg.wait_for_selector(".ac-list:not([hidden]) .ac-item"); pg.keyboard.press("Enter")
    pg.locator("#comps tr").nth(0).locator(".c-q").fill("5")
    pg.keyboard.press("Enter")  # nuova riga
    n2 = pg.locator("#comps tr").nth(1).locator(".c-nome")
    n2.fill("vaselina b"); pg.wait_for_selector("#comps tr:nth-child(2) .ac-list:not([hidden]) .ac-item"); pg.keyboard.press("Enter")
    pg.wait_for_timeout(500)
    if not pg.locator("#comps tr").nth(1).locator(".c-qb").is_checked():
        pg.locator("#comps tr").nth(1).locator(".c-qb").check()
    pg.fill("#paziente", "M. R."); pg.fill("#medico", "Dott. L. Bianchi"); pg.fill("#posologia", "Applicare 2 volte al giorno")
    clk("#btn-suggest"); pg.wait_for_timeout(700)
    pg.wait_for_function("document.getElementById('tot').textContent !== '€ 0,00'")
    tot = pg.text_content("#tot")
    print("prezzo editor:", tot)
    pg.screenshot(path=f"{OUT}/03_editor.png", full_page=True)
    clk("#btn-check"); pg.wait_for_selector("#dlg-check[open]"); pg.screenshot(path=f"{OUT}/04_controllo.png"); clk("#dlg-check .btn-ink")
    with ctx.expect_page() as popup:
        clk("#btn-save-print")
        pg.wait_for_url("**/app/preparazioni/*")
        pg.wait_for_selector("#dlg-print[open]")
        pg.screenshot(path=f"{OUT}/05_dialog_stampa.png")
        clk("#dlg-print button[value=ok]")
    pr = popup.value
    pr.wait_for_load_state(); pr.wait_for_function("document.getElementById('st').textContent.startsWith('Registrata')")
    pr.screenshot(path=f"{OUT}/06_stampa.png")
    print("stampa:", pr.text_content("#st"))
    pr.close()
    pg.wait_for_timeout(1500)
    pg.reload()
    pg.screenshot(path=f"{OUT}/07_dettaglio.png", full_page=True)

    # ristampa con motivo
    clk("#btn-print"); pg.wait_for_selector("#dlg-print[open]")
    assert pg.is_visible("#motivo-box"), "box motivo ristampa non visibile"
    clk("#dlg-print .chip[data-m='Inceppamento stampante']")
    with ctx.expect_page() as popup2:
        clk("#dlg-print button[value=ok]")
    p2 = popup2.value; p2.wait_for_function("document.getElementById('st').textContent.startsWith('Registrata')"); print("ristampa:", p2.text_content("#st")); p2.close()
    pg.wait_for_timeout(1500); pg.reload()

    # modifica etichetta inline
    pid = pg.url.rstrip("/").split("/")[-1].split("?")[0]
    pg.goto(f"{BASE}/app/preparazioni/{pid}/etichetta")
    pg.wait_for_selector("#lbl [data-edit='nome']")
    pg.locator("#fields [data-k='avvertenze']").fill("Solo per uso esterno. Non applicare su cute lesa o irritata.")
    pg.fill("#motivo", "Avvertenza aggiunta")
    pg.screenshot(path=f"{OUT}/08_editor_etichetta.png", full_page=True)
    clk("#save"); pg.wait_for_url("**salvato=etichetta*")
    pg.wait_for_selector("[data-diff]"); clk("[data-diff]"); pg.wait_for_timeout(200)
    pg.screenshot(path=f"{OUT}/09_revisioni.png", full_page=True)

    # correzione dati con motivo
    pg.goto(f"{BASE}/app/preparazioni/{pid}/modifica")
    pg.wait_for_function("document.getElementById('tot').textContent !== '€ 0,00'")
    pg.locator("#comps tr").nth(0).locator(".c-q").fill("10"); pg.fill("#nome", "Unguento salicilico 10%")
    pg.wait_for_timeout(400)
    clk("#btn-save"); pg.wait_for_selector("#dlg-motivo[open]"); clk("#dlg-motivo .chip[data-m='Quantità errata']"); pg.click("#motivo-ok")
    pg.wait_for_url("**salvato=correzione*"); print("correzione ok:", pg.text_content("h1"))

    # duplica dal formulario
    pg.goto(BASE + "/app/formulario"); pg.screenshot(path=f"{OUT}/10_formulario.png", full_page=True)
    clk("text=Prepara →"); pg.wait_for_function("document.getElementById('tot').textContent !== '€ 0,00'")
    pg.click("#btn-save")
    try:
        pg.wait_for_selector("#av-ok", timeout=4000); pg.click("#av-ok")  # avvisi: paziente/medico mancanti → procedi
    except Exception:
        pass
    pg.wait_for_url("**salvato=1*")

    # import Magistra-like
    pg.goto(BASE + "/app/import")
    pg.set_input_files("#file", os.path.join("/home/claude/forma/tests", "fixtures", "export_tipo_magistra.csv"))
    pg.wait_for_selector("#s2:not([hidden])"); pg.screenshot(path=f"{OUT}/11_import_mappa.png", full_page=True)
    clk("#go-preview"); pg.wait_for_selector("#s3:not([hidden])"); pg.screenshot(path=f"{OUT}/12_import_anteprima.png", full_page=True)
    clk("#go-import"); pg.wait_for_selector("#s4:not([hidden])"); print("import:", pg.text_content("#done-txt"))

    for path, name in [("/app", "13_dashboard"), ("/app/preparazioni", "14_registro"), ("/app/sostanze", "15_sostanze"), ("/app/tariffa", "16_tariffa"),
                       ("/app/etichette", "17_modelli"), ("/app/aggiornamenti", "18_aggiornamenti"), ("/app/abbonamento", "19_abbonamento"),
                       ("/app/attivita", "20_attivita"), ("/accedi", "21_accedi")]:
        pg.goto(BASE + path); pg.wait_for_timeout(300); pg.screenshot(path=f"{OUT}/{name}.png", full_page=True)
    pg.goto(f"{BASE}/app/preparazioni/{pid}/foglio"); pg.screenshot(path=f"{OUT}/22_foglio.png", full_page=True)

    # mobile
    m = b.new_context(viewport={"width": 390, "height": 844}, storage_state=ctx.storage_state())
    mp = m.new_page(); mp.on("pageerror", lambda e: errors.append(f"mobile pageerror: {e}"))
    for path, name in [("/app", "m_dashboard"), ("/app/preparazioni/nuova", "m_editor"), (f"/app/preparazioni/{pid}", "m_dettaglio")]:
        mp.goto(BASE + path); mp.wait_for_timeout(700)
        w = mp.evaluate("document.documentElement.scrollWidth")
        if w > 392: errors.append(f"overflow orizzontale mobile su {path}: {w}px")
        mp.screenshot(path=f"{OUT}/{name}.png", full_page=True)
    b.close()

print("ERRORI:", errors or "nessuno")
