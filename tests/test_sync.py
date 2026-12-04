import pytest
import requests

import downloader


class Resp:
    def __init__(self, body, status=200):
        self._body, self.status_code = body, status

    def json(self):
        return self._body


def fake_get(routes):
    def get(url, timeout=None, **_):
        return routes[url]
    return get


ITEM = {"object": "bulk_data", "type": "default_cards", "uri": "https://api.scryfall.com/bulk-data/abc",
        "updated_at": "2026-12-04T10:00:00+00:00"}


def test_meta_with_download_uri(monkeypatch):
    item = dict(ITEM, download_uri="https://data.scryfall.io/default.json")
    monkeypatch.setattr(downloader.session, "get", fake_get({downloader.SCRYFALL_BULK_URL: Resp({"data": [item]})}))
    assert downloader._default_cards_meta()["download_uri"].endswith("default.json")


def test_meta_missing_download_uri_falls_back_to_item(monkeypatch):
    monkeypatch.setattr(downloader.session, "get", fake_get({
        downloader.SCRYFALL_BULK_URL: Resp({"data": [ITEM]}),
        ITEM["uri"]: Resp(dict(ITEM, download_uri="https://data.scryfall.io/x.json")),
    }))
    assert downloader._default_cards_meta()["download_uri"] == "https://data.scryfall.io/x.json"


def test_meta_missing_everywhere_gives_readable_error(monkeypatch):
    monkeypatch.setattr(downloader.session, "get", fake_get({
        downloader.SCRYFALL_BULK_URL: Resp({"data": [ITEM]}),
        ITEM["uri"]: Resp(ITEM),
    }))
    with pytest.raises(downloader.SyncError, match="download link"):
        downloader._default_cards_meta()


def test_scryfall_error_object(monkeypatch):
    monkeypatch.setattr(downloader.session, "get", fake_get({
        downloader.SCRYFALL_BULK_URL: Resp({"object": "error", "details": "Too many requests"}, 429),
    }))
    with pytest.raises(downloader.SyncError, match="429: Too many requests"):
        downloader._default_cards_meta()


def test_describe_errors():
    assert "internet" in downloader.describe_sync_error(requests.ConnectionError())
    assert downloader.describe_sync_error(KeyError("download_uri")) == "KeyError: 'download_uri'"
