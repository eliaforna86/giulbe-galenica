# Come produrre `migrazione-giulbe.exe` (per i clienti)

Lo strumento è `dump_magistra.py`. Per i clienti va distribuito come **singolo .exe**
Windows che si apre con doppio clic, senza installare nulla.

## Opzione consigliata — build automatica su GitHub (nessun PC Windows richiesto)

Il file `.github/workflows/strumento-migrazione.yml` (già nel repo) compila l'exe
su un runner Windows e lo pubblica come artefatto. Per ottenerlo:

1. Vai su GitHub → Actions → workflow "Strumento migrazione" → Run workflow.
2. Al termine scarica l'artefatto `migrazione-giulbe-exe`.
3. Carica quel file come asset scaricabile da Giulbe (vedi sotto).

## Opzione manuale (su un PC Windows)

```bat
py -m pip install firebird-driver pyinstaller
py -m PyInstaller --onefile --name migrazione-giulbe dump_magistra.py
```
L'exe esce in `dist\migrazione-giulbe.exe`. `firebird-driver` include il client
Firebird necessario per collegarsi al motore del gestionale.

## Dove lo serve Giulbe

Il pulsante di download nella pagina Importa archivio punta a
`/static/download/migrazione-giulbe.exe`. Finché il file non è stato **validato su
un Magistra reale**, il pulsante resta in stato BETA ("in validazione") e non va
promesso ai clienti. Dopo la prova:
- metti l'exe in `static/download/migrazione-giulbe.exe`;
- togli l'attributo `data-beta` dal pulsante.

## La prova da fare una volta sola

Sul PC con Magistra aperto:
```
py dump_magistra.py --diagnostica
```
- Se elenca le tabelle → la connessione funziona: lancia senza `--diagnostica`
  per generare lo zip, e verifica che i numeri combacino con Magistra.
- Se dà errore di connessione o di cifratura → annota il messaggio: dirà se serve
  utente/password diversi o se Magistra non espone il server. Da lì si definisce
  la ricetta definitiva (o si passa all'export nativo di Magistra).
