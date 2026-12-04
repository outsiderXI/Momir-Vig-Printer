"""
Scryfall data sync: bulk card data, the SQLite search index, the token list
and the thermal-ready image cache.

Everything here is safe to run in a background thread while the web app and
console are serving requests:

* the index is built into a temporary database and swapped in atomically,
  so searches never see half-built tables;
* progress is published through ``SYNC_STATUS`` for the UI to display;
* nothing loads the ~500 MB bulk file into memory at once.
"""

import gzip
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO

import requests
from PIL import Image, ImageEnhance, ImageFilter
from requests.adapters import HTTPAdapter

from config import (
    BULK_JSON,
    BULK_JSONL,
    CACHE_MODE,
    DATA_DIR,
    DB_FILE,
    DOWNLOAD_WORKERS,
    HTTP_USER_AGENT,
    IMAGE_DIR,
    MIN_FREE_DISK_MB,
    PRINTER_MAX_WIDTH,
    SCRYFALL_BULK_URL,
    TOKEN_FILE,
    VERSION_FILE,
)

log = logging.getLogger(__name__)

# Bump whenever the cards table layout changes; an old database is then
# rebuilt from the bulk file already on disk (no download needed).
SCHEMA_VERSION = 2

TOKEN_LAYOUTS = {"token", "double_faced_token", "emblem"}
# Un-set filtering is applied at query time (see search.py) so it can be
# toggled with MOMIR_INCLUDE_UNSETS without rebuilding the index.
NON_MOMIR_SET_TYPES = {"memorabilia", "minigame", "token", "alchemy", "vanguard"}

session = requests.Session()
session.headers.update({"User-Agent": HTTP_USER_AGENT, "Accept": "application/json;q=0.9,*/*;q=0.8"})
_adapter = HTTPAdapter(pool_connections=50, pool_maxsize=50)
session.mount("http://", _adapter)
session.mount("https://", _adapter)


# --------------------------------------------------------------------------
# Progress reporting
# --------------------------------------------------------------------------
class SyncStatus:
    """Thread-safe snapshot of what the background sync is doing."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {
            "state": "idle",
            "message": "Not started",
            "done": 0,
            "total": 0,
            "last_sync": None,
            "error": None,
            "unit": None,
        }

    def update(self, **kwargs):
        if kwargs.get("state") in ("checking", "error", "ready", "offline", "waiting_for_internet"):
            kwargs.setdefault("last_attempt", time.time())
        with self._lock:
            self._data.update(kwargs)
            self._data["updated_at"] = time.time()
        if "message" in kwargs:
            log.info("sync: %s", kwargs["message"])

    def advance(self, n=1):
        with self._lock:
            self._data["done"] += n

    def snapshot(self):
        with self._lock:
            return dict(self._data)


SYNC_STATUS = SyncStatus()


# --------------------------------------------------------------------------
# Image cache paths
# --------------------------------------------------------------------------
def image_path(card_id):
    """Return the cached image for a card, or None.

    New images are stored as PNG (lossless keeps the dither pattern crisp);
    images cached by older versions as .jpg are still used.
    """
    for ext in (".png", ".jpg"):
        path = IMAGE_DIR / f"{card_id}{ext}"
        if path.exists():
            return path
    return None


def is_cached(card_id):
    return image_path(card_id) is not None


# --------------------------------------------------------------------------
# Connectivity
# --------------------------------------------------------------------------
def has_internet(timeout=5):
    try:
        session.head("https://api.scryfall.com", timeout=timeout)
        return True
    except requests.RequestException:
        return False


def free_disk_mb(path=DATA_DIR):
    try:
        return shutil.disk_usage(path).free // (1024 * 1024)
    except OSError:
        return 0


# --------------------------------------------------------------------------
# Bulk data
# --------------------------------------------------------------------------
class SyncError(Exception):
    """A sync problem with a message that makes sense to a player."""


def _get_json(url):
    resp = session.get(url, timeout=30)
    try:
        body = resp.json()
    except ValueError:
        body = None
    if resp.status_code != 200 or not isinstance(body, dict) or body.get("object") == "error":
        details = (body or {}).get("details") if isinstance(body, dict) else None
        raise SyncError(
            f"Scryfall answered {resp.status_code}" + (f": {details}" if details else "")
        )
    return body


def _download_link(meta):
    """(url, format) for a bulk item. Scryfall now publishes gzipped JSON
    Lines (``jsonl_download_uri``); older responses had one big JSON array
    (``download_uri``). Prefer the smaller JSONL file when both exist."""
    if meta.get("jsonl_download_uri"):
        return meta["jsonl_download_uri"], "jsonl"
    if meta.get("download_uri"):
        return meta["download_uri"], "json"
    return None, None


def _default_cards_meta():
    """Scryfall's description of the "Default Cards" bulk file."""
    body = _get_json(SCRYFALL_BULK_URL)
    items = body.get("data") or []
    meta = next((x for x in items if x.get("type") == "default_cards"), None)
    if meta is None:
        raise SyncError("Scryfall's bulk data list has no \"default_cards\" file right now.")

    if _download_link(meta)[0] is None and meta.get("uri"):
        # The list entry has no link; the item's own API object may.
        log.warning("default_cards entry has no download link (fields: %s); fetching %s",
                    sorted(meta), meta["uri"])
        meta = {**meta, **_get_json(meta["uri"])}

    if _download_link(meta)[0] is None:
        log.error("Bulk data entry without a download link: %s", json.dumps(meta)[:2000])
        raise SyncError(
            "Scryfall didn't include a download link for the card data "
            f"(it sent: {', '.join(sorted(meta))})."
        )
    meta.setdefault("updated_at", "")
    return meta


def remote_bulk_version():
    return _default_cards_meta()["updated_at"]


def describe_sync_error(exc):
    """Turn an exception from the sync into a short, readable sentence."""
    if isinstance(exc, SyncError):
        return str(exc)
    if isinstance(exc, requests.ConnectionError):
        return "Couldn't reach Scryfall. Check that the printer is connected to the internet."
    if isinstance(exc, requests.Timeout):
        return "Scryfall took too long to answer."
    if isinstance(exc, requests.HTTPError):
        return f"Download failed: {exc}"
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
        return "The SD card is full."
    return f"{exc.__class__.__name__}: {exc}"


def local_bulk_version():
    if VERSION_FILE.exists():
        return VERSION_FILE.read_text(encoding="utf-8").strip()
    return None


def bulk_file():
    """The card data file on disk (newest format first), or None."""
    for path in (BULK_JSONL, BULK_JSON):
        if path.exists():
            return path
    return None


def download_bulk_database(meta=None):
    meta = meta or _default_cards_meta()
    url, fmt = _download_link(meta)
    target = BULK_JSONL if fmt == "jsonl" else BULK_JSON
    tmp = target.with_name(target.name + ".part")

    with session.get(url, stream=True, timeout=60) as response:
        response.raise_for_status()
        total = int(response.headers.get("content-length", 0)) or int(meta.get("compressed_size") or 0)
        SYNC_STATUS.update(
            state="downloading_bulk",
            message="Downloading card data from Scryfall",
            unit="bytes",
            done=0,
            total=total,
        )
        with tmp.open("wb") as f:
            # iter_content undoes any transport compression; a .gz file
            # stays gzipped and is detected when it is read.
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)
                    SYNC_STATUS.advance(len(chunk))

    tmp.replace(target)
    # Free the space taken by the other format, if an older download exists.
    for other in (BULK_JSONL, BULK_JSON):
        if other != target and other.exists():
            other.unlink()
    # Only record the version once the file is complete, so an interrupted
    # download is retried on the next start instead of being skipped.
    if meta.get("updated_at"):
        VERSION_FILE.write_text(meta["updated_at"], encoding="utf-8")


def _is_gzip(path):
    with path.open("rb") as f:
        return f.read(2) == b"\x1f\x8b"


def iter_bulk_cards(path=None, progress=None):
    """Yield cards from a Scryfall bulk file without loading it all at once.

    Handles JSON Lines (one card per line, optionally gzipped) and the
    older JSON array with one card per line. Anything else falls back to
    json.load. ``progress(bytes_read)`` reports position in the file on disk.
    """
    path = path or bulk_file()
    gzipped = _is_gzip(path)
    with path.open("rb") as raw_file:
        stream = gzip.GzipFile(fileobj=raw_file) if gzipped else raw_file
        streamed_any = False
        for raw in stream:
            line = raw.strip()
            if line in (b"[", b"]", b""):
                continue
            if line.endswith(b","):
                line = line[:-1]
            try:
                card = json.loads(line)
            except json.JSONDecodeError:
                if streamed_any:
                    raise
                break
            streamed_any = True
            if progress is not None:
                progress(raw_file.tell())
            yield card
        else:
            return

    log.warning("Bulk file is not line-delimited; loading it into memory instead.")
    opener = gzip.open if gzipped else open
    with opener(path, "rt", encoding="utf-8") as f:
        yield from json.load(f)


# --------------------------------------------------------------------------
# Card helpers
# --------------------------------------------------------------------------
def _card_image_url(card):
    if "image_uris" in card:
        return card["image_uris"].get("large") or card["image_uris"].get("normal")

    for face in card.get("card_faces", []):
        if "image_uris" in face:
            return face["image_uris"].get("large") or face["image_uris"].get("normal")

    return None


def _front_type_line(card):
    faces = card.get("card_faces") or []
    if faces and faces[0].get("type_line"):
        return faces[0]["type_line"]
    return (card.get("type_line") or "").split(" // ")[0]


def _is_printable_paper_card(card):
    if card.get("digital"):
        return False
    if card.get("games") and "paper" not in card.get("games", []):
        return False
    if card.get("set_type") == "minigame":
        return False
    if card.get("oversized"):
        return False
    return _card_image_url(card) is not None


def _is_momir_eligible(card, is_token, front_type):
    if is_token or "Creature" not in front_type:
        return False
    set_type = card.get("set_type", "")
    if set_type in NON_MOMIR_SET_TYPES:
        return False
    if card.get("layout") in ("art_series", "vanguard", "scheme", "planar"):
        return False
    return True


def _token_record(card, image):
    face = (card.get("card_faces") or [{}])[0]
    return {
        "id": card["id"],
        "name": card["name"],
        "power": card.get("power", face.get("power")),
        "toughness": card.get("toughness", face.get("toughness")),
        "colors": card.get("colors", face.get("colors", [])),
        "type_line": card.get("type_line", ""),
        "oracle_text": card.get("oracle_text", face.get("oracle_text", "")),
        "image": image,
        "set_name": card.get("set_name", ""),
        "set_code": card.get("set", "").upper(),
        "layout": card.get("layout"),
    }


CARD_COLUMNS = (
    "id", "oracle_id", "name", "cmc", "type_line", "front_type_line", "image",
    "is_creature", "is_token", "momir_ok", "layout", "released_at", "set_code",
    "set_name", "set_type", "rarity", "lang", "promo", "border_color", "frame",
    "full_art", "textless",
)


def _create_schema(cur):
    cur.execute(
        """
        CREATE TABLE cards (
            id TEXT PRIMARY KEY,
            oracle_id TEXT,
            name TEXT NOT NULL,
            cmc INTEGER,
            type_line TEXT,
            front_type_line TEXT,
            image TEXT,
            is_creature INTEGER NOT NULL DEFAULT 0,
            is_token INTEGER NOT NULL DEFAULT 0,
            momir_ok INTEGER NOT NULL DEFAULT 0,
            layout TEXT,
            released_at TEXT,
            set_code TEXT,
            set_name TEXT,
            set_type TEXT,
            rarity TEXT,
            lang TEXT,
            promo INTEGER NOT NULL DEFAULT 0,
            border_color TEXT,
            frame TEXT,
            full_art INTEGER NOT NULL DEFAULT 0,
            textless INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    cur.execute("CREATE VIRTUAL TABLE cards_fts USING fts5(name, id UNINDEXED)")
    cur.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")


def build_indexes():
    """Build cards.db and tokens.json in a single streaming pass."""
    SYNC_STATUS.update(
        state="indexing",
        message="Building the card search index",
        unit="bytes",
        done=0,
        total=bulk_file().stat().st_size,
        error=None,
    )

    tmp_db = DB_FILE.with_suffix(".db.building")
    if tmp_db.exists():
        tmp_db.unlink()

    conn = sqlite3.connect(tmp_db)
    cur = conn.cursor()
    _create_schema(cur)

    placeholders = ",".join("?" * len(CARD_COLUMNS))
    insert_sql = f"INSERT OR REPLACE INTO cards ({','.join(CARD_COLUMNS)}) VALUES ({placeholders})"

    batch, fts_batch, tokens = [], [], []
    count = 0

    position = {"bytes": 0}

    def track(n):
        position["bytes"] = n

    for card in iter_bulk_cards(progress=track):
        if not _is_printable_paper_card(card):
            continue

        image = _card_image_url(card)
        layout = card.get("layout")
        is_token = layout in TOKEN_LAYOUTS
        front_type = _front_type_line(card)
        type_line = card.get("type_line") or front_type

        batch.append(
            (
                card["id"],
                card.get("oracle_id") or (card.get("card_faces") or [{}])[0].get("oracle_id"),
                card["name"],
                int(card.get("cmc", 0) or 0),
                type_line,
                front_type,
                image,
                1 if "Creature" in front_type else 0,
                1 if is_token else 0,
                1 if _is_momir_eligible(card, is_token, front_type) else 0,
                layout,
                card.get("released_at"),
                card.get("set", "").upper(),
                card.get("set_name", ""),
                card.get("set_type", ""),
                card.get("rarity", ""),
                card.get("lang", ""),
                1 if card.get("promo") else 0,
                card.get("border_color", ""),
                card.get("frame", ""),
                1 if card.get("full_art") else 0,
                1 if card.get("textless") else 0,
            )
        )
        fts_batch.append((card["name"], card["id"]))
        if is_token:
            tokens.append(_token_record(card, image))

        count += 1
        if len(batch) >= 5000:
            cur.executemany(insert_sql, batch)
            cur.executemany("INSERT INTO cards_fts VALUES (?,?)", fts_batch)
            batch.clear()
            fts_batch.clear()
            SYNC_STATUS.update(done=position["bytes"])

    SYNC_STATUS.update(done=position["bytes"], message="Saving the card search index")
    if batch:
        cur.executemany(insert_sql, batch)
        cur.executemany("INSERT INTO cards_fts VALUES (?,?)", fts_batch)

    cur.execute("CREATE INDEX idx_cards_name ON cards(name)")
    cur.execute("CREATE INDEX idx_cards_momir ON cards(momir_ok, cmc)")
    cur.execute("CREATE INDEX idx_cards_token_name ON cards(is_token, name)")
    cur.execute("INSERT INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    conn.commit()
    conn.close()

    # Atomic swap: readers open a fresh connection per query, so they pick
    # up the new database immediately and never see a half-built one.
    os.replace(tmp_db, DB_FILE)

    tmp_tokens = TOKEN_FILE.with_suffix(".json.building")
    with tmp_tokens.open("w", encoding="utf-8") as f:
        json.dump(tokens, f)
    os.replace(tmp_tokens, TOKEN_FILE)

    SYNC_STATUS.update(message=f"Indexed {count} printable cards and {len(tokens)} tokens")
    return count


def database_schema_version():
    if not DB_FILE.exists():
        return None
    try:
        conn = sqlite3.connect(DB_FILE)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        finally:
            conn.close()
        return int(row[0]) if row else 1
    except sqlite3.Error:
        return 1


def database_ready():
    return database_schema_version() == SCHEMA_VERSION and TOKEN_FILE.exists()


def database_summary():
    """Facts about the local card data for the status page."""
    version = local_bulk_version()
    return {
        "ready": database_ready(),
        "data_version": version,  # Scryfall's updated_at for the data we have
        "has_bulk_file": bulk_file() is not None,
    }


# --------------------------------------------------------------------------
# Images
# --------------------------------------------------------------------------
def _process_and_save_image_bytes(content, path):
    tmp = path.with_name(path.stem + ".tmp" + path.suffix)

    img = Image.open(BytesIO(content)).convert("L")

    scale = PRINTER_MAX_WIDTH / img.width
    w = max(1, int(img.width * scale))
    h = max(1, int(img.height * scale))

    img = img.resize((w, h), Image.LANCZOS)
    # Boost contrast and sharpen so rules text survives thermal printing.
    img = ImageEnhance.Contrast(img).enhance(1.8)
    img = img.filter(ImageFilter.SHARPEN)
    img = img.convert("1", dither=Image.FLOYDSTEINBERG)

    img.save(tmp, format="PNG", optimize=True)
    tmp.replace(path)


def download_card_image(card_id, url):
    existing = image_path(card_id)
    if existing:
        return str(existing)

    path = IMAGE_DIR / f"{card_id}.png"
    r = session.get(url, timeout=30)
    r.raise_for_status()
    _process_and_save_image_bytes(r.content, path)
    return str(path)


def _image_url_for(card_id):
    if not DB_FILE.exists():
        return None
    conn = sqlite3.connect(DB_FILE)
    try:
        row = conn.execute("SELECT image FROM cards WHERE id=?", (card_id,)).fetchone()
    finally:
        conn.close()
    return row[0] if row and row[0] else None


def ensure_card_image(card_id):
    """Return a local image path for a card, downloading it if needed."""
    existing = image_path(card_id)
    if existing:
        return str(existing)

    url = _image_url_for(card_id)
    if not url:
        return None

    try:
        return download_card_image(card_id, url)
    except Exception as e:  # network down, bad image, etc.
        log.warning("Card image download failed for %s: %s", card_id, e)
        return None


def _images_to_cache():
    """(id, url) pairs the current cache mode wants stored locally."""
    if CACHE_MODE == "ondemand":
        where = "is_token = 1"
    elif CACHE_MODE == "momir":
        where = "(momir_ok = 1 OR is_token = 1)"
    else:
        where = "1 = 1"

    conn = sqlite3.connect(DB_FILE)
    try:
        rows = conn.execute(
            f"SELECT id, image FROM cards WHERE {where} AND image IS NOT NULL AND image != '' "
            "ORDER BY is_token DESC, momir_ok DESC"
        ).fetchall()
    finally:
        conn.close()

    # Tokens, then Momir creatures, then everything else: the things people
    # print most become available offline first.
    return [(cid, url) for cid, url in rows if not is_cached(cid)]


def download_missing_images(stop_event=None):
    missing = _images_to_cache()
    total = len(missing)
    if total == 0:
        SYNC_STATUS.update(message="All images for this cache mode are already cached")
        return

    SYNC_STATUS.update(
        state="downloading_images",
        message=f"Saving card images for offline use ({CACHE_MODE} mode)",
        unit="images",
        done=0,
        total=total,
    )

    disk_full = threading.Event()

    def worker(cid, url):
        if (stop_event and stop_event.is_set()) or disk_full.is_set():
            return
        if free_disk_mb() < MIN_FREE_DISK_MB:
            disk_full.set()
            return
        download_card_image(cid, url)

    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
        futures = [pool.submit(worker, cid, url) for cid, url in missing]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as e:
                log.debug("Image download failed: %s", e)
            SYNC_STATUS.advance()

    if disk_full.is_set():
        SYNC_STATUS.update(
            error=f"Stopped caching images: less than {MIN_FREE_DISK_MB} MB disk space left. "
            "Try MOMIR_CACHE_MODE=momir."
        )


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------
def initialize_database(download_images=True, stop_event=None):
    """One full sync pass. Returns True if the local database is usable."""
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)

    if not has_internet():
        if not database_ready() and bulk_file():
            build_indexes()  # (re)build from the card data already on disk
        ready = database_ready()
        SYNC_STATUS.update(
            state="offline" if ready else "waiting_for_internet",
            message="Offline: using the saved card data (it updates when the printer is online)"
            if ready
            else "No card data yet. Connect the printer to Wi-Fi to download it.",
            unit=None,
            done=0,
            total=0,
        )
        return ready

    SYNC_STATUS.update(
        state="checking", message="Checking Scryfall for card updates", error=None, unit=None, done=0, total=0
    )
    meta = _default_cards_meta()
    if not bulk_file() or not meta["updated_at"] or local_bulk_version() != meta["updated_at"]:
        download_bulk_database(meta)
        build_indexes()
    elif not database_ready():
        build_indexes()

    if download_images:
        download_missing_images(stop_event=stop_event)

    SYNC_STATUS.update(
        state="ready", message="Card data is up to date", last_sync=time.time(), unit=None, done=0, total=0
    )
    return True


def sync_forever(stop_event, wake_event=None, interval_hours=24):
    """Background loop: sync when online, retry while offline, re-check daily."""
    while not stop_event.is_set():
        try:
            online_sync = initialize_database(stop_event=stop_event)
            wait = interval_hours * 3600 if online_sync and SYNC_STATUS.snapshot()["state"] == "ready" else 60
        except Exception as e:
            log.exception("Card sync failed")
            error = describe_sync_error(e)
            # Can't update from Scryfall, but card data already on the SD
            # card can still be made printable.
            if not database_ready() and bulk_file():
                try:
                    build_indexes()
                except Exception:
                    log.exception("Building the index from saved card data failed")
            SYNC_STATUS.update(
                state="error",
                message="Card update failed; retrying in 5 minutes",
                error=error,
                unit=None,
                done=0,
                total=0,
            )
            wait = 300

        if wake_event is not None:
            wake_event.wait(wait)
            wake_event.clear()
        else:
            stop_event.wait(wait)
