# Momir Vig Printer

A **Raspberry Pi MTG thermal card printer** you control from your phone:

* 🎲 **Momir**: tap X (0–16) to print a random creature, with a 2‑second undo, a per‑game history and one‑tap reprints
* 🐀 **Tokens**: one‑tap common tokens (Treasure, Clue, Food, Soldier, Zombie…), recently printed tokens, or search with P/T and color filters
* 🃏 **Any card**: search by name (typos are fine), choose the printing, preview it, print ×1/×2/×3/×5
* 📶 **Wireless setup from your phone**: no Ethernet, keyboard or monitor needed
* 🖨️ **Printer status**: out‑of‑paper, low‑paper and unplugged warnings
* 🎨 **Themes**: Simic (default), Azorius (light), Black (OLED), Izzet and Golgari; installable to your home screen
* 💾 **Offline play** from a local image cache, even with no Wi‑Fi at all
* 🖥️ The original **console kiosk UI** still runs on the Pi's screen, if one is attached

---

## How Wi‑Fi setup works

1. Plug in the Pi and printer. If the Pi can't reach a known network within ~45 seconds, it
   starts its own open Wi‑Fi network called **`MomirVig-XXXX`** (no password).
2. The printer **prints a setup slip**. Scan its first QR code with your phone camera to join
   the printer's network.
3. Your phone pops up the setup page automatically (a captive portal). If it doesn't, scan the
   second QR code or open `http://10.42.0.1`.
4. Tap your home Wi‑Fi and enter its password. The printer leaves its setup network and joins
   yours, then **prints a slip with its new address** (a QR code, `http://momir.local`, and its IP).
5. Reconnect your phone to your home Wi‑Fi and scan that slip.

If the password is wrong, the setup network comes back within a minute and the page explains the
problem. If the printer later loses its Wi‑Fi (for example at a friend's house), it falls back to
setup mode on its own. It retries known networks every few minutes while no phone is connected.

**No Wi‑Fi at the venue?** Stay connected to `MomirVig-XXXX` and open `http://10.42.0.1`.
Everything already in the image cache can be printed.

To move the printer to a new network later, open the **Printer** tab, scan for networks, and connect.

---

## Hardware

* Raspberry Pi with Wi‑Fi (Pi 3B+/4/5/Zero 2 W) running **Raspberry Pi OS Bookworm or newer**
  (it uses NetworkManager; Lite is fine)
* USB ESC/POS thermal printer: Epson TM‑T88 series recommended
* Storage: about 60 GB for the full image cache, or a few GB in `momir` cache mode (see below)

---

## Installation

```bash
git clone https://github.com/outsiderXI/Momir-Vig-Printer.git
cd Momir-Vig-Printer
sudo ./deploy/install.sh
```

The installer:

* installs the system packages (NetworkManager, avahi for `momir.local`, polkit, libusb)
* creates the Python venv and installs `requirements.txt`
* sets the Wi‑Fi country (`WIFI_COUNTRY=GB sudo -E ./deploy/install.sh` to choose one; default US)
* sets the hostname to `momir`, so the app lives at **http://momir.local** (`SET_HOSTNAME=0` to skip)
* adds the captive‑portal DNS rule, the polkit rule that lets the service manage Wi‑Fi, and the
  USB printer udev rule
* installs and starts the `momir-printer` systemd service

No monitor or keyboard? Use `HEADLESS=1 sudo -E ./deploy/install.sh`.

> First boot downloads Scryfall's card data (about 500 MB) and builds the search index. This
> happens in the background, so the web app is usable straight away and shows progress under
> **Printer → Card data**.

### Settings

Edit `/etc/default/momir-printer`, then run `sudo systemctl restart momir-printer`. The main options:

| Setting | Default | |
|---|---|---|
| `MOMIR_CACHE_MODE` | `full` | `full` = every card image (~60 GB). `momir` = creatures + tokens only. `ondemand` = download when printed |
| `MOMIR_HOTSPOT_PASSWORD` | *(empty)* | Setup network password; empty = open network, or 8–63 chars for WPA2 |
| `MOMIR_WIFI_BOOT_GRACE` | `45` | Seconds to wait for a known network before starting setup mode |
| `MOMIR_PRINT_NETWORK_SLIPS` | `true` | Print the setup and address slips |
| `MOMIR_INCLUDE_UNSETS` | `false` | Include silver‑bordered Un‑cards in Momir |
| `MOMIR_PRINTER_VENDOR_ID` / `_PRODUCT_ID` | `04b8` / `0202` | For other ESC/POS printers (see `lsusb`) |

All settings are listed in [`config.py`](config.py).

### Logs

```bash
journalctl -u momir-printer -f
tail -f data/momir.log
```

---

## Add it to your phone's home screen

Open the web app, then **iPhone:** Safari → Share → *Add to Home Screen*;
**Android:** Chrome menu → *Add to Home screen*. It then opens full screen with the
Momir Vig icon. (Because the printer serves plain `http://` on your local network,
browsers create a shortcut rather than a fully "installed" app, which works the same.)

## Credits

Card data and images from [Scryfall](https://scryfall.com). Magic: The Gathering and the
Momir Vig artwork are © Wizards of the Coast; this project isn't affiliated with Wizards.
Headings use [Cardo](https://fonts.google.com/specimen/Cardo) (SIL Open Font License,
`static/fonts/Cardo-OFL.txt`).

## Console UI

With a screen and keyboard attached, the classic prompt runs on tty1 alongside the web app:

```text
⚡ Input > 8          random 8-drop
⚡ Input > rat        token mode
⚡ Input > sol ring   print a card
⚡ Input > wifi       show the web address / setup network
⚡ Input > stats      cache and sync status
```

---

## Development

Run the whole app on a laptop with a fake Wi‑Fi backend and a dummy printer:

```bash
pip install -r requirements.txt
python3 main.py --dev          # http://localhost:8080
python3 -m pytest              # tests
```

### Layout

| File | What it does |
|---|---|
| `main.py` | Entry point: starts the services, the web server and the console UI |
| `wifi.py` | NetworkManager (`nmcli`) control and the setup‑hotspot state machine |
| `webapp.py` | Flask API, captive portal, static web app (`static/`) |
| `services.py` | Shared actions (Momir, print card/token, network slips) |
| `printer.py` | Thread‑safe print queue for the ESC/POS printer |
| `downloader.py` | Scryfall sync, streaming index build, image cache |
| `search.py` / `tokens.py` | Card and token lookup |
| `console_ui.py` | Keyboard/monitor interface |
| `deploy/` | Installer, systemd unit, polkit, udev and captive‑portal configs |
