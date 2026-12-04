import threading

import pytest

import wifi


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def make_manager(backend, **kw):
    clock = Clock()
    events = {"hotspot": [], "connected": []}
    mgr = wifi.WifiManager(
        backend,
        on_hotspot_started=lambda s: events["hotspot"].append(s),
        on_connected=lambda s: events["connected"].append(s),
        clock=clock,
        sleep=clock.sleep,
        boot_grace=45,
        lost_grace=120,
        retry_saved=300,
        **kw,
    )
    return mgr, clock, events


def run_connect(mgr, *args):
    """request_connect spawns a thread; run it synchronously for tests."""
    started = []
    real = threading.Thread

    class Inline:
        def __init__(self, target, args=(), **_):
            self.target, self.args = target, args

        def start(self):
            started.append(self)
            self.target(*self.args)

    wifi.threading.Thread = Inline
    try:
        mgr.request_connect(*args)
    finally:
        wifi.threading.Thread = real
    return started


def test_split_terse_handles_escaped_colons():
    assert wifi.split_terse(r"*:Bob\:s Wi\\Fi:70:WPA2") == ["*", "Bob:s Wi\\Fi", "70", "WPA2"]


def test_parse_scan_dedupes_and_sorts():
    out = "\n".join([
        " :HomeNet:40:WPA2",
        " :HomeNet:80:WPA2",
        "*:Cafe:30:",
        " ::90:WPA2",          # hidden network, skipped
        " :Lab\\:5G:55:WPA2 WPA3",
    ])
    nets = wifi.parse_scan(out)
    assert [n["ssid"] for n in nets] == ["Cafe", "HomeNet", "Lab:5G"]
    assert nets[0]["in_use"] and not nets[0]["secure"]
    assert nets[1]["signal"] == 80


def test_friendly_errors():
    assert "password" in wifi.friendly_error("Secrets were required, but not provided", "X")
    assert "find" in wifi.friendly_error("Error: No network with SSID 'X' found.", "X")


def test_boot_without_network_starts_hotspot_after_grace():
    backend = wifi.FakeBackend(online=False)
    mgr, clock, events = make_manager(backend)

    mgr.tick()
    assert mgr.state == "searching" and not backend.hotspot_active()
    clock.t += 46
    mgr.tick()
    assert mgr.state == "hotspot" and backend.hotspot_active()
    assert mgr.scan_results, "networks are scanned before the radio becomes an AP"
    assert len(events["hotspot"]) == 1
    assert events["hotspot"][0]["hotspot_ssid"] == "MomirVig-3F2A"


def test_already_online_never_starts_hotspot_or_prints():
    backend = wifi.FakeBackend(online=True)
    mgr, clock, events = make_manager(backend)
    for _ in range(5):
        mgr.tick()
        clock.t += 100
    assert mgr.state == "connected"
    assert events == {"hotspot": [], "connected": []}


def test_connect_from_hotspot_success_prints_address():
    backend = wifi.FakeBackend(online=False)
    mgr, clock, events = make_manager(backend)
    clock.t += 50
    mgr.tick()
    assert mgr.in_hotspot

    run_connect(mgr, "HomeNet", "correct horse")
    assert mgr.state == "connected"
    assert not backend.hotspot_active()
    assert len(events["connected"]) == 1
    assert mgr.error is None


def test_wrong_password_brings_hotspot_back_with_error():
    backend = wifi.FakeBackend(online=False)
    mgr, clock, events = make_manager(backend)
    clock.t += 50
    mgr.tick()

    run_connect(mgr, "HomeNet", "wrongpass")
    assert mgr.state == "hotspot" and backend.hotspot_active()
    assert "password" in mgr.error.lower()
    assert events["connected"] == []
    assert len(events["hotspot"]) == 1, "setup slip is printed once, not after every retry"


def test_validation():
    mgr, _, _ = make_manager(wifi.FakeBackend())
    with pytest.raises(ValueError):
        mgr.request_connect("", "password1")
    with pytest.raises(ValueError):
        mgr.request_connect("HomeNet", "short")


def test_lost_connection_falls_back_to_hotspot_then_recovers():
    backend = wifi.FakeBackend(online=True)
    mgr, clock, events = make_manager(backend)
    mgr.tick()
    backend.drop_connection()

    mgr.tick()
    clock.t += 60
    mgr.tick()
    assert mgr.state == "searching", "short outages don't kick off the hotspot"
    clock.t += 61
    mgr.tick()
    assert mgr.state == "hotspot"

    # Router comes back: after the retry interval with no phones connected,
    # the manager drops the hotspot and lets NetworkManager rejoin.
    backend._online_ssid = "HomeNet"
    clock.t += 301
    real = threading.Thread

    class Inline:
        def __init__(self, target, args=(), **_):
            self.target = target

        def start(self):
            self.target()

    wifi.threading.Thread = Inline
    try:
        mgr.tick()
    finally:
        wifi.threading.Thread = real
    assert mgr.state == "connected"
    assert len(events["connected"]) == 1


def test_retry_skipped_while_phone_is_on_hotspot():
    backend = wifi.FakeBackend(online=False, saved=["HomeNet"])
    mgr, clock, _ = make_manager(backend)
    clock.t += 50
    mgr.tick()
    backend.stations = 1
    clock.t += 1000
    mgr.tick()
    assert mgr.state == "hotspot"
    assert ("stop_hotspot",) not in backend.calls


def test_short_hotspot_password_becomes_open():
    mgr, _, _ = make_manager(wifi.FakeBackend(), password="short")
    assert mgr.hotspot_password == ""
