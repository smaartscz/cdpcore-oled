# Technická architektura (`cdpcore-oled`)

Dokument pro vývojáře popisující strukturu `systemd` služeb, meziprocesovou komunikaci, vykreslování OLED panelu, retro VU metr i CI kontrolu.

---

## 1. Přehled služeb a komunikace

```mermaid
flowchart LR
  CDP["cdpcore backend (:8000)"] -- "HTTP /status, /cover" --> OLED["cdpcore-oled.py"]
  MPV["mpv (mpv.sock)"] -- "af-metadata/vu" --> OLED
  OLED -- "I2C" --> SH1106["SH1106 128x64"]
  IR["ir_control.py"] -- "HTTP akce" --> CDP
  IR -- "UDP :8091" --> OLED
  WEB["web_ui.py (:8090)"] -- "UDP :8091" --> OLED
  OLED -- "status.json, preview.png" --> RAM["/run/cdpcore-oled/"]
  IR -- "ir_last.json" --> RAM
  RAM --> WEB
  UPD["cdpcore-oled-update"] -. "snapshot / rollback" .-> OLED
```

| Jednotka | Skript | Typ | Účel |
| :--- | :--- | :--- | :--- |
| `cdpcore-oled-boot.service` | `cdpcore-oled-boot.py` | `oneshot` | Boot splash: **`Vítejte`** → **`Nabíhám...`** bez vymazání obrazovky pro plynulé předání hlavnímu démonu. |
| `cdpcore-oled.service` | `cdpcore-oled.py` | `simple` | Hlavní OLED démon (SH1106 I2C, režimy `normal`/`big`/`vu`, burn-in ochrana, `cover_cache/`, první boot věnování). |
| `cdpcore-oled-ir.service` | `ir_control.py` | `simple` | Čtení Linux `evdev` IR událostí v čistém Pythonu (`struct.unpack`). |
| `cdpcore-oled-web.service` | `web_ui.py` | `simple` | HTTP server (`:8090`) pro WebGUI nastavení, galerii obalů, diagnostiku a updater. |
| `cdpcore-oled-update.service` | `cdpcore-oled-update` | `oneshot` | Bezpečný self-updater (GitHub Releases / větve) se snapshotem a rollbackem. |

`cdpcore-oled.service` má `After=cdpcore-oled-boot.service` (nečeká na `network.target`), takže displej přebírá okamžitě po boot splashi.

---

## 2. Meziprocesová komunikace (`runtime_ipc.py`)

### Sdílený RAM adresář (`/run/cdpcore-oled/`)
Zápisy probíhají atomicky (`.tmp` + `os.replace()`), v simulátoru se používá `.runtime/`:

| Soubor | Zapisuje | Obsah |
| :--- | :--- | :--- |
| `status.json` | `cdpcore-oled.py` (1×/s) | `api_ok`, `state`, metadata skladby, `volume`, `muted`, `repeat_disc`, `repeat_track`, stav mechaniky a velikost `cover_cache/`. |
| `preview.png` | `cdpcore-oled.py` (max 1×/0.4s) | `384×192` (`3× NEAREST`) náhled displeje; příznak `_preview_pending` zabraňuje ztrátě přechodu statických obrazovek. |
| `ir_last.json` | `ir_control.py` | Poslední zachycený IR kód (`key_name`, `scancode`, `device`, `timestamp`). |

### Lokální UDP kanál (`127.0.0.1:8091`, `OLED_IPC_PORT`)

| Zpráva (`event`) | Reakce v `cdpcore-oled.py` |
| :--- | :--- |
| `ir_action` (`power`) | Přepne standby displeje (`manual_display_off`). |
| `ir_action` (`toggle_time`) | Přepne `elapsed` ↔ `remaining`. |
| `ir_action` (`toggle_display_mode`) | Přepne `normal` ↔ `big`. |
| `ir_action` (`next` / `prev`) | Spustí `0.6 s` animaci přeskočení. |
| `ir_action` (`volume_up` / `volume_down` / `mute`) | Zobrazí `3.0 s` overlay hlasitosti / ztlumení. |
| `ir_action` (`repeat_disc` / `repeat_track`) | Zobrazí `2.0 s` overlay opakování (`off` / `all` / `once`). |
| `poweroff` | Nastaví `shutdown_requested = True` a spustí CRT vypínací animaci. |
| `reload_config` | Znovu načte `.env` (`override=True`) a aplikuje změny za běhu. |
| `reload_cover` | Vymaže paměťovou cache obalu po změně `cover_cache/`. |
| `display_test` | Zobrazí vybranou demo obrazovku (18 možností, `duration` 2–15 s). |

---

## 3. Vykreslování OLED a režimy (`cdpcore-oled.py`)

### SH1106 pipeline
1. Snímek vzniká v 1-bitovém plátně Pillow `Image.new("1", (128, 64), 0)` s bitmap cache (`_TEXT_BMP_CACHE`, `_SCROLL_CACHE`).
2. **Dirty-page dávkování (`_flush_dirty_pages()`):** porovnává 8 vodorovných stránek po 8 px výšky s `_last_pages`, měněné transponuje přes `_ROW_MASK_LUT` a odesílá v jednom `smbus2.i2c_msg` (`bus.i2c_rdwr(*msgs)`).
3. **Adaptivní FPS (`_target_frame_interval()`):** `~30 Hz` (`quality`) / `20 Hz` (`performance`) při animacích, scrollu, VU metru a prvním boot věnování; `4–5 Hz` při statice.
4. **Asynchronní API poller:** `poll_api()` (`0.2 s`, `timeout=1.2 s`) běží na vlákně na pozadí.

### Priorita obrazovek
1. **Shutdown** (3fázová CRT animace `Vypínám...`) a **Standby** (`manual_display_off`).
2. **Testovací vzor** (`display_test_until`).
3. **Uvítací věnování prvního bootu** (`first_boot_greeting_until` + `.not_first_boot`, pixel-art srdíčko `draw_pixel_heart()` a zalamování přes `|`).
4. **Dočasné překryvy:** hlasitost (`3.0 s`), skip (`0.6 s`), opakování (`2.0 s`).
5. **Systémové stavy:** úvodní `connecting` (*`Nabíhám...`* + živý podtitulek *Čekám na mechaniku* / *Získávám IP adresu* / *Spouštím přehrávač*), `api_timeout` (`≥ 20 s`), `error`, `drive_disconnected`, `non_audio`, `inserting`, `loading`, `tray_open`, `truly_empty` (spořič každých `20 s`), `paused`.
6. **Uvítací karta CD** (`OLED_DISC_WELCOME_SEC`) a **přehrávání** v režimech `normal`, `big` nebo `vu`.

### Retro VU metr (`MpvVuReader`)
- Čte živé stereo úrovně zvuku z `mpv` IPC Unix socketu (`/var/cache/cd-player/mpv.sock`, nebo `MPV_IPC_SOCKET`) na vlákně na pozadí (~25 Hz).
- Dynamicky připojuje filtr `@vu:lavfi=[astats=metadata=1:reset=1:length=0.05:measure_perchannel=RMS_level+Peak_level:measure_overall=none]` a při opuštění režimu `vu`, pauze nebo vypnutí služby jej čistě odebere (`af remove @vu`).
- `_dbfs_to_unit()` používá **lineární amplitudovou křivku** (`10 ** (dB / 20) / 0.52`), aby běžná CD (RMS `-15` až `-8 dBFS`) dynamicky rozpohybovala ručičku bez přibití na 100 %.

### Ochrana proti vypálení & cache obalů
- Vertikální posun `Y_OFF = 4`, pixel orbiting každých `45 s`, plynulý fade kontrastu, noční okno, útlum při přehrávání (`OLED_PLAYBACK_DIM_SEC`) a auto-sleep (`OLED_IDLE_SLEEP_SEC`).
- Obaly alb: `cover_cache/<disc_id>.png` → CDPcore `/cover` → iTunes Search API → Discogs API (`DISCOGS_TOKEN`). Převod na `36×36 px` 1-bit PNG, LRU limit `200`, čitelné názvy v `cover_cache/index.json`.

---

## 4. IR přijímač (`ir_control.py`)

- Přímé čtení `/dev/input/event*` bez C kompilátoru nebo balíčku `evdev`.
- Automatické povolení protokolů v `/sys/class/rc/rc*/protocols`.
- Podpora `KEY_*` i surových `MSC_SCAN` kódů (`0x...`), hlídání `mtime` u `ir_keymap.json`, debouncing `0.25 s` (transport) / `0.08 s` (hlasitost, seek).

---

## 5. CI (`.github/workflows/ci.yml`)

GitHub Actions workflow při každém `push` a `pull_request` na `main` kontroluje syntaxi (`python -m py_compile`) hlavních Python skriptů projektu.

---

Zpět na [README.md](../README.md) · HTTP API: [API.md](API.md) · Simulátor: [SIMULATOR.md](SIMULATOR.md).
