# Průvodce WebGUI (`:8090`)

Webové rozhraní běží jako služba `cdpcore-oled-web.service` na portu **`8090`** (`http://<IP-zařízení>:8090`). Je napsané v čistém Pythonu (`http.server.ThreadingHTTPServer`) bez externích webových frameworků a automaticky přepíná světlý i tmavý motiv podle prohlížeče.

V hlavičce je vždy rychlý odkaz **`Otevřít přehrávač ↗`**, který vede přímo na webové rozhraní přehrávače CDPcore (`:8000`, odvozený z `CDPCORE_API_URL`).

---

## Přehled 6 záložek

### 1. Přehled
- **Živý náhled OLED:** průběžně zobrazuje 3× zvětšený reálný snímek `128×64` (`384×192 px`) přímo z displeje.
- **Stav přehrávače a mechaniky:** stav přehrávání, skladba, interpret, album, stav `/dev/sr0` a velikost `cover_cache/`.
- **Rychlé akce:** *Vymazat cache* (smaže všechny uložené obaly) a *Restartovat* (restartuje služby `cdpcore-oled`, `cdpcore-oled-ir`, `cdpcore-oled-web`).
- **Vlastní obal pro aktuální CD:** nahrání ze souboru nebo URL (automatická konverze na ostrý `36×36 px` 1-bit PNG) a smazání obalu aktuálního disku.
- **Galerie uložených obalů:**
  - Zobrazuje všechny uložené obaly v `cover_cache/` s čitelnými názvy (`cover_cache/index.json`):
    ```
    INTERPRET
    ALBUM
    (Nahradit) (Smazat)
    ```
  - Aktuálně přehrávané CD je zvýrazněné **zeleným rámečkem**.
  - Tlačítko ***Smazat*** se před odstraněním vždy zeptá na potvrzení.

### 2. Nastavení
Základní hardwarová a systémová konfigurace v `.env`:
- **Displej a I2C:** port, adresa (`0x3C` / `0x3D`), přepínač `400 kHz` I2C Fast Mode a výchozí jas.
- **Zdroje a porty:** `CDPCORE_API_URL`, `CD_DEVICE`, `OLED_WEB_PORT`, `OLED_IPC_PORT`.
- **IR přijímač:** zapnutí/vypnutí a výběr zařízení z detekovaných `/dev/input/event*` vstupů.

### 3. Funkce
Volitelné funkce a zálohování (viz podrobně [CONFIGURATION.md](CONFIGURATION.md)):
- **Chování displeje:** útlum při přehrávání, auto-sleep při nečinnosti, doba uvítací karty CD, režim času (`elapsed` / `remaining`), výkon (`quality` / `performance`).
- **Režim zobrazení (`OLED_DISPLAY_MODE`):** *Standardní*, *BIG MODE* nebo *VU METR*.
- **Noční režim:** časové okno (včetně přechodu přes půlnoc) a noční jas.
- **Uvítací věnování (první boot):** text (oddělovač `|` zalomí řádek), doba zobrazení (`2–30 s`), stav marker souboru `.not_first_boot`, tlačítko *Zobrazit náhled na OLED* (nemění marker) a *Připravit na další boot* (smaže `.not_first_boot`).
- **Obaly:** volitelný `DISCOGS_TOKEN`.
- **Záloha & obnova:** stažení a nahrání `cdpcore-oled-backup.json` (`.env` + `ir_keymap.json`).

### 4. Diagnostika
- **Stav služeb:** přehled `cdpcore-oled`, `cdpcore-oled-ir`, `cdpcore-oled-web` s tlačítky **Start / Stop / Restart / Logy**.
- **Vypnout systém:** bezpečné vypnutí celého Orange Pi (s potvrzením a vypínací CRT animací na displeji).
- **Tester displeje (18 obrazovek):** `pattern`, `playing`, `vu`, `first_boot`, `welcome`, `paused`, `skip_next`, `skip_prev`, `inserting`, `loading`, `tray_open`, `truly_empty`, `drive_disconnected`, `non_audio`, `connecting`, `api_timeout`, `error`, `shutdown`.
- **Systémové údaje & report:** aktivní verze/větev, teplota SoC, rychlost I2C, stav mechaniky, IR vstupy a stažení kompletního `.txt` reportu.

### 5. IR ovladač
- Živé zachytávání kódů stisknutých na fyzickém ovladači.
- Mapování kódů na kteroukoli z **18 akcí** (včetně `repeat_disc`, `repeat_track`, `toggle_time`, `toggle_display_mode`, `power`, `shutdown`) do `ir_keymap.json`.

### 6. Aktualizace
Bezpečný aktualizátor poháněný službou `cdpcore-oled-update.service`:
- **GitHub Releases:** kontrola nové verze proti lokálnímu `VERSION` a aktualizace jedním kliknutím.
- **Git větve:** výběr a nasazení libovolné větve repozitáře.
- **Snapshot & rollback:** před každou změnou vytvoří zálohu; při selhání provede automatický návrat do funkčního stavu. Průběh se zobrazuje v reálném čase.

---

Potřebujete přehled HTTP endpointů? Viz **[docs/API.md](API.md)**.  
Zpět na [README.md](../README.md) · Konfigurace: [CONFIGURATION.md](CONFIGURATION.md).
