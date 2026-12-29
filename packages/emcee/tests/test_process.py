"""Tests for `emcee.process`: presenter assignment resolution, voice/bed
resolution (`speech_for`), and the `process_package` orchestrator.

Also carries the `interleave_broadcast`/`broadcast_m3u_text` parity tests
ported from llama's `test_manifest.py` (the functions live in `emcee.audio`,
but Task 8's plan groups them here alongside the orchestrator that calls
them).
"""

import json
from pathlib import Path

import pytest
from herder import FakeProvider

from emcee.audio import broadcast_m3u_text, interleave_broadcast, m3u_text
from emcee.config import Assignment, EmceeConfig, TTSConfig
from emcee.errors import EmceeError
from emcee.models import DJClips
from emcee.package_io import Package
from emcee.presenters import Presenter, save_presenter
from emcee.process import (_resolve_bed, ad_hoc_bed, ad_hoc_speech, process_package,
                           resolve_assignment, speech_for)
from emcee.tts.bed import Bed
from emcee.tts.fake import FakeSpeechProvider
from emcee.tts.provider import SpeechError

from tests.helpers import build_package, voicing_for
from tests.mlx_helpers import TEST_MODEL, calibrate_test_model

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _presenter(**overrides) -> Presenter:
    d = dict(id="waldo", name="Waldo", sex="male", voice="waldo-preset",
             character="Laid-back, knowledgeable.")
    d.update(overrides)
    return Presenter(**d)


def _good_notes_json(**overrides) -> str:
    # Matches build_package's default fixture (sets=("1", "2"), encore=True):
    # tracks are Morning Dew/Sugaree (set 1), Jack Straw/China Cat Sunflower
    # (set 2), I Know You Rider (encore) -- all valid mentioned_songs.
    d = {
        "context": "Spring '73 tour",
        "set_intros": {
            "1": "Tonight: the Dead at RFK. Opens with Morning Dew.",
            "2": "China Cat Sunflower leads set two.",
        },
        "outro": "I Know You Rider sends us off. Thanks for listening.",
        "mentioned_songs": ["Morning Dew", "China Cat Sunflower", "I Know You Rider"],
    }
    d.update(overrides)
    return json.dumps(d)


# ---------------------------------------------------------------------------
# resolve_assignment: profile match -> [assign] default -> neutral
# ---------------------------------------------------------------------------


def test_resolve_assignment_matches_profile(tmp_path):
    save_presenter(tmp_path, _presenter(id="casey"))
    config = EmceeConfig(
        root=tmp_path,
        assign={"profiles": {"prime-dead": Assignment(presenter="casey", title="The Primal Dead Hour")}},
    )

    presenter, title = resolve_assignment(config, "prime-dead")

    assert presenter is not None and presenter.id == "casey"
    assert title == "The Primal Dead Hour"


def test_resolve_assignment_falls_back_to_default_when_profile_unmatched(tmp_path):
    save_presenter(tmp_path, _presenter(id="waldo"))
    config = EmceeConfig(root=tmp_path, assign={"default": "waldo"})
    # The profile has no [assign.profiles.*] entry.

    presenter, title = resolve_assignment(config, "some-other-profile")

    assert presenter is not None and presenter.id == "waldo"
    assert title is None


def test_resolve_assignment_falls_back_to_default_when_no_profile_stamped(tmp_path):
    save_presenter(tmp_path, _presenter(id="waldo"))
    config = EmceeConfig(root=tmp_path, assign={"default": "waldo"})

    presenter, title = resolve_assignment(config, None)

    assert presenter is not None and presenter.id == "waldo"
    assert title is None


def test_resolve_assignment_neutral_when_nothing_configured(tmp_path):
    config = EmceeConfig(root=tmp_path)

    presenter, title = resolve_assignment(config, "prime-dead")

    assert presenter is None
    assert title is None


# ---------------------------------------------------------------------------
# speech_for: presenter-owns-its-voice precedence + bed folding
# ---------------------------------------------------------------------------


def _recorder(calls):
    def fake_factory(config, resolution, *, voice, clone_ref, clone_text):
        calls.append((resolution.backend, resolution.presenter, voice, clone_ref, clone_text))
        return "sentinel"
    return fake_factory


def test_speech_for_presenter_voice_wins_and_house_clone_never_bleeds_in(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder(calls))
    presenter = _presenter(voice="presenter-preset")  # voice set, voice_clone None
    config = EmceeConfig(tts=TTSConfig(voice="house-voice", voice_clone="house-clone.wav",
                                       voice_clone_text="house words"))

    speech, bed = speech_for(config, presenter)

    assert speech == "sentinel"
    # house voice_clone and its transcript did NOT bleed in
    assert calls == [("voxtral", "waldo", "presenter-preset", None, None)]
    assert bed is None


def test_speech_for_presenter_voice_clone_and_transcript(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder(calls))
    presenter = _presenter(voice=None, voice_clone="/refs/casey.wav",
                           voice_clone_text="Casey's words.")

    speech_for(EmceeConfig(root=tmp_path), presenter)

    assert calls == [("voxtral", "waldo", None, "/refs/casey.wav", "Casey's words.")]


def test_speech_for_no_presenter_uses_the_house_voice_and_transcript(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder(calls))
    config = EmceeConfig(tts=TTSConfig(voice="house-voice", voice_clone="house-clone.wav",
                                       voice_clone_text="house words"))

    speech_for(config, None)

    assert calls == [("voxtral", None, "house-voice", "house-clone.wav", "house words")]


def test_speech_for_honors_a_presenter_pin(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder(calls))
    config = EmceeConfig(tts=TTSConfig(backend="fake", voice="house-voice"))

    speech_for(config, _presenter(tts="voxtral"))

    assert calls[0][0] == "voxtral"


def test_speech_for_raises_when_no_voice_resolvable_at_all(tmp_path):
    # Match on wording unique to speech_for's own message, not just
    # "[tts] voice" -- speech_provider_for's voxtral branch also raises a
    # SpeechError (an EmceeError subclass) containing "[tts] voice" when no
    # voice is configured, so a looser match/guard-removal mutation would
    # slip past undetected if speech_for's own guard were ever deleted.
    with pytest.raises(EmceeError, match="give the profile a presenter") as exc_info:
        speech_for(EmceeConfig(root=tmp_path), None)
    assert type(exc_info.value) is EmceeError


def test_speech_for_folds_in_presenter_bed(monkeypatch):
    monkeypatch.setattr("emcee.process.speech_provider_for", lambda *a, **k: "sentinel")
    presenter = _presenter(bed="/beds/casey.wav")
    config = EmceeConfig(tts=TTSConfig(voice="house-voice", bed="/beds/house.wav", bed_gain_db=-15.0))

    _, bed = speech_for(config, presenter)

    assert bed == Bed(Path("/beds/casey.wav"), -15.0)  # gain is always the station's


def test_resolve_bed_falls_back_to_house_bed_when_presenter_has_none(tmp_path):
    presenter = _presenter()  # no bed override
    config = EmceeConfig(root=tmp_path, tts=TTSConfig(bed="/beds/house.wav", bed_gain_db=-20.0))
    assert _resolve_bed(config, presenter) == Bed(Path("/beds/house.wav"), -20.0)


def test_resolve_bed_none_when_neither_set(tmp_path):
    assert _resolve_bed(EmceeConfig(root=tmp_path), _presenter()) is None


# ---------------------------------------------------------------------------
# process_package: manifest written LAST -- a mid-pipeline failure must
# leave the manifest byte-for-byte unchanged (no partial "looks ready" state)
# ---------------------------------------------------------------------------


def test_process_package_writes_dj_notes_and_audio_and_manifest_last(tmp_path, monkeypatch):
    monkeypatch.setattr("emcee.process._today", lambda: "2026-10-01")
    monkeypatch.setattr(
        "emcee.process.provider_for",
        lambda settings, task: FakeProvider(completes=[_good_notes_json()]),
    )
    pkg_dir = build_package(tmp_path / "station", voiced=False)
    pkg = Package(pkg_dir)
    config = EmceeConfig(root=tmp_path / "home")

    process_package(config, pkg, FakeSpeechProvider(), voicing=voicing_for(config, pkg))

    assert (pkg_dir / "dj-notes.md").exists()
    assert (pkg_dir / "dj-audio" / "set1-intro.mp3").exists()
    assert (pkg_dir / "dj-audio" / "99-outro.mp3").exists()
    assert (pkg_dir / "broadcast.m3u").exists()
    m = pkg.manifest()
    assert m["dj_notes"]["outro"] == "I Know You Rider sends us off. Thanks for listening."
    assert m["dj_audio"] == {
        "set_intros": {"1": "dj-audio/set1-intro.mp3", "2": "dj-audio/set2-intro.mp3"},
        "outro": "dj-audio/99-outro.mp3",
        "presenter": None,  # house narrator: key present, null
        "profile": None,
        "profile_source": "llama",
        "tts": {"backend": "voxtral", "model": "fake-model", "voice": "fake-voice"},
        "voiced_on": "2026-10-01",
        "voiced_before": None,
        "title": None,
    }


def test_process_package_manifest_unchanged_on_tts_failure_after_script(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "emcee.process.provider_for",
        lambda settings, task: FakeProvider(completes=[_good_notes_json()]),
    )
    pkg_dir = build_package(tmp_path / "station", voiced=False)
    pkg = Package(pkg_dir)
    config = EmceeConfig(root=tmp_path / "home")
    before = pkg.manifest_path.read_text()

    with pytest.raises(SpeechError):
        process_package(config, pkg, FakeSpeechProvider(fail=True),
                        voicing=voicing_for(config, pkg))

    # The manifest is byte-for-byte untouched -- proof the manifest write is
    # genuinely last: the script step ran and wrote dj-notes.md to disk
    # (proving we got PAST write_script), yet the manifest still has neither
    # block, so station.readiness reads this package as still `pending`
    # regardless of the dj-notes.md a failed run left behind.
    assert (pkg_dir / "dj-notes.md").exists()  # script step did run
    after = pkg.manifest_path.read_text()
    assert after == before
    m = json.loads(after)
    assert m.get("dj_notes") is None
    assert m.get("dj_audio") is None
    assert not (pkg_dir / "broadcast.m3u").exists()


def test_process_package_uses_resolved_presenter_for_the_script(tmp_path, monkeypatch):
    captured = {}

    def fake_write_script(pkg, provider, presenter, title):
        captured["presenter"] = presenter
        captured["title"] = title
        from emcee.models import ScriptNotes
        return ScriptNotes.model_validate_json(_good_notes_json())

    monkeypatch.setattr("emcee.process.write_script", fake_write_script)
    monkeypatch.setattr(
        "emcee.process.provider_for",
        lambda settings, task: FakeProvider(completes=[]),  # never called; write_script is patched
    )
    save_presenter(tmp_path / "home", _presenter(id="casey"))
    pkg_dir = build_package(tmp_path / "station", voiced=False, profile="prime-dead")
    pkg = Package(pkg_dir)
    config = EmceeConfig(
        root=tmp_path / "home",
        assign={"profiles": {"prime-dead": Assignment(presenter="casey", title="The Show")}},
    )

    process_package(config, pkg, FakeSpeechProvider(), voicing=voicing_for(config, pkg))

    assert captured["presenter"].id == "casey"
    assert captured["title"] == "The Show"


def _voice_and_read_presenter(tmp_path, monkeypatch, config_kwargs, profile):
    monkeypatch.setattr(
        "emcee.process.provider_for",
        lambda settings, task: FakeProvider(completes=[_good_notes_json()]),
    )
    save_presenter(tmp_path / "home", _presenter(id="casey"))
    pkg = Package(build_package(tmp_path / "station", voiced=False, profile=profile))
    config = EmceeConfig(root=tmp_path / "home", **config_kwargs)
    process_package(config, pkg, FakeSpeechProvider(), voicing=voicing_for(config, pkg))
    return json.loads(pkg.manifest_path.read_text())["dj_audio"]


def test_process_package_records_assigned_presenter(tmp_path, monkeypatch):
    dj_audio = _voice_and_read_presenter(
        tmp_path, monkeypatch,
        {"assign": {"profiles": {"prime-dead": Assignment(presenter="casey", title="T")}}},
        "prime-dead")
    assert dj_audio["presenter"] == "casey"


def test_process_package_records_default_presenter(tmp_path, monkeypatch):
    dj_audio = _voice_and_read_presenter(
        tmp_path, monkeypatch, {"assign": {"default": "casey"}}, "unmatched")
    assert dj_audio["presenter"] == "casey"


def test_voicing_records_the_program_title(tmp_path, monkeypatch):
    dj_audio = _voice_and_read_presenter(
        tmp_path, monkeypatch,
        {"assign": {"profiles": {"bluegrass": Assignment(presenter="casey", title="Gravel & Steel")}}},
        "bluegrass")
    assert dj_audio["title"] == "Gravel & Steel"
    assert list(dj_audio)[-1] == "title"


def test_voicing_by_default_or_house_records_null_title(tmp_path, monkeypatch):
    house = _voice_and_read_presenter(tmp_path / "a", monkeypatch, {}, None)
    default = _voice_and_read_presenter(
        tmp_path / "b", monkeypatch, {"assign": {"default": "casey"}}, "unmatched")
    for block in (house, default):
        assert "title" in block and block["title"] is None
        assert list(block)[-1] == "title"


def test_title_follows_the_effective_profile(tmp_path, monkeypatch):
    from emcee.config import ArtistRule

    dj_audio = _voice_and_read_presenter(
        tmp_path, monkeypatch,
        {"assign": {
            "profiles": {"bluegrass": Assignment(presenter="casey", title="Gravel & Steel")},
            "artists": {"Grateful Dead": ArtistRule(profile="bluegrass")}}},
        "prime-dead")
    assert dj_audio["profile"] == "bluegrass"
    assert dj_audio["title"] == "Gravel & Steel"


def test_process_package_records_null_presenter_for_house(tmp_path, monkeypatch):
    dj_audio = _voice_and_read_presenter(tmp_path, monkeypatch, {}, None)
    assert "presenter" in dj_audio and dj_audio["presenter"] is None


# ---------------------------------------------------------------------------
# broadcast.m3u interleave -- parity with llama's test_manifest.py
# ---------------------------------------------------------------------------


def make_tracks() -> list[dict]:
    return [
        {"index": 1, "set": "1", "title": "Morning Dew", "filename": "01 - Morning Dew.mp3"},
        {"index": 2, "set": "2", "title": "Dark Star", "filename": "02 - Dark Star.mp3"},
        {"index": 3, "set": "encore", "title": "Johnny B. Goode",
         "filename": "03 - Johnny B. Goode.mp3"},
    ]


def make_dj_audio() -> DJClips:
    return DJClips(
        set_intros={"1": "dj-audio/set1-intro.mp3", "2": "dj-audio/set2-intro.mp3"},
        outro="dj-audio/99-outro.mp3",
    )


def test_m3u_text():
    # m3u_text is byte-identical to llama's port and has no src/ caller of
    # its own (only broadcast_m3u_text is used by process_package) but it's
    # part of the faithful manifest.py port range and deserves its own
    # coverage rather than riding along on broadcast_m3u_text's tests.
    text = m3u_text(["01 - Morning Dew.mp3", "02 - Dark Star.mp3"])
    lines = text.splitlines()
    assert lines[0] == "#EXTM3U"
    assert lines[1] == "audio/01 - Morning Dew.mp3"
    assert text.endswith("\n")


def test_interleave_broadcast_slots_leadins_and_outro():
    # Each set's lead-in precedes that set's first track; the encore (no
    # set_intros key) gets none; the outro closes.
    assert interleave_broadcast(make_tracks(), make_dj_audio()) == [
        "dj-audio/set1-intro.mp3",
        "audio/01 - Morning Dew.mp3",
        "dj-audio/set2-intro.mp3",
        "audio/02 - Dark Star.mp3",
        "audio/03 - Johnny B. Goode.mp3",  # encore: plays straight into the outro
        "dj-audio/99-outro.mp3",
    ]


def test_broadcast_m3u_text_wraps_interleaved_paths():
    text = broadcast_m3u_text(make_tracks(), make_dj_audio())
    lines = text.splitlines()
    assert lines[0] == "#EXTM3U"
    assert lines[1] == "dj-audio/set1-intro.mp3"
    assert lines[2] == "audio/01 - Morning Dew.mp3"
    assert lines[-1] == "dj-audio/99-outro.mp3"
    assert text.endswith("\n")


# ---------------------------------------------------------------------------
# Ad-hoc narration (`emcee say`): voice + bed resolution
# ---------------------------------------------------------------------------
# `say` reuses the station's voice and bed configuration but lets the command
# line override either, so an ad-hoc read is not forced through whatever the
# station happens to be set up to broadcast.


def test_ad_hoc_speech_falls_back_to_the_house_voice():
    config = EmceeConfig(tts=TTSConfig(backend="voxtral", voice="house-preset",
                                       api_key="k"))

    speech = ad_hoc_speech(config)

    assert speech.voice == "house-preset"


def test_ad_hoc_speech_prefers_an_explicit_preset_over_the_house_voice():
    config = EmceeConfig(tts=TTSConfig(backend="voxtral", voice="house-preset",
                                       api_key="k"))

    speech = ad_hoc_speech(config, voice="other-preset")

    assert speech.voice == "other-preset"


def test_ad_hoc_speech_clones_the_given_reference_clip(tmp_path):
    ref = tmp_path / "ref.wav"
    ref.write_bytes(b"REFERENCE-AUDIO-BYTES")
    config = EmceeConfig(tts=TTSConfig(backend="voxtral", voice="house-preset",
                                       api_key="k"))

    speech = ad_hoc_speech(config, clone_ref=str(ref))

    # Clone mode ignores the house preset entirely (VoxtralProvider stamps a
    # content-hash voice id for a cloned reference).
    assert speech.voice.startswith("clone:")


def test_ad_hoc_speech_uses_a_presenters_own_voice():
    config = EmceeConfig(tts=TTSConfig(backend="voxtral", voice="house-preset",
                                       api_key="k"))

    speech = ad_hoc_speech(config, presenter=_presenter(voice="waldo-preset"))

    assert speech.voice == "waldo-preset"


def test_ad_hoc_speech_rejects_more_than_one_voice_source(tmp_path):
    config = EmceeConfig(tts=TTSConfig(backend="voxtral", api_key="k"))

    with pytest.raises(EmceeError, match="mutually exclusive"):
        ad_hoc_speech(config, voice="a-preset", presenter=_presenter())


def test_ad_hoc_speech_presenter_routes_through_the_resolver(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder(calls))
    config = EmceeConfig(tts=TTSConfig(backend="fake", voice="house"))

    ad_hoc_speech(config, presenter=_presenter(voice=None, voice_clone="/r.wav",
                                               voice_clone_text="words", tts="voxtral"))

    assert calls == [("voxtral", "waldo", None, "/r.wav", "words")]


def test_ad_hoc_speech_clone_passes_its_transcript_on_the_house_backend(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder(calls))

    ad_hoc_speech(EmceeConfig(), clone_ref="/x.wav", clone_text="spoken words")

    assert calls == [("voxtral", None, None, "/x.wav", "spoken words")]


def test_ad_hoc_speech_preset_has_no_clone(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder(calls))

    ad_hoc_speech(EmceeConfig(), voice="preset-x")

    assert calls == [("voxtral", None, "preset-x", None, None)]


def test_ad_hoc_bed_defaults_to_the_station_bed():
    config = EmceeConfig(tts=TTSConfig(bed="/station/bed.wav", bed_gain_db=-18.0))

    bed = ad_hoc_bed(config, None)

    assert bed == Bed(Path("/station/bed.wav"), -18.0)


def test_ad_hoc_bed_prefers_a_presenters_own_bed():
    config = EmceeConfig(tts=TTSConfig(bed="/station/bed.wav", bed_gain_db=-18.0))

    bed = ad_hoc_bed(config, _presenter(bed="/waldo/bed.wav"))

    # The presenter owns the bed FILE; gain stays station-level, matching
    # `_resolve_bed`.
    assert bed == Bed(Path("/waldo/bed.wav"), -18.0)


def test_ad_hoc_bed_path_overrides_presenter_and_station():
    config = EmceeConfig(tts=TTSConfig(bed="/station/bed.wav", bed_gain_db=-18.0))

    bed = ad_hoc_bed(config, _presenter(bed="/waldo/bed.wav"),
                     bed_path=Path("/cli/bed.wav"))

    assert bed == Bed(Path("/cli/bed.wav"), -18.0)


def test_ad_hoc_bed_no_bed_wins_over_every_other_source():
    config = EmceeConfig(tts=TTSConfig(bed="/station/bed.wav"))

    bed = ad_hoc_bed(config, _presenter(bed="/waldo/bed.wav"),
                     bed_path=Path("/cli/bed.wav"), no_bed=True)

    assert bed is None


def test_ad_hoc_bed_gain_override_replaces_the_station_gain():
    config = EmceeConfig(tts=TTSConfig(bed="/station/bed.wav", bed_gain_db=-18.0))

    bed = ad_hoc_bed(config, None, gain_db=-6.0)

    assert bed == Bed(Path("/station/bed.wav"), -6.0)


def test_ad_hoc_bed_is_none_when_nothing_configures_one():
    assert ad_hoc_bed(EmceeConfig(), None) is None


def test_assignment_for_three_rules_and_labels():
    from emcee.config import AssignConfig, Assignment, EmceeConfig
    from emcee.process import AssignmentView, assignment_for, presenter_label

    cfg = EmceeConfig(assign=AssignConfig(
        default="dflt", profiles={"dead": Assignment(presenter="billyg", title="Host")}))
    hit = assignment_for(cfg, "dead")
    assert hit == AssignmentView("billyg", "Host", "profile")
    assert presenter_label(hit) == "billyg"
    miss = assignment_for(cfg, "phish")
    assert miss == AssignmentView("dflt", None, "default")
    assert presenter_label(miss) == "dflt (default)"
    assert assignment_for(cfg, None).source == "default"
    house = assignment_for(EmceeConfig(), "dead")
    assert house == AssignmentView(None, None, "house")
    assert presenter_label(house) == "house"


from herder import TaskFailed

from emcee.tts.provider import SpeechBlocked

CLEAN_S1 = "China Cat Sunflower leads set two."
BLOCKED_S2 = "The climax comes a little early tonight."
SEG2 = f"{CLEAN_S1} {BLOCKED_S2}"
SET1 = "Tonight: the Dead at RFK. Opens with Morning Dew."


def _arm(monkeypatch, rephrases, notes_json=None):
    """Route provider_for: scriptwrite -> one script, rephrase -> `rephrases`
    queue. Returns (rephrase FakeProvider, list of tasks requested)."""
    script = FakeProvider(completes=[notes_json or _good_notes_json(
        set_intros={"1": SET1, "2": SEG2})])
    rephrase = FakeProvider(completes=[json.dumps({"text": t}) if isinstance(t, str) else t
                                       for t in rephrases])
    requested: list[str] = []

    def fake_provider_for(settings, task):
        requested.append(task)
        return {"scriptwrite": script, "rephrase": rephrase}[task]

    monkeypatch.setattr("emcee.process.provider_for", fake_provider_for)
    return rephrase, requested


def _setup(tmp_path):
    # Unchunked: these tests count whole-segment calls and exercise the
    # whole-passage block, which only exists unchunked. The chunked repair
    # path has its own test (test_chunked_repair_through_process_package).
    pkg = Package(build_package(tmp_path / "station", voiced=False))
    return pkg, EmceeConfig(root=tmp_path / "home", tts=TTSConfig(chunk=False))


def test_blocked_sentence_is_rephrased_and_package_succeeds(tmp_path, monkeypatch):
    revised = f"{CLEAN_S1} The peak arrives a little early tonight."
    rephrase, _ = _arm(monkeypatch, [revised])
    pkg, config = _setup(tmp_path)
    speech = FakeSpeechProvider(block="climax")

    process_package(config, pkg, speech, voicing=voicing_for(config, pkg))

    m = pkg.manifest()
    assert m["dj_notes"]["set_intros"]["2"] == revised
    notes_md = (pkg.dir / "dj-notes.md").read_text()
    assert "The peak arrives" in notes_md and "climax" not in notes_md
    assert speech.calls.count(SET1) == 1          # set 1 rendered once, then cached
    assert revised in speech.calls                # the revision is what was voiced
    assert f'"{BLOCKED_S2}"' in rephrase.calls[0][1]  # the located sentence, quoted, filled `blocked`


def test_force_still_renders_each_clip_once(tmp_path, monkeypatch):
    _arm(monkeypatch, [f"{CLEAN_S1} The peak arrives a little early tonight."])
    pkg, config = _setup(tmp_path)
    speech = FakeSpeechProvider(block="climax")

    process_package(config, pkg, speech, force=True, voicing=voicing_for(config, pkg))

    assert speech.calls.count(SET1) == 1


def test_reblocked_twice_raises_and_manifest_untouched(tmp_path, monkeypatch):
    rephrase, _ = _arm(monkeypatch, [f"{CLEAN_S1} The climax lands early tonight.",
                                     f"{CLEAN_S1} The climax hits early tonight."])
    pkg, config = _setup(tmp_path)
    before = pkg.manifest_path.read_text()

    with pytest.raises(EmceeError) as ei:
        process_package(config, pkg, FakeSpeechProvider(block="climax"),
                        voicing=voicing_for(config, pkg))

    assert "set2-intro" in str(ei.value) and "sexual" in str(ei.value)
    assert any("also blocked" in d for d in ei.value.details)
    assert "also blocked" in rephrase.calls[1][1]
    assert pkg.manifest_path.read_text() == before


def test_guard_failing_rephrase_is_never_voiced(tmp_path, monkeypatch):
    bad = f"{CLEAN_S1} All three sets peak early tonight."   # guard: 3 sets vs 2
    good = f"{CLEAN_S1} The peak arrives a little early tonight."
    rephrase, _ = _arm(monkeypatch, [bad, good])
    pkg, config = _setup(tmp_path)
    speech = FakeSpeechProvider(block="climax")

    process_package(config, pkg, speech, voicing=voicing_for(config, pkg))

    assert not any("three sets" in c for c in speech.calls)
    assert "claim 3 sets" in rephrase.calls[1][1]
    assert "The peak arrives" in (pkg.dir / "dj-notes.md").read_text()
    assert pkg.manifest()["dj_notes"]["set_intros"]["2"] == good


def test_unchanged_rephrase_consumes_an_attempt(tmp_path, monkeypatch):
    good = f"{CLEAN_S1} The peak arrives a little early tonight."
    rephrase, _ = _arm(monkeypatch, [SEG2, good])
    pkg, config = _setup(tmp_path)

    process_package(config, pkg, FakeSpeechProvider(block="climax"),
                    voicing=voicing_for(config, pkg))

    assert "unchanged" in rephrase.calls[1][1]
    assert pkg.manifest()["dj_notes"]["set_intros"]["2"] == good


def test_whole_passage_block_is_not_rephrased(tmp_path, monkeypatch):
    rephrase, requested = _arm(monkeypatch, [])
    pkg, config = _setup(tmp_path)
    before = pkg.manifest_path.read_text()

    with pytest.raises(SpeechBlocked) as ei:
        process_package(config, pkg, FakeSpeechProvider(block="two. The climax"),
                        voicing=voicing_for(config, pkg))

    assert ei.value.whole_passage is True and ei.value.segment == "set2-intro"
    assert "rephrase" not in requested and rephrase.calls == []
    assert pkg.manifest_path.read_text() == before


def test_containment_failing_rephrase_is_never_voiced(tmp_path, monkeypatch):
    rejected = "Jack Straw arrives a little early tonight."
    bad = f"{CLEAN_S1} {rejected}"   # names a track the segment did not; script_guard can't see it
    good = f"{CLEAN_S1} The peak arrives a little early tonight."
    rephrase, _ = _arm(monkeypatch, [bad, good])
    pkg, config = _setup(tmp_path)
    speech = FakeSpeechProvider(block="climax")

    process_package(config, pkg, speech, voicing=voicing_for(config, pkg))

    assert not any("Jack Straw" in c for c in speech.calls)
    second_prompt = rephrase.calls[1][1]
    assert "names a track the original did not: Jack Straw" in second_prompt
    # Attempt 2 rephrases the ADOPTED text, never the rejected candidate.
    assert SEG2 in second_prompt and rejected not in second_prompt
    assert pkg.manifest()["dj_notes"]["set_intros"]["2"] == good


def test_two_blocked_segments_each_get_their_own_budget(tmp_path, monkeypatch):
    outro = "I Know You Rider sends us off. The climax of the night was early."
    notes = _good_notes_json(set_intros={"1": SET1, "2": SEG2}, outro=outro)
    bad2 = f"{CLEAN_S1} All three sets peak early tonight."   # guard rejects: attempt 1
    rev2 = f"{CLEAN_S1} The peak arrives a little early tonight."
    rev_outro = "I Know You Rider sends us off. The peak of the night came early."
    # Three attempts in all (two for set 2, one for the outro): a single
    # package-wide budget of 2 would raise on the outro.
    _arm(monkeypatch, [bad2, rev2, rev_outro], notes_json=notes)
    pkg, config = _setup(tmp_path)

    process_package(config, pkg, FakeSpeechProvider(block="climax"),
                    voicing=voicing_for(config, pkg))

    m = pkg.manifest()
    assert m["dj_notes"]["set_intros"]["2"] == rev2
    assert m["dj_notes"]["outro"] == rev_outro


def test_rephrase_llm_failure_leaves_manifest_untouched(tmp_path, monkeypatch):
    script = FakeProvider(completes=[_good_notes_json(set_intros={"1": SET1, "2": SEG2})])
    rephrase = FakeProvider(completes=["not json", "still not json", "nope"])
    monkeypatch.setattr("emcee.process.provider_for",
                        lambda settings, task: {"scriptwrite": script, "rephrase": rephrase}[task])
    pkg, config = _setup(tmp_path)
    before = pkg.manifest_path.read_text()

    with pytest.raises(EmceeError) as ei:
        process_package(config, pkg, FakeSpeechProvider(block="climax"),
                        voicing=voicing_for(config, pkg))

    assert "set2-intro" in str(ei.value) and "rephrase task failed" in str(ei.value)
    assert isinstance(ei.value.__cause__, TaskFailed)
    assert any(BLOCKED_S2 in d for d in ei.value.details)
    assert pkg.manifest_path.read_text() == before


def test_chunked_repair_through_process_package(tmp_path, monkeypatch, capsys):
    revised = f"{CLEAN_S1} The peak arrives a little early tonight."
    _, requested = _arm(monkeypatch, [revised])
    pkg, _ = _setup(tmp_path)
    config = EmceeConfig(root=tmp_path / "home", tts=TTSConfig(chunk=True))

    process_package(config, pkg, FakeSpeechProvider(block="climax"), force=True,
                    voicing=voicing_for(config, pkg))

    out = capsys.readouterr().out
    assert "rephrased" in out and "blocked:" in out and "revised:" in out
    assert f'blocked: "{BLOCKED_S2}"' in out   # the one refused sentence, not the chunk
    assert pkg.manifest()["dj_notes"]["set_intros"]["2"] == revised
    assert requested.count("rephrase") == 1


def test_chunked_reblocked_twice_raises_and_names_the_sentence(tmp_path, monkeypatch):
    rephrase, _ = _arm(monkeypatch, [f"{CLEAN_S1} The climax lands early tonight.",
                                     f"{CLEAN_S1} The climax hits early tonight."])
    pkg, _ = _setup(tmp_path)
    config = EmceeConfig(root=tmp_path / "home", tts=TTSConfig(chunk=True))
    before = pkg.manifest_path.read_text()

    with pytest.raises(EmceeError) as ei:
        process_package(config, pkg, FakeSpeechProvider(block="climax"),
                        voicing=voicing_for(config, pkg))

    assert "set2-intro" in str(ei.value)
    assert "also blocked" in rephrase.calls[1][1]
    assert '"The climax lands early tonight."' in rephrase.calls[1][1]
    feedback = rephrase.calls[1][1].split("also blocked", 1)[1].splitlines()[0]
    assert CLEAN_S1 not in feedback   # the sentence, not the segment or chunk
    assert pkg.manifest_path.read_text() == before


def test_chunked_cross_sentence_block_needs_no_rephrase(tmp_path, monkeypatch):
    _, requested = _arm(monkeypatch, [])
    pkg, _ = _setup(tmp_path)
    config = EmceeConfig(root=tmp_path / "home", tts=TTSConfig(chunk=True))

    process_package(config, pkg, FakeSpeechProvider(block="two. The climax"),
                    voicing=voicing_for(config, pkg))

    assert pkg.manifest()["dj_notes"]["set_intros"]["2"] == SEG2
    assert "rephrase" not in requested
    assert (pkg.dir / "dj-audio" / "set2-intro.mp3").exists()


# ---------------------------------------------------------------------------
# emcee say --tts / --tts-model
# ---------------------------------------------------------------------------

def _res_recorder(calls):
    def fake_factory(config, resolution, *, voice, clone_ref, clone_text):
        calls.append((resolution.backend, resolution.model, voice, clone_ref, clone_text))
        return "sentinel"
    return fake_factory


def test_tts_override_reaches_the_provider_for_a_presenter_clone(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _res_recorder(calls))
    calibrate_test_model(monkeypatch)
    config = EmceeConfig(tts=TTSConfig(backend="voxtral", voice="house"))
    host = _presenter(voice=None, voice_clone="/r.wav", voice_clone_text="words", tts="voxtral")

    ad_hoc_speech(config, presenter=host, tts="mlx_audio", tts_model=TEST_MODEL)

    assert calls == [("mlx_audio", TEST_MODEL, None, "/r.wav", "words")]


def test_tts_override_bypasses_the_unpinned_presenter_under_mlx_house_error(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _res_recorder(calls))
    config = EmceeConfig(tts=TTSConfig(backend="mlx_audio"))
    host = _presenter(voice=None, voice_clone="/r.wav", voice_clone_text="words")
    ad_hoc_speech(config, presenter=host, tts="voxtral")
    assert calls[0][0] == "voxtral"


def test_tts_override_uses_the_presenters_tts_model_by_default(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _res_recorder(calls))
    calibrate_test_model(monkeypatch)
    host = _presenter(voice=None, voice_clone="/r.wav", voice_clone_text="words",
                      tts="mlx_audio", tts_model=TEST_MODEL)
    ad_hoc_speech(EmceeConfig(), presenter=host, tts="mlx_audio")
    assert calls[0][:2] == ("mlx_audio", TEST_MODEL)


def test_tts_override_reaches_the_provider_for_clone(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _res_recorder(calls))
    calibrate_test_model(monkeypatch)
    ad_hoc_speech(EmceeConfig(), clone_ref="/x.wav", clone_text="spoken", tts="mlx_audio",
                  tts_model=TEST_MODEL)
    assert calls == [("mlx_audio", TEST_MODEL, None, "/x.wav", "spoken")]


def test_tts_override_reaches_the_provider_for_voice(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _res_recorder(calls))
    ad_hoc_speech(EmceeConfig(), voice="el-voice", tts="elevenlabs")
    assert calls[0][0] == "elevenlabs" and calls[0][2] == "el-voice"


@pytest.mark.parametrize("kwargs, message", [
    (dict(clone_ref="/x.wav", clone_text="t", tts="elevenlabs"), "cannot be voiced on elevenlabs"),
    (dict(clone_ref="/x.wav", tts="mlx_audio"), "needs the clip's transcript"),
    (dict(voice="p", tts="mlx_audio"), "clone-only"),
    (dict(tts="mlx_audio"), "mlx_audio is clone-only"),
    (dict(presenter=_presenter(), tts="mlx_audio"), "mlx_audio is clone-only"),
    (dict(presenter=_presenter(), tts="elevenlabs"), "use --voice instead of --presenter"),
    (dict(tts="elevenlabs"), "use --voice to name one for elevenlabs"),
    (dict(clone_ref="/x.wav", clone_text="t", tts="mlx_audio", tts_model="nope"),
     "not calibrated"),
    (dict(tts_model="m"), "--tts-model needs --tts mlx_audio"),
    (dict(tts="voxtral", tts_model="m"), "--tts-model needs --tts mlx_audio"),
])
def test_tts_override_refusals(monkeypatch, kwargs, message):
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder([]))
    calibrate_test_model(monkeypatch)
    config = EmceeConfig(tts=TTSConfig(backend="voxtral", voice="house"))
    with pytest.raises(EmceeError, match=message):
        ad_hoc_speech(config, **kwargs)


def test_no_tts_flag_resolution_is_unchanged(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _res_recorder(calls))
    ad_hoc_speech(EmceeConfig(), voice="preset-x")
    assert [(c[0], c[2], c[3], c[4]) for c in calls] == [("voxtral", "preset-x", None, None)]


def test_tts_override_mlx_with_no_house_clip_is_refused(monkeypatch):
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder([]))
    with pytest.raises(EmceeError, match="needs a reference clip"):
        ad_hoc_speech(EmceeConfig(tts=TTSConfig(backend="voxtral")), tts="mlx_audio")


def test_unpinned_preset_presenter_under_an_mlx_house_is_a_preset_of_unknown_backend(monkeypatch):
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder([]))
    config = EmceeConfig(tts=TTSConfig(backend="mlx_audio"))
    with pytest.raises(EmceeError) as exc:
        ad_hoc_speech(config, presenter=_presenter(), tts="voxtral")
    assert "preset voice of unknown backend" in str(exc.value)
    assert "preset voice for mlx_audio" not in str(exc.value)


def test_a_presenter_clone_cannot_go_to_elevenlabs(monkeypatch):
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder([]))
    host = _presenter(voice=None, voice_clone="/r.wav", voice_clone_text="words", tts="voxtral")
    with pytest.raises(EmceeError, match="presenter 'waldo'.*cannot be voiced on elevenlabs"):
        ad_hoc_speech(EmceeConfig(), presenter=host, tts="elevenlabs")


def test_a_presenter_clip_without_a_transcript_cannot_go_to_mlx_audio(monkeypatch):
    monkeypatch.setattr("emcee.process.speech_provider_for", _recorder([]))
    calibrate_test_model(monkeypatch)
    host = _presenter(voice=None, voice_clone="/r.wav", tts="voxtral")
    with pytest.raises(EmceeError, match="needs the clip's transcript"):
        ad_hoc_speech(EmceeConfig(), presenter=host, tts="mlx_audio", tts_model=TEST_MODEL)


def test_a_house_clone_goes_to_mlx_audio_and_not_to_elevenlabs(monkeypatch):
    calls = []
    monkeypatch.setattr("emcee.process.speech_provider_for", _res_recorder(calls))
    calibrate_test_model(monkeypatch)
    house = TTSConfig(backend="voxtral", voice_clone="/house.wav", voice_clone_text="house words")
    ad_hoc_speech(EmceeConfig(tts=house), tts="mlx_audio", tts_model=TEST_MODEL)
    assert calls == [("mlx_audio", TEST_MODEL, None, "/house.wav", "house words")]
    with pytest.raises(EmceeError, match="the house.*cannot be voiced on elevenlabs"):
        ad_hoc_speech(EmceeConfig(tts=house), tts="elevenlabs")


def test_a_failed_rephrase_task_names_its_saved_replies_before_the_hint(tmp_path):
    from herder import FakeProvider
    from herder.failures import set_capture_dir
    from emcee.models import ScriptNotes
    from emcee.process import _repair
    from emcee.tts.provider import SpeechBlocked
    blocked = SpeechBlocked("voxtral", text="Refused.", categories=[])
    blocked.segment = "set1-intro"
    set_capture_dir(tmp_path / "cap", replies=True)
    with pytest.raises(EmceeError, match="rephrase task failed") as exc:
        _repair(ScriptNotes(set_intros={"1": "Refused."}, outro="Bye."), blocked,
                {"briefing": {"narration": "full"}, "tracks": []},
                FakeProvider(completes=["not json"] * 3), {}, {}, set(), "HINT")
    saved = list((tmp_path / "cap").iterdir())
    assert len(saved) == 3
    assert all(any(str(p) in line for line in exc.value.details) for p in saved)
    assert exc.value.details[-1] == "HINT"
