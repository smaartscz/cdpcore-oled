cat << 'EOF' > /opt/cdpcore-oled/update.sh
#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_REF="${1:-}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Chyba: Spusťte aktualizační skript jako root (sudo ./update.sh)." >&2
  exit 1
fi

echo "==> Stahuji aktualizace z GitHubu..."
git -C "${INSTALL_DIR}" config core.fileMode false
git -C "${INSTALL_DIR}" config remote.origin.fetch "+refs/heads/*:refs/remotes/origin/*"
git -C "${INSTALL_DIR}" fetch --prune --tags origin
git -C "${INSTALL_DIR}" reset --hard

if [[ -n "${TARGET_REF}" ]]; then
  echo "==> Přepínám na '${TARGET_REF}'..."
  if git -C "${INSTALL_DIR}" show-ref --verify --quiet "refs/remotes/origin/${TARGET_REF}"; then
    git -C "${INSTALL_DIR}" checkout -f -B "${TARGET_REF}" "origin/${TARGET_REF}"
  else
    git -C "${INSTALL_DIR}" checkout -f "${TARGET_REF}"
  fi
else
  CURRENT_BRANCH="$(git -C "${INSTALL_DIR}" rev-parse --abbrev-ref HEAD)"
  if [[ "${CURRENT_BRANCH}" == "HEAD" ]]; then
    echo "Chyba: Repozitář je v detached HEAD. Zadejte větev nebo commit: sudo ./update.sh main" >&2
    exit 1
  fi
  git -C "${INSTALL_DIR}" reset --hard "origin/${CURRENT_BRANCH}"
fi

echo "==> Aktualizuji Python závislosti..."
"${INSTALL_DIR}/venv/bin/pip" install -r "${INSTALL_DIR}/requirements.txt"

echo "==> Aktualizuji systemd služby a restartuji démona..."
cp "${INSTALL_DIR}/systemd/cdpcore-oled-boot.service" /etc/systemd/system/
cp "${INSTALL_DIR}/systemd/cdpcore-oled.service" /etc/systemd/system/
systemctl daemon-reload
systemctl restart cdpcore-oled.service

echo "==> Aktualizace dokončena ($(git -C "${INSTALL_DIR}" rev-parse --abbrev-ref HEAD) @ $(git -C "${INSTALL_DIR}" log -n 1 --oneline))."
systemctl status cdpcore-oled.service --no-pager || true
EOF
chmod +x /opt/cdpcore-oled/update.sh && /opt/cdpcore-oled/update.sh feat/playback-album-art
