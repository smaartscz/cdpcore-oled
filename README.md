# cdpcore-oled

Displejová nadstavba pro CD přehrávač **CDPcore** využívající **128×64 I2C OLED displej (SH1106)**, IR dálkové ovládání a webové rozhraní pro nastavení.

## Co umí

- **3 režimy zobrazení OLED:** *Standardní* (všechny detaily), *BIG MODE* (velký text čitelný z dálky) a *VU METR* (retro Hi-Fi ručičkové budíky `L`/`R` podle živého zvuku z `mpv`).
- **Obaly alb a galerie:** automatické stahování obalů, ostrá 1-bitová konverze, lokální cache (`max 200`, LRU) a galerie ve WebUI s popisky `INTERPRET` / `ALBUM`.
- **Boot splash & osobní věnování:** při startu zobrazí **Vítejte** → **Nabíhám...** s živým stavem čekání, plus volitelné jednorázové věnování při úplném prvním bootu (`.not_first_boot`).
- **IR ovládání & Repeat:** ovládání přehrávání, hlasitosti, opakování CD i skladby, přepínání režimu displeje, standby i bezpečné vypnutí systému (`poweroff`).
- **WebGUI (`:8090`):** živý náhled displeje, učení IR tlačítek, diagnostika, tester 18 obrazovek, záloha konfigurace a odkaz na přehrávač (`:8000`).
- **Bezpečný updater:** aktualizace z **GitHub Releases** i **libovolné větve** se snapshotem a automatickým rollbackem.
- **PC simulátor:** plné testování bez hardwaru na Windows i Linuxu.

---

## Rychlý start

### Instalace jedním příkazem

```bash
curl -fsSL https://raw.githubusercontent.com/smaartscz/cdpcore-oled/main/install.sh | sudo bash
```

### Manuální instalace

```bash
git clone https://github.com/smaartscz/cdpcore-oled.git /opt/cdpcore-oled
cd /opt/cdpcore-oled
sudo bash install.sh
```

Po instalaci otevřete v prohlížeči:
- **OLED WebGUI (nastavení):** `http://<IP-zařízení>:8090`
- **CDPcore přehrávač:** `http://<IP-zařízení>:8000`

---

## Rozcestník dokumentace

Dokumentace je rozdělená do krátkých tematických průvodců:

| Dokument | Co v něm najdete |
| :--- | :--- |
| **[docs/HARDWARE.md](docs/HARDWARE.md)** | Zapojení OLED displeje (I2C), IR přijímače (TSOP4838 / 3,3 V), I2C Fast Mode a optické mechaniky. |
| **[docs/CONFIGURATION.md](docs/CONFIGURATION.md)** | Kompletní přehled `.env` voleb, režimů zobrazení, prvního boot věnování, všech 18 IR akcí a zálohování. |
| **[docs/WEBGUI.md](docs/WEBGUI.md)** | Uživatelský průvodce všemi 6 záložkami WebGUI (`:8090`), galerií obalů, testerem displeje a updaterem. |
| **[docs/SIMULATOR.md](docs/SIMULATOR.md)** | Jak spustit a používat simulátor na PC bez Orange Pi nebo displeje (mock i vzdálený backend). |
| **[docs/API.md](docs/API.md)** | Referenční přehled všech HTTP API endpointů `web_ui.py` (`:8090`). |
| **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** | Technická architektura 5 `systemd` služeb, IPC diagram, vykreslování SH1106, VU metr (`mpv`) a CI. |

---

## Nejčastější příkazy

```bash
# Stav služeb
sudo systemctl status cdpcore-oled.service cdpcore-oled-ir.service cdpcore-oled-web.service

# Živé logy
sudo journalctl -u cdpcore-oled.service -f

# Aktualizace z terminálu (doporučená je přes WebGUI → Aktualizace)
sudo /opt/cdpcore-oled/update.sh
```
