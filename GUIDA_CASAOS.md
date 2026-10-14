# Dispensa Vocale su CasaOS — Guida passo passo

Questa guida installa il bot su **CasaOS** come app personalizzata. È indipendente dalla guida Docker generale. Tempo richiesto: circa 45 minuti la prima volta.

---

## Come funziona

CasaOS installa le app scaricando **immagini Docker già pronte** da un registro; non compila il codice sorgente. Per questo il percorso è:

```
 il tuo computer           GitHub                                  CasaOS
┌──────────────┐  push  ┌──────────────────────────────┐  pull  ┌───────────────────────┐
│ codice       │──────▶ │ repository dispensa-vocale    │        │ app "Dispensa Vocale" │
│ (lo zip)     │        │   └ GitHub Actions:           │        │  /DATA/AppData/       │
└──────────────┘        │      test + build immagine    │        │   dispensa-vocale     │
                        │   └ ghcr.io/<utente>/         │──────▶ │                       │
                        │      dispensa-vocale:latest   │        └───────────────────────┘
                        └──────────────────────────────┘
```

1. Metti il codice su **GitHub**.
2. **GitHub Actions** (già configurato nel progetto, file `.github/workflows/docker-image.yml`) esegue i test e costruisce l'immagine per **amd64** e **arm64**.
3. L'immagine viene pubblicata gratis su **GitHub Container Registry** (`ghcr.io`).
4. **CasaOS** la scarica e la avvia con le tue impostazioni.

Per aggiornare l'app in futuro basterà fare un nuovo push e aggiornare l'app in CasaOS.

---

## 0. Cosa ti serve

| Cosa | Note |
|---|---|
| CasaOS funzionante | Su PC/mini PC (amd64) o Raspberry Pi 4/5, ZimaBoard ecc. con **sistema a 64 bit** (arm64). I sistemi ARM a 32 bit non sono supportati. |
| Accesso alla dashboard di CasaOS | Dal browser, anche tramite Tailscale. |
| Accesso SSH al server CasaOS | Serve solo per i log e per alcune operazioni di manutenzione. |
| Account GitHub | Gratuito. |
| Account Telegram e account OpenRouter | Punti 1 e 2. |
| Il pacchetto `dispensa-vocale.zip` | Contiene codice, workflow GitHub e compose per CasaOS. |

Il bot non espone porte e non ha interfaccia web: si usa solo da Telegram.

---

## 1. Crea il bot Telegram

1. Su Telegram apri **@BotFather** (spunta blu) e scrivi `/newbot`.
2. Scegli un **nome** (es. `Dispensa di casa`) e uno **username** che finisce con `bot` (es. `dispensa_mario_bot`).
3. Copia il **token** che ricevi (`7412345678:AAH...`). È la password del bot: non condividerlo.

---

## 2. Crea la chiave OpenRouter

1. Registrati su **openrouter.ai**.
2. Menu → **Credits**: carica un piccolo importo (5 $ bastano per mesi).
3. Menu → **Keys** → **Create Key**, nome `dispensa-vocale`. Se la finestra lo consente, imposta un **limite di credito** (es. 2 $).
4. Copia la chiave (`sk-or-v1-...`): viene mostrata una sola volta.
5. Su **openrouter.ai/models** verifica che esistano `openai/gpt-4o-mini-transcribe` e `google/gemini-2.5-flash-lite`.

---

## 3. Crea il repository su GitHub

1. Accedi a **github.com** → in alto a destra **+** → **New repository**.
2. **Repository name:** `dispensa-vocale` (usa questo nome: le istruzioni seguenti lo danno per scontato).
3. **Visibilità:**
   - **Public** (consigliato): il codice non contiene segreti (token e chiavi stanno solo in CasaOS), l'immagine si scarica senza login e l'icona dell'app viene mostrata.
   - **Private**: va bene, ma al punto 6 dovrai fare un passaggio in più e l'icona non comparirà.
4. **Non** aggiungere README, .gitignore o licenza (il progetto li ha già).
5. **Create repository**.

---

## 4. Carica il codice

Il progetto contiene una cartella nascosta, `.github`, indispensabile: è quella che costruisce l'immagine. Per non perderla usa uno dei due metodi seguenti invece del caricamento via browser.

### Metodo A — Terminale (macOS/Linux, o Windows con Git installato)

Sul tuo computer, dove hai scaricato lo zip:

```bash
unzip dispensa-vocale.zip
cd dispensa
git init
git add .
git commit -m "Prima versione"
git branch -M main
git remote add origin https://github.com/TUO-UTENTE-GITHUB/dispensa-vocale.git
git push -u origin main
```

Al primo push Git chiede di autenticarti. Il modo più semplice è installare la **GitHub CLI** e lanciare prima `gh auth login` (scegli *GitHub.com → HTTPS → Login with a web browser*). In alternativa usa un *personal access token* come password.

### Metodo B — GitHub Desktop (senza terminale)

1. Installa **GitHub Desktop** e accedi con il tuo account.
2. Estrai lo zip. Su macOS, per vedere le cartelle nascoste nel Finder premi `Cmd + Maiusc + .`
3. **File → Add Local Repository** → scegli la cartella `dispensa` → quando dice che non è un repository, clicca **create a repository**.
4. Fai il primo commit (**Commit to main**), poi **Publish repository**. Togli la spunta da *Keep this code private* se hai scelto Public, e assicurati che il nome sia `dispensa-vocale`.

### Verifica

Su GitHub, nella pagina del repository, devi vedere le cartelle `.github`, `app`, `casaos`, `alembic`, `tests` e i file `Dockerfile`, `docker-entrypoint.sh`, `requirements.txt`. Il file `.env` **non** deve esserci (è escluso apposta).

---

## 5. Controlla la costruzione dell'immagine

1. Nel repository apri la scheda **Actions**.
2. Trovi l'esecuzione **"Test e immagine Docker"** partita col push. Ha due fasi:
   - **test**: esegue i test automatici (circa 1 minuto);
   - **image**: costruisce l'immagine per amd64 e arm64 e la pubblica (la prima volta 5–15 minuti, per la compilazione arm64; poi molto meno grazie alla cache).
3. Attendi il segno di spunta verde ✅.

Se la scheda Actions chiede di abilitare i workflow, abilitali e lancia l'esecuzione a mano: **Test e immagine Docker → Run workflow**.

Al termine l'immagine è disponibile come:

```
ghcr.io/tuo-utente-github/dispensa-vocale:latest
```

Il nome utente va scritto **tutto in minuscolo**, anche se su GitHub contiene maiuscole.

---

## 6. Rendi scaricabile l'immagine

Le immagini su ghcr.io nascono spesso **private**, anche se il repository è pubblico. Controlla:

1. Sul tuo profilo GitHub apri la scheda **Packages** → **dispensa-vocale**.
2. A destra **Package settings** → in fondo, *Danger Zone* → **Change visibility** → **Public** → conferma digitando il nome.

**Se preferisci tenerla privata**, CasaOS deve autenticarsi a ghcr.io:

1. GitHub → **Settings → Developer settings → Personal access tokens → Tokens (classic) → Generate new token**, con il solo permesso **read:packages**.
2. Sul server CasaOS, via SSH:
   ```bash
   sudo docker login ghcr.io -u TUO-UTENTE-GITHUB
   # come password incolla il token appena creato
   ```

---

## 7. Installa l'app in CasaOS

1. Apri il file `casaos/docker-compose.casaos.yml` del progetto (nello zip o su GitHub) e copia tutto il contenuto in un editor di testo.
2. Sostituisci **TUO-UTENTE-GITHUB** con il tuo nome utente **in minuscolo** (compare tre volte: `image`, `author`, `icon`).
3. Dashboard di CasaOS → accanto a **Apps** clicca **+** → **Install a customized app**.
4. In alto a destra clicca **Import**, incolla il compose modificato e premi **Submit**. CasaOS converte il compose nel modulo dell'app.
5. Controlla i campi del modulo:

   | Campo | Valore |
   |---|---|
   | Docker Image | `ghcr.io/tuo-utente-github/dispensa-vocale:latest` |
   | Titolo | `Dispensa Vocale` |
   | Web UI / porta | **lascia vuoto**: il bot non ha interfaccia web |
   | Ports | nessuna |
   | Volumes | Host `/DATA/AppData/dispensa-vocale` → Container `/data` |
   | Restart policy | `unless-stopped` |

6. Nella sezione **Environment variables** compila:

   | Variabile | Valore |
   |---|---|
   | `TELEGRAM_BOT_TOKEN` | il token del punto 1 |
   | `OPENROUTER_API_KEY` | la chiave del punto 2 |
   | `TELEGRAM_ALLOWED_CHAT_ID` | **lascialo vuoto** per ora (punto 8) |
   | `TZ` | `Europe/Rome` |

   Le altre variabili hanno già valori adatti; trovi il significato di ciascuna in fondo alla guida.
7. Clicca **Install**. CasaOS scarica l'immagine (qualche centinaio di MB, soprattutto per ffmpeg) e avvia il container.

La cartella `/DATA/AppData/dispensa-vocale` viene creata automaticamente e i permessi li sistema il container stesso (gira poi come utente 1000:1000, modificabile con `PUID`/`PGID`).

Se l'**Import** segnala un errore sulla sezione `x-casaos`, cancella dal compose tutto il blocco `x-casaos:` in fondo (serve solo per titolo e icona) e riprova.

---

## 8. Autorizza la tua chat

1. Su Telegram apri il tuo bot e premi **Avvia** (o scrivi `/start`).
2. Finché `TELEGRAM_ALLOWED_CHAT_ID` è vuoto il bot risponde:
   > 👋 Il tuo chat_id è `123456789`.
3. In CasaOS passa il mouse sull'icona dell'app → **⋮** → **Settings**.
4. Inserisci il numero in `TELEGRAM_ALLOWED_CHAT_ID` e clicca **Save**: CasaOS ricrea il container con la nuova impostazione.
5. Scrivi di nuovo `/start`: ora ricevi la guida d'uso del bot.

Da questo momento il bot ignora qualunque altra chat.

---

## 9. Primo test

1. Manda un **vocale** al bot: *«Mozzarella due pezzi scade il quindici, latte intero scade il venti ottobre, quattro banane»*.
2. Controlla la **bozza** e premi **✅ Salva**. Prova anche **✏️ Correggi**.
3. `/scorte` per vedere la dispensa; tocca un prodotto per la sua scheda.
4. Per provare subito il riepilogo delle scadenze imposta l'orario a un paio di minuti da ora (es. `/orario 21:47`), aspetta il messaggio, poi rimetti l'orario preferito (es. `/orario 08:45`).

Tutti i comandi: `/aiuto`.

---

## 10. Log e stato

Via SSH sul server CasaOS:

```bash
sudo docker ps --filter name=dispensa-vocale     # STATUS deve diventare "(healthy)" dopo qualche minuto
sudo docker logs -f --tail 100 dispensa-vocale   # Ctrl+C per uscire
```

All'avvio corretto, nei log (in JSON) trovi:

```
"msg": "Categorie iniziali create: 13"
"msg": "Avvio polling (STT=openai/gpt-4o-mini-transcribe, LLM=google/gemini-2.5-flash-lite)"
"msg": "Bot avviato come @dispensa_mario_bot"
```

---

## 11. Aggiornare l'app

Quando modifichi il codice (o ricevi una nuova versione dello zip):

1. **Pubblica il codice nuovo:**
   - Terminale: sostituisci i file, poi `git add . && git commit -m "Aggiornamento" && git push`.
   - GitHub Desktop: **Commit to main** → **Push origin**.
2. **Attendi la build** nella scheda **Actions** (spunta verde): viene pubblicata una nuova `:latest`.
3. **Aggiorna in CasaOS.** Prova nell'ordine:
   - icona dell'app → **⋮** → se compare un'opzione di aggiornamento/*Update*, usala;
   - altrimenti, via SSH, scarica la nuova immagine e poi in CasaOS apri **Settings** dell'app e premi **Save** per ricreare il container:
     ```bash
     sudo docker pull ghcr.io/tuo-utente-github/dispensa-vocale:latest
     ```
4. Verifica con i log (punto 10). Il database viene migrato automaticamente.

**Versioni fisse e ritorno indietro.** Se crei un tag Git che inizia con `v` (es. `git tag v1.0.1 && git push --tags`), Actions pubblica anche l'immagine `:1.0.1`. In CasaOS puoi usare quel tag al posto di `latest` nel campo Docker Image per bloccare una versione, o per tornare a una precedente se un aggiornamento non ti convince.

---

## 12. Backup e ripristino

- Ogni notte alle 03:30 il bot salva una copia del database in `/DATA/AppData/dispensa-vocale/backup/` (ultimi 14 giorni). Puoi scaricarla dall'app **Files** di CasaOS.
- Il file vivo è `/DATA/AppData/dispensa-vocale/dispensa.db`.

**Ripristino** (via SSH):

```bash
sudo docker stop dispensa-vocale
cd /DATA/AppData/dispensa-vocale
sudo cp backup/dispensa-20261012.db dispensa.db
sudo rm -f dispensa.db-wal dispensa.db-shm
sudo docker start dispensa-vocale
```

---

## 13. Risoluzione problemi

| Sintomo | Causa probabile | Soluzione |
|---|---|---|
| Actions: fase **test** rossa | Un test non passa | Apri l'esecuzione, leggi il log del passo *Test* |
| Actions: fase **image** rossa con `denied` o `permission` | Permessi del workflow | Repository → **Settings → Actions → General → Workflow permissions** → *Read and write permissions*, poi **Re-run jobs** |
| CasaOS: `unauthorized` o `denied` durante il download | Immagine privata | Rendila pubblica o fai `docker login` (punto 6) |
| CasaOS: `manifest unknown` o `not found` | Nome sbagliato, maiuscole, o build non ancora finita | Controlla il nome in minuscolo e la spunta verde in Actions |
| `no matching manifest for linux/arm/v7` o `exec format error` | Sistema ARM a 32 bit | Serve un sistema operativo a 64 bit |
| Il container si ferma subito; nei log `TELEGRAM_BOT_TOKEN mancante` o `OPENROUTER_API_KEY mancante` | Variabili non compilate | **Settings** dell'app → compila → **Save** |
| Il bot non risponde | Token errato o chat non autorizzata | Verifica il token (@BotFather → `/mybots` → *API Token*) e `TELEGRAM_ALLOWED_CHAT_ID`; controlla i log |
| Log: `Permission denied` su `/data` | Disco che non permette il cambio di proprietario | Imposta `PUID`/`PGID` uguali al proprietario della cartella |
| Bozza con "⚠️ … errore 401 / 402 / 404" | Chiave OpenRouter errata / credito finito / modello non disponibile | Nuova chiave, ricarica crediti o cambia `STT_MODEL`/`LLM_MODEL` |
| "servizio non raggiungibile" | Rete o OpenRouter momentaneamente giù | **🔁 Riprova** più tardi |
| Import del compose rifiutato | Sezione `x-casaos` non accettata dalla tua versione di CasaOS | Cancella il blocco `x-casaos:` e reimporta |
| Icona dell'app assente | Repository privato o nome utente non sostituito | È solo estetica; puoi lasciare così |

---

## 14. Sicurezza

- Token e chiave stanno **solo** nelle impostazioni dell'app in CasaOS, mai su GitHub. Il repository può restare pubblico.
- Chi accede alla dashboard di CasaOS vede quelle impostazioni: usa una password robusta e non esporre CasaOS su Internet (accedi tramite Tailscale).
- Il bot risponde solo alla tua chat e non apre porte.
- Se un segreto finisce in giro: revoca il token con @BotFather (`/revoke`) e la chiave su OpenRouter, poi aggiorna le variabili dell'app e premi **Save**.

---

## Riferimento: variabili d'ambiente

| Variabile | Default | Significato |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | — | Token di @BotFather (obbligatorio) |
| `TELEGRAM_ALLOWED_CHAT_ID` | vuoto | La tua chat; vuoto = modalità configurazione |
| `OPENROUTER_API_KEY` | — | Chiave OpenRouter (obbligatoria) |
| `STT_MODEL` | `openai/gpt-4o-mini-transcribe` | Modello di trascrizione |
| `LLM_MODEL` | `google/gemini-2.5-flash-lite` | Modello che struttura la spesa |
| `STT_BASE_URL`, `LLM_BASE_URL` | `https://openrouter.ai/api/v1` | Endpoint compatibili OpenAI |
| `TZ` | `Europe/Rome` | Fuso orario |
| `NOTIFY_TIME` | `08:45` | Orario iniziale del riepilogo (poi `/orario`) |
| `DEFAULT_ALERT_DAYS` | `3,1` | Preavviso iniziale (poi `/soglie`) |
| `KEEP_AUDIO` | `false` | `true` per conservare i vocali |
| `MAX_AUDIO_MINUTES` | `10` | Durata massima di un vocale |
| `BACKUP_KEEP_DAYS` | `14` | Giorni di backup conservati |
| `PUID`, `PGID` | `1000` | Utente con cui gira l'app |
| `DATA_DIR` | `/data` | Cartella dati dentro il container (non cambiarla) |
| `LOG_LEVEL` | `INFO` | `DEBUG` per log più dettagliati |
