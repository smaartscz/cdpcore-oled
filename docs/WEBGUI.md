# Jak funguje WebGUI (`web_ui.py`)

Webové rozhraní běží jako samostatná `systemd` služba `cdpcore-oled-web.service` na portu **`8090`** (`OLED_WEB_PORT`) a je kompletně napsané v čistém Pythonu (`http.server.ThreadingHTTPServer`) bez externích webových frameworků. Celé rozhraní (HTML, CSS i JavaScript) je servírováno z jednoho souboru `web_ui.py` a automaticky přepíná světlý a tmavý motiv podle nastavení prohlížeče (`prefers-color-scheme`).

---

## 1. Jak WebGUI komunikuje se systémem

`web_ui.py` nikdy nesahá přímo na I2C sběrnici displeje ani na `/dev/input/event*` IR přijímače – tím je zaručeno, že vykreslování OLED běží plynule bez blokování HTTP požadavky. Komunikace probíhá třemi cestami:

1. **Čtení živého stavu z RAM (`/run/cdpcore-oled/`):**
   - `status.json` – aktuální stav přehrávače, metadat, mechaniky a statistiky `cover_cache/`.
   - `preview.png` – 3× zvětšený náhled reálného `128×64` snímku z OLED (`384×192 px`), který `cdpcore-oled.py` průběžně generuje.
   - `ir_last.json` – poslední zachycený IR kód ze služby `cdpcore-oled-ir.service`.
2. **Zápis konfigurace a souborů na disk (`/opt/cdpcore-oled/`):**
   - `.env` – systémová a uživatelská konfigurace (přepisuje se s `0600`/standardními právy po uložení).
   - `ir_keymap.json` – mapa IR kódů na akce přehrávače a displeje.
   - `cover_cache/*.png` – vlastní nahrané nebo stažené `36×36 px` 1-bitové obaly alb.
3. **Okamžité UDP příkazy (`127.0.0.1:8091`, `runtime_ipc.py`):**
   - Po uložení `.env` pošle WebGUI zprávu `reload_config` → OLED démon okamžitě změní jas, režim času, noční plán nebo renderovací režim bez restartu služby.
   - Po nahrání/smazání obalu pošle `reload_cover` → OLED démon vymaže paměťovou cache a ihned překreslí nový obal.
   - Při spuštění testu obrazovky pošle `display_test` (s názvem vybrané obrazovky a dobou `4.0 s`).

---

## 2. Popis jednotlivých záložek v UI

Rozhraní je rozděleno do **6 záložek** (`role="tablist"`):

### 1. Přehled (`#tab-overview`)
- **Živý náhled OLED (`#oled-preview`):** Periodicky stahuje `/api/preview.png?t=<timestamp>` (`Cache-Control: no-store`) a zobrazuje přesně to, co je právě na displeji.
- **Stav přehrávače a mechaniky:** Čte `/api/status` (stav přehrávání, skladba, umělec, album, stav `/dev/sr0` včetně varování při odpojené mechanice, počet a velikost souborů v `cover_cache/`).
- **Rychlé akce:**
  - *Vymazat cache* (`POST /api/cache/clear`) – smaže všechny `.png` obaly v `cover_cache/` a pošle `reload_cover`.
  - *Restartovat* (`POST /api/service/restart`) – restartuje všechny tři služby (`cdpcore-oled`, `cdpcore-oled-ir`, `cdpcore-oled-web`).
- **Vlastní obal pro aktuální CD:** Umožňuje nahrát obrázek ze souboru (čte se v prohlížeči přes `FileReader` jako Base64) nebo stáhnout z URL. Backend obrázek převede na ostrý `36×36 px` 1-bitový PNG (stejný algoritmus jako pro automatické obaly) a uloží ho pod `disc_id` nebo hash alba. Tlačítko *Smazat obal tohoto CD* odstraní jen obal aktuálního disku.

### 2. Nastavení (`#tab-settings`)
Slouží pro základní hardwarovou a systémovou konfiguraci v `.env`:
- **Displej a I2C:** `OLED_I2C_PORT`, `OLED_I2C_ADDRESS`, `OLED_I2C_FAST_MODE` (při zapnutí/vypnutí vygeneruje nebo odebere Device Tree overlay pro 400 kHz I2C), výchozí jas `OLED_CONTRAST`.
- **Zdroje a porty:** `CDPCORE_API_URL`, `CD_DEVICE`, `OLED_WEB_PORT`, `OLED_IPC_PORT`.
- **IR přijímač:** `IR_ENABLED`, výběr `IR_DEVICE` ze seznamu detekovaných `/dev/input/event*` zařízení (filtrováno tak, aby se primárně nabízely IR vstupy).

### 3. Funkce (`#tab-features`)
Soustředí volitelné QoL funkce a zálohování:
- **Jas a spořič:** `OLED_PLAYBACK_DIM_SEC` (útlum při přehrávání), `OLED_IDLE_SLEEP_SEC` (auto-sleep při nečinnosti), `OLED_DISC_WELCOME_SEC` (délka uvítací karty CD).
- **Zobrazení a výkon:** `OLED_TIME_MODE` (`elapsed` / `remaining`), `OLED_RENDER_MODE` (`quality` 30 Hz vs. `performance` 20 Hz pro nižší zátěž CPU).
- **Noční režim:** `OLED_NIGHT_SCHEDULE_ENABLED`, `OLED_NIGHT_START`, `OLED_NIGHT_END`, `OLED_NIGHT_CONTRAST`.
- **Obaly:** `DISCOGS_TOKEN` jako záložní zdroj obalů alb.
- **Záloha & obnova konfigurace:**
  - *Exportovat zálohu (`.json`)* (`GET /api/backup`) stáhne kompletní `.env` + `ir_keymap.json`.
  - *Obnovit ze zálohy* (`POST /api/backup`) zapíše oba soubory zpět a ihned odešle `reload_config` i `reload_cover`.

### 4. Diagnostika (`#tab-diagnostics`)
Načítá se při otevření záložky (`GET /api/diagnostics`) a zobrazuje:
- **Stav služeb (`MANAGED_SERVICES`):** živý stav `cdpcore-oled`, `cdpcore-oled-ir`, `cdpcore-oled-web` a `cdpcore-backend` s tlačítky **Start / Stop / Restart / Logy** (čte `journalctl` přes `/api/service/logs`).
- **Tester displeje (`#display-test-screen` + `#display-test-btn`):** Odešle `POST /api/display/test` s vybranou obrazovkou ze 14 možností (`pattern`, `playing`, `welcome`, `paused`, `inserting`, `loading`, `tray_open`, `truly_empty`, `drive_disconnected`, `non_audio`, `connecting`, `api_timeout`, `error`, `shutdown`) na `4.0 s`. Při volbě `playing` nebo `welcome` navíc demo používá reálná testovací metadata i cached obal, pokud je k dispozici.
- **Systémové údaje:** aktivní git větev a commit, teplota SoC, rychlost I2C sběrnice, stav `/dev/sr0`, detekovaná RC/IR zařízení.
- **Stáhnout report (`GET /api/diagnostics/report`):** vygeneruje `.txt` soubor se stavem systému, zamaskovaným `.env` (bez citlivých tokenů) a posledními 200 řádky logů služeb.

### 5. IR ovladač (`#tab-ir`)
- Periodicky čte `/api/ir/last` a zobrazuje poslední stisknutý kód (`scancode` / `key_name`) zachycený službou `cdpcore-oled-ir`.
- Tlačítkem *Přidat do mapy* nebo *+ Přidat řádek ručně* lze kódu přiřadit akci (`play_pause`, `stop`, `next`, `prev`, `volume_up`, `volume_down`, `mute`, `eject`, `power`, `toggle_time`, …) a uložit přes `POST /api/ir/keymap` do `ir_keymap.json`.

### 6. Aktualizace (`#tab-update`)
- Načte dostupné větve repozitáře přes `GET /api/git/branches` (`git branch -r` / lokální větve).
- Tlačítko *Aktualizovat* (`POST /api/system/update`) spustí na pozadí `/opt/cdpcore-oled/update.sh <branch>`, který provede `git fetch`, přepnutí na zvolenou větev, kontrolu Python závislostí v `venv` a restart `systemd` služeb.

---

## 3. Přehled HTTP API endpointů

| Metoda & Cesta | Popis |
| :--- | :--- |
| `GET /` | Kompletní HTML/CSS/JS aplikace WebGUI. |
| `GET /api/status` | Živý stav z `/run/cdpcore-oled/status.json` + velikost `cover_cache/`. |
| `GET /api/preview.png` | Aktuální `384×192` PNG náhled OLED displeje (`Cache-Control: no-store`). |
| `GET /api/config` | Aktuální `.env`, detekované `/dev/input/event*` vstupy, `ir_keymap.json` a seznam akcí. |
| `POST /api/config` | Validace a uložení `.env`, případná úprava `OLED_I2C_FAST_MODE`, UDP `reload_config`. |
| `GET /api/backup` | Export `.env` + `ir_keymap.json` jako `cdpcore-oled-backup.json`. |
| `POST /api/backup` | Obnova `.env` + `ir_keymap.json` ze zálohy + UDP reload. |
| `GET /api/ir/last` | Poslední zachycený IR kód z `/run/cdpcore-oled/ir_last.json`. |
| `POST /api/ir/keymap` | Uložení mapování do `ir_keymap.json`. |
| `POST /api/cache/clear` | Smazání všech `.png` v `cover_cache/` + UDP `reload_cover`. |
| `POST /api/cache/upload` | Převod `image_base64` nebo `image_url` na `36×36` 1-bit PNG pro aktuální CD + `reload_cover`. |
| `POST /api/cache/delete_current` | Smazání obalu aktuálně vloženého CD + `reload_cover`. |
| `GET /api/diagnostics` | Stav `systemd` služeb, git verze, teplota SoC, I2C frekvence, stav mechaniky, IR vstupy. |
| `GET /api/diagnostics/report` | Stažení diagnostického `.txt` reportu (včetně posledních 200 řádků logů). |
| `GET /api/service/logs` | Posledních 10–200 řádků `journalctl` pro vybranou službu z `MANAGED_SERVICES`. |
| `POST /api/service/control` | `start` / `stop` / `restart` pro vybranou službu z `MANAGED_SERVICES`. |
| `POST /api/service/restart` | Restart všech tří služeb `cdpcore-oled*`. |
| `POST /api/display/test` | Spuštění 4s testovací/demo obrazovky na OLED přes UDP `display_test`. |
| `GET /api/git/branches` | Seznam dostupných git větví pro aktualizaci. |
| `POST /api/system/update` | Spuštění `/opt/cdpcore-oled/update.sh <branch>` na pozadí. |
