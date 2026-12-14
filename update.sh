#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Chyba: Spusťte aktualizační skript jako root (sudo ./update.sh)." >&2
  exit 1
fi

echo "==> Stahuji aktualizace z GitHubu..."
git -C "${INSTALL_DIR}" pull --ff-only

echo "==> Aktualizuji Python závislosti..."
"${INSTALL_DIR}/venv/bin/pip" install -r "${INSTALL_DIR}/requirements.txt"

echo "==> Aktualizuji systemd služby a restartuji démona..."
cp "${INSTALL_DIR}/systemd/cdpcore-oled-boot.service" /etc/systemd/system/
cp "${INSTALL_DIR}/systemd/cdpcore-oled.service" /etc/systemd/system/
systemctl daemon-reload
systemctl restart cdpcore-oled.service

echo "==> Aktualizace dokončena."
systemctl status cdpcore-oled.service --no-pager || true
