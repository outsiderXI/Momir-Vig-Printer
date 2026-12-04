"""
Wi-Fi provisioning for the printer.

How it works
------------
1. At boot the Pi tries its saved Wi-Fi networks (and Ethernet) as usual.
2. If nothing is connected after ``WIFI_BOOT_GRACE_SECONDS`` the Pi starts
   its own hotspot (``MomirVig-XXXX``) and prints a setup slip with a QR
   code that joins the phone to it.
3. The phone gets a captive-portal popup (see webapp.py) where the player
   picks their home network and enters the password.
4. The Pi leaves hotspot mode and joins that network. On success it prints
   a slip with the web app's address; on failure the hotspot comes back and
   the setup page shows what went wrong.

The hotspot also serves the full web app, so the printer can be used with
no internet at all once the card cache is filled.

NetworkManager (default on Raspberry Pi OS Bookworm and later) is driven
through ``nmcli``. ``FakeBackend`` simulates it for development and tests.
"""

import logging
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import config

log = logging.getLogger(__name__)

WIFI_TYPES = {"802-11-wireless", "wifi"}
ONLINE_TYPES = WIFI_TYPES | {"802-3-ethernet", "ethernet"}


# --------------------------------------------------------------------------
# nmcli helpers
# --------------------------------------------------------------------------
def split_terse(line):
    """Split one line of ``nmcli -t`` output.

    nmcli separates fields with ':' and escapes literal ':' and '\\' with a
    backslash, which matters for SSIDs like "Bob's Wi:Fi".
    """
    fields, current, escaped = [], [], False
    for ch in line:
        if escaped:
            current.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(ch)
    fields.append("".join(current))
    return fields


def parse_scan(output):
    """Parse ``nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY device wifi list``.

    Returns one entry per SSID (strongest signal wins), strongest first.
    Hidden networks (empty SSID) are skipped.
    """
    best = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = split_terse(line)
        if len(parts) < 4:
            continue
        in_use, ssid, signal, security = parts[0], parts[1], parts[2], ":".join(parts[3:])
        if not ssid:
            continue
        try:
            strength = int(signal)
        except ValueError:
            strength = 0
        security = security.strip()
        entry = {
            "ssid": ssid,
            "signal": strength,
            "security": "" if security in ("", "--") else security,
            "secure": security not in ("", "--"),
            "in_use": in_use.strip() == "*",
        }
        prev = best.get(ssid)
        if prev is None or entry["signal"] > prev["signal"]:
            entry["in_use"] = entry["in_use"] or bool(prev and prev["in_use"])
            best[ssid] = entry
        elif entry["in_use"]:
            prev["in_use"] = True
    return sorted(best.values(), key=lambda n: (-n["in_use"], -n["signal"], n["ssid"].lower()))


def friendly_error(message, ssid):
    text = (message or "").lower()
    if "secrets were required" in text or "802-1x" in text or "psk" in text or "password" in text:
        return f"Couldn't join “{ssid}”. The password looks wrong — please try again."
    if "no network with ssid" in text or "not found" in text:
        return f"Couldn't find “{ssid}”. Move the printer closer to the router or check the name."
    if "timeout" in text or "timed out" in text:
        return f"Timed out joining “{ssid}”. Check the password and signal strength."
    if "ip configuration could not be reserved" in text or "dhcp" in text:
        return f"Joined “{ssid}” but didn't get an IP address from the router."
    return f"Couldn't join “{ssid}”: {message.strip() if message else 'unknown error'}"


def local_ip_addresses():
    """Non-loopback IPv4 addresses of this machine."""
    addrs = []
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout
        addrs = [a for a in out.split() if "." in a and not a.startswith("127.")]
    except (OSError, subprocess.SubprocessError):
        pass
    if not addrs:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.0.2.1", 80))  # no packet is sent
                addrs = [s.getsockname()[0]]
        except OSError:
            pass
    return addrs


# --------------------------------------------------------------------------
# Backends
# --------------------------------------------------------------------------
class NmcliBackend:
    def __init__(self, interface=config.WIFI_INTERFACE, hotspot_name=config.HOTSPOT_CONNECTION_NAME):
        self.interface = interface
        self.hotspot_name = hotspot_name

    # ---- plumbing --------------------------------------------------------
    def _run(self, args, timeout=30, check=True):
        cmd = ["nmcli"] + args
        log.debug("run: %s", " ".join(a if "psk" not in a else "<secret>" for a in cmd))
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if check and proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout).strip() or f"nmcli exited {proc.returncode}")
        return proc

    def available(self):
        if not shutil.which("nmcli"):
            return False
        try:
            return self._run(["-t", "-f", "RUNNING", "general"], timeout=10).stdout.strip() == "running"
        except Exception:
            return False

    # ---- queries ---------------------------------------------------------
    def active_connections(self):
        out = self._run(["-t", "-f", "NAME,TYPE,DEVICE,STATE", "connection", "show", "--active"]).stdout
        conns = []
        for line in out.splitlines():
            parts = split_terse(line)
            if len(parts) >= 4:
                conns.append({"name": parts[0], "type": parts[1], "device": parts[2], "state": parts[3]})
        return conns

    def online_connection(self):
        """The active Wi-Fi/Ethernet connection (not our hotspot), or None."""
        for conn in self.active_connections():
            if (
                conn["name"] != self.hotspot_name
                and conn["type"] in ONLINE_TYPES
                and conn["state"] == "activated"
            ):
                return conn
        return None

    def hotspot_active(self):
        return any(c["name"] == self.hotspot_name for c in self.active_connections())

    def current_ssid(self):
        out = self._run(["-t", "-f", "ACTIVE,SSID", "device", "wifi", "list", "ifname", self.interface,
                         "--rescan", "no"], check=False).stdout
        for line in out.splitlines():
            parts = split_terse(line)
            if len(parts) >= 2 and parts[0] == "yes":
                return parts[1]
        return None

    def scan(self, rescan=True):
        args = ["-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                "ifname", self.interface, "--rescan", "yes" if rescan else "no"]
        return parse_scan(self._run(args, timeout=45).stdout)

    def saved_networks(self):
        out = self._run(["-t", "-f", "NAME,TYPE", "connection", "show"]).stdout
        names = []
        for line in out.splitlines():
            parts = split_terse(line)
            if len(parts) >= 2 and parts[1] in WIFI_TYPES and parts[0] != self.hotspot_name:
                names.append(parts[0])
        return names

    def mac_address(self):
        try:
            return Path(f"/sys/class/net/{self.interface}/address").read_text().strip()
        except OSError:
            return ""

    def station_count(self):
        """Phones connected to the hotspot, or None if it can't be determined."""
        if not shutil.which("iw"):
            return None
        try:
            proc = subprocess.run(["iw", "dev", self.interface, "station", "dump"],
                                  capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        return sum(1 for line in proc.stdout.splitlines() if line.startswith("Station "))

    # ---- actions ---------------------------------------------------------
    def start_hotspot(self, ssid, password):
        self._run(["connection", "delete", "id", self.hotspot_name], check=False)
        args = [
            "connection", "add", "type", "wifi", "ifname", self.interface,
            "con-name", self.hotspot_name, "autoconnect", "no", "ssid", ssid,
            "802-11-wireless.mode", "ap", "802-11-wireless.band", "bg",
            "ipv4.method", "shared", "ipv4.addresses", f"{config.HOTSPOT_ADDRESS}/24",
            "ipv6.method", "disabled",
        ]
        if password:
            # WPA2-only settings: the Pi's brcmfmac chip is unreliable as an
            # access point with WPA3/PMF enabled.
            args += [
                "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password,
                "wifi-sec.proto", "rsn", "wifi-sec.pairwise", "ccmp",
                "wifi-sec.group", "ccmp", "wifi-sec.pmf", "disable",
            ]
        self._run(args)
        self._run(["connection", "up", self.hotspot_name], timeout=60)

    def stop_hotspot(self):
        self._run(["connection", "down", self.hotspot_name], check=False)

    def connect(self, ssid, password, hidden=False, timeout=45):
        # Replace any old profile so a corrected password takes effect.
        self.forget(ssid)
        args = ["--wait", str(timeout), "device", "wifi", "connect", ssid]
        if password:
            args += ["password", password]
        args += ["ifname", self.interface, "name", ssid]
        if hidden:
            args += ["hidden", "yes"]
        proc = self._run(args, timeout=timeout + 15, check=False)
        if proc.returncode == 0:
            return True, proc.stdout.strip()
        self.forget(ssid)  # don't keep a profile with a bad password
        return False, (proc.stderr or proc.stdout).strip()

    def forget(self, name):
        if name == self.hotspot_name:
            return
        self._run(["connection", "delete", "id", name], check=False)

    def rescan(self):
        self._run(["device", "wifi", "rescan", "ifname", self.interface], check=False, timeout=20)


class FakeBackend:
    """In-memory NetworkManager stand-in for laptops and tests.

    Any password works except "wrongpass".
    """

    def __init__(self, online=False, saved=None, networks=None):
        self.hotspot_name = config.HOTSPOT_CONNECTION_NAME
        self._online_ssid = "HomeNet" if online else None
        self._hotspot = False
        self.saved = list(saved or (["HomeNet"] if online else []))
        self.networks = networks or [
            {"ssid": "HomeNet", "signal": 82, "security": "WPA2", "secure": True, "in_use": False},
            {"ssid": "Game Store Guest", "signal": 64, "security": "", "secure": False, "in_use": False},
            {"ssid": "Neighbor 5G", "signal": 31, "security": "WPA3", "secure": True, "in_use": False},
        ]
        self.stations = 0
        self.calls = []

    def available(self):
        return True

    def online_connection(self):
        if self._online_ssid and not self._hotspot:
            return {"name": self._online_ssid, "type": "802-11-wireless", "device": "wlan0", "state": "activated"}
        return None

    def hotspot_active(self):
        return self._hotspot

    def current_ssid(self):
        return None if self._hotspot else self._online_ssid

    def scan(self, rescan=True):
        if self._hotspot and rescan:
            raise RuntimeError("Scanning not possible while in AP mode")
        return [dict(n, in_use=(n["ssid"] == self._online_ssid)) for n in self.networks]

    def saved_networks(self):
        return list(self.saved)

    def mac_address(self):
        return "dc:a6:32:12:3f:2a"

    def station_count(self):
        return self.stations

    def start_hotspot(self, ssid, password):
        self.calls.append(("start_hotspot", ssid))
        self._hotspot = True

    def stop_hotspot(self):
        self.calls.append(("stop_hotspot",))
        self._hotspot = False

    def connect(self, ssid, password, hidden=False, timeout=45):
        self.calls.append(("connect", ssid))
        self._hotspot = False
        if password == "wrongpass":
            return False, "Error: Connection activation failed: Secrets were required, but not provided."
        if not hidden and ssid not in {n["ssid"] for n in self.networks}:
            return False, f"Error: No network with SSID '{ssid}' found."
        self._online_ssid = ssid
        if ssid not in self.saved:
            self.saved.append(ssid)
        return True, "Device successfully activated"

    def forget(self, name):
        self.calls.append(("forget", name))
        if name in self.saved:
            self.saved.remove(name)
        if name == self._online_ssid:
            self._online_ssid = None

    def rescan(self):
        pass

    # test helpers
    def drop_connection(self):
        self._online_ssid = None


# --------------------------------------------------------------------------
# Manager
# --------------------------------------------------------------------------
class WifiManager:
    """Decides when to run the setup hotspot and performs connections."""

    def __init__(
        self,
        backend,
        on_hotspot_started=None,
        on_connected=None,
        clock=time.monotonic,
        sleep=time.sleep,
        boot_grace=config.WIFI_BOOT_GRACE_SECONDS,
        lost_grace=config.WIFI_LOST_GRACE_SECONDS,
        retry_saved=config.WIFI_RETRY_SAVED_SECONDS,
        password=config.HOTSPOT_PASSWORD,
    ):
        self.backend = backend
        self.on_hotspot_started = on_hotspot_started
        self.on_connected = on_connected
        self.clock = clock
        self.sleep = sleep
        self.boot_grace = boot_grace
        self.lost_grace = lost_grace
        self.retry_saved = retry_saved

        if password and not 8 <= len(password) <= 63:
            log.warning("Hotspot password must be 8-63 characters; using an open hotspot instead.")
            password = ""
        self.hotspot_password = password
        mac = (backend.mac_address() or "").replace(":", "").upper()
        suffix = mac[-4:] if len(mac) >= 4 else "0000"
        self.hotspot_ssid = f"{config.HOTSPOT_SSID_PREFIX}-{suffix}"

        self._lock = threading.RLock()
        self._busy = False
        self._started_at = clock()
        self._offline_since = None
        self._ever_online = False
        self._last_retry = clock()
        self._hotspot_announced = False
        self._announce_next_connect = False
        self._next_hotspot_attempt = 0
        self._stop = threading.Event()

        self.state = "starting"
        self.connection = None
        self.target_ssid = None
        self.error = None
        self.scan_results = []
        self.scan_time = None

    # ---- lifecycle -------------------------------------------------------
    def start(self, interval=5):
        thread = threading.Thread(target=self._loop, args=(interval,), name="wifi-manager", daemon=True)
        thread.start()
        return thread

    def stop(self):
        self._stop.set()

    def _loop(self, interval):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("Wi-Fi manager tick failed")
            self._stop.wait(interval)

    # ---- state machine ---------------------------------------------------
    def tick(self):
        with self._lock:
            if self._busy:
                return
            now = self.clock()
            conn = self.backend.online_connection()
            hotspot = self.backend.hotspot_active()

            if conn:
                if hotspot:
                    self.backend.stop_hotspot()
                self._mark_online(conn)
                return

            self.connection = None
            if hotspot:
                self.state = "hotspot"
                self._maybe_retry_saved(now)
                return

            if self._offline_since is None:
                # At boot, count from when the service started.
                self._offline_since = now if self._ever_online else self._started_at
            grace = self.lost_grace if self._ever_online else self.boot_grace
            if now - self._offline_since < grace or now < self._next_hotspot_attempt:
                self.state = "searching"
                return

            self._start_hotspot()

    def _mark_online(self, conn):
        newly = self.state != "connected"
        self.state = "connected"
        self.connection = conn
        self._offline_since = None
        self._ever_online = True
        if newly and self._announce_next_connect:
            self._announce_next_connect = False
            self._notify(self.on_connected, self.status())

    @staticmethod
    def _notify(callback, status):
        if callback is None:
            return
        try:
            callback(status)
        except Exception:
            log.exception("Wi-Fi notification callback failed")

    def _start_hotspot(self):
        self._refresh_scan_before_hotspot()
        try:
            self.backend.start_hotspot(self.hotspot_ssid, self.hotspot_password)
        except Exception as e:
            log.error("Could not start setup hotspot: %s", e)
            self.state = "error"
            self.error = f"Could not start the setup hotspot: {e}"
            self._next_hotspot_attempt = self.clock() + 60
            return
        log.info("Setup hotspot %s is up", self.hotspot_ssid)
        self.state = "hotspot"
        self._last_retry = self.clock()
        # Anyone who sets up Wi-Fi through the hotspot needs to learn the
        # printer's new address, so print it once the connection succeeds.
        self._announce_next_connect = True
        if not self._hotspot_announced:
            self._hotspot_announced = True
            self._notify(self.on_hotspot_started, self.status())

    def _refresh_scan_before_hotspot(self):
        # The Pi has one radio: once it is an access point it can't scan
        # reliably, so take a fresh list of nearby networks first.
        try:
            self.scan_results = self.backend.scan(rescan=True)
            self.scan_time = time.time()
        except Exception as e:
            log.warning("Wi-Fi scan before hotspot failed: %s", e)

    def _maybe_retry_saved(self, now):
        if not self.retry_saved or now - self._last_retry < self.retry_saved:
            return
        self._last_retry = now
        try:
            saved = self.backend.saved_networks()
        except Exception:
            saved = []
        if not saved:
            return
        stations = self.backend.station_count()
        if stations:
            return  # someone is using the hotspot; don't pull it out from under them
        if stations is None and now - self._started_at < 2 * self.retry_saved:
            return  # unknown: be conservative early on

        log.info("Retrying saved Wi-Fi networks %s", saved)
        self._busy = True
        threading.Thread(target=self._retry_saved_worker, daemon=True).start()

    def _retry_saved_worker(self):
        try:
            self.backend.stop_hotspot()
            if self._wait_online(40):
                with self._lock:
                    self._mark_online(self.backend.online_connection())
                return
            with self._lock:
                self._start_hotspot()
        finally:
            self._busy = False

    def _wait_online(self, seconds):
        deadline = self.clock() + seconds
        while self.clock() < deadline:
            if self.backend.online_connection():
                return True
            self.sleep(2)
        return False

    # ---- user actions ----------------------------------------------------
    def request_connect(self, ssid, password="", hidden=False):
        ssid = (ssid or "").strip()
        password = password or ""
        if not ssid:
            raise ValueError("Choose a network first.")
        if len(ssid.encode()) > 32:
            raise ValueError("Network names can be at most 32 bytes.")
        if password and not 8 <= len(password) <= 63:
            raise ValueError("Wi-Fi passwords are 8 to 63 characters.")

        with self._lock:
            if self._busy:
                raise RuntimeError("Already connecting, please wait.")
            self._busy = True
            self.state = "connecting"
            self.target_ssid = ssid
            self.error = None

        threading.Thread(
            target=self._connect_worker, args=(ssid, password, hidden), name="wifi-connect", daemon=True
        ).start()

    def _connect_worker(self, ssid, password, hidden):
        was_hotspot = False
        try:
            was_hotspot = self.backend.hotspot_active()
            if was_hotspot:
                # Give the phone a moment to receive the "connecting" page.
                self.sleep(2)
                self.backend.stop_hotspot()
                self.sleep(2)
                self.backend.rescan()
                self.sleep(4)

            ok, message = self.backend.connect(ssid, password, hidden=hidden)
            if ok and self._wait_online(20):
                with self._lock:
                    self._announce_next_connect = True
                    self.state = "connecting"  # so _mark_online sees a transition
                    self._mark_online(self.backend.online_connection())
                    self.error = None
                log.info("Joined Wi-Fi %s", ssid)
                return

            error = friendly_error(message if not ok else "timed out waiting for an address", ssid)
            log.warning("Joining %s failed: %s", ssid, message)
            with self._lock:
                self.error = error
                if was_hotspot:
                    self._start_hotspot()
                else:
                    self.state = "searching"
                    self._offline_since = self.clock()
        except Exception as e:
            log.exception("Wi-Fi connect failed")
            with self._lock:
                self.error = friendly_error(str(e), ssid)
                if was_hotspot:
                    self._start_hotspot()
        finally:
            with self._lock:
                self._busy = False
                self.target_ssid = None

    def scan(self, rescan=True):
        """Nearby networks. While the hotspot runs, a live scan may fail; the
        list captured just before the hotspot started is used instead."""
        try:
            results = self.backend.scan(rescan=rescan and not self.backend.hotspot_active())
            if results or not self.scan_results:
                self.scan_results = results
                self.scan_time = time.time()
        except Exception as e:
            log.info("Wi-Fi scan failed (%s); using cached results", e)
        return self.scan_results

    def forget(self, name):
        self.backend.forget(name)

    def saved_networks(self):
        try:
            return self.backend.saved_networks()
        except Exception:
            return []

    # ---- reporting -------------------------------------------------------
    @property
    def in_hotspot(self):
        return self.state == "hotspot"

    def status(self):
        conn = self.connection or {}
        ssid = None
        if conn.get("type") in WIFI_TYPES:
            try:
                ssid = self.backend.current_ssid() or conn.get("name")
            except Exception:
                ssid = conn.get("name")
        return {
            "state": self.state,
            "connection_type": "wifi" if conn.get("type") in WIFI_TYPES else ("ethernet" if conn else None),
            "ssid": ssid,
            "target_ssid": self.target_ssid,
            "error": self.error,
            "hotspot_ssid": self.hotspot_ssid,
            "hotspot_password": self.hotspot_password,
            "hotspot_address": config.HOTSPOT_ADDRESS,
            "addresses": local_ip_addresses(),
            "hostname": f"{config.MDNS_HOSTNAME}.local",
        }


class DisabledWifiManager:
    """Used when Wi-Fi provisioning is turned off or NetworkManager is missing."""

    def __init__(self, reason):
        self.reason = reason
        self.state = "disabled"
        self.in_hotspot = False
        self.scan_results = []

    def start(self, interval=5):
        return None

    def status(self):
        return {
            "state": "disabled",
            "error": self.reason,
            "addresses": local_ip_addresses(),
            "hostname": f"{config.MDNS_HOSTNAME}.local",
        }

    def scan(self, rescan=True):
        return []

    def saved_networks(self):
        return []

    def request_connect(self, *_args, **_kwargs):
        raise RuntimeError(self.reason)

    def forget(self, _name):
        raise RuntimeError(self.reason)


def create_manager(on_hotspot_started=None, on_connected=None):
    backend_name = config.WIFI_BACKEND.lower()
    if backend_name == "off":
        return DisabledWifiManager("Wi-Fi setup is disabled (MOMIR_WIFI_BACKEND=off).")
    if backend_name == "fake":
        backend = FakeBackend()
    else:
        backend = NmcliBackend()
        if not backend.available():
            return DisabledWifiManager(
                "NetworkManager isn't running, so phone Wi-Fi setup is unavailable. "
                "Use Raspberry Pi OS Bookworm or newer (see README)."
            )
    return WifiManager(backend, on_hotspot_started=on_hotspot_started, on_connected=on_connected)
