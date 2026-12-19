# HTTP API (`web_ui.py`, port `:8090`)

Referenční přehled všech HTTP endpointů poskytovaných službou `cdpcore-oled-web.service`. Odpovědi jsou ve formátu JSON (`application/json; charset=utf-8`), pokud není uvedeno jinak.

---

## Stav a náhled

| Metoda & Cesta | Popis |
| :--- | :--- |
| `GET /` | Kompletní HTML/CSS/JS rozhraní WebGUI. |
| `GET /api/status` | Živý stav z `/run/cdpcore-oled/status.json` + velikost `cover_cache/`. |
| `GET /api/preview.png` | Aktuální `384×192` PNG náhled OLED displeje (`Cache-Control: no-store`). |

## Konfigurace a záloha

| Metoda & Cesta | Popis |
| :--- | :--- |
| `GET /api/config` | Aktuální `.env`, detekované `/dev/input/event*` vstupy, `ir_keymap.json`, seznam `ir_actions` a příznak `first_boot_done`. |
| `POST /api/config` | Validace a uložení `.env` (včetně sanitizace `OLED_FIRST_BOOT_MESSAGE`), případná změna `OLED_I2C_FAST_MODE` a UDP `reload_config`. |
| `POST /api/first_boot/reset` | Smaže `.not_first_boot`, aby se uvítací věnování zobrazilo při příštím startu. |
| `GET /api/backup` | Export `.env` a `ir_keymap.json` jako příloha `cdpcore-oled-backup.json`. |
| `POST /api/backup` | Obnova `.env` a `ir_keymap.json` z JSON zálohy + odeslání live reload událostí. |

## Obaly alb a galerie (`cover_cache/`)

| Metoda & Cesta | Popis |
| :--- | :--- |
| `GET /api/cache/list` | Seznam uložených PNG obalů včetně čitelných metadat z `cover_cache/index.json`. |
| `GET /api/cache/image/<filename>` | Vrátí PNG obal z `cover_cache/` (chráněno proti path traversal). |
| `POST /api/cache/upload` | Nahraje obrázek (`image_base64` nebo `image_url`), převede ho na `36×36` 1-bit PNG pro aktuální CD nebo nahradí zadaný `filename` + UDP `reload_cover`. |
| `POST /api/cache/delete` | Smaže konkrétní soubor obalu a jeho záznam v `index.json` + UDP `reload_cover`. |
| `POST /api/cache/delete_current` | Smaže obal aktuálně vloženého CD + UDP `reload_cover`. |
| `POST /api/cache/clear` | Smaže všechny `.png` soubory v `cover_cache/` + UDP `reload_cover`. |

## IR ovladač

| Metoda & Cesta | Popis |
| :--- | :--- |
| `GET /api/ir/last` | Poslední zachycený IR kód z `/run/cdpcore-oled/ir_last.json`. |
| `POST /api/ir/keymap` | Uložení mapování tlačítek do `ir_keymap.json`. |

## Diagnostika, služby a displej

| Metoda & Cesta | Popis |
| :--- | :--- |
| `GET /api/diagnostics` | Stav `systemd` služeb, git verze, teplota SoC, rychlost I2C, stav mechaniky a IR vstupy. |
| `GET /api/diagnostics/report` | Stažení `.txt` reportu se stavem systému, zamaskovaným `.env` a posledními 200 řádky logů. |
| `GET /api/service/logs` | Posledních 10–200 řádků z `journalctl` pro vybranou povolenou službu (`MANAGED_SERVICES`). |
| `POST /api/service/control` | `start` / `stop` / `restart` pro vybranou službu z `MANAGED_SERVICES`. |
| `POST /api/service/restart` | Restart všech tří služeb `cdpcore-oled*`. |
| `POST /api/display/test` | Odešle UDP `display_test` s `screen` (z `DEMO_SCREENS`) a volitelným `duration` (`2–15 s`, výchozí `4.0 s`). |

## Aktualizace a systém

| Metoda & Cesta | Popis |
| :--- | :--- |
| `GET /api/git/branches` | Seznam dostupných git větví pro aktualizaci. |
| `GET /api/system/update/check` | Porovná lokální `VERSION` s nejnovějším release na GitHubu. |
| `GET /api/system/update/status` | Aktuální fáze a stav aktualizace z atomického `update_status.json`. |
| `POST /api/system/update` | Spustí bezpečnou aktualizaci (`mode: "release"` nebo `"branch"`) přes `cdpcore-oled-update.service`. |
| `POST /api/system/poweroff` | Odešle UDP `poweroff` a po vypínací animaci zavolá `systemctl poweroff`. |

---

Zpět na [README.md](../README.md) · Uživatelský průvodce: [WEBGUI.md](WEBGUI.md).
