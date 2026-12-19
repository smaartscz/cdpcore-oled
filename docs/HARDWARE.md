# Zapojení hardwaru

Tento průvodce shrnuje zapojení I2C OLED displeje, IR přijímače a poznámky k optické mechanice a USB zvukovce.

---

## 1. OLED displej SH1106 (128×64, I2C)

| Pin OLED | Raspberry Pi (GPIO / fyzický pin) | Poznámka |
| :--- | :--- | :--- |
| **VCC** | `3.3V` (Pin 1) | Napájení 3,3 V |
| **GND** | `GND` (Pin 6) | Společná zem |
| **SDA** | `GPIO 2 / SDA1` (Pin 3) | Data I2C |
| **SCL** | `GPIO 3 / SCL1` (Pin 5) | Hodiny I2C |

> **Tip:**
> - Na **Raspberry Pi** povolte I2C přes `sudo raspi-config` (*Interface Options → I2C*).
> - Na **Orange Pi / DietPi / Armbianu** povolte I2C v `dietpi-config` / `armbian-config` a upravte `OLED_I2C_PORT` podle výpisu `i2cdetect`.

### Ověření displeje na sběrnici

```bash
sudo i2cdetect -y 1
```

Displej se typicky hlásí na adrese **`0x3C`** (někdy `0x3D`). Tuto adresu zadejte do `OLED_I2C_ADDRESS`.

### I2C Fast Mode (400 kHz)

Volba `OLED_I2C_FAST_MODE=1` (ve WebGUI → **Nastavení**) zvýší rychlost I2C sběrnice ze 100 kHz na **400 kHz** pro plynulejší animace a scrollování.
- Na Orange Pi / DietPi / Armbianu vyžaduje balíček `device-tree-compiler`:
  ```bash
  sudo apt install device-tree-compiler
  ```
- Vygeneruje overlay do `/boot/overlay-user/i2c<port>-fastmode.dtbo` a vyžaduje **restart zařízení** (`sudo reboot`).

---

## 2. IR přijímač (volitelné)

Pro příjem signálu ze standardních IR ovladačů (např. **Vishay TSOP4838**):

| Pin čidla | Připojení | Poznámka |
| :--- | :--- | :--- |
| **VCC** | **`3.3V`** | Nepřipojujte na 5 V — výstupní signál by měl vyšší napětí než GPIO logika. |
| **GND** | **GND** | Nutná společná zem s deskou (bez GND nepřijde žádný signál). |
| **OUT** | GPIO pin pro `gpio-ir-recv` | Pin podle použitého Device Tree overlaye jádra. |

> **Poznámka pro Orange Pi Zero 2W (DietPi):** Pro externí čidlo je vhodné použít GPIO pin podporující přerušení přes `gpio-ir-recv` overlay (např. **PC12 / Pin 36** s overlayem `ir-gpio-pc12.dtbo` v `/boot/dietpiEnv.txt`).

### Ověření a test IR přijímače

```bash
# Seznam detekovaných /dev/input/event* zařízení
/opt/cdpcore-oled/venv/bin/python /opt/cdpcore-oled/ir_control.py --list

# Živý výpis zachycených IR kódů
sudo /opt/cdpcore-oled/venv/bin/python /opt/cdpcore-oled/ir_control.py --test
```

Při startu služba `cdpcore-oled-ir.service` automaticky povolí všechny dostupné jaderné dekodéry v `/sys/class/rc/rc*/protocols`.

---

## 3. Optická mechanika a zvuková karta

- **CD mechanika (`CD_DEVICE`):** výchozí cesta `/dev/sr0`. Stav mechaniky (odpojená / otevřená / prázdná / nepodporovaný disk / audio CD) čte OLED démon přímo přes Linux `ioctl`.
- **Zvuková karta & VU metr:** živé úrovně pro režim `vu` čte `MpvVuReader` přímo z IPC socketu přehrávače `mpv` (`/var/cache/cd-player/mpv.sock`), takže funguje s jakoukoliv USB i vestavěnou zvukovou kartou bez úprav ALSA.

---

Zpět na [README.md](../README.md) · Pokračujte na [CONFIGURATION.md](CONFIGURATION.md).
