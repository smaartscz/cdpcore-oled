# cdpcore-oled

Obsluha 128×64 I2C OLED displeje (řadič **SH1106**) pro CD přehrávač **CDPcore**.
Obsahuje bootovací splash screen (`cdpcore-oled-boot.py`) a hlavní stavový démon (`cdpcore-oled.py`) s ochranou proti vypálení displeje, přímou detekcí stavu mechaniky přes `/dev/sr0` (`ioctl`) a CRT animací vypínání.

---

## 1. Zapojení displeje (I2C)

| Pin OLED | Raspberry Pi (GPIO / fyzický pin) | Poznámka |
| :--- | :--- | :--- |
| **VCC** | `3.3V` (Pin 1) | Napájení 3.3 V |
| **GND** | `GND` (Pin 6) | Zem |
| **SDA** | `GPIO 2 / SDA1` (Pin 3) | Data I2C |
| **SCL** | `GPIO 3 / SCL1` (Pin 5) | Hodiny I2C |

> **Tip:** Na Raspberry Pi povolte I2C přes `sudo raspi-config` (*Interface Options → I2C*). Na Orange Pi / Armbian povolte I2C v `armbian-config` a případně upravte číslo sběrnice v `.env`.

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

Instalační skript nainstaluje systémové závislosti (`fonts-dejavu-core`, `python3-venv`, `i2c-tools`, vývojové hlavičky pro Pillow), vytvoří virtuální prostředí v `/opt/cdpcore-oled/venv`, zkopíruje `.env.example` do `.env` a zaregistruje služby `cdpcore-oled-boot.service` a `cdpcore-oled.service`.

---

## 3. Konfigurace (`.env`)

Konfigurační soubor se nachází v `/opt/cdpcore-oled/.env`:

```ini
OLED_I2C_PORT=1
OLED_I2C_ADDRESS=0x3C
CDPCORE_API_URL=http://127.0.0.1:8000/status
CD_DEVICE=/dev/sr0
```

Po úpravě `.env` restartujte démona:
```bash
sudo systemctl restart cdpcore-oled.service
```

---

## 4. Aktualizace

Pro stažení nové verze z GitHubu a restart služby spusťte:
```bash
sudo /opt/cdpcore-oled/update.sh
```

---

## 5. Správa služeb a logy

```bash
# Stav démona
sudo systemctl status cdpcore-oled.service

# Živé logy
sudo journalctl -u cdpcore-oled.service -f

# Testovací spuštění bootovací obrazovky
sudo /opt/cdpcore-oled/venv/bin/python /opt/cdpcore-oled/cdpcore-oled-boot.py
```
