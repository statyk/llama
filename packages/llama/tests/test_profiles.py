from pathlib import Path

import pytest

from llama.errors import LlamaError
from llama.models import Criteria, SetlistConstraint
from llama.profiles import Profile, ProfileError, delete_profile, list_profiles, load_profile, save_profile


def test_profile_toml_roundtrip_with_none_fields(tmp_path: Path):
    crit = Criteria(query="sunday dead hour", collection="GratefulDead",
                    date_from="1972-01-01", date_to=None,  # None must survive TOML (dropped + re-defaulted)
                    setlist_constraints=[SetlistConstraint(sequence=["Ripple"])])
    p = Profile(name="sunday-dead-hour", criteria=crit, count=2, human_gate=True)
    path = save_profile(tmp_path, p)
    assert path == tmp_path / "profiles" / "sunday-dead-hour.toml"
    loaded = load_profile(tmp_path, "sunday-dead-hour")
    assert loaded.criteria.collection == "GratefulDead"
    assert loaded.criteria.date_to is None
    assert loaded.criteria.setlist_constraints[0].sequence == ["Ripple"]
    assert loaded.human_gate is True and loaded.count == 2


def test_profile_legacy_voice_key_is_ignored(tmp_path: Path):
    # Profile.voice shipped with the ElevenLabs DJ-voice feature and is gone;
    # a hand-edited profile that still carries it must load (key dropped).
    path = tmp_path / "profiles" / "old.toml"
    path.parent.mkdir(parents=True)
    path.write_text('name = "old"\nvoice = "v-legacy"\n[criteria]\nquery = "q"\n')
    loaded = load_profile(tmp_path, "old")
    assert not hasattr(loaded, "voice")


def test_missing_profile_raises_profile_error(tmp_path: Path):
    with pytest.raises(ProfileError) as exc:
        load_profile(tmp_path, "ghost")
    assert "ghost" in str(exc.value)
    assert isinstance(exc.value, LlamaError)     # CLI boundary prints it cleanly


def test_invalid_toml_raises_profile_error(tmp_path: Path):
    path = tmp_path / "profiles" / "bad.toml"
    path.parent.mkdir(parents=True)
    path.write_text("name = [unclosed")
    with pytest.raises(ProfileError):
        load_profile(tmp_path, "bad")


def test_failed_validation_raises_profile_error(tmp_path: Path):
    path = tmp_path / "profiles" / "half.toml"
    path.parent.mkdir(parents=True)
    path.write_text('name = "half"\n')          # no [criteria] table at all
    with pytest.raises(ProfileError):
        load_profile(tmp_path, "half")


def test_delete_profile_removes_file_and_errors_on_unknown(tmp_path: Path):
    crit = Criteria(query="q")
    path = save_profile(tmp_path, Profile(name="gone", criteria=crit))
    assert path.exists()
    removed = delete_profile(tmp_path, "gone")
    assert removed == path
    assert not path.exists()
    with pytest.raises(ProfileError):
        delete_profile(tmp_path, "gone")


def test_list_profiles_returns_name_and_profile_or_error_string(tmp_path: Path):
    save_profile(tmp_path, Profile(name="a", criteria=Criteria(query="q1")))
    save_profile(tmp_path, Profile(name="b", criteria=Criteria(query="q2")))
    bad = tmp_path / "profiles" / "bad.toml"
    bad.write_text("not valid toml [[[")
    rows = list_profiles(tmp_path)
    assert [n for n, _ in rows] == ["a", "b", "bad"]
    by_name = dict(rows)
    assert isinstance(by_name["a"], Profile) and by_name["a"].criteria.query == "q1"
    assert isinstance(by_name["bad"], str)


# --- additive roster fields -------------------------------------------------

from pydantic import ValidationError  # noqa: E402


def test_new_roster_fields_default_to_todays_behaviour():
    c = Criteria(query="q")
    assert c.exclude_artists == []
    assert c.fixed_roster is False
    assert c.similar_to_pinned is False
    assert c.similar_limit == 6


def test_criteria_rejects_pin_excluded_overlap():
    with pytest.raises(ValidationError) as exc:
        Criteria(query="q", artists=["A"], exclude_artists=["A"])
    assert "'A'" in str(exc.value) and "exclude_artists" in str(exc.value)


def test_criteria_rejects_fixed_without_pins():
    with pytest.raises(ValidationError, match="fixed_roster"):
        Criteria(query="q", fixed_roster=True)


def test_criteria_rejects_similar_with_fixed():
    with pytest.raises(ValidationError, match="similar_to_pinned"):
        Criteria(query="q", artists=["A"], fixed_roster=True, similar_to_pinned=True)


def test_criteria_rejects_similar_without_pins():
    with pytest.raises(ValidationError, match="similar_to_pinned"):
        Criteria(query="q", similar_to_pinned=True)


def test_criteria_rejects_duplicate_pins():
    with pytest.raises(ValidationError, match="'A'"):
        Criteria(query="q", artists=["A", "A"])


def test_criteria_rejects_duplicate_excludes():
    with pytest.raises(ValidationError, match="'A'"):
        Criteria(query="q", exclude_artists=["A", "A"])


def test_similar_limit_bounds():
    for bad in (0, 21):
        with pytest.raises(ValidationError):
            Criteria(query="q", similar_limit=bad)
    for ok in (1, 20):
        assert Criteria(query="q", similar_limit=ok).similar_limit == ok


def test_similar_with_collection_is_allowed():
    c = Criteria(query="q", collection="GratefulDead", artists=["A"], similar_to_pinned=True)
    assert c.similar_to_pinned


def test_save_profile_revalidates_and_writes_nothing(tmp_path: Path):
    c = Criteria(query="q", artists=["A"], similar_to_pinned=True)
    p = Profile(name="p", criteria=c)
    path = save_profile(tmp_path, p)
    before, mtime = path.read_bytes(), path.stat().st_mtime_ns
    bad = p.model_copy(update={"criteria": c.model_copy(update={"artists": []})})
    with pytest.raises(ProfileError):
        save_profile(tmp_path, bad)
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == mtime


def test_load_profile_rejects_unknown_criteria_key(tmp_path: Path):
    path = tmp_path / "profiles" / "t.toml"
    path.parent.mkdir(parents=True)
    path.write_text('name = "t"\n[criteria]\nquery = "q"\nexlude_artists = ["X"]\n')
    with pytest.raises(ProfileError, match=r"criteria\.exlude_artists"):
        load_profile(tmp_path, "t")


def test_load_profile_rejects_unknown_top_level_key(tmp_path: Path):
    path = tmp_path / "profiles" / "t.toml"
    path.parent.mkdir(parents=True)
    path.write_text('name = "t"\nnmae = "x"\n[criteria]\nquery = "q"\n')
    with pytest.raises(ProfileError, match="nmae"):
        load_profile(tmp_path, "t")
