#!/usr/bin/env bash
# Remove the scheduled runs installed by scripts/install_schedule.sh (Linux, systemd user timers).
# Keeps everything in data/ (memory, browser profile, outbox) and .env. Safe to run when nothing is installed.
set -euo pipefail

UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNITS=(harcerz-digest.timer harcerz-digest.service harcerz-review.timer harcerz-review.service)

command -v systemctl >/dev/null || { echo "Error: systemctl not found." >&2; exit 1; }

found=false
for u in "${UNITS[@]}"; do [[ -f "$UNIT_DIR/$u" ]] && found=true; done

# stop the timers (and a run in progress), then remove the unit files
systemctl --user disable --now harcerz-digest.timer harcerz-review.timer >/dev/null 2>&1 || true
systemctl --user stop harcerz-digest.service harcerz-review.service >/dev/null 2>&1 || true
for u in "${UNITS[@]}"; do rm -f "$UNIT_DIR/$u"; done
systemctl --user daemon-reload 2>/dev/null || true
systemctl --user reset-failed "${UNITS[@]}" >/dev/null 2>&1 || true

if $found; then
    echo "Scheduled runs removed. data/ and .env were left untouched."
else
    echo "No scheduled runs were installed; nothing to remove."
fi

if [[ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)" == "yes" ]]; then
    echo "Lingering is still on for $USER (user services keep running while you are logged out)."
    echo "If nothing else needs it:  loginctl disable-linger $USER"
fi
