import re

import pytest

from llama.prompts import load_prompt

EXPECTED = {
    "interpret": {"query"},
    "score_reviews": {"candidates_json", "soft_preferences", "ts_block"},
    "light_research": {"artist", "date", "venue"},
    "extract_setlist": {"description"},
    "deep_research": {"artist", "date", "venue", "dossier", "setlist"},
    "find_artists": {"query", "max_results", "artist_table", "ts_note"},
    "find_similar_artists": {"query", "max_results", "seed_table", "artist_table", "ts_note"},
    "align_structure": {"tracks", "setlist"},
    "vet_research": {"research"},
    "adjudicate": {"bundle"},
}


@pytest.mark.parametrize("name,placeholders", EXPECTED.items())
def test_prompt_loads_with_placeholders(name, placeholders):
    text = load_prompt(name)
    found = set(re.findall(r"\{\{(\w+)\}\}", text))
    assert found == placeholders
    assert len(text) > 200  # a real prompt, not a stub


def test_vet_research_prompt_excludes_context_mentions():
    text = load_prompt("vet_research")
    assert text.count("Exclude") >= 2  # once for songs, once for dates
    assert "at this show, on this date" in text  # 4d reworded item 1


def test_vet_research_prompt_extracts_set_count():
    text = load_prompt("vet_research")
    assert "asserted_set_count" in text
    assert "encore" in text.lower()  # encores must not count as sets


def test_vet_research_prompt_asks_for_songs_on_this_recording():
    from llama.prompts import load_prompt
    assert "on this recording" in load_prompt("vet_research")
