# Giulbe Galenica — direzione visiva «Laboratorio di notte»

Riferimento che il cliente ama: hero scuro e cinematografico, titolo enorme e pesantissimo,
una fascia a gradiente viola→magenta **inclinata** dietro la seconda riga, un muro di card in
prospettiva sullo sfondo con piccoli badge numerici, un contatore «REC» in alto, una barra di
navigazione a sezioni con avanzamento in basso. Lo traduciamo nel mondo della galenica: niente
video, ma etichette, vasetti, ricette, numeri di registro e prezzi.

## Principi
- Scuro profondo, mai nero piatto: viola-notte con profondità (vignettatura, luce radiale soffusa).
- Tipografia pesante e compatta per i titoli, sobria per il testo. Un solo gesto forte per pagina:
  la **fascia inclinata a gradiente** dietro la parola chiave.
- La carta bianca è il protagonista: etichette e fogli restano BIANCHI e brillano sul buio.
- Niente emoji, niente glassmorphism a griglia, niente blob, niente stock photo, niente testimonianze inventate.

## Token
```
--bg:        #0B0912   (sfondo pagina)
--bg-2:      #110E1B   (fasce alternate, sidebar)
--surface:   #17131F   (card)
--surface-2: #1F1A2B   (card hover / input)
--line:      rgba(255,255,255,.08)   --line-2: rgba(255,255,255,.14)
--ink:       #F5F2FB   --ink-2: #D9D3E6   --muted: #A39CB4   --faint: #6F6882
--violet:    #7C4DFF   --violet-ink: #A88BFF   --magenta: #D246D9
--grad:      linear-gradient(100deg,#6A3BFF 0%,#8B5CF6 42%,#C04BE0 78%,#E04FC6 100%)
--mint:      #3EE6A8 (ok/consegnata)   --amber: #FFC65C (attenzione)   --red: #FF5F72 (errore)
--paper:     #FFFFFF (etichette)       --radius: 18px  --radius-sm: 12px
```
Ombre: `0 30px 80px -30px rgba(0,0,0,.7)`; glow sui CTA primari: `0 10px 40px -10px rgba(124,77,255,.65)`.

## Tipografia (font inclusi in /static/fonts/fonts.css — NON usare Google Fonts)
- Display: `"Outfit"` peso 700, letter-spacing −0.045em, line-height .92; per enfasi extra
  `-webkit-text-stroke: .018em currentColor` (rende il peso «black» come nel riferimento).
- Alternativa display ultra-pesante: `"Inter Display"` 900 (per numeri enormi / KPI).
- Testo: `"Inter"` 400/500/600/700. Numeri/codici/etichette tecniche: `"JetBrains Mono"`.

## Firma visiva: la fascia inclinata
```css
.band-tag{display:inline-block;background:var(--grad);padding:.04em .28em .12em;border-radius:.16em;
  transform:rotate(-2.2deg);box-shadow:0 20px 60px -20px rgba(160,70,255,.7), inset 0 1px 0 rgba(255,255,255,.25)}
```
Nell'app: `<h1>Nuova <em>preparazione</em></h1>` → l'`em` diventa una fascia inclinata più piccola.

## Pulsanti
Primario: pill, `background:var(--grad)`, testo bianco 600, glow. Secondario: pill scuro con bordo `--line-2`.
Ghost: trasparente. Raggio 999px per i CTA, 12px per i controlli piccoli.

## Movimento
Un solo movimento importante per vista (deriva lenta del muro di card, comparsa della fascia).
Tutto disattivato con `prefers-reduced-motion`.
