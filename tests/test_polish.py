import pytest
from PIL import Image

import history
import printer
import services
import wifi


@pytest.fixture
def client(card_db):
    import webapp
    from test_webapp import FakeServices

    history.reset_for_tests()
    svc = FakeServices(wifi.FakeBackend(online=True))
    svc.wifi.tick()
    app = webapp.create_app(svc)
    app.testing = True
    return app.test_client()


def cache_all_images():
    import sqlite3

    import config

    for (cid,) in sqlite3.connect(config.DB_FILE).execute("SELECT id FROM cards"):
        path = config.IMAGE_DIR / f"{cid}.png"
        if not path.exists():
            Image.new("1", (40, 56), 1).save(path)


def test_momir_game_history_and_new_game(client):
    cache_all_images()
    for mv in (1, 2, 1):
        assert client.post("/api/momir", json={"mv": mv}).status_code == 200
    h = client.get("/api/momir/history").get_json()
    assert [s["mv"] for s in h["summons"]] == [1, 2, 1]  # newest first
    assert h["summons"][1]["name"] == "Grizzly Bears"

    client.post("/api/momir/new-game", json={})
    assert client.get("/api/momir/history").get_json()["summons"] == []


def test_history_persists_across_restart(card_db):
    history.reset_for_tests()
    history.record_momir(3, {"id": "x", "name": "Bonecrusher Giant // Stomp", "type_line": "Creature"})
    history._state = None  # simulate a restart: reload from disk
    assert history.game()["summons"][0]["name"] == "Bonecrusher Giant // Stomp"


def test_quick_tokens_presets_and_recent(client):
    cache_all_images()
    q = client.get("/api/tokens/quick").get_json()
    labels = {p["label"]: p for p in q["presets"]}
    assert "Treasure" in labels and "1/1 Soldier" in labels
    assert labels["1/1 Soldier"]["colors"] == "W"  # the white one, not the red hasty one
    assert q["recent"] == []

    tid = labels["Treasure"]["id"]
    client.post("/api/tokens/print", json={"id": tid})
    assert [t["id"] for t in client.get("/api/tokens/quick").get_json()["recent"]] == [tid]


class PaperPrinter(printer._LogPrinter):
    def __init__(self, paper):
        self._paper = paper

    def paper_status(self):
        return self._paper


def test_out_of_paper_fails_job_with_clear_message(monkeypatch, tmp_path):
    img = tmp_path / "card.png"
    Image.new("1", (10, 10), 1).save(img)
    q = printer.PrintQueue(retries=3, retry_delay=0)
    opened = []

    def open_out():
        opened.append(1)
        return PaperPrinter(0)

    monkeypatch.setattr(printer, "_open_printer", open_out)
    job = printer.PrintJob("test", images=[img])
    with pytest.raises(printer.PrinterProblem, match="Out of paper"):
        q._execute(job)
    assert len(opened) == 1, "no pointless retries when the paper is out"

    q.check_health()
    s = q.status()
    assert s["online"] is False and s["paper"] == "out" and "paper" in s["message"].lower()

    monkeypatch.setattr(printer, "_open_printer", lambda: PaperPrinter(2))
    q.check_health()
    assert q.status()["online"] is True


def test_unplugged_printer_status(monkeypatch):
    q = printer.PrintQueue()

    def boom():
        raise OSError("USB device not found")

    monkeypatch.setattr(printer, "_open_printer", boom)
    q.check_health()
    s = q.status()
    assert s["online"] is False and "USB" in s["message"]


def test_static_assets_served(client):
    assert client.get("/manifest.webmanifest").status_code == 200
    assert client.get("/static/fonts/Cardo-Bold.woff").status_code == 200
    assert client.get("/favicon.ico").status_code == 200
