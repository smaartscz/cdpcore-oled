# cdpcore-oled

Obsluha 128×64 I2C OLED displeje (řadič **SH1106**) pro CD přehrávač **CDPcore**.
Obsahuje bootovací splash screen (`cdpcore-oled-boot.py`), hlavní stavový démon (`cdpcore-oled.py`) s 1-bitovými obaly alb, lokální cache, ochranou proti vypálení, IR ovládáním přes Linux `evdev` (`ir_control.py`) a WebGUI pro konfiguraci (`web_ui.py`).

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

Instalační skript nainstaluje systémové závislosti (`fonts-dejavu-core`, `python3-venv`, `i2c-tools`, vývojové hlavičky pro Pillow), vytvoří virtuální prostředí v `/opt/cdpcore-oled/venv`, a zaregistruje služby `cdpcore-oled-boot.service` a `cdpcore-oled.service`.

---

## 3. WebGUI nastavení (`:8090`)

Démon spouští vestavěné WebGUI na portu `8090` (`http://<IP-zarizeni>:8090`), kde lze bez editace souborů:
- sledovat živý stav přehrávače a velikost `cover_cache/` (max 200 obalů, LRU),
- nahrát vlastní obal pro aktuálně vložené CD nebo vymazat cache obalů,
- upravovat `.env` konfiguraci (včetně jasu displeje, nočního útlumu a I2C Fast Mode `400 kHz`),
- živě zachytávat a mapovat tlačítka libovolného IR ovladače (`ir_keymap.json`).

---

## 4. Konfigurace (`.env`)

Konfigurační soubor se nachází v `/opt/cdpcore-oled/.env`:

```ini
OLED_I2C_PORT=1
OLED_I2C_ADDRESS=0x3C
OLED_I2C_FAST_MODE=0
OLED_CONTRAST=70
OLED_PLAYBACK_DIM_SEC=15
OLED_WEB_PORT=8090
CDPCORE_API_URL=http://127.0.0.1:8000/status
CD_DEVICE=/dev/sr0
DISCOGS_TOKEN=
IR_ENABLED=1
IR_DEVICE=
```

- **`OLED_I2C_FAST_MODE=1`**: zapne `400 kHz` I2C Fast Mode (pro Armbian / DietPi / Orange Pi vyžaduje `sudo apt install device-tree-compiler` a následný `sudo reboot`).
- **`OLED_PLAYBACK_DIM_SEC`**: po kolika sekundách přehrávání jas klesne na ~55 % (`0` = vypnuto).
- **`DISCOGS_TOKEN`**: volitelný token z [discogs.com/settings/developers](https://www.discogs.com/settings/developers) jako záložní zdroj obalů alb.
- **`IR_DEVICE`**: cesta např. `/dev/input/event1` (prázdné = automatická detekce `sunxi-ir` / `gpio_ir_recv`). Tlačítko `power` přepíná standby displeje.

Po ruční úpravě `.env` restartujte démona:
```bash
sudo systemctl restart cdpcore-oled.service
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
# Stav démona
sudo systemctl status cdpcore-oled.service

# Živé logy
sudo journalctl -u cdpcore-oled.service -f

# Testovací spuštění bootovací obrazovky
sudo /opt/cdpcore-oled/venv/bin/python /opt/cdpcore-oled/cdpcore-oled-boot.py

# Výpis vstupních IR zařízení
/opt/cdpcore-oled/venv/bin/python /opt/cdpcore-oled/ir_control.py --list
```
