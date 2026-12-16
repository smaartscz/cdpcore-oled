# Technická dokumentace `cdpcore-oled`

Tento dokument popisuje kompletní architekturu, meziprocesovou komunikaci, vykreslování OLED displeje, IR ovládání, WebGUI i automatické testy projektu **cdpcore-oled**.

---

## 1. Architektura služeb (`systemd`)

Projekt je rozdělen do čtyř samostatných `systemd` jednotek v adresáři `systemd/`:

| Jednotka | Skript | Typ | Účel |
| :--- | :--- | :--- | :--- |
| `cdpcore-oled-boot.service` | `cdpcore-oled-boot.py` | `oneshot` | Jednorázová úvodní animace `Ahoj` při startu systému (25 FPS fade-in/out). |
| `cdpcore-oled.service` | `cdpcore-oled.py` | `simple` | Hlavní OLED démon – obsluha SH1106 přes I2C, animace, burn-in ochrana, `cover_cache/` a polling CDPcore API. |
| `cdpcore-oled-ir.service` | `ir_control.py` | `simple` | Čtení Linux `evdev` IR událostí, mapování tlačítek a odesílání příkazů do CDPcore API + OLED démona. |
| `cdpcore-oled-web.service` | `web_ui.py` | `simple` | Samostatný HTTP server (`:8090`) pro WebGUI nastavení, živý náhled OLED a správu cache/IR. |

### Závislosti a spouštění
- `cdpcore-oled.service` startuje po `cdpcore-oled-boot.service` a `network.target`.
- `cdpcore-oled-ir.service` a `cdpcore-oled-web.service` mají `After=cdpcore-oled.service` a `Wants=cdpcore-oled.service`.
- Všechny služby sdílí konfiguraci z `/opt/cdpcore-oled/.env` (`EnvironmentFile=-/opt/cdpcore-oled/.env`).

---

## 2. Meziprocesová komunikace (`runtime_ipc.py`)

Oddělené služby komunikují bez zatěžování SD karty dvěma kanály:

### A. Sdílený RAM adresář (`/run/cdpcore-oled/`)
Na Linuxu se automaticky používá `tmpfs` v `/run/cdpcore-oled/` (v testech bez práv k `/run` záložní `.runtime/`). Zápisy probíhají atomicky přes dočasný `.tmp` soubor a `os.replace()`:

| Soubor | Zapisuje | Čte | Obsah |
| :--- | :--- | :--- | :--- |
| `status.json` | `cdpcore-oled.py` (1×/s) | `web_ui.py`, `ir_control.py` | `api_ok`, `state`, `title`, `artist`, `album`, `disc_id`, `volume`, `muted`, `physical_disc`, `cd_device`, velikost `cover_cache/`. |
| `preview.png` | `cdpcore-oled.py` (max 1×/0.4s) | `web_ui.py` | Aktuální `128×64` obraz zvětšený 3× (`384×192`, `NEAREST`). Při spánku černý snímek. |
| `ir_last.json` | `ir_control.py` | `web_ui.py` | Poslední zachycený IR signál (`key_name`, `scancode`, `device`, `timestamp`). |

### B. Lokální UDP kanál (`127.0.0.1:8091`, `OLED_IPC_PORT`)
Neblokující UDP datagramy pro okamžitou reakci OLED displeje bez čekání na polling:

| Zpráva (`event`) | Odesílatel | Reakce v `cdpcore-oled.py` |
| :--- | :--- | :--- |
| `{"event": "ir_action", "action": "power"}` | `ir_control.py` | Okamžitě přepne `manual_display_off` (standby displeje). |
| `{"event": "ir_action", "action": "toggle_time"}` | `ir_control.py` | Okamžitě přepne zobrazení času mezi `elapsed` a `remaining`. |
| `{"event": "ir_action", "action": "next"\|"prev"}` | `ir_control.py` | Spustí `0.6 s` animaci přeskočení skladby. |
| `{"event": "ir_action", "action": "volume_up"\|"volume_down"\|"mute", ...}` | `ir_control.py` | Okamžitě zobrazí 3s overlay hlasitosti / ztlumení. |
| `{"event": "reload_config"}` | `web_ui.py` | Znovu načte `.env` (`override=True`) a aplikuje jas, noční útlum, API URL i Discogs token. |
| `{"event": "reload_cover"}` | `web_ui.py` | Vymaže paměťovou cache obalu (po nahrání vlastního obalu nebo promazání `cover_cache/`). |
| `{"event": "display_test", "screen": "...", "duration": 4.0}` | `web_ui.py` | Spustí 4s testovací/demo obrazovku na OLED panelu (testovací vzor nebo libovolný ze 14 stavů z `DEMO_SCREENS`). |

---

## 3. OLED displej (`cdpcore-oled.py`)

### Jak funguje vykreslování displeje a komunikace I2C
1. **Zdrojový 1-bitový snímek (Pillow):** Každý snímek se kreslí v paměti do černobílého plátna `Image.new("1", (128, 64), 0)` pomocí knihovny Pillow (`ImageDraw`), s předkreslenými bitmapami fontů (`_TEXT_BMP_CACHE`) a rolujících textů (`_SCROLL_CACHE`).
2. **Rozdělení SH1106 do 8 stránek:** Řadič SH1106 má paměť organizovanou jako **8 vodorovných pruhů (stránek) po 8 pixelech výšky × 128 sloupců** (`8 × 128 B = 1024 B`). Jeden bajt představuje 8 pixelů pod sebou v jednom sloupci (LSB nahoře).
3. **Dirty-page dávkování (`_flush_dirty_pages()`):**
   - Z 1-bitového obrázku se vyčtou surová řádková data (`img.tobytes()`).
   - Každá z 8 stránek (128 B řádků) se porovná s předchozím snímkem (`_last_pages`). Pokud se stránka nezměnila, úplně se přeskočí (ušetří bitovou transpozici i I2C přenos).
   - Změněné stránky se převedou přes předpočítanou tabulku (`_ROW_MASK_LUT`, 8× rychlejší než čistý Python bit-shifting) do sloupcového formátu SH1106 a odešlou se v jednom `smbus2.i2c_msg` (`bus.i2c_rdwr(*msgs)`) volání (max 16 zpráv, výrazně pod jaderným limitem `42`).
4. **Adaptivní frekvence smyčky (`_target_frame_interval()`):**
   - V režimu `quality` běží animace a plynulý scroll na `~30 Hz` (`LOOP_SLEEP_SEC = 0.033 s`), v režimu `performance` na `20 Hz` (`0.050 s` s 1px krokem scrollu).
   - Pokud se zrovna nic nehýbe (statický text bez scrollu, pauza neprobíhá, žádné překryvy), interval klesne na `4–5 Hz` (`0.200–0.250 s`), čímž výrazně klesá zátěž CPU.
5. **Asynchronní HTTP polling & náhled:** `poll_api()` (`0.2 s` interval, `timeout=1.2 s`) běží v samostatném vlákně, aby vykreslovací smyčka nikdy nečekala na síť. Pro WebGUI se výsledný snímek max 1× za `0.4 s` zvětší `3×` metodou `NEAREST` a atomicky uloží do `/run/cdpcore-oled/preview.png`.
6. **I2C Fast Mode (`400 kHz`):** přepínač `OLED_I2C_FAST_MODE=1` v `.env` / WebGUI vygeneruje přes `dtc` Device Tree overlay `/boot/overlay-user/i2c<port>-fastmode.dtbo` s `target-path` zjištěným ze `/sys/bus/i2c/devices/i2c-<port>/of_node` (funguje i na DietPi/Armbian/Orange Pi, kde se číslování sběrnic liší od DT aliasů).

### Priorita obrazovek a překryvů
1. **Shutdown (`SIGTERM` / `SIGINT` / `error == "powering_off"`):** 3fázová CRT animace ze zaobleného rámečku `(8, 9, 120, 55)` s textem `Vypínám...`, následně `device.clear()` + `device.hide()`.
2. **Standby (`manual_display_off`):** vypnutý panel ovládaný tlačítkem `power` na IR ovladači.
3. **Dočasné překryvy (pokud není `connecting`/`api_timeout`/`error`):**
   - **Hlasitost (`3.0 s`):** ikona reproduktoru + `HLASITOST` + `%` + lišta; při `muted` velký přeškrtnutý reproduktor + `ZTLUMENO`.
   - **Přeskočení skladby (`0.6 s`):** plynule klouzající ikona `▶▶|` / `|◀◀` s popiskem `DALŠÍ SKLADBA` / `PŘEDCHOZÍ`.
4. **Hlavní stavy:**
   - `connecting` (`< 20 s` bez odpovědi API): animovaná ikona signálu + `Připojování...`.
   - `api_timeout` (`>= 20 s` bez odpovědi API): `CHYBA SPOJENÍ` / `Backend nedostupný` + adresa.
   - `error`: varovný trojúhelník + `CHYBA MECHANIKY` + až 42 znaků hlášky ve 2 řádcích.
   - `drive_disconnected`: přeškrtnutá ikona optické mechaniky + `Mechanika odpojena` (pokud `/dev/sr0` neexistuje nebo vrátí `ENOENT`/`ENODEV`/`ENXIO`).
   - `non_audio`: `NEPODPOROVÁNO` / `DVD / Datový disk` (detekováno přes `/dev/sr0` `ioctl`).
   - `inserting`: animované CD zajíždějící do štěrbiny mechaniky + `Vkládám...` při zavření dvířek (`tray_open` → `empty`, `DISC_INSERT_ANIM_SEC = 3.0 s`).
   - `loading`: rotující silueta CD (`9 rad/s`) + `Načítám...` (pro `not_ready`, `audio` před načtením TOC, `LOADING_STATES` i boolean `loading: true` z `/status`; při přechodu z aktivního disku do `idle` po `Eject` je `loading` potlačen ochranným oknem až do detekce `tray_open`, aby při vysouvání neproblikl).
   - `tray_open`: ikona vysunutí (`▲`) + `OTEVŘENÁ MECHANIKA`.
   - `truly_empty`: spořič s ikonou prázdného CD + `Žádné CD` měnící pozici každých `20 s`.
   - `paused`: celoobrazovková animovaná ikona pauzy + `POZASTAVENO`.
   - **Uvítací karta (`OLED_DISC_WELCOME_SEC`, výchozí `4.5 s`):** při vložení nového CD zobrazí obal alba, název alba, interpreta, počet skladeb a spodní odpočtový pruh.
   - `playing` / `stopped` / `loaded`: vlevo `38×38 px` obal alba (nebo točící se CD při `playing`), vpravo stavová ikona (při `muted` nebo `volume == 0` trvalá ikona přeškrtnutého reproduktoru), číslo stopy, uplynulý nebo zbývající čas (`OLED_TIME_MODE`, příp. `PŘIPR.`), oříznutý rolující název skladby a interpreta (příp. varování `C2`), celková délka a spodní progress bar (při `buffering: true` animovaný).

### Ochrana proti vypálení a jas
- **Vertikální posun (`Y_OFF = 4`) + Pixel Orbiting:** posun o `0–2 px` vodorovně a `0–1 px` svisle každých `45 s` (`ORBIT_STEPS`).
- **Plynulý fade kontrastu (`_step_contrast()`):** neblokující rampa jasu (~`0.3 s`) bez zasekávání smyčky.
- **Plánovač nočního režimu (`OLED_NIGHT_SCHEDULE_ENABLED`):** v nastaveném časovém okně (`OLED_NIGHT_START` → `OLED_NIGHT_END`, včetně přechodu přes půlnoc) omezí aktivní kontrast na `min(OLED_CONTRAST, OLED_NIGHT_CONTRAST)`.
- **Noční / provozní útlum (`OLED_PLAYBACK_DIM_SEC`, výchozí `15 s`):** při přehrávání bez IR aktivity nebo změny skladby ztlumí jas na `~55 %` provozní hodnoty (`0` = vypnuto).
- **Nečinné stavy (`INACTIVE_STATES`):** po `30 s` ztlumení na kontrast `15`, po `OLED_IDLE_SLEEP_SEC` (výchozí `300 s`, `0` = vypnuto) vypnutí displeje (`device.hide()`); probudí se při změně stavu nebo libovolném IR signálu.
- **Adaptivní FPS & optimalizace CPU (`OLED_RENDER_MODE`):** `quality` (30 Hz pro animace a scroll) nebo `performance` (20 Hz s 1px krokem scrollu, 4 Hz statika), bitmap cache pro scrollující i statické texty (`_SCROLL_CACHE`, `_TEXT_BMP_CACHE`), LUT transpozice stránek (`_ROW_MASK_LUT`) a trvalý API poller.

### Obaly alb a disková cache (`cover_cache/`)
1. Nejprve hledá `cover_cache/<disc_id>.png` (příp. `meta_<sha1>.png`).
2. Jinak na pozadí zkouší postupně: CDPcore `/cover` → veřejné **iTunes Search API** (shoda názvu alba s normalizací diakritiky přes NFKD) → **Discogs API** (pokud je nastaven `DISCOGS_TOKEN`).
3. Obrázek se ořízne na `36×36 px`, jednolité/černé obaly (`stddev < 18.0`) a prázdné výsledky (`lit_ratio < 5 %` nebo `> 95 %`) se zahodí ve prospěch ikony CD; ostatní se převedou ostrým 1-bit prahem (`Image.Dither.NONE`) a uloží do `cover_cache/`.
4. **LRU limit (`MAX_CACHED_COVERS = 200`):** při každém uložení se nadbytečné nejstarší soubory automaticky smažou.

---

## 4. IR přijímač (`ir_control.py`)

- Čte `/dev/input/event*` v **čistém Pythonu** (`buffering=0`, `struct.unpack`) bez nutnosti C kompilátoru nebo `evdev` balíčku.
- Při startu automaticky povolí všechny jaderné IR dekodéry v `/sys/class/rc/rc*/protocols` (ekvivalent `ir-keytable -p all`).
- Podporuje jak pojmenované klávesy (`KEY_PLAYPAUSE`, `KEY_VOLUMEUP`, …), tak surové `MSC_SCAN` kódy (`0x...`) z libovolného ovladače.
- Každou sekundu hlídá `mtime` souboru `ir_keymap.json` a případné změny z WebGUI okamžitě načte.
- Debouncing: `0.25 s` pro transportní tlačítka, `0.08 s` pro opakovatelné akce (`volume_up`, `volume_down`, `seek_fwd`, `seek_back`).

---

## 5. WebGUI a HTTP API (`web_ui.py`)

Podrobný průvodce fungováním všech 6 záložek, komunikací se službami i přehledem endpointů najdete v samostatném dokumentu [WEBGUI.md](WEBGUI.md).

| Metoda & Cesta | Popis |
| :--- | :--- |
| `GET /` | 6záložkové WebGUI (*Přehled*, *Nastavení*, *Funkce*, *Diagnostika*, *IR ovladač*, *Aktualizace*) se světlým/tmavým režimem dle systému. |
| `GET /api/status` | Živý stav z `/run/cdpcore-oled/status.json` + statistiky `cover_cache/`. |
| `GET /api/diagnostics` | Stav systemd služeb, git verze, teplota SoC, frekvence I2C sběrnice, stav `/dev/sr0` a detekovaná RC/IR zařízení. |
| `GET /api/diagnostics/report` | Stažení kompletního textového diagnostického reportu (stav, maskovaný `.env`, posledních 200 řádků logů služeb). |
| `POST /api/display/test` | Spuštění 4s testovací/demo obrazovky na OLED displeji přes UDP IPC (`display_test`). |
| `GET /api/git/branches` | Seznam dostupných git větví pro výběr aktualizace ve WebGUI. |
| `GET /api/service/logs` | Posledních 10–200 řádků z `journalctl` pro vybranou povolenou službu (`MANAGED_SERVICES`). |
| `POST /api/service/control` | Ovládání (`start` / `stop` / `restart`) vybrané povolené služby (`MANAGED_SERVICES`). |
| `GET /api/preview.png` | Aktuální `384×192` náhled OLED displeje (`image/png`, `Cache-Control: no-store`). |
| `GET /api/config` | Aktuální `.env`, seznam `/dev/input/event*` zařízení, `ir_keymap.json` a podporované akce. |
| `POST /api/config` | Uložení `.env`, případná úprava `OLED_I2C_FAST_MODE` a odeslání `reload_config` přes UDP. |
| `GET /api/backup` | Export `.env` konfigurace a `ir_keymap.json` jako JSON příloha (`cdpcore-oled-backup.json`). |
| `POST /api/backup` | Obnova `.env` a `ir_keymap.json` z JSON zálohy + odeslání live reload signálů démonům. |
| `GET /api/ir/last` | Poslední zachycený IR signál z `/run/cdpcore-oled/ir_last.json`. |
| `POST /api/ir/keymap` | Uložení `ir_keymap.json`. |
| `POST /api/cache/clear` | Vymazání `cover_cache/*.png` + odeslání `reload_cover`. |
| `POST /api/cache/upload` | Převod nahraného obrázku (`image_base64` nebo `image_url`) na `36×36` 1-bit PNG pro aktuální CD + `reload_cover`. |
| `POST /api/cache/delete_current` | Smazání nacachovaného obalu jen pro aktuálně vložené CD + `reload_cover`. |
| `POST /api/service/restart` | Restart všech 3 služeb (`cdpcore-oled`, `cdpcore-oled-ir`, `cdpcore-oled-web`). |
| `POST /api/system/update` | Spuštění `/opt/cdpcore-oled/update.sh <branch>` na pozadí (výchozí `main`). |

---

## 6. CI (`.github/workflows/ci.yml`)

- GitHub Actions workflow `.github/workflows/ci.yml` spouští při každém `push` a `pull_request` na `main` kontrolu syntaxe (`python -m py_compile`) pro `cdpcore-oled.py`, `cdpcore-oled-boot.py`, `ir_control.py` a `web_ui.py`.
