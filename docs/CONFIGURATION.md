# Konfigurace (`.env` a IR mapování)

Veškerá konfigurace se ukládá do `/opt/cdpcore-oled/.env`. Většinu voleb můžete měnit přímo ve WebGUI (`:8090`), které je uloží a přes UDP `reload_config` aplikuje **okamžitě bez restartu**.

---

## 1. Displej, režimy a výkon

| Klíč | Výchozí | Popis |
| :--- | :--- | :--- |
| `OLED_I2C_PORT` | `1` | Číslo I2C sběrnice (`/dev/i2c-<port>`). |
| `OLED_I2C_ADDRESS` | `0x3C` | I2C adresa displeje SH1106 (`0x3C` nebo `0x3D`). |
| `OLED_I2C_FAST_MODE` | `0` | `1` zapne `400 kHz` I2C Fast Mode (viz [HARDWARE.md](HARDWARE.md)). |
| `OLED_CONTRAST` | `70` | Výchozí jas displeje (`1–255`). |
| `OLED_DISPLAY_MODE` | `normal` | Režim zobrazení: `normal` (Standardní), `big` (BIG MODE), `vu` (retro Hi-Fi VU budíky). |
| `OLED_TIME_MODE` | `elapsed` | Zobrazení času: `elapsed` (`02:10`) nebo `remaining` (`-03:13`). |
| `OLED_RENDER_MODE` | `quality` | `quality` (~30 Hz plynulé animace) nebo `performance` (20 Hz, nižší zátěž CPU). |
| `OLED_DISC_WELCOME_SEC` | `4.5` | Doba zobrazení uvítací karty alba při vložení CD (`0` = vypnuto). |

### Porovnání režimů zobrazení (`OLED_DISPLAY_MODE`)

- **`normal`:** `38×38 px` obal alba, ikona stavu/mute, číslo stopy, čas, rolující název skladby i interpreta, indikátor opakování (CD / nota + `∞` / `1×`), celková délka a seek bar.
- **`big`:** velký snadno čitelný název a interpret pro sledování z dálky; velké čisté ikony pro hlasitost (reproduktor + 0–3 vlny / mute), skip/back, vysunutí a stav bez CD.
- **`vu`:** dva retro Hi-Fi analogové budíky (`L` / `R`) s peak-hold značkou a hladkou balistikou poháněné živým RMS signálem z `mpv`.

---

## 2. Uvítací věnování (první boot)

| Klíč | Výchozí | Popis |
| :--- | :--- | :--- |
| `OLED_FIRST_BOOT_MESSAGE` | *(prázdné)* | Text zobrazený **pouze při prvním bootu**. Prázdné = vypnuto. Znak `|` zalomí řádek (např. `Pro mámu|Krásný poslech!`). Max 120 znaků. |
| `OLED_FIRST_BOOT_DURATION_SEC` | `8` | Doba zobrazení věnování (`2–30` s). |

Zobrazení řídí marker soubor `/opt/cdpcore-oled/.not_first_boot`:
- Pokud je text nastaven a `.not_first_boot` **neexistuje**, věnování se při startu zobrazí a soubor `.not_first_boot` se poté automaticky vytvoří.
- Ve WebGUI (záložka **Funkce**) najdete živý indikátor stavu, tlačítko **Zobrazit náhled na OLED** (nemění marker) i **Připravit na další boot** (smaže `.not_first_boot`).

---

## 3. Noční režim a ochrana displeje

| Klíč | Výchozí | Popis |
| :--- | :--- | :--- |
| `OLED_PLAYBACK_DIM_SEC` | `15` | Po kolika sekundách přehrávání bez aktivity klesne jas na ~55 % (`0` = vypnuto). |
| `OLED_IDLE_SLEEP_SEC` | `300` | Po kolika sekundách nečinnosti se displej uspí (`0` = vypnuto). |
| `OLED_NIGHT_SCHEDULE_ENABLED` | `0` | `1` aktivuje časové okno s omezeným nočním jasem. |
| `OLED_NIGHT_START` | `22:00` | Začátek nočního okna (`HH:MM`, podporuje přechod přes půlnoc). |
| `OLED_NIGHT_END` | `07:00` | Konec nočního okna (`HH:MM`). |
| `OLED_NIGHT_CONTRAST` | `15` | Maximální jas v nočním okně (`1–255`). |

---

## 4. Připojení, obaly, VU metr a IR

| Klíč | Výchozí | Popis |
| :--- | :--- | :--- |
| `CDPCORE_API_URL` | `http://127.0.0.1:8000/status` | Endpoint stavu backendu CDPcore. |
| `CD_DEVICE` | `/dev/sr0` | Cesta k optické mechanice. |
| `MPV_IPC_SOCKET` | `/var/cache/cd-player/mpv.sock` | Unix socket `mpv` pro živé stereo úrovně v režimu `vu`. |
| `OLED_WEB_PORT` | `8090` | Port webového rozhraní nastavení. |
| `OLED_IPC_PORT` | `8091` | Lokální UDP port pro IPC zprávy mezi službami. |
| `DISCOGS_TOKEN` | *(prázdné)* | Volitelný token z [discogs.com/settings/developers](https://www.discogs.com/settings/developers) jako záložní zdroj obalů alb. |
| `IR_ENABLED` | `1` | `1` zapne IR přijímač, `0` vypne. |
| `IR_DEVICE` | *(prázdné)* | Cesta např. `/dev/input/event1` (prázdné = automatická detekce). |

Po **ruční** úpravě `.env` restartujte služby:

```bash
sudo systemctl restart cdpcore-oled.service cdpcore-oled-ir.service cdpcore-oled-web.service
```

---

## 5. Podporované IR akce (`ir_keymap.json`)

Soubor `/opt/cdpcore-oled/ir_keymap.json` mapuje názvy kláves (`KEY_*`) nebo surové `MSC_SCAN` kódy (`0x...`) na těchto **18 akcí**:

| Akce | Popis |
| :--- | :--- |
| `play_pause` | Přepíná přehrávání / pauza |
| `play` | Spustí přehrávání |
| `pause` | Pozastaví přehrávání |
| `stop` | Zastaví přehrávání |
| `next` | Další skladba (+ animace na OLED) |
| `prev` | Předchozí skladba (+ animace na OLED) |
| `seek_fwd` | Přetočit vpřed |
| `seek_back` | Přetočit vzad |
| `eject` | Vysunout CD |
| `volume_up` | Zvýšit hlasitost (+ 3s overlay) |
| `volume_down` | Snížit hlasitost (+ 3s overlay) |
| `mute` | Ztlumit / obnovit zvuk (+ overlay / ikona) |
| `repeat_disc` | Přepnout opakování CD (`off` → `all` → `once`) |
| `repeat_track` | Přepnout opakování skladby (`off` → `all` → `once`) |
| `toggle_time` | Přepnout zobrazení času (`elapsed` ↔ `remaining`) |
| `toggle_display_mode` | Přepnout režim displeje (`normal` ↔ `big`) |
| `power` | Standby displeje (zapnout / vypnout panel) |
| `shutdown` | Bezpečně vypnout celý systém (`systemctl poweroff` s CRT animací) |

---

## 6. Záloha a obnova

V záložce **Funkce** ve WebGUI lze:
- **Exportovat zálohu** jako `cdpcore-oled-backup.json` (obsahuje kompletní `.env` + `ir_keymap.json`).
- **Obnovit ze zálohy** — přepíše oba soubory a okamžitě odešle `reload_config` a `reload_cover`.

---

Zpět na [README.md](../README.md) · Pokračujte na [WEBGUI.md](WEBGUI.md).
