"""Card lookups against the local SQLite index."""

import random
import re
import sqlite3
import threading
import time
import unicodedata

from config import DB_FILE, IMAGE_DIR, MOMIR_INCLUDE_UNSETS
from downloader import is_cached

try:
    from rapidfuzz import fuzz, process
except ImportError:  # pragma: no cover - rapidfuzz is in requirements.txt
    fuzz = process = None


# Which printing to use when someone just types a card name.
PREFERRED_PRINTING_ORDER = """
    CASE WHEN lang = 'en' THEN 0 ELSE 1 END,
    CASE WHEN promo = 0 THEN 0 ELSE 1 END,
    CASE WHEN full_art = 0 THEN 0 ELSE 1 END,
    CASE WHEN textless = 0 THEN 0 ELSE 1 END,
    CASE WHEN border_color = 'black' THEN 0 ELSE 1 END,
    CASE WHEN frame = '2015' THEN 0
         WHEN frame = '2003' THEN 1
         WHEN frame = '1997' THEN 2
         ELSE 3
    END,
    CASE WHEN rarity = 'common' THEN 0
         WHEN rarity = 'uncommon' THEN 1
         WHEN rarity = 'rare' THEN 2
         WHEN rarity = 'mythic' THEN 3
         ELSE 4
    END,
    released_at ASC,
    set_code ASC,
    id ASC
"""

CARD_FIELDS = "id, name, cmc, type_line"


def _connect():
    conn = sqlite3.connect(DB_FILE)
    return conn


def _query(sql, params=(), one=False):
    if not DB_FILE.exists():
        return None if one else []
    conn = _connect()
    try:
        cur = conn.execute(sql, params)
        return cur.fetchone() if one else cur.fetchall()
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Momir
# --------------------------------------------------------------------------
def _momir_filter():
    if MOMIR_INCLUDE_UNSETS:
        return "momir_ok = 1"
    return "momir_ok = 1 AND NOT (set_type = 'funny' AND border_color = 'silver')"


def random_creature_by_cmc(cmc):
    """Pick a random creature with this mana value.

    Every distinct creature has the same chance, no matter how many times it
    has been reprinted (picking a random *printing* would make Llanowar Elves
    dozens of times likelier than a creature printed once).
    """
    names = _query(
        f"SELECT DISTINCT name FROM cards WHERE {_momir_filter()} AND cmc = ?",
        (cmc,),
    )
    if not names:
        return None

    name = random.choice(names)[0]
    return exact_card_row_by_name(name)


def momir_pool_sizes():
    rows = _query(
        f"SELECT cmc, COUNT(DISTINCT name) FROM cards WHERE {_momir_filter()} GROUP BY cmc"
    )
    return {cmc: n for cmc, n in rows}


# --------------------------------------------------------------------------
# Lookups
# --------------------------------------------------------------------------
def get_card_details(card_id):
    return _query(f"SELECT {CARD_FIELDS} FROM cards WHERE id = ? LIMIT 1", (card_id,), one=True)


def exact_card_row_by_name(name):
    """Preferred non-token printing for an exact (case-insensitive) name."""
    return _query(
        f"""
        SELECT {CARD_FIELDS}
        FROM cards
        WHERE name = ? COLLATE NOCASE
          AND is_token = 0
        ORDER BY {PREFERRED_PRINTING_ORDER}
        LIMIT 1
        """,
        (name,),
        one=True,
    )


def exact_card_id_by_name(name):
    row = exact_card_row_by_name(name)
    return row[0] if row else None


def printings_for_name(name, limit=60):
    """All printings of a card, preferred first (for the art/set picker)."""
    rows = _query(
        f"""
        SELECT id, name, cmc, type_line, set_code, set_name, released_at
        FROM cards
        WHERE name = ? COLLATE NOCASE AND is_token = 0
        ORDER BY {PREFERRED_PRINTING_ORDER}
        LIMIT ?
        """,
        (name, limit),
    )
    return [
        {
            "id": r[0],
            "name": r[1],
            "cmc": r[2],
            "type_line": r[3],
            "set_code": r[4],
            "set_name": r[5],
            "released_at": r[6],
            "cached": is_cached(r[0]),
        }
        for r in rows
    ]


def _normalize(text):
    """Lowercase, strip accents and punctuation: "Lim-Dûl's Vault" -> "lim dul s vault"."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _fts_query(text):
    words = _normalize(text).split()
    return " ".join(f'"{w}"*' for w in words)


_names_cache = {"mtime": None, "names": [], "norms": []}
_names_lock = threading.Lock()


def _all_card_names():
    """(names, normalized names) of every non-token card, cached per DB file."""
    try:
        mtime = DB_FILE.stat().st_mtime
    except FileNotFoundError:
        return [], []
    with _names_lock:
        if _names_cache["mtime"] != mtime:
            rows = _query("SELECT DISTINCT name FROM cards WHERE is_token = 0")
            names = [r[0] for r in rows]
            _names_cache.update(names=names, norms=[_normalize(n) for n in names], mtime=mtime)
        return _names_cache["names"], _names_cache["norms"]


def _ratio_scores(query, choices, cutoff):
    """{index: score} for choices scoring >= cutoff (0-100, edit-distance based)."""
    if process is not None:
        return {
            idx: score
            for _, score, idx in process.extract(
                query, choices, scorer=fuzz.ratio, score_cutoff=cutoff, limit=50
            )
        }
    # Fallback when rapidfuzz isn't installed: the same Indel similarity that
    # fuzz.ratio computes (2 * longest common subsequence / total length).
    out = {}
    for idx, choice in enumerate(choices):
        total = len(query) + len(choice)
        score = 100.0 * 2 * _lcs_length(query, choice) / total if total else 100.0
        if score >= cutoff:
            out[idx] = score
    return out


def _lcs_length(a, b):
    prev = [0] * (len(b) + 1)
    for ch in a:
        cur = [0]
        for j, other in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if ch == other else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


def _typo_cutoff(query):
    n = len(query)
    if n <= 4:
        return 88
    if n <= 7:
        return 84
    return 80


def _fuzzy_names(text, limit=8):
    """Card names within a few typos of the text.

    Compares against the whole name ("conterspell" -> Counterspell) and
    against the start of the name, for a typo made while still typing
    ("lightnig bo" -> Lightning Bolt). Only names nearly as close as the
    best match are kept, so one typo doesn't produce a page of loose hits.
    """
    query = _normalize(text)
    if len(query) < 3:
        return []
    names, norms = _all_card_names()
    if not names:
        return []

    cutoff = _typo_cutoff(query)
    scores = _ratio_scores(query, norms, cutoff)
    prefixes = [n[: len(query)] for n in norms]
    for idx, score in _ratio_scores(query, prefixes, cutoff + 3).items():
        if len(norms[idx]) > len(query):
            score -= 3  # a whole-name match beats a prefix match
            if score > scores.get(idx, 0):
                scores[idx] = score

    if not scores:
        return []
    best = max(scores.values())
    ranked = sorted(
        (idx for idx, score in scores.items() if score >= best - 6),
        key=lambda i: (-scores[i], len(names[i]), names[i]),
    )
    return [names[i] for i in ranked[:limit]]


def _rank_name(name, query):
    """Exact match first, then names starting with the text, then the rest."""
    norm = _normalize(name)
    if norm == query:
        tier = 0
    elif norm.startswith(query):
        tier = 1
    else:
        tier = 2
    return (tier, len(name), name)


def search_card_candidates(text, limit=20):
    """Card names matching what was typed, each with its preferred printing.

    Every word typed must start a word in the card name ("count spell" finds
    Counterspell). Only if nothing matches is the text treated as a typo,
    and the closest names are returned with ``match = "typo"``.
    """
    query = _normalize(text)
    if not query:
        return []

    names = []
    match = "name"
    fts = _fts_query(text)
    if fts:
        try:
            rows = _query(
                """
                SELECT DISTINCT c.name
                FROM cards_fts f
                JOIN cards c ON c.id = f.id
                WHERE cards_fts MATCH ? AND c.is_token = 0
                LIMIT 500
                """,
                (fts,),
            )
            names = sorted((r[0] for r in rows), key=lambda n: _rank_name(n, query))[:limit]
        except sqlite3.OperationalError:
            names = []

    if not names:
        names = _fuzzy_names(text)
        match = "typo"

    out = []
    for name in names:
        row = exact_card_row_by_name(name)
        if row:
            out.append(row)
    results = _decorate_candidates(out)
    for r in results:
        r["match"] = match
    return results


def _decorate_candidates(rows):
    return [
        {
            "id": card_id,
            "name": name,
            "cmc": cmc,
            "type_line": type_line,
            "cached": is_cached(card_id),
        }
        for card_id, name, cmc, type_line in rows
    ]


def search_card(name):
    exact = exact_card_id_by_name(name)
    if exact:
        return exact

    candidates = search_card_candidates(name, limit=1)
    return candidates[0]["id"] if candidates else None


# --------------------------------------------------------------------------
# Stats
# --------------------------------------------------------------------------
_stats_cache = {"at": 0, "value": None}


def cache_stats(max_age=60):
    """Image cache size. Cached for a minute: walking ~100k files is slow."""
    now = time.time()
    if _stats_cache["value"] is None or now - _stats_cache["at"] > max_age:
        count = 0
        size = 0
        for path in IMAGE_DIR.iterdir():
            if path.suffix in (".png", ".jpg") and ".tmp" not in path.name:
                count += 1
                try:
                    size += path.stat().st_size
                except OSError:
                    pass
        _stats_cache["value"] = {"image_count": count, "image_size_bytes": size}
        _stats_cache["at"] = now
    return dict(_stats_cache["value"])


_count_cache = {"mtime": None, "value": 0}


def card_count():
    """Distinct card names; recomputed only when the database file changes."""
    try:
        mtime = DB_FILE.stat().st_mtime
    except FileNotFoundError:
        return 0
    if _count_cache["mtime"] != mtime:
        try:
            row = _query("SELECT COUNT(DISTINCT name) FROM cards WHERE is_token = 0", one=True)
        except sqlite3.Error:
            row = None
        _count_cache["value"] = row[0] if row else 0
        _count_cache["mtime"] = mtime
    return _count_cache["value"]


def human_size(num_bytes):
    value = float(num_bytes)
    units = ["B", "KB", "MB", "GB", "TB"]
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.1f} {unit}"
        value /= 1024
