# Simulátor na PC (bez hardwaru)

Soubor `simulator.py` umožňuje spustit a otestovat OLED displej, animace, obaly alb, virtuální IR ovladač i plné WebGUI (`:8090`) přímo na **Windows nebo Linuxu** — bez Orange Pi, displeje SH1106 nebo CD mechaniky.

---

## 1. Instalace a spuštění

```bash
python -m venv .venv-sim
```

**Windows (PowerShell):**
```powershell
.\.venv-sim\Scripts\pip install -r requirements-sim.txt
.\.venv-sim\Scripts\python.exe simulator.py
```

**Linux / macOS:**
```bash
./.venv-sim/bin/pip install -r requirements-sim.txt
./.venv-sim/bin/python simulator.py
```

Po spuštění jsou dostupná dvě rozhraní:
- **Ovládací panel simulátoru + živý OLED náhled:** `http://127.0.0.1:8000`
- **Plné OLED WebUI nastavení:** `http://127.0.0.1:8090`

---

## 2. Režimy backendu (mock vs vzdálené Orange Pi)

- **Lokální mock backend (výchozí):** pokud `CDPCORE_API_URL` míří na `127.0.0.1:8000/status`, simulátor napodobuje vložené CD, skladby, hlasitost, chyby C2, odpojenou mechaniku, otevřená dvířka i timeout API. Stahuje i skutečné obaly alb z iTunes Search API.
- **Vzdálený reálný backend:** pokud `CDPCORE_API_URL` míří např. na `http://192.168.1.230:8000/status`, simulátor přeposílá ovládací tlačítka i akce virtuálního IR přímo jako reálné HTTP požadavky na běžící přehrávač.

---

## 3. Co simulátor umí a rozdíly oproti Orange Pi

- **Živá simulace jasu:** náhled odráží úroveň kontrastu, útlum při přehrávání, noční režim i vypnutí panelu (standby).
- **Virtuální IR tlačítka:** simulují odeslání IR akcí (`play_pause`, `next`, `prev`, `volume_up`, `volume_down`, `mute`, `repeat_disc`, `repeat_track`, `toggle_time`, `toggle_display_mode`, `power`).
- **Bezpečné chování bez Linuxu:**
  - `OLED_SIMULATE=1` nahradí `luma.oled` / I2C třídou `_DummyOledDevice`.
  - Tlačítka využívající `systemctl` (restart služeb, vypnutí systému) vrátí srozumitelnou hlášku, že jsou v simulačním režimu nedostupná.
  - V režimu `vu` (bez Unix socketu `mpv.sock`) se používá plynulá syntetická stereo animace.
- **Runtime soubory:** ukládají se do lokální složky `.runtime/` (v `.gitignore`), na Orange Pi se při aktualizacích soubory simulátoru vůbec nekopírují.

---

Zpět na [README.md](../README.md) · Pokračujte na [ARCHITECTURE.md](ARCHITECTURE.md).
