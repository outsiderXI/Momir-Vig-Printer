"""
Small persistent lists shared by every phone: the current Momir game's
summons and recently printed tokens. Stored as JSON in the data folder so
they survive restarts.
"""

import json
import logging
import os
import threading
import time

from config import DATA_DIR

log = logging.getLogger(__name__)

HISTORY_FILE = DATA_DIR / "history.json"
MAX_GAME_ENTRIES = 200
MAX_RECENT_TOKENS = 8

_lock = threading.Lock()
_state = None


def _load():
    global _state
    if _state is None:
        try:
            _state = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _state = {}
        _state.setdefault("game", [])
        _state.setdefault("game_started", time.time())
        _state.setdefault("recent_tokens", [])
    return _state


def _save():
    tmp = HISTORY_FILE.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(_state), encoding="utf-8")
        os.replace(tmp, HISTORY_FILE)
    except OSError as e:
        log.warning("Couldn't save history: %s", e)


def record_momir(mv, card):
    with _lock:
        state = _load()
        state["game"].insert(0, {
            "mv": mv,
            "id": card["id"],
            "name": card["name"],
            "type_line": card.get("type_line", ""),
            "time": time.time(),
        })
        del state["game"][MAX_GAME_ENTRIES:]
        _save()


def game():
    with _lock:
        state = _load()
        return {"started": state["game_started"], "summons": list(state["game"])}


def new_game():
    with _lock:
        state = _load()
        state["game"] = []
        state["game_started"] = time.time()
        _save()


def record_token(token_id):
    with _lock:
        state = _load()
        recent = [t for t in state["recent_tokens"] if t != token_id]
        recent.insert(0, token_id)
        state["recent_tokens"] = recent[:MAX_RECENT_TOKENS]
        _save()


def recent_tokens():
    with _lock:
        return list(_load()["recent_tokens"])


def reset_for_tests():
    global _state
    with _lock:
        _state = None
        try:
            HISTORY_FILE.unlink()
        except FileNotFoundError:
            pass
