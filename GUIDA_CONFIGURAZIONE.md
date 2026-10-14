# Dispensa Vocale — Guida di configurazione passo passo

Questa guida porta da zero al bot funzionante sul tuo server: Telegram, OpenRouter, Docker, primo avvio, test e manutenzione. Tempo richiesto: circa 30 minuti.

---

## 0. Cosa ti serve

| Cosa | Note |
|---|---|
| Server Linux sempre acceso | Basta poco: 1 vCPU, 512 MB RAM liberi, 1 GB di disco. Funziona anche su Raspberry Pi 4/5 (64 bit). |
| Accesso al server via Tailscale | Lo usi solo per amministrarlo (SSH). Il bot **non** richiede porte aperte. |
| Docker + Docker Compose | Il punto 2 spiega come installarli se mancano. |
| Telegram sull'iPhone | Per creare il bot e usarlo. |
| Account OpenRouter con qualche dollaro di credito | Per trascrizione e LLM. 5 $ bastano per mesi. |
| Il pacchetto `dispensa-vocale.zip` | Contiene il codice. |

Il container ha bisogno solo di connessioni **in uscita** verso `api.telegram.org` e `openrouter.ai`.

---

## 1. Collegati al server

Dal computer (o dall'iPhone con un'app SSH come Termius/Blink), con Tailscale attivo:

```bash
ssh tuo-utente@nome-server        # nome MagicDNS di Tailscale, oppure l'IP 100.x.y.z
```

Tutti i comandi seguenti si eseguono sul server.

---

## 2. Installa Docker (salta se già presente)

Verifica:

```bash
docker --version
docker compose version
```

Se uno dei due comandi fallisce, installa Docker con lo script ufficiale:

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
```

Esci e rientra nella sessione SSH (serve per il gruppo `docker`), poi ripeti la verifica. Devi vedere qualcosa come `Docker Compose version v2.x`.

---

## 3. Copia il progetto sul server

Dal **tuo computer** (non dal server), nella cartella dove hai scaricato lo zip:

```bash
scp dispensa-vocale.zip tuo-utente@nome-server:~
```

Poi **sul server**:

```bash
cd ~
sudo apt-get install -y unzip      # solo se unzip manca
unzip dispensa-vocale.zip
cd dispensa
ls
```

Devi vedere `Dockerfile`, `docker-compose.yml`, `.env.example`, la cartella `app/` e le altre.

---

## 4. Crea il bot Telegram

1. Su Telegram cerca **@BotFather** (ha la spunta blu) e apri la chat.
2. Scrivi `/newbot`.
3. **Nome** visualizzato: per esempio `Dispensa di casa`.
4. **Username**: deve finire con `bot` ed essere unico, per esempio `dispensa_mario_bot`.
5. BotFather risponde con un **token** simile a `7412345678:AAH...xyz`. Copialo: è la password del bot, non condividerlo.

Opzionali, sempre in @BotFather:
- `/setuserpic` per l'immagine del bot;
- `/setdescription` per il testo mostrato prima di avviarlo.

I comandi del menu (`/scorte`, `/scadenze`…) li imposta il bot da solo al primo avvio.

---

## 5. Configura OpenRouter

1. Vai su **openrouter.ai** e registrati (Google, GitHub o email).
2. **Credits** (menu in alto a destra → *Credits*): aggiungi un piccolo importo, per esempio 5 $. L'app costa circa 0,10 $ al mese con due spese a settimana.
3. **API Keys** (menu → *Keys* → *Create Key*):
   - nome: `dispensa-vocale`;
   - se la finestra offre un **limite di credito** per la chiave, impostalo (es. 2 $): è la protezione contro consumi imprevisti;
   - copia la chiave (`sk-or-v1-...`). Viene mostrata **una sola volta**.
4. Controlla che i modelli usati siano disponibili, cercandoli in **openrouter.ai/models**:
   - `openai/gpt-4o-mini-transcribe` (trascrizione);
   - `google/gemini-2.5-flash-lite` (strutturazione).

   Se in futuro uno dei due non fosse più disponibile, scegline un altro e cambia `STT_MODEL` o `LLM_MODEL` nel file `.env` (punto 6). Per la trascrizione puoi filtrare i modelli con output *transcription*.
5. **Settings → Privacy**: se hai attivato restrizioni su modelli o provider (allowlist, sole policy di zero data retention), assicurati che i due modelli siano ammessi; altrimenti le chiamate vengono rifiutate.

---

## 6. Compila il file `.env`

Sul server, nella cartella `dispensa`:

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

Compila almeno queste righe:

```dotenv
TELEGRAM_BOT_TOKEN=7412345678:AAH...xyz      # il token del punto 4
TELEGRAM_ALLOWED_CHAT_ID=                    # lascialo vuoto per ora (punto 9)
OPENROUTER_API_KEY=sk-or-v1-...              # la chiave del punto 5
```

Il resto può restare com'è. Le voci principali:

| Variabile | Default | A cosa serve |
|---|---|---|
| `TZ` | `Europe/Rome` | Fuso orario per date e orario del riepilogo |
| `STT_MODEL` | `openai/gpt-4o-mini-transcribe` | Modello di trascrizione |
| `LLM_MODEL` | `google/gemini-2.5-flash-lite` | Modello che struttura la spesa |
| `NOTIFY_TIME` | `08:45` | Orario iniziale del riepilogo (poi `/orario`) |
| `DEFAULT_ALERT_DAYS` | `3,1` | Preavviso iniziale di default (poi `/soglie`) |
| `KEEP_AUDIO` | `false` | `true` per conservare i vocali in `data/audio` |
| `MAX_AUDIO_MINUTES` | `10` | Durata massima di un vocale |
| `BACKUP_KEEP_DAYS` | `14` | Giorni di backup conservati |

In `nano` salvi con `Ctrl+O` e `Invio`, esci con `Ctrl+X`.

---

## 7. Prepara la cartella dei dati

Database, audio temporanei e backup finiscono in `./data`. Creala:

```bash
mkdir -p data
```

Non serve sistemare i permessi: all'avvio il container li imposta da solo e poi gira come utente non privilegiato (uid/gid 1000, modificabili con le variabili `PUID` e `PGID` nel `.env`).

---

## 8. Avvia il container

```bash
docker compose up -d --build
```

La prima volta scarica l'immagine Python e installa le dipendenze (1–3 minuti). Poi controlla i log:

```bash
docker compose logs -f
```

Devi vedere, tra le altre, queste righe (i log sono in JSON):

```
"msg": "Categorie iniziali create: 13"
"msg": "Avvio polling (STT=openai/gpt-4o-mini-transcribe, LLM=google/gemini-2.5-flash-lite)"
"msg": "Bot avviato come @dispensa_mario_bot"
```

Esci dai log con `Ctrl+C` (il container continua a girare).

---

## 9. Autorizza la tua chat

Il bot risponde solo a una chat. Per scoprire il tuo identificativo:

1. Su Telegram apri il bot (cerca lo username del punto 4) e premi **Avvia** (oppure scrivi `/start`).
2. Finché `TELEGRAM_ALLOWED_CHAT_ID` è vuoto, il bot risponde con:
   > 👋 Il tuo chat_id è `123456789`.
3. Copia il numero nel file `.env`:
   ```bash
   nano .env
   # TELEGRAM_ALLOWED_CHAT_ID=123456789
   ```
4. Riavvia il container con la nuova configurazione:
   ```bash
   docker compose up -d --force-recreate
   ```
5. Scrivi di nuovo `/start`: ora ricevi la guida d'uso del bot.

Da questo momento i messaggi di qualunque altra chat vengono ignorati (e annotati nei log).

---

## 10. Primo test

1. **Vocale:** tieni premuto il microfono e detta, ad esempio:
   > «Mozzarella due pezzi scade il quindici, latte intero scade il venti ottobre, quattro banane»
2. Dopo qualche secondo arriva la **bozza**: controlla nomi, quantità e date. Le banane avranno una data *stimata* in base alla categoria.
3. Prova **✏️ Correggi** e scrivi o detta: «la mozzarella scade il 18».
4. Premi **✅ Salva**.
5. Prova `/scorte`, poi tocca un prodotto per aprire la sua scheda.
6. Prova un consumo: scrivi «ho finito il latte» → bozza → **Salva**.
7. **Test del riepilogo:** imposta l'orario a un paio di minuti da adesso, ad esempio `/orario 21:47`. All'ora indicata arriva il messaggio "🛒 Scadenze…" se qualche prodotto è entro la soglia (la mozzarella lo sarà, se la scadenza è vicina). Poi rimetti l'orario che preferisci, ad esempio `/orario 08:45`.
8. `/costi` mostra quanto hai speso finora.

---

## 11. Uso quotidiano e personalizzazione

| Cosa vuoi fare | Come |
|---|---|
| Registrare la spesa | Vocale (o testo) al bot → bozza → *Salva* |
| Correggere una bozza | *Correggi* oppure **rispondi** al messaggio della bozza con la correzione |
| Prodotto ambiguo (≈) | Pulsanti *✔ è lui* (stesso prodotto, il bot impara il sinonimo) o *🆕 nuovo* |
| Segnare un consumo | «ho finito il latte», «ho buttato lo yogurt», oppure i pulsanti nella scheda prodotto |
| Vedere la dispensa | `/scorte` |
| Vedere cosa scade | `/scadenze` (7 giorni) o `/scadenze 14` |
| Cercare un prodotto | `/cerca mozzarella` |
| Preavviso per categoria | `/soglie latticini 5,2` (avvisi 5 e 2 giorni prima) |
| Preavviso di default | `/soglie default 3,1` |
| Preavviso per un prodotto | Scheda prodotto → ⏱ Preavviso |
| Cambiare categoria o nome | Scheda prodotto → 📂 Categoria / ✏️ Rinomina |
| Orario del riepilogo | `/orario 08:45` |
| Scaricare l'inventario | `/export` (CSV apribile con Numbers/Excel) |

Ogni lotto viene notificato una sola volta per soglia. Oltre alle soglie che imposti, il bot avvisa sempre anche il giorno della scadenza e il giorno dopo (scaduto). *⏰* rimanda l'avviso a domani.

---

## 12. Manutenzione

**Stato e log**

```bash
cd ~/dispensa
docker compose ps            # "healthy" = tutto ok (il controllo parte qualche minuto dopo l'avvio)
docker compose logs --tail 100
```

**Aggiornare il codice** (dopo aver sostituito i file con una versione nuova):

```bash
docker compose up -d --build
```

Il database viene migrato automaticamente all'avvio.

**Cambiare modello o altre impostazioni del `.env`**

```bash
nano .env
docker compose up -d --force-recreate
```

**Backup**

- Ogni notte alle 03:30 il bot salva una copia in `data/backup/dispensa-AAAAMMGG.db` (ultimi 14 giorni).
- Per una copia fuori dal server, dal tuo computer:
  ```bash
  scp tuo-utente@nome-server:~/dispensa/data/backup/dispensa-*.db .
  ```

**Ripristinare un backup**

```bash
docker compose stop
cp data/backup/dispensa-20261012.db data/dispensa.db
rm -f data/dispensa.db-wal data/dispensa.db-shm
docker compose start
```

**Fermare o rimuovere**

```bash
docker compose stop          # ferma
docker compose down          # rimuove il container (i dati in ./data restano)
```

**Riavvio automatico:** il container riparte da solo dopo un riavvio del server (`restart: unless-stopped`), purché Docker sia abilitato all'avvio (`sudo systemctl enable docker`). Se il server era spento all'orario del riepilogo, il bot lo invia appena riparte.

---

## 13. Risoluzione problemi

| Sintomo | Causa probabile | Soluzione |
|---|---|---|
| Il container si ferma subito, log: `TELEGRAM_BOT_TOKEN mancante` o `OPENROUTER_API_KEY mancante` | `.env` incompleto | Compila le variabili e `docker compose up -d --force-recreate` |
| Log: `unable to open database file` o `Permission denied` su `/data` | Cartella dati su un disco che non permette di cambiare proprietario (es. alcune condivisioni di rete) | Imposta `PUID`/`PGID` del proprietario della cartella nel `.env` e riavvia |
| Il bot non risponde e nei log non compare nulla | Token errato o messaggi da un'altra chat | Verifica il token con @BotFather (`/mybots` → API Token); verifica `TELEGRAM_ALLOWED_CHAT_ID` |
| Log: `Messaggio ignorato da chat non autorizzata` | `chat_id` sbagliato | Svuota `TELEGRAM_ALLOWED_CHAT_ID`, ricrea il container, rifai il punto 9 |
| Bozza con "⚠️ … errore 401" | Chiave OpenRouter errata o revocata | Crea una nuova chiave e aggiorna `.env` |
| "⚠️ … errore 402" | Credito OpenRouter esaurito o limite della chiave raggiunto | Ricarica i crediti o alza il limite |
| "⚠️ … errore 404" o "model not found" | Modello rinominato, ritirato o bloccato dalle impostazioni privacy | Controlla il nome su openrouter.ai/models, cambia `STT_MODEL`/`LLM_MODEL` o le impostazioni Privacy |
| "servizio non raggiungibile" | Rete o OpenRouter momentaneamente giù | Premi **🔁 Riprova** più tardi: l'audio è conservato |
| "Non ho sentito nulla" | Vocale troppo basso o vuoto | Avvicina il telefono e riprova |
| Prodotti riconosciuti male | Ambiente rumoroso o nomi insoliti | Correggi la bozza; il bot impara i sinonimi confermati. Dettare a casa dà risultati migliori |
| Nessun riepilogo al mattino | Niente entro le soglie, oppure orario diverso | `/scadenze`, `/soglie`, `/orario` |
| `docker compose ps` mostra `unhealthy` | Il processo del bot è bloccato | `docker compose restart` e controlla i log |

---

## 14. Sicurezza: riepilogo

- Nessuna porta esposta: il server resta raggiungibile solo dalla tua tailnet.
- Il file `.env` contiene i segreti: permessi `600`, mai in chat o su repository.
- Il bot risponde solo alla tua chat.
- I token non compaiono nei log (vengono sostituiti con `***`).
- I vocali vengono cancellati dopo la conferma o l'annullamento (salvo `KEEP_AUDIO=true`).
- Il limite di credito sulla chiave OpenRouter protegge da consumi imprevisti.
- Se un segreto finisce per errore in giro: revoca il token con @BotFather (`/revoke`) e la chiave su OpenRouter, poi aggiorna `.env`.
