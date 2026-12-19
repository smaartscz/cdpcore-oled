# cdpcore-oled

Displejová nadstavba pro CD přehrávač **CDPcore** využívající 128×64 I2C OLED panel (**SH1106**), IR přijímač a přehledné webové rozhraní pro nastavení.

## Hlavní funkce

- **3 režimy zobrazení OLED** — *Standardní*, *BIG MODE* (velký text a čisté ikony čitelné z dálky) a *VU METR* (dva retro Hi-Fi analogové budíky `L` / `R` podle živého zvuku z `mpv`).
- **Obaly alb & galerie** — automatické stahování obalů (`CDPcore` / `iTunes` / `Discogs`), ostrá 1-bitová konverze, lokální cache (`max 200`, LRU) a galerie ve WebUI s popisky `INTERPRET` / `ALBUM`, nahrazením i smazáním.
- **Boot splash & první spuštění** — při každém startu zobrazí **Vítejte** → **Nabíhám...** s živým stavem (*Čekám na mechaniku*, *Získávám IP adresu*, *Spouštím přehrávač*), plus volitelné osobní věnování při úplném prvním bootu (soubor `.not_first_boot`).
- **IR dálkové ovládání** — přehrávání, hlasitost, opakování CD i skladby (`repeat_disc` / `repeat_track`), přepínání času, režimu displeje, standby i bezpečné vypnutí systému (`shutdown`).
- **Signalizace opakování (Repeat)** — ikona opakování s CD nebo notou přímo na OLED + 2s potvrzovací překryv.
- **WebGUI nastavení (`:8090`)** — živý náhled displeje, učení IR kódů, diagnostika, tester 18 obrazovek, záloha/obnova konfigurace a rychlý odkaz na přehrávač (`:8000`).
- **Bezpečný self-updater** — aktualizace přímo z WebUI z **GitHub Releases** i **libovolné větve** se snapshotem a automatickým rollbackem.
- **Simulátor na PC** — lokální vývoj a testování displeje, WebUI i virtuálního IR bez jakéhokoliv hardwaru.

---

## Rychlý start (instalace)

### Jedním příkazem (doporučeno)

```bash
curl -fsSL https://raw.githubusercontent.com/smaartscz/cdpcore-oled/main/install.sh | sudo bash
```

### Manuálně

```bash
git clone https://github.com/smaartscz/cdpcore-oled.git /opt/cdpcore-oled
cd /opt/cdpcore-oled
sudo bash install.sh
```

Instalační skript doinstaluje systémové balíčky (`fonts-dejavu-core`, `python3-venv`, `i2c-tools`, závislosti pro Pillow), vytvoří virtuální prostředí v `/opt/cdpcore-oled/venv` a zaregistruje služby:

| Služba | Skript | Účel |
| :--- | :--- | :--- |
| `cdpcore-oled-boot.service` | `cdpcore-oled-boot.py` | Boot splash `Vítejte` → `Nabíhám...` |
| `cdpcore-oled.service` | `cdpcore-oled.py` | Hlavní OLED démon (SH1106 I2C, animace, obaly, VU metr) |
| `cdpcore-oled-ir.service` | `ir_control.py` | Příjem IR ovladače přes Linux `evdev` |
| `cdpcore-oled-web.service` | `web_ui.py` | WebGUI nastavení a živý náhled na portu `8090` |
| `cdpcore-oled-update.service` | `cdpcore-oled-update` | Bezpečná aktualizace (Releases / větve) s rollbackem |

---

## Zapojení hardwaru

### OLED displej SH1106 (I2C)

| Pin OLED | Raspberry Pi (fyzický pin) | Poznámka |
| :--- | :--- | :--- |
| **VCC** | `3.3V` (Pin 1) | Napájení 3,3 V |
| **GND** | `GND` (Pin 6) | Společná zem |
| **SDA** | `GPIO 2 / SDA1` (Pin 3) | Data I2C |
| **SCL** | `GPIO 3 / SCL1` (Pin 5) | Hodiny I2C |

> **Tip:** Na Raspberry Pi povolte I2C přes `sudo raspi-config`. Na Orange Pi / DietPi / Armbianu povolte I2C v `dietpi-config` / `armbian-config` a nastavte `OLED_I2C_PORT` podle výpisu `i2cdetect`.

Ověření adresy displeje (typicky `0x3C` nebo `0x3D`):

```bash
sudo i2cdetect -y 1
```

### IR přijímač (volitelné)

Pro přijímač typu **Vishay TSOP4838** připojte napájení **3,3 V** (ne 5 V, kvůli logické úrovni GPIO), **GND** a datový výstup na GPIO pin nakonfigurovaný v overlayi jádra (např. na Orange Pi Zero 2W přes `gpio-ir-recv`). Zařízení se detekuje automaticky, případně ho lze vybrat ve WebGUI.

---

## Režimy zobrazení OLED

Přepíná se volbou **`OLED_DISPLAY_MODE`** ve WebGUI (záložka **Funkce**) nebo v `.env`:

| Režim | Hodnota | Popis |
| :--- | :--- | :--- |
| **Standardní** | `normal` | Obal alba, ikona stavu, číslo stopy, čas, název, interpret, indikátor opakování a seek bar. |
| **BIG MODE** | `big` | Vlevo ikona/obal alba, vpravo velký čitelný název skladby a interpret. Čisté velké ikony pro hlasitost, skip, vysunutí a stav bez CD. |
| **VU METR** | `vu` | Dva retro Hi-Fi ručičkové budíky (`L` / `R`) s peak-hold značkou poháněné živým RMS signálem z `mpv` IPC socketu (`/var/cache/cd-player/mpv.sock`). |

---

## WebGUI nastavení (`:8090`)

Otevřete v prohlížeči **`http://<IP-zařízení>:8090`**. V hlavičce je navíc rychlý odkaz **`Otevřít přehrávač ↗`**, který vede přímo na webové rozhraní CDPcore (`:8000`).

| Záložka | Co v ní najdete |
| :--- | :--- |
| **Přehled** | Živý 3× zvětšený náhled OLED, stav přehrávače/mechaniky, nahrání vlastního obalu, **Galerie uložených obalů** (`INTERPRET` / `ALBUM`, zelený rámeček u aktuálního CD, *Nahradit* / *Smazat* s potvrzením), promazání cache a restart služeb. |
| **Nastavení** | I2C port a adresa, `400 kHz` I2C Fast Mode, výchozí jas, API URL přehrávače, mechanika, port WebGUI a výběr IR zařízení. |
| **Funkce** | Útlum při přehrávání, auto-sleep, uvítací karta CD, zobrazení času, `Quality` / `Performance`, **`OLED_DISPLAY_MODE`**, **noční režim**, **uvítací věnování prvního bootu** (`.not_first_boot`), `DISCOGS_TOKEN` a záloha/obnova JSON. |
| **Diagnostika** | Stav `systemd` služeb (Start / Stop / Restart / Logy), **Tester displeje** (18 obrazovek), **Vypnout systém**, stažení `.txt` reportu, git verze, teplota SoC, rychlost I2C, stav mechaniky a IR vstupy. |
| **IR ovladač** | Živé zachytávání kódů z ovladače a správa mapování (`ir_keymap.json`) včetně `repeat_disc`, `repeat_track` a `shutdown`. |
| **Aktualizace** | Kontrola a instalace **GitHub Releases** nebo přepnutí na libovolnou **větev** se sledováním průběhu a automatickým rollbackem. |

Podrobný průvodce včetně tabulky všech HTTP API endpointů najdete v [docs/WEBGUI.md](docs/WEBGUI.md).

---

## Konfigurace (`.env`)

Konfigurace je uložena v `/opt/cdpcore-oled/.env` a většina položek se po uložení ve WebGUI projeví okamžitě bez restartu.

### Displej, režimy a výkon

```ini
OLED_I2C_PORT=1
OLED_I2C_ADDRESS=0x3C
OLED_I2C_FAST_MODE=0        # 1 = 400 kHz (vyžaduje device-tree-compiler + reboot)
OLED_CONTRAST=70            # Výchozí jas (1–255)
OLED_DISPLAY_MODE=normal    # normal | big | vu
OLED_TIME_MODE=elapsed      # elapsed | remaining
OLED_RENDER_MODE=quality    # quality (30 Hz) | performance (20 Hz, nižší CPU)
OLED_DISC_WELCOME_SEC=4.5   # Délka uvítací karty po vložení CD (0 = vypnuto)
```

### Uvítací věnování (první boot)

```ini
OLED_FIRST_BOOT_MESSAGE=        # Např. Pro mámu|Krásný poslech! ('|' zalomí řádek)
OLED_FIRST_BOOT_DURATION_SEC=8  # Doba zobrazení (2–30 s)
```

Pokud je `OLED_FIRST_BOOT_MESSAGE` neprázdné a neexistuje soubor `/opt/cdpcore-oled/.not_first_boot`, věnování se jednou zobrazí při startu a poté se marker soubor `.not_first_boot` vytvoří. Stav i reset (*Připravit na další boot*) lze ovládat ve WebGUI.

### Noční režim & úspora energie

```ini
OLED_PLAYBACK_DIM_SEC=15        # Útlum při přehrávání na ~55 % (0 = vypnuto)
OLED_IDLE_SLEEP_SEC=300         # Auto-sleep při nečinnosti (0 = vypnuto)
OLED_NIGHT_SCHEDULE_ENABLED=0   # Automatický noční útlum
OLED_NIGHT_START=22:00
OLED_NIGHT_END=07:00
OLED_NIGHT_CONTRAST=15
```

### Připojení, obaly, VU metr & IR

```ini
CDPCORE_API_URL=http://127.0.0.1:8000/status
CD_DEVICE=/dev/sr0
MPV_IPC_SOCKET=/var/cache/cd-player/mpv.sock
OLED_WEB_PORT=8090
OLED_IPC_PORT=8091
DISCOGS_TOKEN=                  # Volitelný token z discogs.com/settings/developers
IR_ENABLED=1
IR_DEVICE=                      # Prázdné = automatická detekce
```

Po ruční úpravě `.env` restartujte služby:

```bash
sudo systemctl restart cdpcore-oled.service cdpcore-oled-ir.service cdpcore-oled-web.service
```

---

## Simulátor na PC (bez hardwaru)

Pro vyzkoušení rozhraní, displeje a virtuálního IR na Windows/Linuxu bez Orange Pi nebo displeje:

```bash
python -m venv .venv-sim
# Windows: .\.venv-sim\Scripts\pip install -r requirements-sim.txt
# Linux:   ./.venv-sim/bin/pip install -r requirements-sim.txt
# Windows: .\.venv-sim\Scripts\python simulator.py
# Linux:   ./.venv-sim/bin/python simulator.py
```

Po spuštění běží:
- **Ovládací panel simulátoru + OLED náhled:** `http://127.0.0.1:8000` (podporuje i přepojení na vzdálený backend)
- **OLED WebUI nastavení:** `http://127.0.0.1:8090`

---

## Aktualizace a správa služeb

Doporučený způsob aktualizace je přes záložku **Aktualizace** ve WebGUI (`:8090`), která používá bezpečnou službu `cdpcore-oled-update.service` (snapshot před updatem + automatický rollback při chybě).

Ruční aktualizace z terminálu:

```bash
sudo /opt/cdpcore-oled/update.sh
# nebo konkrétní větev:
sudo /opt/cdpcore-oled/update.sh main
```

Užitečné příkazy:

```bash
# Stav všech služeb
sudo systemctl status cdpcore-oled.service cdpcore-oled-ir.service cdpcore-oled-web.service

# Živé logy
sudo journalctl -u cdpcore-oled.service -f
sudo journalctl -u cdpcore-oled-ir.service -f
sudo journalctl -u cdpcore-oled-web.service -f

# Testovací spuštění boot splashe
sudo /opt/cdpcore-oled/venv/bin/python /opt/cdpcore-oled/cdpcore-oled-boot.py

# Výpis a test IR vstupů
/opt/cdpcore-oled/venv/bin/python /opt/cdpcore-oled/ir_control.py --list
sudo /opt/cdpcore-oled/venv/bin/python /opt/cdpcore-oled/ir_control.py --test
```

---

## Další dokumentace

- **[docs/WEBGUI.md](docs/WEBGUI.md)** — podrobný popis všech 6 záložek a kompletní přehled HTTP API.
- **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** — architektura služeb, IPC, vykreslování SH1106, VU metr, IR a testy.
