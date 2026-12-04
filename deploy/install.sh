#!/usr/bin/env bash
#
# One-shot installer for the Momir Vig Printer on Raspberry Pi OS
# (Bookworm or newer, which uses NetworkManager).
#
#   cd ~/Momir-Vig-Printer
#   sudo ./deploy/install.sh
#
# Optional environment variables:
#   WIFI_COUNTRY=GB      two-letter Wi-Fi country code (default: keep current, else US)
#   MOMIR_HOSTNAME=momir hostname, so the web app is at http://momir.local
#   SET_HOSTNAME=0       don't change the hostname
#   HEADLESS=1           no monitor/keyboard: web app only, tty1 left alone
#
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Please run with sudo: sudo $0" >&2
  exit 1
fi

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_USER="${SUDO_USER:-$(stat -c %U "$APP_DIR")}"
HOSTNAME_WANTED="${MOMIR_HOSTNAME:-momir}"
DEPLOY="$APP_DIR/deploy"

say() { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m!!  %s\033[0m\n' "$*"; }

say "Installing Momir Vig Printer from $APP_DIR for user $APP_USER"

# ---------------------------------------------------------------- packages
say "Installing system packages"
apt-get update -y
apt-get install -y python3-venv python3-pip network-manager dnsmasq-base avahi-daemon iw rfkill libusb-1.0-0
# polkit lets the (non-root) service user drive NetworkManager.
apt-get install -y polkitd || apt-get install -y policykit-1

if ! systemctl is-active --quiet NetworkManager; then
  warn "NetworkManager is not running. Phone Wi-Fi setup needs Raspberry Pi OS Bookworm or newer."
  warn "On older images, enable it with: sudo raspi-config -> Advanced Options -> Network Config -> NetworkManager"
fi

# ------------------------------------------------------------------ python
say "Creating Python virtual environment"
sudo -u "$APP_USER" python3 -m venv "$APP_DIR/venv"
sudo -u "$APP_USER" "$APP_DIR/venv/bin/pip" install --upgrade pip
sudo -u "$APP_USER" "$APP_DIR/venv/bin/pip" install -r "$APP_DIR/requirements.txt"

# ------------------------------------------------------------------- wi-fi
say "Preparing Wi-Fi"
# The radio stays blocked until a country is set.
if command -v raspi-config >/dev/null; then
  CURRENT_COUNTRY="$(raspi-config nonint get_wifi_country 2>/dev/null || true)"
  COUNTRY="${WIFI_COUNTRY:-${CURRENT_COUNTRY:-US}}"
  raspi-config nonint do_wifi_country "$COUNTRY" || warn "Could not set Wi-Fi country"
  echo "Wi-Fi country: $COUNTRY"
fi
rfkill unblock wifi || true

install -D -m 0644 "$DEPLOY/momir-captive-portal.conf" /etc/NetworkManager/dnsmasq-shared.d/momir-captive-portal.conf
mkdir -p /etc/polkit-1/rules.d
sed "s/@USER@/$APP_USER/g" "$DEPLOY/50-momir-networkmanager.rules" > /etc/polkit-1/rules.d/50-momir-networkmanager.rules
chmod 0644 /etc/polkit-1/rules.d/50-momir-networkmanager.rules
systemctl restart polkit 2>/dev/null || true

# --------------------------------------------------------------- hostname
if [[ "${SET_HOSTNAME:-1}" == "1" && "$(hostname)" != "$HOSTNAME_WANTED" ]]; then
  say "Setting hostname to $HOSTNAME_WANTED (web app at http://$HOSTNAME_WANTED.local)"
  OLD_HOSTNAME="$(hostname)"
  hostnamectl set-hostname "$HOSTNAME_WANTED"
  sed -i "s/127\.0\.1\.1.*/127.0.1.1\t$HOSTNAME_WANTED/" /etc/hosts
  grep -q "127.0.1.1" /etc/hosts || echo -e "127.0.1.1\t$HOSTNAME_WANTED" >> /etc/hosts
  systemctl restart avahi-daemon || true
  echo "Hostname changed from $OLD_HOSTNAME"
fi
systemctl enable --now avahi-daemon

# ----------------------------------------------------------------- printer
say "Setting up USB printer permissions"
install -m 0644 "$DEPLOY/99-momir-printer.rules" /etc/udev/rules.d/99-momir-printer.rules
usermod -aG lp "$APP_USER"
udevadm control --reload-rules
udevadm trigger --subsystem-match=usb || true

# ----------------------------------------------------------------- service
say "Installing systemd service"
if [[ ! -f /etc/default/momir-printer ]]; then
  install -m 0644 "$DEPLOY/momir-printer.env" /etc/default/momir-printer
fi
if [[ "$HOSTNAME_WANTED" != "momir" ]] && ! grep -q '^MOMIR_HOSTNAME=' /etc/default/momir-printer; then
  echo "MOMIR_HOSTNAME=$HOSTNAME_WANTED" >> /etc/default/momir-printer
fi

SERVICE=/etc/systemd/system/momir-printer.service
sed -e "s|@USER@|$APP_USER|g" -e "s|@APP_DIR@|$APP_DIR|g" "$DEPLOY/momir-printer.service" > "$SERVICE"
if [[ "${HEADLESS:-0}" == "1" ]]; then
  sed -i -e '/^StandardInput=tty/d' -e '/^StandardOutput=tty/d' -e '/^TTYPath=/d' \
         -e '/^Conflicts=getty@tty1.service/d' \
         -e "s|main.py$|main.py --headless|" "$SERVICE"
fi

# The old README asked for "Console Autologin" on tty1; the service now
# owns tty1, so turn the autologin shell off to stop them fighting.
rm -f /etc/systemd/system/getty@tty1.service.d/autologin.conf 2>/dev/null || true

systemctl daemon-reload
systemctl enable momir-printer.service
systemctl restart momir-printer.service

say "Done!"
cat <<EOF

  • Connected to a network?  Open http://$HOSTNAME_WANTED.local on your phone.
  • No network?  Within a minute the printer starts the "MomirVig-XXXX"
    Wi-Fi network and prints a setup slip. Scan its QR code with your phone.

  Settings:  /etc/default/momir-printer
  Logs:      journalctl -u momir-printer -f   (and $APP_DIR/data/momir.log)

  Log out and back in (or reboot) so the 'lp' group change takes effect.
EOF
