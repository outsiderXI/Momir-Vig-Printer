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


# The exact entry Scryfall returned on 2026-12-04: JSONL only, no download_uri.
REAL_ITEM = {
    "object": "bulk_data", "id": "e2ef41e3-5778-4bc2-af3f-78eca4dd9c23", "type": "default_cards",
    "updated_at": "2026-12-04T10:06:28.551+00:00",
    "uri": "https://api.scryfall.com/bulk-data/e2ef41e3-5778-4bc2-af3f-78eca4dd9c23",
    "name": "Default Cards", "description": "…",
    "jsonl_download_uri": "https://data.scryfall.io/default-cards/default-cards-20261204100628.jsonl.gz",
    "compressed_size": 81361145,
}


def test_meta_jsonl_only(monkeypatch):
    monkeypatch.setattr(downloader.session, "get", fake_get({downloader.SCRYFALL_BULK_URL: Resp({"data": [REAL_ITEM]})}))
    meta = downloader._default_cards_meta()
    assert downloader._download_link(meta) == (REAL_ITEM["jsonl_download_uri"], "jsonl")


class StreamResp:
    def __init__(self, data):
        self.data, self.headers = data, {"content-length": str(len(data))}

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        for i in range(0, len(self.data), chunk_size):
            yield self.data[i:i + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def test_download_and_read_jsonl_gz(monkeypatch, tmp_path):
    import gzip
    import json

    from conftest import SAMPLE_CARDS

    payload = gzip.compress("\n".join(json.dumps(c) for c in SAMPLE_CARDS).encode() + b"\n")
    monkeypatch.setattr(downloader, "BULK_JSONL", tmp_path / "cards.jsonl.gz")
    monkeypatch.setattr(downloader, "BULK_JSON", tmp_path / "cards.json")
    monkeypatch.setattr(downloader, "VERSION_FILE", tmp_path / "version.txt")
    (tmp_path / "cards.json").write_text("[]")  # an old-format file to be cleaned up
    monkeypatch.setattr(downloader.session, "get", lambda url, **kw: StreamResp(payload))

    downloader.download_bulk_database(REAL_ITEM)

    assert (tmp_path / "cards.jsonl.gz").exists()
    assert not (tmp_path / "cards.json").exists()
    assert (tmp_path / "version.txt").read_text() == REAL_ITEM["updated_at"]
    positions = []
    cards = list(downloader.iter_bulk_cards(progress=positions.append))
    assert [c["id"] for c in cards] == [c["id"] for c in SAMPLE_CARDS]
    assert positions[-1] <= (tmp_path / "cards.jsonl.gz").stat().st_size


def test_plain_jsonl(tmp_path):
    import json

    from conftest import SAMPLE_CARDS

    p = tmp_path / "plain.jsonl"
    p.write_text("\n".join(json.dumps(c) for c in SAMPLE_CARDS[:4]) + "\n")
    assert len(list(downloader.iter_bulk_cards(p))) == 4
