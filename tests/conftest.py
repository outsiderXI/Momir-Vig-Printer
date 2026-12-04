import json
import os
import sys
import tempfile
from pathlib import Path

# Configure before any app module imports config.
_DATA = tempfile.mkdtemp(prefix="momir-test-")
os.environ["MOMIR_DATA_DIR"] = _DATA
os.environ["MOMIR_PRINTER"] = "dummy"
os.environ["MOMIR_WIFI_BACKEND"] = "fake"

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402


def make_card(name, cmc=1, type_line="Creature — Elf", layout="normal", set_code="tst", **extra):
    card = {
        "id": extra.pop("id", f"{abs(hash((name, set_code, layout, extra.get('released_at')))) % 10**12:012d}"),
        "oracle_id": f"oracle-{name}",
        "name": name,
        "cmc": cmc,
        "type_line": type_line,
        "layout": layout,
        "set": set_code,
        "set_name": f"Set {set_code.upper()}",
        "set_type": "expansion",
        "lang": "en",
        "border_color": "black",
        "frame": "2015",
        "rarity": "common",
        "released_at": "2020-01-01",
        "games": ["paper"],
        "image_uris": {"large": f"https://img.example/{name}.jpg"},
    }
    card.update(extra)
    # Real Scryfall ids are UUIDs; keep the fake ones UUID-shaped too.
    raw = card["id"].rjust(32, "0")[-32:]
    card["id"] = f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"
    return card


SAMPLE_CARDS = [
    make_card("Llanowar Elves", 1, set_code="m19"),
    make_card("Llanowar Elves", 1, set_code="dom", released_at="2018-04-27"),
    make_card("Llanowar Elves", 1, set_code="m12", released_at="2011-07-15"),
    make_card("Llanowar Elves", 1, set_code="lea", released_at="1993-08-05", frame="1993"),
    make_card("Elvish Mystic", 1, set_code="m14"),
    make_card("Sol Ring", 1, "Artifact", set_code="c21"),
    make_card("Grizzly Bears", 2, "Creature — Bear", set_code="lea"),
    make_card("Memnite", 0, "Artifact Creature — Construct", set_code="som"),
    # Back face is a creature, front is not -> not a Momir creature.
    make_card(
        "Bala Ged Recovery // Bala Ged Sanctuary", 3, "Sorcery // Land", layout="modal_dfc", set_code="znr",
        card_faces=[{"type_line": "Sorcery", "oracle_id": "x"}, {"type_line": "Land"}],
    ),
    make_card(
        "Fake Spell // Fake Beast", 2, "Instant // Creature — Beast", layout="modal_dfc", set_code="znr",
        card_faces=[{"type_line": "Instant"}, {"type_line": "Creature — Beast"}],
    ),
    # Adventure: front is the creature.
    make_card("Bonecrusher Giant // Stomp", 3, "Creature — Giant // Instant — Adventure", layout="adventure",
              set_code="eld", card_faces=[{"type_line": "Creature — Giant"}, {"type_line": "Instant — Adventure"}]),
    # Silver-bordered Un-card.
    make_card("Wacky Goblin", 2, "Creature — Goblin", set_code="ust", set_type="funny", border_color="silver"),
    # Digital-only: excluded entirely.
    make_card("Arena Thing", 2, "Creature — Bot", set_code="ymid", digital=True, games=["arena"]),
    # Search ranking / typo tests (non-creatures, so the Momir pool is unchanged)
    make_card("Counterspell", 2, "Instant", set_code="mh2"),
    make_card("Counterflux", 3, "Instant", set_code="rtr"),
    make_card("Countermand", 4, "Instant", set_code="ths"),
    make_card("Counterlash", 6, "Instant", set_code="bok"),
    make_card("Lightning Bolt", 1, "Instant", set_code="m10"),
    make_card("Brainstorm", 1, "Instant", set_code="ice"),
    make_card("Lim-Dûl's Vault", 2, "Instant", set_code="all"),
    # Tokens
    make_card("Rat", 0, "Token Creature — Rat", layout="token", set_code="tm21", power="1", toughness="1", colors=["B"]),
    make_card("Rat", 0, "Token Creature — Rat", layout="token", set_code="twoe", power="1", toughness="1", colors=["B"]),
    make_card("Soldier", 0, "Token Creature — Soldier", layout="token", set_code="tm21", power="1", toughness="1", colors=["W"]),
    make_card("Soldier", 0, "Token Creature — Soldier", layout="token", set_code="tdom", power="1", toughness="1",
              colors=["R"], oracle_text="Haste"),
    make_card("Treasure", 0, "Token Artifact — Treasure", layout="token", set_code="tm21", colors=[],
              oracle_text="{T}, Sacrifice this artifact: Add one mana of any color."),
]


def write_bulk(path, cards, line_delimited=True):
    with open(path, "w", encoding="utf-8") as f:
        if line_delimited:
            f.write("[\n")
            f.write(",\n".join(json.dumps(c) for c in cards))
            f.write("\n]\n")
        else:
            json.dump(cards, f, indent=2)


@pytest.fixture(scope="session")
def card_db():
    import config
    import downloader

    write_bulk(config.BULK_JSON, SAMPLE_CARDS)
    downloader.build_indexes()
    return config
