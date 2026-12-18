#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${CDPCORE_OLED_REPO:-https://github.com/smaartscz/cdpcore-oled.git}"
INSTALL_DIR="/opt/cdpcore-oled"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Chyba: Spusťte instalační skript jako root (např. sudo bash install.sh)." >&2
  exit 1
fi

echo "==> Instalace systémových balíčků..."
apt-get update
apt-get install -y --no-install-recommends \
  git \
  python3 \
  python3-venv \
  python3-pip \
  fonts-dejavu-core \
  i2c-tools \
  libfreetype6-dev \
  libjpeg-dev \
  zlib1g-dev

if [[ -d "${INSTALL_DIR}/.git" ]]; then
  echo "==> Repozitář již existuje v ${INSTALL_DIR}, aktualizuji..."
  git -C "${INSTALL_DIR}" pull --ff-only
else
  echo "==> Klonuji repozitář do ${INSTALL_DIR}..."
  git clone "${REPO_URL}" "${INSTALL_DIR}"
fi

echo "==> Vytvářím Python virtuální prostředí a instaluji závislosti..."
python3 -m venv "${INSTALL_DIR}/venv"
"${INSTALL_DIR}/venv/bin/pip" install --upgrade pip
"${INSTALL_DIR}/venv/bin/pip" install -r "${INSTALL_DIR}/requirements.txt"

if [[ ! -f "${INSTALL_DIR}/.env" ]]; then
  cp "${INSTALL_DIR}/.env.example" "${INSTALL_DIR}/.env"
  echo "==> Vytvořena výchozí konfigurace ${INSTALL_DIR}/.env"
fi

chmod +x "${INSTALL_DIR}/install.sh" "${INSTALL_DIR}/update.sh" \
  "${INSTALL_DIR}/cdpcore-oled-update" \
  "${INSTALL_DIR}/cdpcore-oled.py" "${INSTALL_DIR}/cdpcore-oled-boot.py" \
  "${INSTALL_DIR}/ir_control.py" "${INSTALL_DIR}/web_ui.py"

echo "==> Nastavuji systemd služby..."
install -m 0755 -o root -g root "${INSTALL_DIR}/cdpcore-oled-update" /usr/local/bin/cdpcore-oled-update
cp "${INSTALL_DIR}/systemd/cdpcore-oled-boot.service" /etc/systemd/system/
cp "${INSTALL_DIR}/systemd/cdpcore-oled.service" /etc/systemd/system/
cp "${INSTALL_DIR}/systemd/cdpcore-oled-ir.service" /etc/systemd/system/
cp "${INSTALL_DIR}/systemd/cdpcore-oled-web.service" /etc/systemd/system/
cp "${INSTALL_DIR}/systemd/cdpcore-oled-update.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable cdpcore-oled-boot.service cdpcore-oled.service cdpcore-oled-ir.service cdpcore-oled-web.service
systemctl restart cdpcore-oled.service cdpcore-oled-ir.service cdpcore-oled-web.service

echo "==> Hotovo! Stav služeb:"
systemctl status cdpcore-oled.service cdpcore-oled-ir.service cdpcore-oled-web.service --no-pager || true
