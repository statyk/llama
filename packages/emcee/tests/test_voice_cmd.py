"""Tests for `emcee voice`: script + voice + broadcast-assemble ONE
delivered package, including `--fresh`'s per-clip re-roll (ported from
llama's `packages/llama/tests/test_voice_cmd.py` fresh cases, adapted to
emcee's single-package call shape -- no selectors, no batch).

Task 9. Shares a basename with llama's own `test_voice_cmd.py`;
`packages/emcee/tests/__init__.py` disambiguates the two, so it must not be
touched or renamed away.
"""

import json
from pathlib import Path

from typer.testing import CliRunner

import emcee.process as process_mod
from emcee.cli import app
from emcee.config import load_config
from emcee.errors import EmceeError

from herder import FakeProvider

from tests.helpers import build_package, no_moves

runner = CliRunner()


def _write_config(root: Path, station_root: Path | None = None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    lines = ['[tts]', 'backend = "fake"', 'voice = "test-voice"', '']
    if station_root is not None:
        lines = ['[station]', f'root = "{station_root}"', ''] + lines
    (root / "config.toml").write_text("\n".join(lines))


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


def _arm_fake_llm(monkeypatch) -> None:
    monkeypatch.setattr(
        process_mod, "provider_for",
        lambda settings, task: FakeProvider(completes=[_good_notes_json()]),
    )


# ---------------------------------------------------------------------------
# voice: one package, single path argument
# ---------------------------------------------------------------------------


def test_voice_processes_a_single_unvoiced_package(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    _arm_fake_llm(monkeypatch)
    pkg_dir = build_package(station, slug="showA", voiced=False)

    result = runner.invoke(app, ["voice", str(pkg_dir)])

    assert result.exit_code == 0, result.output
    assert (pkg_dir / "dj-notes.md").exists()
    assert (pkg_dir / "dj-audio" / "set1-intro.mp3").exists()
    assert (pkg_dir / "dj-audio" / "99-outro.mp3").exists()
    assert (pkg_dir / "broadcast.m3u").exists()
    manifest = json.loads((pkg_dir / "manifest.json").read_text())
    assert manifest["dj_notes"] is not None
    assert manifest["dj_audio"] is not None
    assert f"voiced: {pkg_dir}" in result.output


def test_voice_missing_manifest_raises_emcee_error(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    empty_dir = tmp_path / "not-a-package"
    empty_dir.mkdir()

    result = runner.invoke(app, ["voice", str(empty_dir)])

    assert result.exit_code == 1
    assert isinstance(result.exception, EmceeError)


def test_voice_v2_package_raises_unsupported_and_is_untouched(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    v2_dir = tmp_path / "v2-show"
    v2_dir.mkdir()
    (v2_dir / "manifest.json").write_text(json.dumps({"schema_version": 2}))
    before = (v2_dir / "manifest.json").read_text()

    result = runner.invoke(app, ["voice", str(v2_dir)])

    assert result.exit_code == 1
    assert (v2_dir / "manifest.json").read_text() == before


# ---------------------------------------------------------------------------
# --fresh: per-segment TTS re-roll (delete the named clip so reprocessing
# re-synthesizes only it; the untouched sibling clip's on-disk bytes never
# change because its cached hash key still matches).
# ---------------------------------------------------------------------------


def _fully_voiced_package(tmp_path, station, monkeypatch, slug="showA"):
    """Voice a package for real once (seeds a correct dj-audio/segments.json
    cache), then stamp both clips with identifiable placeholder bytes so a
    later untouched-vs-changed comparison is unambiguous (FakeSpeechProvider
    always returns the same static SILENT_MP3 bytes for every real
    synthesis, so comparing "did this clip's bytes change" only works if we
    first overwrite it with bytes a real re-synth could never reproduce)."""
    _arm_fake_llm(monkeypatch)
    pkg_dir = build_package(station, slug=slug, voiced=False)
    r = runner.invoke(app, ["voice", str(pkg_dir)])
    assert r.exit_code == 0, r.output
    audio_dir = pkg_dir / "dj-audio"
    (audio_dir / "set1-intro.mp3").write_bytes(b"stale-set1-take")
    (audio_dir / "99-outro.mp3").write_bytes(b"stale-99-take")
    return pkg_dir


def test_voice_fresh_rerolls_only_named_clip(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = _fully_voiced_package(tmp_path, station, monkeypatch)
    audio_dir = pkg_dir / "dj-audio"

    _arm_fake_llm(monkeypatch)
    result = runner.invoke(app, ["voice", str(pkg_dir), "--fresh", "set1-intro"])

    assert result.exit_code == 0, result.output
    assert "set1-intro" in result.output
    # named clip re-rendered: no longer the stale placeholder bytes
    assert (audio_dir / "set1-intro.mp3").read_bytes() != b"stale-set1-take"
    # sibling clip untouched: still byte-identical to its stale placeholder
    assert (audio_dir / "99-outro.mp3").read_bytes() == b"stale-99-take"


def test_voice_fresh_multiple_clips_rerolls_both(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = _fully_voiced_package(tmp_path, station, monkeypatch)
    audio_dir = pkg_dir / "dj-audio"

    _arm_fake_llm(monkeypatch)
    result = runner.invoke(
        app, ["voice", str(pkg_dir), "--fresh", "set1-intro", "--fresh", "99-outro"])

    assert result.exit_code == 0, result.output
    assert (audio_dir / "set1-intro.mp3").read_bytes() != b"stale-set1-take"
    assert (audio_dir / "99-outro.mp3").read_bytes() != b"stale-99-take"


def test_voice_fresh_duplicate_stem_is_ok(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = _fully_voiced_package(tmp_path, station, monkeypatch)
    audio_dir = pkg_dir / "dj-audio"

    _arm_fake_llm(monkeypatch)
    result = runner.invoke(
        app, ["voice", str(pkg_dir), "--fresh", "set1-intro", "--fresh", "set1-intro"])

    assert result.exit_code == 0, result.output  # a repeated stem must not double-unlink
    assert (audio_dir / "set1-intro.mp3").read_bytes() != b"stale-set1-take"


def test_voice_fresh_unknown_stem_lists_available_and_deletes_nothing(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = _fully_voiced_package(tmp_path, station, monkeypatch)
    audio_dir = pkg_dir / "dj-audio"

    result = runner.invoke(app, ["voice", str(pkg_dir), "--fresh", "set3-intro"])

    assert result.exit_code == 1
    assert isinstance(result.exception, EmceeError)
    assert "set3-intro" in str(result.exception)
    assert "set1-intro" in str(result.exception) and "99-outro" in str(result.exception)
    # nothing was deleted
    assert (audio_dir / "set1-intro.mp3").read_bytes() == b"stale-set1-take"
    assert (audio_dir / "99-outro.mp3").read_bytes() == b"stale-99-take"


def test_voice_fresh_on_unvoiced_package_errors(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = build_package(station, slug="bare", voiced=False)  # no dj-audio/ at all

    result = runner.invoke(app, ["voice", str(pkg_dir), "--fresh", "set1-intro"])

    assert result.exit_code == 1
    assert isinstance(result.exception, EmceeError)
    assert "no dj audio" in str(result.exception).lower()


# ---------------------------------------------------------------------------
# Stale-ready judgment call: re-voicing an already-"ready" package that
# fails mid-synthesis must degrade the manifest to "pending" (dj_notes/
# dj_audio cleared), not leave it looking "ready" while dj-notes.md has
# already been overwritten with the new (unrecorded) script.
# ---------------------------------------------------------------------------


def test_voice_failure_on_already_ready_package_degrades_manifest_to_pending(tmp_path, monkeypatch):
    from emcee.package_io import Package
    from emcee.station import readiness

    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = _fully_voiced_package(tmp_path, station, monkeypatch)
    pkg = Package(pkg_dir)
    ok_before, _ = readiness(pkg, load_config(), no_moves())
    assert ok_before is True  # sanity: genuinely ready before the failing re-voice

    def flaky_process_package(config, p, speech, force=False, **kwargs):
        raise RuntimeError("synthetic mid-pipeline blowup")

    import emcee.cli as cli_mod
    monkeypatch.setattr(cli_mod, "process_package", flaky_process_package)

    result = runner.invoke(app, ["voice", str(pkg_dir)])

    assert result.exit_code == 1
    manifest = json.loads((pkg_dir / "manifest.json").read_text())
    assert manifest["dj_notes"] is None
    assert manifest["dj_audio"] is None
    ok_after, reasons_after = readiness(pkg, load_config(), no_moves())
    assert ok_after is False  # now honestly "pending", not stale "ready"
    assert reasons_after


# ---------------------------------------------------------------------------
# Fix 1 (whole-branch review, Important): resolve_assignment/speech_for can
# both fail on configuration alone -- no [tts] voice configured, or an
# [assign] default naming a presenter with no TOML file -- with no manifest
# write ever attempted. The pre-clear must run only AFTER both have already
# succeeded, so a config typo alone never takes a genuinely ready package
# off air.
# ---------------------------------------------------------------------------


def _write_config_no_voice(root: Path) -> None:
    """Like _write_config, but deliberately omits [tts] voice -- speech_for
    has nothing to resolve and raises EmceeError."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.toml").write_text('[tts]\nbackend = "fake"\n')


def test_voice_failing_speech_for_leaves_a_ready_package_untouched(tmp_path, monkeypatch):
    from emcee.package_io import Package
    from emcee.station import readiness

    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)  # working config, so the fixture below can actually voice
    pkg_dir = _fully_voiced_package(tmp_path, station, monkeypatch)
    pkg = Package(pkg_dir)
    before_manifest = (pkg_dir / "manifest.json").read_text()
    ok_before, _ = readiness(pkg, load_config(), no_moves())
    assert ok_before is True  # sanity: genuinely ready before the failing re-voice

    # Now reconfigure with a busted [tts] voice, as if a config typo landed.
    _write_config_no_voice(home)

    result = runner.invoke(app, ["voice", str(pkg_dir)])

    assert result.exit_code == 1
    assert "error: " in result.stderr
    # nothing was ever going to be overwritten -- the manifest must come out
    # byte-for-byte untouched, not pre-cleared to dj_notes/dj_audio = None
    assert (pkg_dir / "manifest.json").read_text() == before_manifest
    ok_after, reasons_after = readiness(pkg, load_config(), no_moves())
    assert ok_after is True  # still genuinely ready, not knocked off air
    assert reasons_after == []


def test_voice_failing_resolve_assignment_leaves_a_ready_package_untouched(tmp_path, monkeypatch):
    """The presenter-missing variant: [assign] default names a presenter
    with no TOML file on disk, so resolve_assignment itself raises before
    speech_for is ever reached."""
    from emcee.package_io import Package
    from emcee.station import readiness

    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = _fully_voiced_package(tmp_path, station, monkeypatch)
    pkg = Package(pkg_dir)
    before_manifest = (pkg_dir / "manifest.json").read_text()
    ok_before, _ = readiness(pkg, load_config(), no_moves())
    assert ok_before is True

    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(
        '[tts]\nbackend = "fake"\nvoice = "test-voice"\n\n'
        '[assign]\ndefault = "waldo"\n'
    )

    result = runner.invoke(app, ["voice", str(pkg_dir)])

    assert result.exit_code == 1
    assert "error: " in result.stderr
    assert "waldo" in result.stderr
    assert (pkg_dir / "manifest.json").read_text() == before_manifest
    ok_after, reasons_after = readiness(pkg, load_config(), no_moves())
    assert ok_after is True
    assert reasons_after == []


# ---------------------------------------------------------------------------
# Fix 3 (whole-branch review, Important): voice must not traceback on a
# malformed-but-valid-JSON v3 manifest -- it gets the same broad handling
# `run` has, rendering a clean `error: <slug>: <message>` line and exiting 1.
# ---------------------------------------------------------------------------


def test_voice_malformed_manifest_missing_briefing_key_reports_cleanly(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    _arm_fake_llm(monkeypatch)

    pkg_dir = build_package(station, slug="badbriefing", voiced=False)
    manifest = json.loads((pkg_dir / "manifest.json").read_text())
    del manifest["briefing"]
    (pkg_dir / "manifest.json").write_text(json.dumps(manifest))

    result = runner.invoke(app, ["voice", str(pkg_dir)])

    assert result.exit_code == 1
    # no raw traceback: the KeyError was caught and rendered, not propagated
    assert result.exception is None or not isinstance(result.exception, KeyError)
    assert "error: badbriefing: KeyError: 'briefing'" in result.stderr


# ---------------------------------------------------------------------------
# voice: a bare name (or unique substring) resolves under [station] root
# ---------------------------------------------------------------------------


def test_voice_resolves_a_bare_name_under_station_root(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    monkeypatch.chdir(tmp_path)  # the name must not resolve against cwd
    _write_config(home, station_root=station)
    _arm_fake_llm(monkeypatch)
    pkg_dir = build_package(station, slug="gratefuldead-1973-06-10", voiced=False)
    build_package(station, slug="gratefuldead-1977-05-08", voiced=False)

    result = runner.invoke(app, ["voice", "gratefuldead-1973-06-10"])

    assert result.exit_code == 0, result.output
    assert (pkg_dir / "broadcast.m3u").exists()
    assert not (station / "gratefuldead-1977-05-08" / "broadcast.m3u").exists()


def test_voice_resolves_a_unique_substring(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home, station_root=station)
    _arm_fake_llm(monkeypatch)
    pkg_dir = build_package(station, slug="gratefuldead-1973-06-10", voiced=False)
    build_package(station, slug="gratefuldead-1977-05-08", voiced=False)

    result = runner.invoke(app, ["voice", "1973"])

    assert result.exit_code == 0, result.output
    assert (pkg_dir / "broadcast.m3u").exists()


def test_voice_exact_name_wins_over_substring_ambiguity(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    monkeypatch.chdir(tmp_path)
    _write_config(home, station_root=station)
    _arm_fake_llm(monkeypatch)
    pkg_dir = build_package(station, slug="showA", voiced=False)
    build_package(station, slug="showA-late", voiced=False)

    result = runner.invoke(app, ["voice", "showA"])

    assert result.exit_code == 0, result.output
    assert (pkg_dir / "broadcast.m3u").exists()
    assert not (station / "showA-late" / "broadcast.m3u").exists()


def test_voice_ambiguous_substring_lists_candidates_and_voices_nothing(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home, station_root=station)
    _arm_fake_llm(monkeypatch)
    build_package(station, slug="gratefuldead-1973-06-10", voiced=False)
    build_package(station, slug="gratefuldead-1977-05-08", voiced=False)

    result = runner.invoke(app, ["voice", "gratefuldead"])

    assert result.exit_code == 1
    assert isinstance(result.exception, EmceeError)
    assert "ambiguous" in str(result.exception)
    assert result.exception.details == ["gratefuldead-1973-06-10", "gratefuldead-1977-05-08"]
    assert not list(station.glob("*/broadcast.m3u"))


def test_voice_unknown_name_names_the_station_root(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home, station_root=station)
    build_package(station, slug="showA", voiced=False)

    result = runner.invoke(app, ["voice", "nope"])

    assert result.exit_code == 1
    assert isinstance(result.exception, EmceeError)
    assert str(station) in str(result.exception)


def test_voice_bare_name_skips_dot_dirs(tmp_path, monkeypatch):
    # llama's replace-voiced swap stages a dot-prefixed sibling; it is never a target.
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home, station_root=station)
    _arm_fake_llm(monkeypatch)
    pkg_dir = build_package(station, slug="showA", voiced=False)
    build_package(station, slug=".showA.swap", voiced=False)

    result = runner.invoke(app, ["voice", "show"])

    assert result.exit_code == 0, result.output
    assert (pkg_dir / "broadcast.m3u").exists()


def test_voice_bare_name_without_station_root_says_how_to_fix(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    monkeypatch.chdir(tmp_path)
    _write_config(home)

    result = runner.invoke(app, ["voice", "showA"])

    assert result.exit_code == 1
    assert isinstance(result.exception, EmceeError)
    assert "[station] root" in str(result.exception)


def test_voice_station_root_option_overrides_config(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home, station_root=tmp_path / "elsewhere")
    _arm_fake_llm(monkeypatch)
    pkg_dir = build_package(station, slug="showA", voiced=False)

    result = runner.invoke(app, ["voice", "showA", "--station-root", str(station)])

    assert result.exit_code == 0, result.output
    assert (pkg_dir / "broadcast.m3u").exists()


# ---------------------------------------------------------------------------
# preflight runs before the --fresh unlink, the manifest clear and any LLM
# spend (spec section 2; strict surface 2).
# ---------------------------------------------------------------------------

import pytest

from tests.helpers import process_one
from emcee.package_io import Package
from emcee.tts.fake import FakeSpeechProvider


def _arm_failing_preflight(monkeypatch):
    monkeypatch.setattr(process_mod, "speech_provider_for",
                        lambda config, resolution, *, voice, clone_ref, clone_text:
                        FakeSpeechProvider(preflight_fail=True))


def _forbid_scriptwrite(monkeypatch) -> list:
    scripted: list = []

    def no_llm(settings, task):
        scripted.append(task)
        raise AssertionError("scriptwrite LLM called before preflight passed")

    monkeypatch.setattr(process_mod, "provider_for", no_llm)
    return scripted


def test_failed_preflight_keeps_the_manifest_and_the_fresh_clip(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = _fully_voiced_package(tmp_path, station, monkeypatch)
    manifest_before = (pkg_dir / "manifest.json").read_bytes()
    clip_before = (pkg_dir / "dj-audio" / "set1-intro.mp3").read_bytes()
    scripted = _forbid_scriptwrite(monkeypatch)
    _arm_failing_preflight(monkeypatch)

    result = runner.invoke(app, ["voice", str(pkg_dir), "--fresh", "set1-intro"])

    assert result.exit_code == 1
    assert "armed to fail preflight" in result.stderr
    assert scripted == []
    assert (pkg_dir / "manifest.json").read_bytes() == manifest_before
    assert (pkg_dir / "dj-audio" / "set1-intro.mp3").read_bytes() == clip_before
    assert "re-rolling" not in result.output


def test_process_one_failed_preflight_spends_nothing_and_keeps_the_manifest(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = _fully_voiced_package(tmp_path, station, monkeypatch)
    manifest_before = (pkg_dir / "manifest.json").read_bytes()
    scripted = _forbid_scriptwrite(monkeypatch)
    _arm_failing_preflight(monkeypatch)
    from emcee.config import load_config
    from emcee.tts.provider import SpeechError

    with pytest.raises(SpeechError, match="armed to fail preflight"):
        process_one(load_config(), no_moves(), Package(pkg_dir), False)

    assert scripted == []
    assert (pkg_dir / "manifest.json").read_bytes() == manifest_before


def test_preflight_runs_before_the_unlink_and_the_manifest_clear(tmp_path, monkeypatch):
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = _fully_voiced_package(tmp_path, station, monkeypatch)
    events: list[str] = []
    clip = pkg_dir / "dj-audio" / "set1-intro.mp3"

    class Spy(FakeSpeechProvider):
        def preflight(self):
            events.append("preflight:clip-present" if clip.exists() else "preflight:clip-gone")

    import emcee.cli as cli_mod
    real_rewrite = cli_mod.rewrite_manifest

    def spy_rewrite(pkg, **kw):
        events.append("clear")
        return real_rewrite(pkg, **kw)

    monkeypatch.setattr(process_mod, "speech_provider_for",
                        lambda config, resolution, *, voice, clone_ref, clone_text: Spy())
    monkeypatch.setattr(cli_mod, "rewrite_manifest", spy_rewrite)
    _arm_fake_llm(monkeypatch)

    result = runner.invoke(app, ["voice", str(pkg_dir), "--fresh", "set1-intro"])

    assert result.exit_code == 0, result.output
    assert events[:2] == ["preflight:clip-present", "clear"]
    assert "re-rolling set1-intro" in result.output


def test_failed_preflight_still_closes_the_speech_provider(tmp_path, monkeypatch):
    """preflight sits INSIDE the try/finally: a provider whose preflight
    fails is still closed (moving preflight above the try would leak it)."""
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = _fully_voiced_package(tmp_path, station, monkeypatch)
    closed: list[bool] = []

    class Closing(FakeSpeechProvider):
        def close(self):
            closed.append(True)

    monkeypatch.setattr(process_mod, "speech_provider_for",
                        lambda config, resolution, *, voice, clone_ref, clone_text:
                        Closing(preflight_fail=True))
    _forbid_scriptwrite(monkeypatch)
    from emcee.config import load_config
    from emcee.tts.provider import SpeechError

    with pytest.raises(SpeechError, match="armed to fail preflight"):
        process_one(load_config(), no_moves(), Package(pkg_dir), False)
    assert closed == [True]


# --- awaiting_fix ---------------------------------------------------------


def test_voice_refuses_a_marked_package_before_preflight(tmp_path, monkeypatch):
    from tests.helpers import mark_awaiting_fix
    home = tmp_path / "home"
    station = tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = build_package(station, slug="showA", voiced=False)
    mark_awaiting_fix(pkg_dir)
    before = (pkg_dir / "manifest.json").read_bytes()
    preflights: list = []

    def stub(config, resolution, *, voice, clone_ref, clone_text):
        preflights.append(1)
        raise AssertionError("provider built for a marked package")

    monkeypatch.setattr(process_mod, "speech_provider_for", stub)

    result = runner.invoke(app, ["voice", str(pkg_dir)])

    assert result.exit_code == 1
    assert ("awaiting fix from llama (changed by the held-backlog fixes: titles); "
            "re-deliver from llama first") in result.stderr
    assert preflights == []
    assert (pkg_dir / "manifest.json").read_bytes() == before


def test_voice_refuses_a_malformed_mark(tmp_path, monkeypatch):
    from tests.helpers import mark_awaiting_fix
    home = tmp_path / "home"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home)
    pkg_dir = build_package(tmp_path / "station", slug="showA", voiced=False)
    mark_awaiting_fix(pkg_dir, "yes")

    result = runner.invoke(app, ["voice", str(pkg_dir)])

    assert result.exit_code == 1
    assert "awaiting fix from llama; re-deliver from llama first" in result.stderr


def test_voice_saves_rejected_replies_and_prints_their_paths(tmp_path, monkeypatch):
    home, station = tmp_path / "home", tmp_path / "station"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home, station_root=station)
    monkeypatch.setattr(process_mod, "provider_for",
                        lambda settings, task: FakeProvider(completes=["not json"] * 3))
    build_package(station, slug="badshow", voiced=False)

    result = runner.invoke(app, ["voice", "badshow"])

    assert result.exit_code == 1
    assert "error: badshow: LLM task 'scriptwrite' failed after 3 attempts" in result.stderr
    saved = sorted((home / "llm-failures").iterdir())
    assert len(saved) == 3
    for path in saved:
        assert f": {path}" in result.stderr
        assert "not json" in path.read_text()
