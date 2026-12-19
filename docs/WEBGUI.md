# Jak funguje WebGUI (`web_ui.py`)

Webové rozhraní běží jako samostatná `systemd` služba `cdpcore-oled-web.service` na portu **`8090`** (`OLED_WEB_PORT`) a je napsané v čistém Pythonu (`http.server.ThreadingHTTPServer`) bez externích webových frameworků. Celé rozhraní (HTML, CSS i JavaScript) je servírováno z jednoho souboru `web_ui.py` a automaticky přepíná světlý a tmavý motiv podle prohlížeče (`prefers-color-scheme`).

V hlavičce rozhraní je vždy dostupný rychlý odkaz **`Otevřít přehrávač ↗`** (`#player-webui-link`), který dynamicky míří na webové rozhraní přehrávače CDPcore (port `:8000` odvozený z `CDPCORE_API_URL`).

---

## 1. Jak WebGUI komunikuje se systémem

`web_ui.py` nesahá přímo na I2C sběrnici displeje ani na `/dev/input/event*` IR přijímače — tím je zaručeno, že vykreslování OLED běží plynule bez blokování HTTP požadavky. Komunikace probíhá třemi cestami:

1. **Čtení živého stavu z RAM (`/run/cdpcore-oled/`):**
   - `status.json` – aktuální stav přehrávače, metadat, mechaniky a statistiky `cover_cache/`.
   - `preview.png` – 3× zvětšený náhled reálného `128×64` snímku z OLED (`384×192 px`).
   - `ir_last.json` – poslední zachycený IR kód ze služby `cdpcore-oled-ir.service`.
2. **Zápis konfigurace a souborů na disk (`/opt/cdpcore-oled/`):**
   - `.env` – systémová a uživatelská konfigurace.
   - `ir_keymap.json` – mapa IR kódů na akce přehrávače a displeje.
   - `cover_cache/*.png` + `cover_cache/index.json` – uložené `36×36 px` 1-bitové obaly alb a jejich čitelné názvy (`artist` / `album`).
   - `.not_first_boot` – marker soubor řídící jednorázové uvítací věnování při prvním bootu.
3. **Okamžité UDP příkazy (`127.0.0.1:8091`, `runtime_ipc.py`):**
   - `reload_config` – po uložení `.env` okamžitě aplikuje jas, režim zobrazení, režim času, noční plán i text věnování bez restartu služby.
   - `reload_cover` – po nahrání, nahrazení nebo smazání obalu vymaže paměťovou cache a ihned překreslí nový obal.
   - `display_test` – spustí testovací/demo obrazovku na OLED (výchozí `4.0 s`, lze předat `duration` `2–15 s`).
   - `poweroff` – spustí vypínací animaci před bezpečným vypnutím systému.

---

## 2. Popis jednotlivých záložek v UI

Rozhraní je rozděleno do **6 záložek** (`role="tablist"`):

### 1. Přehled (`#tab-overview`)
- **Živý náhled OLED (`#oled-preview`):** periodicky stahuje `/api/preview.png?t=<timestamp>` (`Cache-Control: no-store`).
- **Stav přehrávače a mechaniky:** čte `/api/status` (stav přehrávání, skladba, umělec, album, stav `/dev/sr0`, velikost `cover_cache/`).
- **Rychlé akce:**
  - *Vymazat cache* (`POST /api/cache/clear`) – smaže všechny `.png` obaly v `cover_cache/` a pošle `reload_cover`.
  - *Restartovat* (`POST /api/service/restart`) – restartuje všechny tři služby (`cdpcore-oled`, `cdpcore-oled-ir`, `cdpcore-oled-web`).
- **Vlastní obal pro aktuální CD:** nahrání obrázku ze souboru nebo z URL (převod na ostrý `36×36 px` 1-bit PNG) a smazání obalu aktuálního disku.
- **Galerie uložených obalů:** načítá `/api/cache/list` a `/api/cache/image/<filename>`. Každá karta zobrazuje náhled obalu, na dvou řádcích **`INTERPRET`** / **`ALBUM`** (z `cover_cache/index.json`), zvýrazňuje aktuálně přehrávané CD **zeleným rámečkem** (`#22c55e`) a nabízí tlačítka ***Nahradit*** (`POST /api/cache/upload` s cílovým `filename`) a ***Smazat*** (`POST /api/cache/delete`, s potvrzovacím dialogem).

### 2. Nastavení (`#tab-settings`)
Základní hardwarová a systémová konfigurace v `.env`:
- **Displej a I2C:** `OLED_I2C_PORT`, `OLED_I2C_ADDRESS`, `OLED_I2C_FAST_MODE` (400 kHz overlay), výchozí jas `OLED_CONTRAST`.
- **Zdroje a porty:** `CDPCORE_API_URL`, `CD_DEVICE`, `OLED_WEB_PORT`, `OLED_IPC_PORT`.
- **IR přijímač:** `IR_ENABLED`, výběr `IR_DEVICE` ze seznamu detekovaných `/dev/input/event*` zařízení.

### 3. Funkce (`#tab-features`)
Volitelné funkce a zálohování:
- **Jas a spořič:** `OLED_PLAYBACK_DIM_SEC` (útlum při přehrávání), `OLED_IDLE_SLEEP_SEC` (auto-sleep při nečinnosti), `OLED_DISC_WELCOME_SEC` (délka uvítací karty CD).
- **Zobrazení a výkon:**
  - `OLED_TIME_MODE` (`elapsed` / `remaining`).
  - `OLED_RENDER_MODE` (`quality` 30 Hz / `performance` 20 Hz).
  - **`OLED_DISPLAY_MODE`**: `normal` (Standardní), `big` (BIG MODE — velký text z dálky), `vu` (VU METR — retro Hi-Fi budíky).
- **Noční režim:** `OLED_NIGHT_SCHEDULE_ENABLED`, `OLED_NIGHT_START`, `OLED_NIGHT_END`, `OLED_NIGHT_CONTRAST`.
- **Uvítací věnování (první boot):**
  - `OLED_FIRST_BOOT_MESSAGE` (max 120 znaků, oddělovač `|` zalomí nový řádek, prázdné = vypnuto) a `OLED_FIRST_BOOT_DURATION_SEC` (2–30 s).
  - Živý indikátor stavu marker souboru `.not_first_boot`.
  - *Zobrazit náhled na OLED* (`POST /api/display/test` s `screen: "first_boot"`, `duration: 5` — nemění `.not_first_boot`).
  - *Připravit na další boot* (`POST /api/first_boot/reset` — smaže `.not_first_boot`).
- **Obaly:** `DISCOGS_TOKEN` jako záložní zdroj obalů alb.
- **Záloha & obnova konfigurace:** export (`GET /api/backup`) i obnova (`POST /api/backup`) `.env` + `ir_keymap.json` jako JSON.

### 4. Diagnostika (`#tab-diagnostics`)
Načítá se přes `GET /api/diagnostics`:
- **Stav služeb (`MANAGED_SERVICES`):** živý stav služeb s tlačítky **Start / Stop / Restart / Logy** (`/api/service/logs`).
- **Vypnout systém:** tlačítko pro bezpečné vypnutí Orange Pi (`POST /api/system/poweroff` s potvrzovacím dialogem — odešle UDP `poweroff`, počká na animaci a zavolá `systemctl poweroff`).
- **Tester displeje (`#display-test-screen` + `#display-test-btn`):** odešle `POST /api/display/test` s vybranou obrazovkou z **18 možností**: `pattern`, `playing`, `vu`, `first_boot`, `welcome`, `paused`, `skip_next`, `skip_prev`, `inserting`, `loading`, `tray_open`, `truly_empty`, `drive_disconnected`, `non_audio`, `connecting`, `api_timeout`, `error`, `shutdown`.
- **Systémové údaje:** aktivní git větev a commit, teplota SoC, rychlost I2C sběrnice, stav `/dev/sr0`, detekovaná RC/IR zařízení.
- **Stáhnout report (`GET /api/diagnostics/report`):** textový report se stavem systému, zamaskovaným `.env` a posledními 200 řádky logů.

### 5. IR ovladač (`#tab-ir`)
- Periodicky čte `/api/ir/last` a zobrazuje poslední stisknutý kód (`scancode` / `key_name`).
- Umožňuje přiřadit kódům libovolnou z **18 akcí** (`play_pause`, `play`, `pause`, `stop`, `next`, `prev`, `seek_fwd`, `seek_back`, `eject`, `volume_up`, `volume_down`, `mute`, `repeat_disc`, `repeat_track`, `toggle_time`, `toggle_display_mode`, `power`, `shutdown`) a uložit je do `ir_keymap.json`.

### 6. Aktualizace (`#tab-update`)
Bezpečný aktualizátor řízený jednorázovou službou `cdpcore-oled-update.service`:
- **GitHub Releases:** přes `GET /api/system/update/check` zobrazí aktuální verzi (`VERSION`), nejnovější dostupný release a umožní aktualizaci jedním kliknutím.
- **Git větve:** přes `GET /api/git/branches` umožní vybrat a nasadit konkrétní větev.
- **Průběh a rollback:** WebUI průběžně sleduje stav atomického souboru `update_status.json` (`GET /api/system/update/status`). Před přepsáním souborů se vždy vytvoří snapshot; při chybě se provede automatický rollback.

---

## 3. Přehled HTTP API endpointů

| Metoda & Cesta | Popis |
| :--- | :--- |
| `GET /` | Kompletní HTML/CSS/JS aplikace WebGUI. |
| `GET /api/status` | Živý stav z `/run/cdpcore-oled/status.json` + velikost `cover_cache/`. |
| `GET /api/preview.png` | Aktuální `384×192` PNG náhled OLED displeje (`Cache-Control: no-store`). |
| `GET /api/config` | Aktuální `.env`, detekované `/dev/input/event*` vstupy, `ir_keymap.json`, `ir_actions` a `first_boot_done`. |
| `POST /api/config` | Validace a uložení `.env` (včetně sanitizace uvítacího věnování), případná úprava `OLED_I2C_FAST_MODE`, UDP `reload_config`. |
| `POST /api/first_boot/reset` | Smaže `.not_first_boot`, aby se věnování zobrazilo při příštím startu. |
| `GET /api/backup` | Export `.env` + `ir_keymap.json` jako `cdpcore-oled-backup.json`. |
| `POST /api/backup` | Obnova `.env` + `ir_keymap.json` ze zálohy + UDP reload. |
| `GET /api/ir/last` | Poslední zachycený IR kód z `/run/cdpcore-oled/ir_last.json`. |
| `POST /api/ir/keymap` | Uložení mapování do `ir_keymap.json`. |
| `GET /api/cache/list` | Seznam uložených obalů v `cover_cache/` včetně metadat z `index.json`. |
| `GET /api/cache/image/<filename>` | Vrátí konkrétní PNG obal z `cover_cache/` (s ochranou proti path traversal). |
| `POST /api/cache/upload` | Převod `image_base64` nebo `image_url` na `36×36` 1-bit PNG pro aktuální CD nebo nahrazení zadaného `filename` + `reload_cover`. |
| `POST /api/cache/delete` | Smazání konkrétního souboru obalu a jeho záznamu v `index.json` + `reload_cover`. |
| `POST /api/cache/delete_current` | Smazání obalu aktuálně vloženého CD + `reload_cover`. |
| `POST /api/cache/clear` | Smazání všech `.png` v `cover_cache/` + UDP `reload_cover`. |
| `GET /api/diagnostics` | Stav `systemd` služeb, git verze, teplota SoC, I2C frekvence, stav mechaniky, IR vstupy. |
| `GET /api/diagnostics/report` | Stažení diagnostického `.txt` reportu (včetně posledních 200 řádků logů). |
| `GET /api/service/logs` | Posledních 10–200 řádků `journalctl` pro vybranou službu z `MANAGED_SERVICES`. |
| `POST /api/service/control` | `start` / `stop` / `restart` pro vybranou službu z `MANAGED_SERVICES`. |
| `POST /api/service/restart` | Restart všech tří služeb `cdpcore-oled*`. |
| `POST /api/system/poweroff` | Odešle UDP `poweroff` a bezpečně vypne systém (`systemctl poweroff`). |
| `POST /api/display/test` | Spuštění testovací/demo obrazovky přes UDP `display_test` (volitelný parametr `duration` 2–15 s, výchozí `4.0 s`). |
| `GET /api/git/branches` | Seznam dostupných git větví pro aktualizaci. |
| `GET /api/system/update/check` | Zkontroluje nejnovější release na GitHubu oproti lokálnímu `VERSION`. |
| `GET /api/system/update/status` | Aktuální fáze a stav aktualizace z `update_status.json`. |
| `POST /api/system/update` | Spuštění bezpečné aktualizace (`mode: "release"` nebo `"branch"`) přes `cdpcore-oled-update.service`. |
