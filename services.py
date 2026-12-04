"""
High-level printer actions shared by the web app and the console UI.
"""

import logging
import threading

import config
import history
from downloader import SYNC_STATUS, database_ready, ensure_card_image, is_cached, sync_forever
from printer import PRINT_QUEUE
from search import get_card_details, random_creature_by_cmc
from tokens import token_by_id

log = logging.getLogger(__name__)


class ActionError(Exception):
    """A user-facing problem (bad input, card missing, offline...)."""


def _clamp_copies(copies):
    try:
        copies = int(copies)
    except (TypeError, ValueError):
        copies = 1
    return max(1, min(config.MAX_COPIES_PER_JOB, copies))


def _card_dict(row):
    card_id, name, cmc, type_line = row
    return {"id": card_id, "name": name, "cmc": cmc, "type_line": type_line, "cached": is_cached(card_id)}


def _progress_text(status):
    done, total = status.get("done") or 0, status.get("total") or 0
    if not total:
        return ""
    return f" ({min(100, int(100 * done / total))}% done)"


def database_not_ready_message(status=None):
    """Explain *why* cards can't be printed yet, based on what the sync is doing."""
    status = status or SYNC_STATUS.snapshot()
    state = status.get("state")
    if state == "downloading_bulk":
        return "Card data is downloading from Scryfall" + _progress_text(status) + ". Try again in a few minutes."
    if state == "indexing":
        return "The card search index is being built" + _progress_text(status) + ". This takes a few minutes."
    if state in ("checking", "idle"):
        return "The printer is checking its card data. Try again in a moment."
    if state == "error":
        return f"The card data update failed ({status.get('error')}). It retries automatically every 5 minutes."
    return (
        "No card data has been downloaded yet. Connect the printer to Wi-Fi; "
        "the download starts automatically (Printer tab shows progress)."
    )


def _require_database():
    if not database_ready():
        raise ActionError(database_not_ready_message())


# --------------------------------------------------------------------------
# Printing
# --------------------------------------------------------------------------
def momir(mv, attempts=6):
    """Print a random creature with mana value ``mv``. Returns (card, job)."""
    _require_database()
    try:
        mv = int(mv)
    except (TypeError, ValueError):
        raise ActionError("Mana value must be a number.")
    if not 0 <= mv <= config.MOMIR_MAX_MV:
        raise ActionError(f"Mana value must be between 0 and {config.MOMIR_MAX_MV}.")

    # If a pick's image can't be fetched (e.g. offline and not cached yet),
    # roll again rather than failing the game.
    for _ in range(attempts):
        row = random_creature_by_cmc(mv)
        if not row:
            raise ActionError(f"There are no creatures with mana value {mv}.")
        path = ensure_card_image(row[0])
        if path:
            card = _card_dict(row)
            job = PRINT_QUEUE.submit_image(path, f"Momir {mv}: {card['name']}")
            history.record_momir(mv, card)
            return card, job
    raise ActionError("Couldn't get a card image. Is the printer online, or the cache still filling?")


def print_card(card_id, copies=1):
    _require_database()
    row = get_card_details(card_id)
    if not row:
        raise ActionError("Card not found.")
    path = ensure_card_image(card_id)
    if not path:
        raise ActionError("This card's image isn't cached and couldn't be downloaded (offline?).")
    card = _card_dict(row)
    job = PRINT_QUEUE.submit_image(path, card["name"], copies=_clamp_copies(copies))
    return card, job


def print_token(token_id, copies=1):
    _require_database()
    token = token_by_id(token_id)
    if not token:
        raise ActionError("Token not found.")
    path = ensure_card_image(token_id)
    if not path:
        raise ActionError("This token's image isn't cached and couldn't be downloaded (offline?).")
    job = PRINT_QUEUE.submit_image(path, f"Token: {token['name']}", copies=_clamp_copies(copies))
    history.record_token(token_id)
    return token, job


# --------------------------------------------------------------------------
# Network slips
# --------------------------------------------------------------------------
def _wifi_qr_escape(value):
    for ch in ("\\", ";", ",", ":", '"'):
        value = value.replace(ch, "\\" + ch)
    return value


def setup_slip(status):
    ssid = status["hotspot_ssid"]
    password = status.get("hotspot_password") or ""
    auth = "WPA" if password else "nopass"
    join_qr = f"WIFI:T:{auth};S:{_wifi_qr_escape(ssid)};P:{_wifi_qr_escape(password)};;"
    setup_url = f"http://{status['hotspot_address']}/setup"

    slip = [
        ("title", "MOMIR VIG"),
        ("text", "Wi-Fi setup"),
        ("feed", 1),
        ("text", "1. Scan with your phone camera"),
        ("text", "   to join the printer's Wi-Fi:"),
        ("qr", join_qr),
        ("text", f"Network:  {ssid}"),
    ]
    if password:
        slip.append(("text", f"Password: {password}"))
    slip += [
        ("feed", 1),
        ("text", "2. The setup page should open."),
        ("text", "   If it doesn't, scan this:"),
        ("qr", setup_url),
        ("small", setup_url),
        ("feed", 1),
        ("text", "3. Pick your Wi-Fi and enter"),
        ("text", "   its password. Done!"),
        ("feed", 1),
        ("small", "No Wi-Fi? Stay on this network"),
        ("small", "and play offline at the link above."),
    ]
    return slip


def address_slip(status):
    addresses = [a for a in status.get("addresses", []) if a != status.get("hotspot_address")]
    primary = addresses[0] if addresses else None
    where = status.get("ssid") or ("Ethernet" if status.get("connection_type") == "ethernet" else "network")

    slip = [("title", "MOMIR VIG"), ("text", f"Connected to {where}"), ("feed", 1)]
    if primary:
        slip += [
            ("text", "Scan to open the printer:"),
            ("qr", f"http://{primary}/"),
            ("text", f"http://{primary}"),
        ]
    slip += [
        ("text", f"http://{status.get('hostname', 'momir.local')}"),
        ("feed", 1),
        ("small", "Your phone must be on the same Wi-Fi."),
    ]
    return slip


def print_setup_slip(status):
    if config.PRINT_NETWORK_SLIPS:
        PRINT_QUEUE.submit_slip("Wi-Fi setup instructions", setup_slip(status))


def print_address_slip(status):
    if config.PRINT_NETWORK_SLIPS:
        PRINT_QUEUE.submit_slip("Printer address", address_slip(status))


# --------------------------------------------------------------------------
# Background services
# --------------------------------------------------------------------------
class Services:
    """Starts and holds the long-running pieces of the app."""

    def __init__(self):
        self.stop_event = threading.Event()
        self.sync_wake = threading.Event()
        self.wifi = None

    def start(self):
        from wifi import create_manager

        PRINT_QUEUE.start()

        self.wifi = create_manager(
            on_hotspot_started=print_setup_slip,
            on_connected=self._on_connected,
        )
        self.wifi.start()

        threading.Thread(
            target=sync_forever,
            args=(self.stop_event, self.sync_wake),
            name="card-sync",
            daemon=True,
        ).start()
        return self

    def _on_connected(self, status):
        print_address_slip(status)
        # Newly online: start the card sync straight away instead of
        # waiting for the next retry.
        self.sync_wake.set()

    def request_sync(self):
        self.sync_wake.set()

    @staticmethod
    def sync_status():
        return SYNC_STATUS.snapshot()
