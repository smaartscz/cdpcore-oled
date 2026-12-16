# cdpcore-oled

Obsluha 128×64 I2C OLED displeje (řadič **SH1106**) pro CD přehrávač **CDPcore**.
Projekt je rozdělený do tří samostatných `systemd` služeb (plus jednorázový boot splash):
- **`cdpcore-oled.service` (`cdpcore-oled.py`)** – vykreslování na SH1106 I2C displej, 1-bitové obaly alb s lokální cache, animace a ochrana proti vypálení.
- **`cdpcore-oled-ir.service` (`ir_control.py`)** – samostatný přijímač IR ovladače přes Linux `evdev`.
- **`cdpcore-oled-web.service` (`web_ui.py`)** – WebGUI nastavení, živý náhled displeje a učení IR ovladače na portu `8090`.
- **`cdpcore-oled-boot.service` (`cdpcore-oled-boot.py`)** – bootovací splash screen.

Služby spolu komunikují přes RAM adresář `/run/cdpcore-oled/` a lokální UDP IPC (`127.0.0.1:8091`, modul `runtime_ipc.py`). Podrobný technický popis architektury a vykreslování najdete v [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), detailní popis WebGUI v [docs/WEBGUI.md](docs/WEBGUI.md).

---

## 1. Zapojení displeje (I2C)

| Pin OLED | Raspberry Pi (GPIO / fyzický pin) | Poznámka |
| :--- | :--- | :--- |
| **VCC** | `3.3V` (Pin 1) | Napájení 3.3 V |
| **GND** | `GND` (Pin 6) | Zem |
| **SDA** | `GPIO 2 / SDA1` (Pin 3) | Data I2C |
| **SCL** | `GPIO 3 / SCL1` (Pin 5) | Hodiny I2C |

> **Tip:** Na Raspberry Pi povolte I2C přes `sudo raspi-config` (*Interface Options → I2C*). Na Orange Pi / Armbian / DietPi povolte I2C v `armbian-config` / `dietpi-config` a upravte `OLED_I2C_PORT` podle `i2cdetect`.

Ověření připojeného displeje:
```bash
sudo i2cdetect -y 1
```
Výchozí adresa displeje bývá `0x3C` (případně `0x3D`).

---

## 2. Instalace

### Rychlá instalace jedním příkazem
```bash
curl -fsSL https://raw.githubusercontent.com/smaartscz/cdpcore-oled/main/install.sh | sudo bash
```

### Manuální instalace
```bash
git clone https://github.com/smaartscz/cdpcore-oled.git /opt/cdpcore-oled
cd /opt/cdpcore-oled
sudo bash install.sh
```

Instalační skript nainstaluje systémové závislosti (`fonts-dejavu-core`, `python3-venv`, `i2c-tools`, vývojové hlavičky pro Pillow), vytvoří virtuální prostředí v `/opt/cdpcore-oled/venv` a zaregistruje služby `cdpcore-oled-boot.service`, `cdpcore-oled.service`, `cdpcore-oled-ir.service` a `cdpcore-oled-web.service`.

---

## 3. WebGUI nastavení (`:8090`)

Služba `cdpcore-oled-web.service` spouští WebGUI na portu `8090` (`http://<IP-zarizeni>:8090`) rozdělené do šesti záložek (podrobně popsáno v [docs/WEBGUI.md](docs/WEBGUI.md)):
- **Přehled:** živý 3× zvětšený `128×64` náhled OLED displeje, aktuální stav přehrávače (včetně upozornění na odpojenou mechaniku), velikost `cover_cache/` (max 200 obalů, LRU), nahrání vlastního obalu ze souboru nebo URL / smazání obalu aktuálního CD, vymazání cache a restart služeb.
- **Nastavení:** základní systémová a hardwarová `.env` konfigurace (I2C sběrnice/adresa, jas displeje, `400 kHz` I2C Fast Mode, API URL, mechanika, port WebGUI, výběr IR zařízení).
- **Funkce:** volitelné QoL funkce (útlum při přehrávání, auto-sleep při nečinnosti, délka uvítací karty CD, režim zobrazení času, režim vykreslování `Quality` / `Performance`, plánovač nočního režimu, `DISCOGS_TOKEN`) a **Záloha & obnova konfigurace** (`.env` + `ir_keymap.json` jako JSON).
- **Diagnostika:** stav systemd služeb s akcemi **Start / Stop / Restart / Logy**, **Tester displeje** (výběr ze 14 obrazovek včetně testovacího vzoru na 4 s), **Stáhnout report** (`.txt` se stavem a logy), aktivní git verze, teplota SoC, rychlost I2C sběrnice, stav CD mechaniky a detekované IR vstupy.
- **IR ovladač:** živé zachytávání stisknutých tlačítek a správa mapování (`ir_keymap.json`).
- **Aktualizace:** výběr větve z GitHubu a spuštění aktualizace aplikace jedním kliknutím.

---

## 4. Konfigurace (`.env`)

Konfigurační soubor se nachází v `/opt/cdpcore-oled/.env`:

```ini
OLED_I2C_PORT=1
OLED_I2C_ADDRESS=0x3C
OLED_I2C_FAST_MODE=0
OLED_CONTRAST=70
OLED_PLAYBACK_DIM_SEC=15
OLED_IDLE_SLEEP_SEC=300
OLED_DISC_WELCOME_SEC=4.5
OLED_TIME_MODE=elapsed
OLED_RENDER_MODE=quality
OLED_NIGHT_SCHEDULE_ENABLED=0
OLED_NIGHT_START=22:00
OLED_NIGHT_END=07:00
OLED_NIGHT_CONTRAST=15
OLED_WEB_PORT=8090
OLED_IPC_PORT=8091
CDPCORE_API_URL=http://127.0.0.1:8000/status
CD_DEVICE=/dev/sr0
DISCOGS_TOKEN=
IR_ENABLED=1
IR_DEVICE=
```

- **`OLED_I2C_FAST_MODE=1`**: zapne `400 kHz` I2C Fast Mode (pro Armbian / DietPi / Orange Pi vyžaduje `sudo apt install device-tree-compiler` a následný `sudo reboot`).
- **`OLED_PLAYBACK_DIM_SEC`**: po kolika sekundách přehrávání jas klesne na ~55 % (`0` = vypnuto).
- **`OLED_IDLE_SLEEP_SEC`**: po kolika sekundách nečinnosti se displej uspí (`0` = vypnuto, výchozí `300`).
- **`OLED_DISC_WELCOME_SEC`**: jak dlouho zobrazit uvítací kartu po vložení CD (`0` = vypnuto, výchozí `4.5`).
- **`OLED_TIME_MODE`**: `elapsed` (uplynulý čas `02:10`) nebo `remaining` (zbývající čas `-03:13`), přepínatelný i IR akcí `toggle_time`.
- **`OLED_RENDER_MODE`**: `quality` (30 Hz pro animace a scroll) nebo `performance` (20 Hz s 1px krokem scrollu pro nižší CPU).
- **`OLED_NIGHT_SCHEDULE_ENABLED` / `OLED_NIGHT_START` / `OLED_NIGHT_END` / `OLED_NIGHT_CONTRAST`**: časové okno (včetně přechodu přes půlnoc) pro automatické snížení jasu.
- **`DISCOGS_TOKEN`**: volitelný token z [discogs.com/settings/developers](https://www.discogs.com/settings/developers) jako záložní zdroj obalů alb.
- **`IR_DEVICE`**: cesta např. `/dev/input/event1` (prázdné = automatická detekce `sunxi-ir` / `gpio_ir_recv`). Tlačítko `power` přepíná standby displeje.

Po ruční úpravě `.env` restartujte služby:
```bash
sudo systemctl restart cdpcore-oled.service cdpcore-oled-ir.service cdpcore-oled-web.service
```

---

## 5. Aktualizace

Pro stažení nové verze z GitHubu (případně konkrétní větve) a restart služby spusťte:
```bash
sudo /opt/cdpcore-oled/update.sh
# nebo pro konkrétní větev:
sudo /opt/cdpcore-oled/update.sh main
```

---

## 6. Správa služeb a logy

```bash
# Stav všech služeb
sudo systemctl status cdpcore-oled.service cdpcore-oled-ir.service cdpcore-oled-web.service

# Živé logy jednotlivých služeb
sudo journalctl -u cdpcore-oled.service -f
sudo journalctl -u cdpcore-oled-ir.service -f
sudo journalctl -u cdpcore-oled-web.service -f

# Testovací spuštění bootovací obrazovky
sudo /opt/cdpcore-oled/venv/bin/python /opt/cdpcore-oled/cdpcore-oled-boot.py

# Výpis vstupních IR zařízení a test IR kódů
/opt/cdpcore-oled/venv/bin/python /opt/cdpcore-oled/ir_control.py --list
sudo /opt/cdpcore-oled/venv/bin/python /opt/cdpcore-oled/ir_control.py --test
```
