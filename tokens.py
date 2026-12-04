"""Token lookup logic (no UI code; used by both the web app and console)."""

import difflib
import json
import threading

from config import TOKEN_FILE

COLOR_MAP = {
    "white": "W", "w": "W",
    "blue": "U", "u": "U",
    "black": "B", "b": "B",
    "red": "R", "r": "R",
    "green": "G", "g": "G",
}

KEYWORDS = [
    "flying", "trample", "vigilance", "haste", "deathtouch", "lifelink",
    "first strike", "double strike", "menace", "reach", "hexproof",
    "indestructible", "ward", "defender", "prowess",
]

_cache = {"mtime": None, "tokens": []}
_lock = threading.Lock()


def load_tokens():
    """Token list, re-read only when tokens.json changes on disk."""
    try:
        mtime = TOKEN_FILE.stat().st_mtime
    except FileNotFoundError:
        return []
    with _lock:
        if _cache["mtime"] != mtime:
            with TOKEN_FILE.open("r", encoding="utf-8") as f:
                _cache["tokens"] = json.load(f)
            _cache["mtime"] = mtime
        return _cache["tokens"]


def smart_match(tokens, name):
    name = name.lower().strip()
    if not name:
        return []

    exact = [t for t in tokens if t["name"].lower() == name]
    if exact:
        return exact

    exact_token = [t for t in tokens if t["name"].lower() == f"{name} token"]
    if exact_token:
        return exact_token

    # "rats" -> "rat", "elves" -> "elf"
    singulars = {name.rstrip("s"), name[:-3] + "f" if name.endswith("ves") else name}
    plural = [t for t in tokens if t["name"].lower() in singulars]
    if plural:
        return plural

    substring = [t for t in tokens if name in t["name"].lower()]
    if substring:
        return substring

    names = sorted({t["name"] for t in tokens})
    close = set(difflib.get_close_matches(name, names, n=10, cutoff=0.7))
    return [t for t in tokens if t["name"] in close]


def filter_pt(tokens, pt):
    try:
        p, t = [x.strip() for x in pt.split("/")]
    except (AttributeError, ValueError):
        return tokens
    return [c for c in tokens if c.get("power") == p and c.get("toughness") == t]


def parse_colors(text):
    """'red green' / 'RG' / 'colorless' -> set of color letters, or None."""
    text = (text or "").strip().lower()
    if not text:
        return None
    if text in ("c", "colorless", "none"):
        return set()

    words = text.replace(",", " ").split()
    if len(words) == 1 and all(ch in "wubrg" for ch in words[0]) and words[0] not in COLOR_MAP:
        return {ch.upper() for ch in words[0]}

    desired = {COLOR_MAP[w] for w in words if w in COLOR_MAP}
    return desired or None


def filter_color(tokens, text):
    desired = text if isinstance(text, set) else parse_colors(text)
    if desired is None:
        return tokens
    return [t for t in tokens if set(t.get("colors") or []) == desired]


def extract_keywords(card):
    text = card.get("oracle_text", "") or ""
    if not text:
        return "No abilities"

    found = [k for k in KEYWORDS if k in text.lower()]
    if found:
        return ", ".join(found)

    first = text.split("\n")[0]
    return first if len(first) <= 60 else first[:57] + "..."


def token_signature(token):
    return (
        token.get("name", "").strip().lower(),
        token.get("power"),
        token.get("toughness"),
        tuple(sorted(token.get("colors") or [])),
        (token.get("oracle_text") or "").strip().lower(),
    )


def dedupe_token_variants(matches):
    """Collapse art/printing variants of the same functional token."""
    grouped = {}

    for token in matches:
        sig = token_signature(token)
        group = grouped.setdefault(sig, {"token": token, "sets": [], "ids": [], "count": 0})
        set_code = token.get("set_code", "") or "?"
        if set_code not in group["sets"]:
            group["sets"].append(set_code)
        group["ids"].append(token["id"])
        group["count"] += 1

    deduped = []
    for group in grouped.values():
        token = dict(group["token"])
        token["_variant_count"] = group["count"]
        token["_set_codes"] = sorted(group["sets"])
        token["_variant_ids"] = group["ids"]
        deduped.append(token)

    deduped.sort(
        key=lambda t: (
            t.get("name", ""),
            t.get("power") or "",
            t.get("toughness") or "",
            t.get("oracle_text") or "",
        )
    )
    return deduped


def search_tokens(name, pt=None, colors=None, limit=40):
    """Distinct functional tokens matching a name and optional filters.

    Filters that would remove every match are ignored, the same way the
    console prompts behave.
    """
    matches = smart_match(load_tokens(), name)
    if pt:
        filtered = filter_pt(matches, pt)
        if filtered:
            matches = filtered
    if colors:
        filtered = filter_color(matches, colors)
        if filtered:
            matches = filtered
    return dedupe_token_variants(matches)[:limit]


def token_by_id(token_id):
    for token in load_tokens():
        if token["id"] == token_id:
            return token
    return None


def describe_token(token):
    """Small JSON-friendly summary for the UI."""
    pt = None
    if token.get("power") is not None or token.get("toughness") is not None:
        pt = f"{token.get('power', '?')}/{token.get('toughness', '?')}"
    return {
        "id": token["id"],
        "name": token["name"],
        "pt": pt,
        "colors": "".join(token.get("colors") or []) or "C",
        "type_line": token.get("type_line", ""),
        "abilities": extract_keywords(token),
        "oracle_text": token.get("oracle_text", ""),
        "sets": token.get("_set_codes", [token.get("set_code", "")]),
        "variants": token.get("_variant_count", 1),
    }


# --------------------------------------------------------------------------
# Quick-pick presets
# --------------------------------------------------------------------------
PRESETS = [
    {"label": "Treasure", "name": "treasure"},
    {"label": "Clue", "name": "clue"},
    {"label": "Food", "name": "food"},
    {"label": "1/1 Soldier", "name": "soldier", "pt": "1/1", "colors": {"W"}},
    {"label": "2/2 Zombie", "name": "zombie", "pt": "2/2", "colors": {"B"}},
    {"label": "1/1 Spirit · flying", "name": "spirit", "pt": "1/1", "colors": {"W"}, "keyword": "flying"},
    {"label": "1/1 Goblin", "name": "goblin", "pt": "1/1", "colors": {"R"}},
    {"label": "1/1 Saproling", "name": "saproling", "pt": "1/1", "colors": {"G"}},
]

_preset_cache = {"mtime": None, "value": []}


def _resolve_preset(tokens, preset):
    matches = [t for t in tokens if t["name"].lower() == preset["name"]]
    if "pt" in preset:
        matches = filter_pt(matches, preset["pt"])
    if "colors" in preset:
        matches = [t for t in matches if set(t.get("colors") or []) == preset["colors"]]
    if preset.get("keyword"):
        matches = [t for t in matches if preset["keyword"] in (t.get("oracle_text") or "").lower()]
    if not matches:
        return None
    # The plainest, most-printed version: e.g. a vanilla 1/1 Soldier rather
    # than one with an extra ability.
    variants = dedupe_token_variants(matches)
    variants.sort(key=lambda t: (len(t.get("oracle_text") or ""), -t["_variant_count"]))
    return variants[0]


def preset_tokens():
    """[(label, token)] for the quick-pick buttons, skipping any not found."""
    tokens = load_tokens()
    mtime = _cache["mtime"]
    if _preset_cache["mtime"] != mtime or mtime is None:
        resolved = []
        for preset in PRESETS:
            token = _resolve_preset(tokens, preset)
            if token:
                resolved.append((preset["label"], token))
        _preset_cache.update(mtime=mtime, value=resolved)
    return list(_preset_cache["value"])
