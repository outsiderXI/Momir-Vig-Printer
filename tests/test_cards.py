import collections
import random

from conftest import SAMPLE_CARDS, write_bulk


def test_iter_bulk_cards_streams_and_falls_back(tmp_path):
    import downloader

    lined = tmp_path / "lined.json"
    pretty = tmp_path / "pretty.json"
    write_bulk(lined, SAMPLE_CARDS[:3], line_delimited=True)
    write_bulk(pretty, SAMPLE_CARDS[:3], line_delimited=False)

    assert [c["id"] for c in downloader.iter_bulk_cards(lined)] == [c["id"] for c in SAMPLE_CARDS[:3]]
    assert [c["id"] for c in downloader.iter_bulk_cards(pretty)] == [c["id"] for c in SAMPLE_CARDS[:3]]


def test_index_built(card_db):
    import downloader

    assert downloader.database_ready()
    assert downloader.database_schema_version() == downloader.SCHEMA_VERSION


def test_momir_pool_uses_front_face_and_excludes_unsets(card_db):
    import search

    pool = search.momir_pool_sizes()
    assert pool[1] == 2  # Llanowar Elves + Elvish Mystic, not one per printing
    assert pool[0] == 1  # Memnite (MV 0 is a legal Momir activation)
    assert pool.get(3) == 1  # Bonecrusher (adventure) yes, Bala Ged (land back) no
    assert pool.get(2) == 1  # Grizzly Bears only: not the creature back face, not the Un-card, not digital


def test_momir_is_uniform_over_distinct_creatures(card_db):
    import search

    random.seed(1)
    counts = collections.Counter(search.random_creature_by_cmc(1)[1] for _ in range(2000))
    # Llanowar Elves has 4 printings, Elvish Mystic 1. Old code: ~80/20.
    assert 0.4 < counts["Llanowar Elves"] / 2000 < 0.6


def test_exact_name_prefers_modern_printing_case_insensitive(card_db):
    import search

    row = search.exact_card_row_by_name("llanowar elves")
    assert row[1] == "Llanowar Elves"
    printings = search.printings_for_name("Llanowar Elves")
    assert len(printings) == 4
    assert printings[0]["id"] == row[0]
    assert printings[-1]["set_code"] == "LEA"  # 1993 frame last


def test_search_returns_distinct_names(card_db):
    import search

    names = [c["name"] for c in search.search_card_candidates("llan")]
    assert names == ["Llanowar Elves"]
    # punctuation in queries must not break FTS
    assert search.search_card_candidates('bonecrusher "giant') != []
    assert search.search_card_candidates("sol-ring")[0]["name"] == "Sol Ring"


def test_tokens(card_db):
    import tokens

    rats = tokens.search_tokens("rats")
    assert len(rats) == 1 and rats[0]["_variant_count"] == 2

    soldiers = tokens.search_tokens("soldier")
    assert len(soldiers) == 2
    red = tokens.search_tokens("soldier", colors="red")
    assert len(red) == 1 and red[0]["colors"] == ["R"]
    assert tokens.search_tokens("soldier", colors="R")[0]["colors"] == ["R"]
    # a filter that matches nothing is ignored
    assert len(tokens.search_tokens("soldier", pt="9/9")) == 2

    treasure = tokens.search_tokens("treasure", colors="colorless")
    assert treasure and tokens.describe_token(treasure[0])["colors"] == "C"


def test_parse_colors():
    from tokens import parse_colors

    assert parse_colors("red green") == {"R", "G"}
    assert parse_colors("WU") == {"W", "U"}
    assert parse_colors("colorless") == set()
    assert parse_colors("") is None


def names(results):
    return [r["name"] for r in results]


def test_exact_name_shows_only_that_card(card_db):
    import search

    assert names(search.search_card_candidates("counterspell")) == ["Counterspell"]
    assert names(search.search_card_candidates("Counterspell"))[0] == "Counterspell"


def test_partial_name_ranks_prefix_matches(card_db):
    import search

    res = names(search.search_card_candidates("counter"))
    assert set(res) == {"Counterspell", "Counterflux", "Countermand", "Counterlash"}
    assert all(r["match"] == "name" for r in search.search_card_candidates("counter"))


def test_word_prefixes_and_accents(card_db):
    import search

    assert names(search.search_card_candidates("light bol")) == ["Lightning Bolt"]
    assert names(search.search_card_candidates("lim dul")) == ["Lim-Dûl's Vault"]


def test_typos_suggest_only_close_names(card_db):
    import search

    # still typing: a normal match, not a typo
    assert search.search_card_candidates("counterspel")[0]["match"] == "name"
    for typo in ("conterspell", "cuonterspell", "countrespell", "counterpsell"):
        res = search.search_card_candidates(typo)
        assert names(res) == ["Counterspell"], (typo, names(res))
        assert res[0]["match"] == "typo"
    assert names(search.search_card_candidates("brainstrom")) == ["Brainstorm"]
    assert names(search.search_card_candidates("lightnig bo")) == ["Lightning Bolt"]
    assert search.search_card_candidates("zzzqqq") == []
