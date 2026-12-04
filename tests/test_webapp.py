import pytest
from PIL import Image

import services
import wifi


class FakeServices:
    def __init__(self, backend):
        self.wifi = wifi.WifiManager(backend, clock=lambda: 0, sleep=lambda s: None)
        self.synced = False

    def request_sync(self):
        self.synced = True

    @staticmethod
    def sync_status():
        return {"state": "ready", "message": "ok", "done": 0, "total": 0, "error": None}


@pytest.fixture
def client(card_db):
    import webapp

    svc = FakeServices(wifi.FakeBackend(online=True))
    svc.wifi.tick()
    app = webapp.create_app(svc)
    app.testing = True
    c = app.test_client()
    c.svc = svc
    return c


def cache_image(card_id):
    import config

    Image.new("1", (40, 56), 1).save(config.IMAGE_DIR / f"{card_id}.png")


def test_index_and_status(client):
    assert client.get("/").status_code == 200
    assert client.get("/setup").status_code == 200
    s = client.get("/api/status").get_json()
    assert s["ok"] and s["wifi"]["state"] == "connected"


def test_captive_portal_only_in_hotspot_mode(client):
    probe = client.get("/generate_204", headers={"Host": "connectivitycheck.gstatic.com"})
    assert probe.status_code == 204

    client.svc.wifi.state = "hotspot"
    probe = client.get("/generate_204", headers={"Host": "connectivitycheck.gstatic.com"})
    assert probe.status_code == 302
    assert probe.headers["Location"] == "http://10.42.0.1/setup"
    apple = client.get("/hotspot-detect.html", headers={"Host": "captive.apple.com"})
    assert apple.status_code == 302
    # The printer's own address keeps working (offline play on the hotspot).
    assert client.get("/api/status", headers={"Host": "10.42.0.1"}).status_code == 200


def test_momir_and_print_endpoints(client):
    import search

    for name in ("Llanowar Elves", "Elvish Mystic"):
        for p in search.printings_for_name(name):
            cache_image(p["id"])

    r = client.post("/api/momir", json={"mv": 1})
    data = r.get_json()
    assert r.status_code == 200, data
    assert data["card"]["name"] in ("Llanowar Elves", "Elvish Mystic")
    assert data["job"]["status"] in ("queued", "printing", "done")

    assert client.post("/api/momir", json={"mv": 99}).status_code == 400
    assert client.post("/api/momir", json={"mv": 9}).get_json()["error"].startswith("There are no creatures")

    card_id = search.exact_card_id_by_name("Llanowar Elves")
    r = client.post("/api/cards/print", json={"id": card_id, "copies": 500})
    assert r.get_json()["job"]["copies"] == 20  # clamped


def test_search_endpoints(client):
    assert client.get("/api/cards/search?q=sol").get_json()["results"][0]["name"] == "Sol Ring"
    toks = client.get("/api/tokens/search?q=soldier&colors=W").get_json()["results"]
    assert len(toks) == 1 and toks[0]["pt"] == "1/1"


def test_image_endpoint_rejects_bad_ids(client):
    assert client.get("/api/image/..%2F..%2Fetc%2Fpasswd").status_code == 404
    assert client.get("/api/image/not-a-uuid").status_code == 404


def test_wifi_endpoints(client):
    nets = client.get("/api/wifi/scan").get_json()["networks"]
    assert any(n["ssid"] == "HomeNet" for n in nets)
    bad = client.post("/api/wifi/connect", json={"ssid": "HomeNet", "password": "short"})
    assert bad.status_code == 400


def test_setup_slip_wifi_qr_escaping():
    slip = services.setup_slip({
        "hotspot_ssid": "Momir;Vig",
        "hotspot_password": "pa:ss",
        "hotspot_address": "10.42.0.1",
    })
    qr = next(v for k, v in slip if k == "qr")
    assert qr == r"WIFI:T:WPA;S:Momir\;Vig;P:pa\:ss;;"


def test_open_hotspot_is_default_and_slip_has_no_password():
    import config

    assert config.HOTSPOT_PASSWORD == ""
    mgr = wifi.WifiManager(wifi.FakeBackend(), clock=lambda: 0, sleep=lambda s: None)
    status = mgr.status()
    assert status["hotspot_password"] == ""
    slip = services.setup_slip(status)
    assert next(v for k, v in slip if k == "qr") == "WIFI:T:nopass;S:MomirVig-3F2A;P:;;"
    assert not any("Password" in str(v) for _, v in slip)


def test_not_ready_message_explains_sync_state():
    msg = services.database_not_ready_message({"state": "indexing", "done": 50, "total": 200})
    assert "search index" in msg and "25%" in msg
    assert "downloading" in services.database_not_ready_message({"state": "downloading_bulk", "done": 1, "total": 4})
    assert "Wi-Fi" in services.database_not_ready_message({"state": "waiting_for_internet"})


def test_status_reports_database(client):
    s = client.get("/api/status").get_json()
    assert s["database"]["ready"] is True


def test_index_progress_reported(card_db):
    import downloader

    seen = []
    list(downloader.iter_bulk_cards(progress=seen.append))
    assert seen and seen[-1] <= card_db.BULK_JSON.stat().st_size
    assert seen == sorted(seen)
