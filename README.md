# Dispensa Vocale

Detti la spesa a voce su Telegram, il bot la trascrive e tiene l'inventario della dispensa per lotti, con le date di scadenza. Ogni mattina ti avvisa su Telegram di cosa sta per scadere. Da un'interfaccia web (anche aggiunta alla Home dell'iPhone) consulti e modifichi la dispensa.

<p>
  <img src="docs/web-dispensa.png" width="300" alt="Interfaccia web: elenco della dispensa con le date di scadenza colorate per urgenza">
  &nbsp;
  <img src="docs/web-prodotto.png" width="300" alt="Interfaccia web: scheda di un prodotto con i suoi lotti">
</p>

- **Inserimento vocale:** Telegram → trascrizione (`openai/gpt-4o-mini-transcribe`) → strutturazione (`google/gemini-2.5-flash-lite`), entrambi via [OpenRouter](https://openrouter.ai). Costo tipico: circa 0,10 $ al mese.
- **Interfaccia web:** dispensa, scadenze, aggiunta manuale, modifica di lotti e prodotti, impostazioni. Pensata per il telefono, nessun login (va usata in rete locale o via Tailscale).
- **Un solo container Docker:** bot, interfaccia web, avvisi e backup girano insieme, con un database SQLite.

## Indice

1. [Cosa ti serve](#1-cosa-ti-serve)
2. [Guida al bot Telegram: crearlo e personalizzarlo](#2-guida-al-bot-telegram-crearlo-e-personalizzarlo)
3. [Chiave OpenRouter](#3-chiave-openrouter)
4. [Installazione A — Server con Docker](#4-installazione-a--server-con-docker)
5. [Installazione B — CasaOS](#5-installazione-b--casaos)
6. [Primo avvio: autorizza la tua chat e imposta il bot](#6-primo-avvio-autorizza-la-tua-chat-e-imposta-il-bot)
7. [Interfaccia web](#7-interfaccia-web)
8. [Uso quotidiano](#8-uso-quotidiano) — con le [API per altri programmi](#81-api-per-altri-programmi)
9. [Aggiornare l'app](#9-aggiornare-lapp)
10. [Backup e ripristino](#10-backup-e-ripristino)
11. [Risoluzione problemi](#11-risoluzione-problemi)
12. [Sicurezza](#12-sicurezza)
13. [Riferimento: variabili d'ambiente](#13-riferimento-variabili-dambiente)
14. [Sviluppo](#14-sviluppo)

Le sezioni 1–3 valgono per tutti. Poi scegli **una** installazione: la **A** per un server Linux con Docker, la **B** per CasaOS. Dalla 6 in avanti le istruzioni tornano comuni.

---

## 1. Cosa ti serve

| Cosa | Note |
|---|---|
| Un server sempre acceso | PC, mini PC, NAS o Raspberry Pi 4/5 con **sistema a 64 bit** (amd64 o arm64). Bastano 512 MB di RAM liberi. |
| Docker (installazione A) oppure CasaOS (installazione B) | |
| Telegram sul telefono | Per creare il bot e usarlo. |
| Un account [OpenRouter](https://openrouter.ai) con qualche dollaro di credito | 5 $ bastano per mesi. |
| Facoltativo: [Tailscale](https://tailscale.com) | Per usare l'interfaccia web fuori casa. |

Il bot ha bisogno solo di connessioni **in uscita** verso `api.telegram.org` e `openrouter.ai`. L'unica porta in ingresso è quella dell'interfaccia web (8080), da usare in rete locale o via Tailscale.

---

## 2. Guida al bot Telegram: crearlo e personalizzarlo

### 2.1 Crea il bot

1. Su Telegram cerca **@BotFather** (ha la spunta blu) e apri la chat.
2. Scrivi `/newbot`.
3. **Nome** visualizzato: per esempio `Dispensa di casa`. Puoi cambiarlo quando vuoi.
4. **Username**: deve finire con `bot` ed essere unico, per esempio `dispensa_marco_bot`. Non si può cambiare.
5. BotFather risponde con un **token** simile a `7412345678:AAH...xyz`. Copialo: è la password del bot, non condividerlo con nessuno.

### 2.2 Personalizzalo (facoltativo)

Sempre in @BotFather, scrivi `/mybots`, scegli il tuo bot e poi **Edit Bot**:

| Opzione | Cosa fare |
|---|---|
| **Edit Botpic** | Manda un'immagine quadrata: puoi usare `casaos/icon.png` di questo repository. |
| **Edit Description** | Il testo che vedi prima di premere *Avvia*, es. «Mandami un vocale con la spesa e le scadenze». |
| **Edit About** | Il testo breve nel profilo del bot, es. «La dispensa di casa». |
| **Edit Commands** | Non serve: il bot imposta da solo il menu dei comandi al primo avvio. |

Il bot non va aggiunto a gruppi e non ha bisogno di altre impostazioni: risponderà solo alla tua chat, che autorizzerai al [punto 6](#6-primo-avvio-autorizza-la-tua-chat-e-imposta-il-bot).

---

## 3. Chiave OpenRouter

1. Registrati su **openrouter.ai**.
2. Menu → **Credits**: carica un piccolo importo (es. 5 $).
3. Menu → **Keys** → **Create Key**, nome `dispensa-vocale`. Se la finestra lo consente, imposta un **limite di credito** (es. 2 $): protegge da consumi imprevisti.
4. Copia la chiave (`sk-or-v1-...`): viene mostrata **una sola volta**.
5. Su **openrouter.ai/models** verifica che esistano `openai/gpt-4o-mini-transcribe` e `google/gemini-2.5-flash-lite`. Se un giorno uno dei due non fosse più disponibile, scegline un altro e cambia `STT_MODEL` o `LLM_MODEL`.
6. Se in **Settings → Privacy** hai limitato modelli o provider, assicurati che questi due siano ammessi.

---

## 4. Installazione A — Server con Docker

> Usi CasaOS? Salta alla [installazione B](#5-installazione-b--casaos).

### 4.1 Installa Docker (se manca)

Collegati al server (anche via Tailscale: `ssh utente@nome-server`) e verifica:

```bash
docker --version
docker compose version
```

Se uno dei due comandi fallisce:

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
```

Esci e rientra nella sessione SSH, poi ripeti la verifica.

### 4.2 Scarica il progetto

```bash
git clone https://github.com/marcoellecode/dispensa-vocale.git
cd dispensa-vocale
```

### 4.3 Configura

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

Compila almeno:

```dotenv
TELEGRAM_BOT_TOKEN=7412345678:AAH...xyz      # il token del punto 2
TELEGRAM_ALLOWED_CHAT_ID=                    # lascialo vuoto per ora (punto 6)
OPENROUTER_API_KEY=sk-or-v1-...              # la chiave del punto 3
```

Il resto può restare com'è (significato di ogni variabile nella [sezione 13](#13-riferimento-variabili-dambiente)). In `nano` salvi con `Ctrl+O` e `Invio`, esci con `Ctrl+X`.

L'interfaccia web usa la porta **8080** del server. Se è già occupata, in `docker-compose.yml` cambia il primo numero di `"8080:8080"`, per esempio `"8090:8080"`.

### 4.4 Avvia

```bash
mkdir -p data
docker compose up -d --build
docker compose logs -f
```

La prima volta l'immagine viene costruita sul server (1–3 minuti). Nei log devi vedere:

```
"msg": "Categorie iniziali create: 13"
"msg": "Interfaccia web su http://0.0.0.0:8080"
"msg": "Bot avviato come @dispensa_marco_bot"
```

Esci dai log con `Ctrl+C` (il container continua a girare). I permessi della cartella `data` li sistema il container da solo.

In alternativa alla build locale puoi usare l'immagine già pronta: in `docker-compose.yml` sostituisci `build: .` con `image: ghcr.io/marcoellecode/dispensa-vocale:latest` e lancia `docker compose up -d`.

Prosegui con il [punto 6](#6-primo-avvio-autorizza-la-tua-chat-e-imposta-il-bot).

---

## 5. Installazione B — CasaOS

CasaOS installa app partendo da **immagini Docker già pronte**. Questo repository le costruisce in automatico con **GitHub Actions** a ogni modifica di `main` e le pubblica su GitHub Container Registry:

```
ghcr.io/marcoellecode/dispensa-vocale:latest
```

Le immagini sono per amd64 e arm64.

### 5.1 Verifica che l'immagine sia scaricabile

L'immagine deve essere **pubblica**, altrimenti CasaOS non riesce a scaricarla:

1. Su GitHub apri il profilo **marcoellecode** → scheda **Packages** → **dispensa-vocale**.
2. **Package settings** → in fondo, *Danger Zone* → **Change visibility** → **Public**.

Basta farlo una volta.

### 5.2 Installa l'app

1. Apri [`casaos/docker-compose.casaos.yml`](casaos/docker-compose.casaos.yml) e copia tutto il contenuto (su GitHub: pulsante **Raw**, poi seleziona tutto).
2. Dashboard di CasaOS → accanto a **Apps** clicca **+** → **Install a customized app**.
3. In alto a destra **Import**, incolla il compose e premi **Submit**.
4. Controlla il modulo:

   | Campo | Valore |
   |---|---|
   | Docker Image | `ghcr.io/marcoellecode/dispensa-vocale:latest` |
   | Web UI | porta `8080` |
   | Ports | host `8080` → container `8080` (se l'8080 è già usata da un'altra app, cambia solo quella dell'host, es. `8090`) |
   | Volumes | host `/DATA/AppData/dispensa-vocale` → container `/data` |

5. In **Environment variables** compila:

   | Variabile | Valore |
   |---|---|
   | `TELEGRAM_BOT_TOKEN` | il token del punto 2 |
   | `OPENROUTER_API_KEY` | la chiave del punto 3 |
   | `TELEGRAM_ALLOWED_CHAT_ID` | **vuoto** per ora (punto 6) |

6. **Install**. CasaOS scarica l'immagine (qualche centinaio di MB) e avvia l'app. Sulla dashboard compare l'icona **Dispensa Vocale**: cliccandola si apre l'interfaccia web.

Se l'**Import** segnala un errore sulla sezione `x-casaos`, cancella dal compose il blocco `x-casaos:` in fondo (serve solo per titolo e icona) e riprova.

### 5.3 Log

Via SSH sul server CasaOS:

```bash
sudo docker ps --filter name=dispensa-vocale     # dopo qualche minuto: "(healthy)"
sudo docker logs -f --tail 100 dispensa-vocale   # Ctrl+C per uscire
```

Prosegui con il [punto 6](#6-primo-avvio-autorizza-la-tua-chat-e-imposta-il-bot).

---

## 6. Primo avvio: autorizza la tua chat e imposta il bot

Il bot risponde a **una sola chat**, la tua.

1. Su Telegram apri il bot (cerca il suo username) e premi **Avvia** (o scrivi `/start`).
2. Finché `TELEGRAM_ALLOWED_CHAT_ID` è vuoto, il bot risponde:
   > 👋 Il tuo chat_id è `123456789`.
3. Inserisci quel numero:
   - **Docker:** in `.env` (`TELEGRAM_ALLOWED_CHAT_ID=123456789`), poi `docker compose up -d --force-recreate`.
   - **CasaOS:** icona dell'app → **⋮** → **Settings** → variabile `TELEGRAM_ALLOWED_CHAT_ID` → **Save**.
4. Scrivi di nuovo `/start`: ora ricevi la guida d'uso. Da qui in poi il bot ignora qualunque altra chat.

**Prime impostazioni** (facoltative; si cambiano anche dall'interfaccia web, in *Impostazioni*):

| Cosa | Comando |
|---|---|
| Orario del riepilogo giornaliero delle scadenze (default 08:45) | `/orario 08:00` |
| Preavviso per una categoria, in giorni prima della scadenza | `/soglie latticini 3,1` |
| Vedere tutti i preavvisi | `/soglie` |

**Prova:** manda un vocale con *«Mozzarella due pezzi scade il quindici, latte intero scade il venti ottobre, quattro banane»*. Arriva una **bozza**: controllala e premi **✅ Salva**. Per verificare subito il riepilogo, imposta l'orario a un paio di minuti da adesso con `/orario`, aspetta il messaggio, poi rimetti quello che preferisci.

Consiglio: fissa la chat del bot in alto in Telegram e lascia attive le notifiche, così l'avviso del mattino non ti sfugge.

---

## 7. Interfaccia web

Apri dal browser:

```
http://IP-DEL-SERVER:8080
```

Per esempio `http://192.168.1.50:8080`; in CasaOS basta cliccare l'icona dell'app. Fuori casa, con Tailscale attivo, usa l'indirizzo Tailscale del server (`http://100.x.y.z:8080` o `http://nome-server:8080`).

| Sezione | Cosa fai |
|---|---|
| **Dispensa** | Tutti i prodotti per categoria, con ricerca e filtro. La data di scadenza più vicina è colorata: verde va bene, giallo scade presto, arancione da consumare subito, rosso barrato scaduto. |
| **Scheda prodotto** | Lotti con *−1*, *Finito*, *Buttato*; *Modifica lotto* per correggere quantità, unità e data; aggiunta di un lotto; nome, categoria e avviso personalizzato; eliminazione del prodotto. |
| **Scadenze** | Cosa scade nei prossimi 3, 7, 14 o 30 giorni, con le stesse azioni rapide. Il numero rosso sulla scheda indica i prodotti scaduti o da consumare subito. |
| **Aggiungi** | Aggiunta manuale: nome (con suggerimenti dai prodotti già noti), quantità, unità, scadenza, categoria. Se il prodotto esiste già, diventa un nuovo lotto. Senza data, la scadenza viene stimata dalla categoria. |
| **Storico** | Tutte le aggiunte, i consumi, gli scarti e le correzioni, giorno per giorno: ultimi 7, 30, 90 giorni o tutto, con filtro per tipo. Ogni movimento dice se è stato fatto dal sito o dalle API. Nella scheda di un prodotto c'è il suo storico. |
| **Impostazioni** | Orario del riepilogo, avvisi per categoria, costi API del mese, download CSV, link alla guida delle API. |
| **API** (`/api`) | Pagina che spiega come leggere e modificare la dispensa da altri programmi: vedi [§8.1](#81-api-per-altri-programmi). |

Bot e web condividono gli stessi dati: una modifica fatta da una parte si vede subito dall'altra.

**Sulla Home dell'iPhone:** apri l'indirizzo in Safari → pulsante **Condividi** → **Aggiungi alla schermata Home**. L'app compare con la sua icona.

---

## 8. Uso quotidiano

| Cosa vuoi fare | Telegram | Web |
|---|---|---|
| Registrare la spesa | Vocale o testo → bozza → *Salva* | *Aggiungi* |
| Correggere una bozza | *Correggi*, oppure rispondi alla bozza con la correzione | — |
| Correggere una singola voce della bozza | *✏️ 1, 2…* → *Nome* o *Scadenza* (scritti), *Categoria* (pulsanti) | — |
| Prodotto ambiguo (≈) | *✔ è lui* (il bot impara il sinonimo) o *🆕 nuovo* | — |
| Dare un nome preciso a un prodotto | Scrivilo tra virgolette: *2 "pizzette" al 20*, anche in *Correggi* | *Aggiungi* |
| Togliere un sinonimo sbagliato | Scheda prodotto → *🏷 Sinonimi* | Scheda prodotto → *Riconosciuto anche come* |
| Segnare un consumo | «ho finito il latte», «ho buttato lo yogurt» | *Finito*, *Buttato*, *−1* |
| Vedere la dispensa | `/scorte` (per categoria), `/ordine` (per scadenza), `/cerca mozzarella` | *Dispensa* |
| Vedere cosa è entrato e uscito | `/storico`, `/storico 30`, `/storico latte`; scheda prodotto → *🕘 Storico* | *Storico*; scheda prodotto → *Storico* |
| Vedere cosa scade | `/scadenze`, `/scadenze 14` | *Scadenze* |
| Correggere quantità o data di un lotto | — | Scheda prodotto → *Modifica lotto* |
| Preavviso per categoria | `/soglie latticini 5,2` | *Impostazioni* |
| Preavviso per un prodotto | Scheda prodotto → ⏱ | Scheda prodotto → *Avviso di scadenza* |
| Orario del riepilogo | `/orario 08:45` | *Impostazioni* |
| Esportare l'inventario | `/export` | *Impostazioni* → CSV |
| Spesa API del mese | `/costi` | *Impostazioni* |

Gli avvisi: ogni lotto viene notificato una sola volta per ciascuna soglia (es. `3,1` = 3 giorni prima e il giorno prima), più il giorno della scadenza e il giorno dopo. Il pulsante *⏰* nel riepilogo rimanda a domani. Se il server era spento all'orario del riepilogo, il messaggio arriva appena riparte.

**`/ordine`** elenca ogni confezione (lotto) dalla scadenza più vicina alla più lontana, così vedi subito cosa consumare prima; quelle senza data sono in fondo. I pulsanti *📅 Per scadenza* e *📂 Per categoria* passano da `/scorte` a `/ordine` e viceversa.

Sotto `/scorte` e `/ordine` c'è un solo pulsante **✏️ Modifica**: aprendolo compaiono, nello stesso messaggio, i pulsanti di tutti i prodotti (30 per pagina, con ◀️ ▶️). Tocca un prodotto per aprirne la scheda; *✖️ Chiudi* li richiude. Così la conversazione non si allunga.

**Storico** (dalla versione 1.4): ogni aggiunta, consumo, scarto, correzione ed eliminazione viene registrata con data, ora e provenienza (Telegram, sito o API), anche se poi il prodotto viene eliminato. Al primo avvio della 1.4 l'app ricostruisce il passato dai dati che aveva già: gli acquisti e i consumi detti a Telegram con le quantità, le confezioni aggiunte o chiuse dal sito solo con la data. I consumi parziali fatti con *−1* prima della 1.4 non si possono recuperare. Le voci ricostruite sono segnate con **≈**.

**Nomi:** il bot riusa i nomi dei prodotti già in dispensa solo se è lo stesso prodotto (plurale, sinonimo). Se vuoi essere sicuro del nome, scrivilo tra virgolette (`"…"` o `«…»`): viene usato così com'è e non viene mai collegato a un altro prodotto o a un sinonimo. Lo stesso vale per il nome scritto con *✏️ Nome* nella bozza.

### 8.1 API per altri programmi

L'app ha delle API JSON per leggere e modificare la dispensa da altri programmi: Comandi Rapidi di iPhone, Home Assistant, script. La guida completa, con gli esempi già pronti con l'indirizzo del tuo server, è nel sito: **Impostazioni → Come usare le API** (`http://IP-DEL-SERVER:8080/api`).

In breve, l'indirizzo di base è `http://IP-DEL-SERVER:8080/api/v1`:

| Richiesta | Cosa fa |
|---|---|
| `GET /info` | Riepilogo: quanti prodotti, lotti, scaduti |
| `GET /prodotti` | Prodotti con quantità, scadenza più vicina e lotti (`?ordine=scadenza`, `?q=latte`) |
| `GET /lotti` | Lotti dal più vicino alla scadenza (`?entro_giorni=7`) |
| `GET /scadenze?giorni=7` | Cosa scade entro N giorni, compresi gli scaduti |
| `GET /storico?giorni=30` | Aggiunte, consumi, scarti e modifiche (`&tipo=buttato`, `&prodotto_id=12`) |
| `POST /lotti` | Aggiunge: `{"nome": "mozzarella", "quantita": 2, "scadenza": "2026-12-24"}` |
| `POST /prodotti/{id}/consuma` | Consuma dal lotto che scade prima |
| `PATCH /lotti/{id}` | Corregge quantità, unità o scadenza |

Le API non chiedono password, come il resto del sito (vedi [Sicurezza](#12-sicurezza)). La documentazione tecnica completa è in `/api/v1/docs`.

---

## 9. Aggiornare l'app

Ogni push su `main` fa partire **GitHub Actions** (scheda *Actions* del repository): esegue i test e pubblica la nuova `ghcr.io/marcoellecode/dispensa-vocale:latest`. Un tag Git `vX.Y.Z` pubblica anche l'immagine `:X.Y.Z`, utile per bloccare una versione o tornare indietro.

**Docker:**

```bash
cd dispensa-vocale
git pull
docker compose up -d --build
```

**CasaOS:** quando la build in *Actions* ha la spunta verde, icona dell'app → **⋮** → aggiornamento, se disponibile. Altrimenti, via SSH:

```bash
sudo docker pull ghcr.io/marcoellecode/dispensa-vocale:latest
```

poi **Settings** dell'app → **Save** per ricreare il container. Il database viene migrato automaticamente all'avvio.

### Passaggio alla versione 1.1 (interfaccia web)

La 1.1 aggiunge l'interfaccia web, che ha bisogno della **porta 8080**: un'installazione fatta prima va aggiornata una volta sola.

- **Docker:** `git pull` porta già la sezione `ports` in `docker-compose.yml`; poi `docker compose up -d --build`.
- **CasaOS:** dopo aver scaricato la nuova immagine, apri **Settings** dell'app e:
  1. in **Ports** aggiungi host `8080` → container `8080`, protocollo TCP;
  2. in **Web UI** imposta la porta `8080`;
  3. **Save**.

  In alternativa elimina l'app e reimportala con il nuovo `casaos/docker-compose.casaos.yml`. I dati in `/DATA/AppData/dispensa-vocale` restano, ma dovrai reinserire token, chiave e chat_id.

---

## 10. Backup e ripristino

Ogni notte alle 03:30 il bot salva una copia del database (ultimi 14 giorni):

| Installazione | Cartella dei backup |
|---|---|
| Docker | `data/backup/` nella cartella del progetto |
| CasaOS | `/DATA/AppData/dispensa-vocale/backup/` (scaricabile dall'app **Files**) |

**Ripristino** (esempio CasaOS; con Docker usa `docker compose stop`/`start` e la cartella `data`):

```bash
sudo docker stop dispensa-vocale
cd /DATA/AppData/dispensa-vocale
sudo cp backup/dispensa-20261012.db dispensa.db
sudo rm -f dispensa.db-wal dispensa.db-shm
sudo docker start dispensa-vocale
```

---

## 11. Risoluzione problemi

| Sintomo | Causa probabile | Soluzione |
|---|---|---|
| Il container si ferma subito; log `TELEGRAM_BOT_TOKEN mancante` o `OPENROUTER_API_KEY mancante` | Variabili non compilate | Compilale e ricrea il container |
| Log `Bot non avviato (…): nuovo tentativo` | Token errato o Telegram irraggiungibile | Verifica il token (@BotFather → `/mybots` → *API Token*). L'interfaccia web funziona comunque |
| Il bot non risponde | Chat non autorizzata | Controlla `TELEGRAM_ALLOWED_CHAT_ID`; svuotalo e rifai il punto 6 |
| L'interfaccia web non si apre | Porta non pubblicata o occupata | Controlla la mappatura 8080 (punti 4.3, 5.2, 9); prova `http://IP:8080/health` |
| Bozza con "⚠️ … errore 401 / 402 / 404" | Chiave errata / credito finito / modello non disponibile | Nuova chiave, ricarica crediti o cambia `STT_MODEL`/`LLM_MODEL` |
| "servizio non raggiungibile" | Rete o OpenRouter momentaneamente giù | **🔁 Riprova** più tardi: l'audio è conservato |
| "Non ho sentito nulla" | Vocale troppo basso o vuoto | Avvicina il telefono e riprova |
| CasaOS: `unauthorized`/`denied` scaricando l'immagine | Immagine privata | Punto 5.1 |
| CasaOS: `manifest unknown` | Build non ancora finita | Attendi la spunta verde in *Actions* |
| `exec format error` | Sistema ARM a 32 bit | Serve un sistema a 64 bit |
| Log `Permission denied` su `/data` | Disco che non permette il cambio di proprietario | Imposta `PUID`/`PGID` del proprietario della cartella |
| Actions: fase *image* rossa con `denied` | Permessi del workflow | Repository → **Settings → Actions → General → Workflow permissions** → *Read and write*, poi **Re-run jobs** |

---

## 12. Sicurezza

- **L'interfaccia web e le API non hanno login, per scelta.** Chiunque raggiunga la porta 8080 può vedere e modificare la dispensa. Va bene in una rete di casa fidata e via Tailscale. **Non** pubblicarla su Internet: niente port forwarding sul router, niente tunnel pubblici.
- Il bot risponde solo alla tua chat e comunica solo in uscita.
- Token e chiave stanno solo nel `.env` (Docker) o nelle impostazioni dell'app (CasaOS), mai su GitHub: il `.gitignore` esclude il `.env`.
- Nei log token e chiavi sono sostituiti da `***`.
- I vocali vengono cancellati dopo la conferma o l'annullamento della bozza (salvo `KEEP_AUDIO=true`).
- Se un segreto finisce in giro: revoca il token con @BotFather (`/revoke`) e la chiave su OpenRouter, poi aggiorna la configurazione.

---

## 13. Riferimento: variabili d'ambiente

| Variabile | Default | Significato |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | — | Token di @BotFather (obbligatorio) |
| `TELEGRAM_ALLOWED_CHAT_ID` | vuoto | La tua chat; vuoto = modalità configurazione |
| `OPENROUTER_API_KEY` | — | Chiave OpenRouter (obbligatoria) |
| `STT_MODEL` | `openai/gpt-4o-mini-transcribe` | Modello di trascrizione |
| `LLM_MODEL` | `google/gemini-2.5-flash-lite` | Modello che struttura la spesa |
| `STT_BASE_URL`, `LLM_BASE_URL` | `https://openrouter.ai/api/v1` | Endpoint compatibili OpenAI |
| `STT_API_KEY`, `LLM_API_KEY` | vuoto | Chiavi diverse per i due stadi (vuoto = `OPENROUTER_API_KEY`) |
| `TZ` | `Europe/Rome` | Fuso orario |
| `NOTIFY_TIME` | `08:45` | Orario iniziale del riepilogo (poi `/orario` o web) |
| `DEFAULT_ALERT_DAYS` | `3,1` | Preavviso iniziale di riserva |
| `KEEP_AUDIO` | `false` | `true` per conservare i vocali |
| `MAX_AUDIO_MINUTES` | `10` | Durata massima di un vocale |
| `BACKUP_KEEP_DAYS` | `14` | Giorni di backup conservati |
| `WEB_ENABLED` | `true` | `false` per spegnere l'interfaccia web |
| `WEB_PORT` | `8080` | Porta interna dell'interfaccia web (quella esterna si cambia nella mappatura delle porte) |
| `PUID`, `PGID` | `1000` | Utente con cui gira l'app |
| `DATA_DIR` | `/data` | Cartella dati dentro il container (non cambiarla) |
| `LOG_LEVEL` | `INFO` | `DEBUG` per log più dettagliati |

---

## 14. Sviluppo

```bash
pip install -r requirements.txt pytest pytest-asyncio
python -m pytest
```

I test non chiamano servizi esterni: Telegram e OpenRouter sono simulati, ffmpeg viene usato davvero.

```
app/
├── main.py            avvio: migrazioni, bot e interfaccia web nello stesso event loop
├── config.py          impostazioni da variabili d'ambiente
├── healthcheck.py     healthcheck del container (database, job del bot, web)
├── ai/                client OpenRouter: trascrizione, LLM, prompt, schema JSON
├── bot/               handler Telegram, pulsanti, bozze, messaggi, job pianificati
├── web/               interfaccia web: server.py (FastAPI), templates/, static/
├── services/          logica condivisa: inventario, riconoscimento prodotti, date, avvisi, bozze, report
└── db/                modelli, sessioni, categorie iniziali
alembic/               migrazioni dello schema
tests/                 test unitari e d'integrazione
casaos/                compose e icona per CasaOS
docs/                  specifica e immagini
.github/workflows/     test + immagine multi-architettura su ghcr.io
```

La specifica completa è in [`docs/SPECIFICA.md`](docs/SPECIFICA.md).

Font dell'interfaccia: [Atkinson Hyperlegible Next](https://www.brailleinstitute.org/freefont/) e [Doto](https://github.com/oliverlalan/Doto), entrambi con licenza SIL Open Font License (testi in `app/web/static/fonts/`).
