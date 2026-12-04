"""
Central configuration.

Every setting can be overridden with an environment variable (handy in the
systemd unit or a `.env`-style EnvironmentFile) so the code never needs
editing on the device.
"""

import os
from pathlib import Path


def _env(name, default):
    return os.environ.get(name, default)


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_bool(name, default):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_hex(name, default):
    value = os.environ.get(name)
    if not value:
        return default
    try:
        return int(value, 16)
    except ValueError:
        return default


# --------------------------------------------------------------------------
# Paths (absolute, so the app works no matter which directory it starts in)
# --------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(_env("MOMIR_DATA_DIR", str(BASE_DIR / "data")))
IMAGE_DIR = DATA_DIR / "images"
# Scryfall card data. New downloads are the gzip-compressed JSON Lines file
# (~80 MB); scryfall_cards.json is the older uncompressed format (~500 MB).
BULK_JSONL = DATA_DIR / "scryfall_cards.jsonl.gz"
BULK_JSON = DATA_DIR / "scryfall_cards.json"
DB_FILE = DATA_DIR / "cards.db"
TOKEN_FILE = DATA_DIR / "tokens.json"
VERSION_FILE = DATA_DIR / "scryfall_version.txt"
LOG_FILE = DATA_DIR / "momir.log"
ASSETS_DIR = BASE_DIR / "assets"
STATIC_DIR = BASE_DIR / "static"

IMAGE_DIR.mkdir(parents=True, exist_ok=True)

# --------------------------------------------------------------------------
# Printer
# --------------------------------------------------------------------------
PRINTER_VENDOR_ID = _env_hex("MOMIR_PRINTER_VENDOR_ID", 0x04B8)
PRINTER_PRODUCT_ID = _env_hex("MOMIR_PRINTER_PRODUCT_ID", 0x0202)
PRINTER_PROFILE = _env("MOMIR_PRINTER_PROFILE", "TM-T88V")
# Width the card images are scaled to. 456 px matches the original
# 384 * 1.19 scaling, so prints look identical to earlier versions.
# An 80 mm TM-T88 can print up to 512 dots wide.
PRINTER_MAX_WIDTH = _env_int("MOMIR_PRINT_WIDTH", 456)
# Set MOMIR_PRINTER=dummy to run without a printer attached (development).
PRINTER_BACKEND = _env("MOMIR_PRINTER", "usb")

# --------------------------------------------------------------------------
# Scryfall / card cache
# --------------------------------------------------------------------------
SCRYFALL_BULK_URL = "https://api.scryfall.com/bulk-data"
HTTP_USER_AGENT = "MomirVigPrinter/2.0 (+https://github.com/outsiderXI/Momir-Vig-Printer)"

# full     -> cache every card image (~60 GB, fully offline afterwards)
# momir    -> cache only creatures + tokens (Momir and tokens work offline)
# ondemand -> download each image the first time it is printed
CACHE_MODE = _env("MOMIR_CACHE_MODE", "full").lower()
# Stop bulk image downloads when free disk space drops below this.
MIN_FREE_DISK_MB = _env_int("MOMIR_MIN_FREE_DISK_MB", 1024)
DOWNLOAD_WORKERS = _env_int("MOMIR_DOWNLOAD_WORKERS", 12)

# Include Un-sets / silver-border cards in the Momir creature pool.
MOMIR_INCLUDE_UNSETS = _env_bool("MOMIR_INCLUDE_UNSETS", False)
MOMIR_MAX_MV = 16

# --------------------------------------------------------------------------
# Web app
# --------------------------------------------------------------------------
WEB_HOST = _env("MOMIR_WEB_HOST", "0.0.0.0")
# Port 80 is required for the phone's captive-portal popup to work.
WEB_PORT = _env_int("MOMIR_WEB_PORT", 80)
MAX_COPIES_PER_JOB = _env_int("MOMIR_MAX_COPIES", 20)

# --------------------------------------------------------------------------
# Wi-Fi provisioning
# --------------------------------------------------------------------------
# "nmcli" on the Pi, "fake" for development on a laptop, "off" to disable.
WIFI_BACKEND = _env("MOMIR_WIFI_BACKEND", "nmcli")
WIFI_INTERFACE = _env("MOMIR_WIFI_INTERFACE", "wlan0")
# SSID prefix; the last 4 hex digits of the Wi-Fi MAC are appended.
HOTSPOT_SSID_PREFIX = _env("MOMIR_HOTSPOT_SSID", "MomirVig")
# Setup hotspot password. Empty (the default) = open network, no password.
# Set 8-63 characters to use WPA2 instead; it's printed on the setup slip.
HOTSPOT_PASSWORD = _env("MOMIR_HOTSPOT_PASSWORD", "")
HOTSPOT_ADDRESS = _env("MOMIR_HOTSPOT_ADDRESS", "10.42.0.1")
HOTSPOT_CONNECTION_NAME = "momir-hotspot"
# How long to wait for a saved network at boot before starting the hotspot.
WIFI_BOOT_GRACE_SECONDS = _env_int("MOMIR_WIFI_BOOT_GRACE", 45)
# How long a lost connection may stay down before the hotspot starts.
WIFI_LOST_GRACE_SECONDS = _env_int("MOMIR_WIFI_LOST_GRACE", 120)
# While in hotspot mode with nobody connected, retry saved networks this often.
WIFI_RETRY_SAVED_SECONDS = _env_int("MOMIR_WIFI_RETRY_SAVED", 300)
# Print the setup / "connected" slips on the thermal printer.
PRINT_NETWORK_SLIPS = _env_bool("MOMIR_PRINT_NETWORK_SLIPS", True)
# Name advertised over mDNS (set by deploy/install.sh), used in slips and UI.
MDNS_HOSTNAME = _env("MOMIR_HOSTNAME", "momir")
