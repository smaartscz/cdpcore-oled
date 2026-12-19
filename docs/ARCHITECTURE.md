# Technická dokumentace `cdpcore-oled`

Tento dokument popisuje architekturu služeb, meziprocesovou komunikaci, vykreslování OLED displeje (včetně *BIG MODE* a retro *VU METR*), IR ovládání, bezpečný updater, PC simulátor i CI kontrolu projektu **cdpcore-oled**.

---

## 1. Architektura služeb (`systemd`)

Projekt je rozdělen do pěti `systemd` jednotek v adresáři `systemd/`:

| Jednotka | Skript | Typ | Účel |
| :--- | :--- | :--- | :--- |
| `cdpcore-oled-boot.service` | `cdpcore-oled-boot.py` | `oneshot` | Boot splash: zobrazí **`Vítejte`** (fade-in/hold/fade-out) a poté **`Nabíhám...`** bez vymazání obrazovky pro plynulé předání hlavnímu démonu. |
| `cdpcore-oled.service` | `cdpcore-oled.py` | `simple` | Hlavní OLED démon – obsluha SH1106 přes I2C, režimy `normal`/`big`/`vu`, burn-in ochrana, `cover_cache/`, první boot věnování a polling CDPcore API. |
| `cdpcore-oled-ir.service` | `ir_control.py` | `simple` | Čtení Linux `evdev` IR událostí, mapování tlačítek a odesílání příkazů do CDPcore API + OLED démona. |
| `cdpcore-oled-web.service` | `web_ui.py` | `simple` | Samostatný HTTP server (`:8090`) pro WebGUI nastavení, živý náhled OLED, galerii obalů, správu IR i aktualizací. |
| `cdpcore-oled-update.service` | `cdpcore-oled-update` | `oneshot` | Bezpečná aktualizace z GitHub Releases nebo Git větví (snapshot, kontrola `requirements.txt`, restart a automatický rollback). |

### Závislosti a spouštění
- `cdpcore-oled.service` má `After=cdpcore-oled-boot.service` (nečeká na `network.target`), takže převezme OLED displej okamžitě po dokončení boot splashe.
- `cdpcore-oled-ir.service` a `cdpcore-oled-web.service` mají `After=cdpcore-oled.service` a `Wants=cdpcore-oled.service`.
- Všechny služby sdílí konfiguraci z `/opt/cdpcore-oled/.env` (`EnvironmentFile=-/opt/cdpcore-oled/.env`).

---

## 2. Meziprocesová komunikace (`runtime_ipc.py`)

Oddělené služby komunikují bez zbytečných zápisů na SD kartu dvěma kanály:

### A. Sdílený RAM adresář (`/run/cdpcore-oled/`)
Na Linuxu se používá `tmpfs` v `/run/cdpcore-oled/` (na Windows / v simulátoru záložní `.runtime/`). Zápisy probíhají atomicky přes dočasný `.tmp` soubor a `os.replace()`:

| Soubor | Zapisuje | Čte | Obsah |
| :--- | :--- | :--- | :--- |
| `status.json` | `cdpcore-oled.py` (1×/s) | `web_ui.py`, `ir_control.py` | `api_ok`, `state`, `title`, `artist`, `album`, `disc_id`, `volume`, `muted`, `repeat_disc`, `repeat_track`, `physical_disc`, `cd_device`, velikost `cover_cache/`. |
| `preview.png` | `cdpcore-oled.py` (max 1×/0.4s) | `web_ui.py` | Aktuální `128×64` obraz zvětšený 3× (`384×192`, `NEAREST`). Při spánku černý snímek. Řídí se `_preview_pending`, aby se neztratil poslední přechod statické obrazovky. |
| `ir_last.json` | `ir_control.py` | `web_ui.py` | Poslední zachycený IR signál (`key_name`, `scancode`, `device`, `timestamp`). |

### B. Lokální UDP kanál (`127.0.0.1:8091`, `OLED_IPC_PORT`)
Neblokující UDP datagramy pro okamžitou reakci OLED displeje:

| Zpráva (`event`) | Odesílatel | Reakce v `cdpcore-oled.py` |
| :--- | :--- | :--- |
| `{"event": "ir_action", "action": "power"}` | `ir_control.py` | Přepne `manual_display_off` (standby displeje). |
| `{"event": "ir_action", "action": "toggle_time"}` | `ir_control.py` | Přepne zobrazení času mezi `elapsed` a `remaining`. |
| `{"event": "ir_action", "action": "toggle_display_mode"}` | `ir_control.py` | Přepne režim zobrazení displeje (`normal` ↔ `big`). |
| `{"event": "ir_action", "action": "next"\|"prev"}` | `ir_control.py` | Spustí `0.6 s` animaci přeskočení skladby. |
| `{"event": "ir_action", "action": "volume_up"\|"volume_down"\|"mute", ...}` | `ir_control.py` | Okamžitě zobrazí `3.0 s` overlay hlasitosti / ztlumení. |
| `{"event": "ir_action", "action": "repeat_disc"\|"repeat_track", ...}` | `ir_control.py` | Okamžitě zobrazí `2.0 s` overlay režimu opakování (`off` / `all` / `once`). |
| `{"event": "poweroff"}` | `ir_control.py`, `web_ui.py` | Nastaví `shutdown_requested = True` a spustí vypínací CRT animaci. |
| `{"event": "reload_config"}` | `web_ui.py` | Znovu načte `.env` (`override=True`) a aplikuje nastavení za běhu. |
| `{"event": "reload_cover"}` | `web_ui.py` | Vymaže paměťovou cache obalu po nahrání, nahrazení nebo smazání obalu. |
| `{"event": "display_test", "screen": "...", "duration": 4.0}` | `web_ui.py` | Spustí testovací/demo obrazovku (libovolnou z 18 obrazovek v `DEMO_SCREENS`, volitelná délka `2–15 s`). |

---

## 3. OLED displej (`cdpcore-oled.py`)

### Vykreslování a I2C přenos
1. **Zdrojový 1-bitový snímek (Pillow):** každý snímek vzniká v `Image.new("1", (128, 64), 0)` s cache pro statické i rolující texty (`_TEXT_BMP_CACHE`, `_SCROLL_CACHE`).
2. **SH1106 stránky:** paměť řadiče má **8 vodorovných stránek po 8 px výšky × 128 sloupců** (`1024 B`).
3. **Dirty-page dávkování (`_flush_dirty_pages()`):** porovnává stránky s `_last_pages`, přeskakuje nezměněné pruhy, měněné transponuje přes `_ROW_MASK_LUT` a odesílá v jednom `smbus2.i2c_msg` (`bus.i2c_rdwr(*msgs)`).
4. **Adaptivní FPS (`_target_frame_interval()`):** `~30 Hz` v režimu `quality` (`20 Hz` v `performance`) při animacích, scrollu, VU metru a prvním boot věnování; `4–5 Hz` při statickém obrazu.
5. **Asynchronní API polling:** `poll_api()` (`0.2 s` interval, `timeout=1.2 s`) běží ve vlastním vlákně, aby I2C smyčka nečekala na HTTP odpověď.
6. **I2C Fast Mode (`400 kHz`):** `OLED_I2C_FAST_MODE=1` vygeneruje přes `dtc` Device Tree overlay `/boot/overlay-user/i2c<port>-fastmode.dtbo`.

### Priorita obrazovek a překryvů
1. **Shutdown (`SIGTERM` / `SIGINT` / `poweroff`):** 3fázová CRT animace s textem `Vypínám...`, poté `device.clear()` + `device.hide()`.
2. **Standby (`manual_display_off`):** vypnutý panel ovládaný tlačítkem `power`.
3. **Testovací vzor (`display_test_until`):** střídající se obrazce pro ověření pixelů a geometrie `128×64`.
4. **Uvítací věnování prvního bootu (`first_boot_greeting_until`):** pokud je `OLED_FIRST_BOOT_MESSAGE` neprázdné a neexistuje `.not_first_boot`, zobrazí se rámeček s pixel-art srdíčkem (`draw_pixel_heart()`), automaticky zalomeným textem (`|` pro nový řádek) a spodní odpočtovou lištou, a marker `.not_first_boot` se vytvoří.
5. **Dočasné překryvy** (mimo `connecting` / `error` / `powering_off`):
   - **Hlasitost (`3.0 s`)** — v `normal` lišta + `%`, v `big` velký reproduktor s 0–3 vlnami / přeškrtnutý reproduktor.
   - **Přeskočení skladby (`0.6 s`)** — klouzající ikona `▶▶|` / `|◀◀`.
   - **Opakování (`2.0 s`)** — ikona opakování + ikona CD (`repeat_disc`) nebo noty (`repeat_track`) a režim (`VŠE` / `1×` / `VYPNUTO`).
6. **Hlavní stavy:**
   - `connecting` — před prvním připojením (`_has_connected_once == False`) zobrazuje stejný rámeček `(8, 9, 120, 55)` jako boot splash s textem **`Nabíhám`** (animované tečky) a podtitulkem podle aktuální fáze (`Čekám na mechaniku` / `Získávám IP adresu` / `Spouštím přehrávač`). Po prvním připojení nebo v demo režimu ukazuje `Připojování...` / `SPOJOVÁNÍ`.
   - `api_timeout` (`>= 20 s` bez API), `error`, `drive_disconnected`, `non_audio`, `inserting` (`3.0 s`), `loading`, `tray_open`, `truly_empty` (spořič každých `20 s`), `paused`.
   - **Uvítací karta CD (`OLED_DISC_WELCOME_SEC`)** při vložení nového disku.
   - **Přehrávání** v jednom ze tří režimů (`OLED_DISPLAY_MODE`):
     - **`normal`:** `38×38 px` obal alba, ikona stavu/mute, stopa, čas (`elapsed`/`remaining`), rolující název a interpret (příp. varování `C2`), indikátor opakování (CD/nota + `∞`/`1×`), celková délka a seek bar.
     - **`big`:** velký snadno čitelný název a interpret vpravo, ikona/obal vlevo, kompaktní ikona mute/opakování pod obalem.
     - **`vu` (retro Hi-Fi VU metr):** dva analogové budíky `L` / `R` (`draw_analog_vu_dial()`) s obloukovou stupnicí `-52°` až `+52°`, peak-hold značkou, plynulou balistikou ručičky a rolujícím názvem skladby nahoře.

### Retro VU metr (`MpvVuReader`)
- Na Linuxu čte živé stereo úrovně zvuku z `mpv` IPC Unix socketu (`/var/cache/cd-player/mpv.sock`, konfigurovatelné přes `MPV_IPC_SOCKET`) na vlákně na pozadí (~25 Hz).
- Při vstupu do režimu `vu` během přehrávání dynamicky připojí filtr `@vu:lavfi=[astats=metadata=1:reset=1:length=0.05:measure_perchannel=RMS_level+Peak_level:measure_overall=none]`.
- Hodnoty dBFS převádí na amplitudovou (lineární napěťovou) křivku (`10 ** (dB / 20) / 0.52`), aby běžná moderní CD (RMS `-15` až `-8 dBFS`) dynamicky pohybovala ručičkou bez přibití na 100 %.
- Při opuštění režimu `vu`, pauze nebo ukončení démonu filtr čistě odebere (`af remove @vu`) — mimo režim `vu` má nulovou režii.
- V simulátoru na PC a v demo obrazovce `vu` používá plynulou syntetickou stereo animaci.

### Ochrana proti vypálení a obaly (`cover_cache/`)
- **Burn-in ochrana:** vertikální offset `Y_OFF = 4`, pixel orbiting každých `45 s`, plynulý fade kontrastu, plánovač nočního režimu, útlum při přehrávání (`OLED_PLAYBACK_DIM_SEC`) a auto-sleep (`OLED_IDLE_SLEEP_SEC`).
- **Obaly alb:** postupně zkouší `cover_cache/<disc_id>.png` → CDPcore `/cover` → iTunes Search API → Discogs API (`DISCOGS_TOKEN`). Obrázky převádí na `36×36 px` 1-bit PNG (LRU limit `MAX_CACHED_COVERS = 200`).
- **Index názvů (`cover_cache/index.json`):** ukládá mapování `filename -> {artist, album}`, které využívá Galerie uložených obalů ve WebGUI.

---

## 4. IR přijímač (`ir_control.py`)

- Čte `/dev/input/event*` v čistém Pythonu (`struct.unpack`) bez nutnosti C kompilátoru nebo balíčku `evdev`.
- Automaticky povoluje jaderné IR dekodéry v `/sys/class/rc/rc*/protocols`.
- Podporuje jak pojmenované klávesy (`KEY_*`), tak surové `MSC_SCAN` kódy (`0x...`) a hlídá změny `ir_keymap.json` přes `mtime`.
- Debouncing: `0.25 s` pro transportní akce, `0.08 s` pro opakovatelné akce (`volume_up`, `volume_down`, `seek_fwd`, `seek_back`).
- Podporuje akce `repeat_disc` / `repeat_track`, `toggle_time`, `toggle_display_mode`, `power` (standby displeje) i `shutdown` (bezpečné vypnutí systému).

---

## 5. Simulátor na PC (`simulator.py`)

- Spouští bez hardwaru lokální mock `cdpcore` backend na `:8000` (s možností přepojení na reálný vzdálený server přes `CDPCORE_API_URL`, včetně proxy API volání a virtuálního IR), živý náhled OLED s simulací jasu/útlumu/standby a plné `web_ui.py` na `:8090`.
- Démon `cdpcore-oled.py` při nastavení `OLED_SIMULATE=1` používá `_DummyOledDevice` místo `luma.oled` / I2C a neaktivuje `MpvVuReader`.
- `cdpcore-oled-update` při nasazování release balíčků na Orange Pi soubory simulátoru přeskakuje.

---

## 6. WebGUI a HTTP API (`web_ui.py`)

Kompletní popis všech 6 záložek i všech HTTP API endpointů (včetně galerie obalů, prvního bootu, vypnutí systému a bezpečného updateru) najdete v [WEBGUI.md](WEBGUI.md).

---

## 7. CI (`.github/workflows/ci.yml`)

GitHub Actions workflow při každém `push` a `pull_request` na `main` kontroluje syntaxi (`python -m py_compile`) hlavních Python skriptů projektu.
