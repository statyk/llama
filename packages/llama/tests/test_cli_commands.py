import json
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

import llama.cli as cli
from conftest import cli_invoke
from llama.config import DEFAULT_CONFIG_TOML
from llama.ledger import Ledger
from llama.models import (
    Candidate, Criteria, LedgerEntry, Overrides, Provenance, QualityAssessment, RecordingSummary,
    Show, ShortlistEntry, Track,
)
from llama.workspace import (
    RunWorkspace, ShowWorkspace, read_model, read_model_list, read_overrides, write_artifact,
)

runner = CliRunner()


def make_entries():
    def entry(rank, pid):
        return ShortlistEntry(
            rank=rank,
            candidate=Candidate(performance_id=pid, collection="GratefulDead",
                                date=f"1973-06-{9 + rank:02d}", venue="V",
                                recordings=[RecordingSummary(identifier=f"id{rank}")]),
            assessment=QualityAssessment(performance_id=pid, quality_score=9.0,
                                         rationale="great show"),
        )
    return [entry(1, "GratefulDead/1973-06-10"), entry(2, "GratefulDead/1973-06-11")]


LONG_RATIONALE = " ".join(f"w{i:03d}" for i in range(120))  # ~600 chars, unique tokens


def _long_rationale_entries():
    entries = make_entries()
    entries[0].assessment.rationale = LONG_RATIONALE
    return entries


def test_shortlist_wraps_long_rationale_and_truncates(capsys):
    cli._print_shortlist(_long_rationale_entries())
    out = capsys.readouterr().out
    assert "w040" in out                     # well past the old 80-char cutoff
    assert "w119" not in out                 # tail still clipped by default
    assert "…" in out                        # clipping is visible


def test_shortlist_full_shows_entire_rationale(capsys):
    cli._print_shortlist(_long_rationale_entries(), full=True)
    out = capsys.readouterr().out
    assert "w119" in out
    assert "…" not in out


def test_shortlist_short_rationale_has_no_ellipsis(capsys):
    cli._print_shortlist(make_entries())
    out = capsys.readouterr().out
    assert "great show" in out
    assert "…" not in out


def test_shortlist_entries_are_visually_separated(capsys):
    cli._print_shortlist(make_entries())
    lines = capsys.readouterr().out.splitlines()
    assert lines.count("") == 1              # one separator for two entries...
    assert lines[2] == ""                    # ...between the blocks, not trailing


def test_profile_add_zero_caps_are_rejected_before_they_poison_criteria(tmp_path: Path, monkeypatch):
    from herder import FakeProvider

    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    criteria_json = json.dumps({"query": "x", "collection": "GratefulDead"})
    monkeypatch.setattr(cli, "make_providers",
                        lambda config: {"interpret": FakeProvider(completes=[criteria_json] * 2)})
    for flag in ("--year-cap", "--artist-cap"):
        result = runner.invoke(cli.app, ["--config", cfg, "profile", "add", "z", "GD", flag, "0.0"])
        assert result.exit_code == 1, f"profile add {flag} 0.0 must be rejected"
        assert "must be above 0" in result.output


def _flagged_show(tmp_path: Path) -> ShowWorkspace:
    from llama.models import Show

    sws = ShowWorkspace(tmp_path / "shows" / "mekons-1989-12-02")
    write_artifact(sws.show, Show(
        performance_id="Mekons/1989-12-02", identifier="mek89", artist="Mekons",
        date="1989-12-02", venue="Metro", needs_review=True,
        review_flags=["single-set structure for a long show"],
    ))
    return sws


def test_show_prints_flags(tmp_path: Path):
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    sws = _flagged_show(tmp_path)
    result = runner.invoke(cli.app, ["--config", cfg, "show", str(sws.dir)])
    assert result.exit_code == 0, result.output
    assert "needs-review: yes" in result.output
    assert "single-set structure for a long show" in result.output


def _approved_run(tmp_path: Path) -> tuple[str, RunWorkspace]:
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    ws = RunWorkspace(tmp_path, "r1")
    write_artifact(ws.criteria, Criteria(query="q"))
    entries = make_entries()
    entries[0].approved = True
    write_artifact(ws.shortlist, entries)
    return cfg, ws


def test_drop_stage_artifacts_cascades_for_one_show(tmp_path: Path):
    from llama.workspace import drop_stage_artifacts

    sws = ShowWorkspace(tmp_path / "s")
    for path in [sws.selection, sws.show, sws.reviews, sws.vetting]:
        write_artifact(path, "{}")
    write_artifact(sws.research, "research")
    write_artifact(sws.package_dir / "manifest.json", "{}")

    drop_stage_artifacts(sws, "gather")
    assert sws.selection.exists()            # upstream stage untouched
    for path in [sws.show, sws.reviews, sws.research, sws.vetting,
                 sws.package_dir / "manifest.json"]:
        assert not path.exists(), path


def test_profile_add_and_list(tmp_path: Path, monkeypatch):
    from herder import FakeProvider
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    criteria_json = json.dumps({
        "query": "x", "collection": "GratefulDead", "artist": "Grateful Dead",
        "date_from": None, "date_to": None, "setlist_constraints": [],
        "soft_preferences": None, "min_avg_rating": 4.0, "min_reviews": 3, "count": 1,
    })
    monkeypatch.setattr(cli, "make_providers",
                        lambda config: {"interpret": FakeProvider(completes=[criteria_json])})
    add = runner.invoke(cli.app, ["--config", cfg, "profile", "add", "sunday-dead", "GD classics",
                                  "--count", "2", "--human-gate", "--artist-cap", "0.5",
                                  "--year-cap", "0.25",
                                  "--min-score", "7.5"])
    assert add.exit_code == 0, add.output
    assert (tmp_path / "profiles" / "sunday-dead.toml").exists()
    from llama.profiles import load_profile
    saved = load_profile(tmp_path, "sunday-dead")
    assert saved.criteria.artist_cap == 0.5
    assert saved.criteria.min_quality_score == 7.5
    assert saved.criteria.year_cap == 0.25
    listing = runner.invoke(cli.app, ["--config", cfg, "profile", "list"])
    assert "sunday-dead" in listing.output
    runs = tmp_path / "runs"
    assert not runs.exists() or not any(runs.iterdir())


def test_profile_artists_set_show_and_clear(tmp_path, monkeypatch):
    from herder import FakeProvider
    from llama.profiles import load_profile
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    criteria_json = json.dumps({
        "query": "q", "collection": "GratefulDead", "artist": "Grateful Dead",
        "date_from": None, "date_to": None, "setlist_constraints": [],
        "soft_preferences": None, "min_avg_rating": 4.0, "min_reviews": 3, "count": 1,
    })
    monkeypatch.setattr(cli, "make_providers",
                        lambda config: {"interpret": FakeProvider(completes=[criteria_json])})
    assert runner.invoke(cli.app, ["--config", cfg, "profile", "add", "myprof", "q"]).exit_code == 0

    # offline artist resolution: echo names as identifiers
    monkeypatch.setattr(cli, "load_or_build", lambda ia, cache, **kw: [])
    monkeypatch.setattr(cli, "resolve_artists",
                        lambda index, names, allowlist=None: [{"identifier": n, "title": n} for n in names])

    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "myprof",
                                "--set", "Galactic, Lettuce"])
    assert r.exit_code == 0, r.output
    assert load_profile(tmp_path, "myprof").criteria.artists == ["Galactic", "Lettuce"]

    shown = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "myprof"])
    assert "Galactic" in shown.output

    runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "myprof", "--set", ""])
    assert load_profile(tmp_path, "myprof").criteria.artists == []



def test_stage_vet_is_valid_and_maps_to_vetting_artifact(tmp_path: Path):
    from llama.workspace import show_stage_artifacts

    assert "vet" in cli.VALID_STAGES
    sws = ShowWorkspace(tmp_path / "s")
    assert show_stage_artifacts(sws, "vet") == [sws.vetting]


def test_stage_research_maps_to_research_and_vetting(tmp_path: Path):
    # re-researching with --force must also drop vetting.json so the fresh
    # document is re-vetted rather than shipping under the old extraction.
    from llama.workspace import show_stage_artifacts

    sws = ShowWorkspace(tmp_path / "s")
    assert show_stage_artifacts(sws, "research") == [sws.research, sws.vetting]


PIN_INDEX = [
    {"identifier": "Galactic", "title": "Galactic"},
    {"identifier": "Lettuce", "title": "Lettuce"},
    {"identifier": "Soulive", "title": "Soulive"},
]


def test_profile_add_pins_resolved_artists(tmp_path: Path, monkeypatch):
    from herder import FakeProvider
    from llama.profiles import load_profile

    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    criteria_json = json.dumps({"query": "funk"})
    monkeypatch.setattr(cli, "make_providers",
                        lambda config: {"interpret": FakeProvider(completes=[criteria_json])})
    monkeypatch.setattr(cli, "load_or_build", lambda ia, cache, **kw: PIN_INDEX)
    result = runner.invoke(cli.app, ["--config", cfg, "profile", "add", "funky", "funk",
                                     "--artists", "galactic, lettuce"])
    assert result.exit_code == 0, result.output
    assert "galactic -> Galactic (Galactic)" in result.output
    assert "lettuce -> Lettuce (Lettuce)" in result.output
    assert load_profile(tmp_path, "funky").criteria.artists == ["Galactic", "Lettuce"]


def test_profile_add_rejects_unknown_pinned_artist(tmp_path: Path, monkeypatch):
    from llama.errors import ArtistResolutionError
    from herder import FakeProvider

    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    monkeypatch.setattr(cli, "make_providers",
                        lambda config: {"interpret": FakeProvider(completes=[json.dumps({"query": "funk"})])})
    monkeypatch.setattr(cli, "load_or_build", lambda ia, cache, **kw: PIN_INDEX)
    result = runner.invoke(cli.app, ["--config", cfg, "profile", "add", "funky", "funk",
                                     "--artists", "Zebra Ensemble"])
    # resolve_artists now raises ArtistResolutionError, an uncaught LlamaError that
    # only main_cli() (not this direct cli.app invocation) renders as clean stderr text.
    assert result.exit_code == 1
    assert isinstance(result.exception, ArtistResolutionError)
    assert "cannot pin artist" in str(result.exception)
    assert not (tmp_path / "profiles" / "funky.toml").exists()


def _seed_show(root: Path, slug: str, pid: str, run: str, *, held=False,
               packaged=True, delivered=False,
               recorded_at="2026-07-17T00:00:00+00:00"):
    sws = ShowWorkspace(root / "shows" / slug)
    write_artifact(sws.provenance, Provenance(
        performance_id=pid, run=run, dossier="d",
        candidate=Candidate(performance_id=pid, collection=pid.split("/")[0],
                            date=pid.split("/")[1],
                            recordings=[RecordingSummary(identifier="x")]),
        processed_at="2026-07-17T00:00:00+00:00"))
    write_artifact(sws.show, Show(
        performance_id=pid, identifier="x", artist=pid.split("/")[0],
        date=pid.split("/")[1],
        tracks=[Track(index=1, set="1", title="T", filename="a.mp3",
                      title_source="tags")],
        needs_review=held, review_flags=["two sets missing"] if held else []))
    if packaged:
        write_artifact(sws.package_dir / "manifest.json", {"schema_version": 2})
    if delivered:
        Ledger(root / "ledger.jsonl").record(LedgerEntry(
            performance_id=pid, artist=pid.split("/")[0], date=pid.split("/")[1],
            status="delivered", run=run, recorded_at=recorded_at))
    return sws


def test_show_resolves_by_name_and_lists_stages(tmp_path: Path):
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    _seed_show(tmp_path, "mekons-1989-12-02", "mekons/1989-12-02", "r1", held=True)
    result = runner.invoke(cli.app, ["--config", cfg, "show", "mek"])
    assert result.exit_code == 0, result.output
    assert "needs-review: yes" in result.output
    assert "show.json" in result.output          # stage table
    assert "research.md" in result.output
    assert "missing" in result.output            # research.md was never written


def test_show_tracks_lists_numbered_tracks(tmp_path: Path):
    from test_catalog import build
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    build(tmp_path, "gratefuldead-1973-06-10", stages={"select", "gather"})
    r = runner.invoke(cli.app, ["--config", cfg, "show", "gratefuldead", "--tracks"])
    assert r.exit_code == 0, r.output
    assert "tracks:" in r.output
    assert "1." in r.output and "Morning Dew" in r.output and "a.mp3" in r.output


def test_show_ambiguous_name_fails_loud(tmp_path: Path):
    from llama.catalog import CatalogError

    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    _seed_show(tmp_path, "aaa-1970-01-01", "aaa/1970-01-01", "r1")
    _seed_show(tmp_path, "aab-1970-01-01", "aab/1970-01-01", "r1")
    result = runner.invoke(cli.app, ["--config", cfg, "show", "aa"])
    # _resolve_show no longer catches CatalogError; only main_cli() (not this direct
    # cli.app invocation) renders the candidate list as indented stderr lines, so
    # assert on the propagated exception's matches instead.
    assert result.exit_code == 1
    assert isinstance(result.exception, CatalogError)
    assert "aaa-1970-01-01" in result.exception.matches
    assert "aab-1970-01-01" in result.exception.matches


def test_config_init_writes_template(tmp_path: Path):
    target = tmp_path / "config.toml"
    result = runner.invoke(cli.app, ["config", "init", "--config", str(target)])
    assert result.exit_code == 0, result.output
    assert target.read_text() == DEFAULT_CONFIG_TOML
    tomllib.loads(target.read_text())        # parseable
    assert str(target) in result.output
    assert "replace" in result.output        # the no-merge reminder


def test_config_init_refuses_existing(tmp_path: Path):
    target = tmp_path / "config.toml"
    target.write_text('audio_format = "flac"\n')
    result = runner.invoke(cli.app, ["config", "init", "--config", str(target)])
    assert result.exit_code == 1
    assert "already exists" in result.output
    assert target.read_text() == 'audio_format = "flac"\n'   # untouched


def test_config_init_defaults_to_root(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cli, "DEFAULT_ROOT", tmp_path)
    result = runner.invoke(cli.app, ["config", "init"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "config.toml").read_text() == DEFAULT_CONFIG_TOML


def test_config_init_stdout_prints_and_writes_nothing(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cli, "DEFAULT_ROOT", tmp_path)
    result = runner.invoke(cli.app, ["config", "init", "--stdout"])
    assert result.exit_code == 0, result.output
    assert "[[selection.lineage_eras]]" in result.output
    assert not (tmp_path / "config.toml").exists()


def test_show_displays_corrected_date(tmp_path: Path):
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    sws = ShowWorkspace(tmp_path / "shows" / "countryjoe-1976-01-01")
    write_artifact(sws.show, Show(
        performance_id="CountryJoe/1976-01-01", identifier="cjm76",
        artist="Country Joe McDonald", date="1976-02-08",
        item_date="1976-01-01", date_source="research", venue="WDR studio",
    ))
    result = runner.invoke(cli.app, ["--config", cfg, "show", str(sws.dir)])
    assert result.exit_code == 0, result.output
    assert "1976-02-08 (item date 1976-01-01, corrected via research)" in result.output


def test_show_displays_jerrybase_venue_provenance(tmp_path: Path):
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    sws = ShowWorkspace(tmp_path / "shows" / "gd-1977-05-08")
    write_artifact(sws.show, Show(
        performance_id="GratefulDead/1977-05-08", identifier="gd77",
        artist="Grateful Dead", date="1977-05-08",
        venue="Barton Hall, Cornell University", city="Ithaca",
        venue_source="jerrybase"))
    result = runner.invoke(cli.app, ["--config", cfg, "show", str(sws.dir)])
    assert result.exit_code == 0, result.output
    assert "(venue from jerrybase)" in result.output


# --- Plan B Task 13: profile show/remove + enriched list ---

def test_profile_show_prints_all_fields_including_roster(tmp_path: Path):
    from llama.profiles import Profile, save_profile
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    crit = Criteria(query="sunday dead hour", collection="GratefulDead", artist="Grateful Dead",
                    date_from="1972-01-01", date_to="1974-12-31",
                    artist_cap=0.5, year_cap=0.25, min_quality_score=7.0,
                    artists=["Galactic", "Lettuce"])
    save_profile(tmp_path, Profile(name="sunday-dead", criteria=crit, count=3,
                                   human_gate=True))
    result = runner.invoke(cli.app, ["--config", cfg, "profile", "show", "sunday-dead"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "sunday-dead  count=3  human_gate=True" in out
    assert "query: sunday dead hour" in out
    assert "pins: Galactic, Lettuce" in out
    assert "collection/artist: GratefulDead / Grateful Dead" in out
    assert "date range: 1972-01-01 .. 1974-12-31" in out
    assert "artist_cap/year_cap/min_quality_score: 0.5 / 0.25 / 7.0" in out


def test_profile_show_no_pinned_roster_and_unknown_name_errors(tmp_path: Path):
    from llama.profiles import Profile, ProfileError, save_profile
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    save_profile(tmp_path, Profile(name="plain", criteria=Criteria(query="q")))
    result = runner.invoke(cli.app, ["--config", cfg, "profile", "show", "plain"])
    assert result.exit_code == 0, result.output
    assert "pins: none" in result.output

    missing = runner.invoke(cli.app, ["--config", cfg, "profile", "show", "ghost"])
    assert missing.exit_code == 1
    assert isinstance(missing.exception, ProfileError)
    assert "ghost" in str(missing.exception)


def test_profile_remove_confirms_deletes_and_errors_on_unknown(tmp_path: Path):
    from llama.profiles import Profile, ProfileError, save_profile
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    path = save_profile(tmp_path, Profile(name="temp", criteria=Criteria(query="q")))

    declined = runner.invoke(cli.app, ["--config", cfg, "profile", "remove", "temp"], input="n\n")
    assert declined.exit_code == 0, declined.output
    assert path.exists()

    confirmed = runner.invoke(cli.app, ["--config", cfg, "profile", "remove", "temp"], input="y\n")
    assert confirmed.exit_code == 0, confirmed.output
    assert not path.exists()
    assert f"removed: {path}" in confirmed.output

    missing = runner.invoke(cli.app, ["--config", cfg, "profile", "remove", "ghost"])
    assert missing.exit_code == 1
    assert isinstance(missing.exception, ProfileError)


def test_profile_remove_yes_skips_confirm(tmp_path: Path):
    from llama.profiles import Profile, save_profile
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    path = save_profile(tmp_path, Profile(name="temp2", criteria=Criteria(query="q")))
    result = runner.invoke(cli.app, ["--config", cfg, "profile", "remove", "temp2", "--yes"])
    assert result.exit_code == 0, result.output
    assert not path.exists()


def test_profile_list_shows_query_and_count_columns(tmp_path: Path):
    from llama.profiles import Profile, save_profile
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    save_profile(tmp_path, Profile(name="sunday-dead", criteria=Criteria(query="sunday dead hour"),
                                   count=3))
    save_profile(tmp_path, Profile(name="plain", criteria=Criteria(query="q")))
    result = runner.invoke(cli.app, ["--config", cfg, "profile", "list"])
    assert result.exit_code == 0, result.output
    name, count, query = "sunday-dead", 3, "sunday dead hour"
    assert f"{name:<20} {count:>3} {query:40.40s}" in result.output
    name2, count2, query2 = "plain", 1, "q"
    assert f"{name2:<20} {count2:>3} {query2:40.40s}" in result.output


# --- cosmetic-followups: clean errors for bad operator input + comma-form ---

def test_resolve_exclude_tokens_comma_form(tmp_path):
    sws = ShowWorkspace(tmp_path / "s")
    write_artifact(sws.show, Show(
        performance_id="X/1970-01-01", identifier="x", artist="X", date="1970-01-01",
        tracks=[Track(index=1, set="1", title="A", filename="a.mp3", title_source="tags"),
                Track(index=2, set="1", title="B", filename="b.mp3", title_source="tags")]))
    assert cli._resolve_exclude_tokens(sws, ["1,2"]) == ["a.mp3", "b.mp3"]
    # filename passthrough needs no show.json read
    assert cli._resolve_exclude_tokens(ShowWorkspace(tmp_path / "none"), ["z.mp3"]) == ["z.mp3"]


def _usage_reading(five, seven):
    from datetime import datetime, timedelta, timezone
    from herder.usage import Meter, UsageReading
    now = datetime(2026, 9, 5, 20, 0, tzinfo=timezone.utc)
    return UsageReading(five_hour=Meter(five, now + timedelta(hours=2)),
                        seven_day=Meter(seven, now + timedelta(days=3)),
                        per_model={}, fetched_at=now)


def _cfg_file(tmp_path, extra=""):
    """A config pointing at tmp_path, so the command never reads the real
    ~/.llama/config.toml. `cli_invoke` lives in conftest.py."""
    path = tmp_path / "config.toml"
    path.write_text(f'root = "{tmp_path}"\n{extra}')
    return path


def test_pacing_command_reports_meters_and_forecast(monkeypatch, tmp_path):
    from llama import cli as cli_mod
    monkeypatch.setattr(cli_mod, "read_usage", lambda *a, **kw: _usage_reading(65, 7))
    result = cli_invoke(_cfg_file(tmp_path), "pacing")
    assert result.exit_code == 0
    assert "5h 65%" in result.stdout
    assert "weekly 7%" in result.stdout


def test_pacing_command_says_so_when_the_meter_cannot_be_read(monkeypatch, tmp_path):
    from llama import cli as cli_mod
    monkeypatch.setattr(cli_mod, "read_usage", lambda *a, **kw: None)
    result = cli_invoke(_cfg_file(tmp_path), "pacing")
    assert result.exit_code == 0
    assert "unavailable" in result.stdout


def test_pacing_command_reports_the_verdict_the_next_show_would_get(
        monkeypatch, tmp_path):
    """The meters are half the answer; what the gate would DO with them is
    the other half, and it is the half `_pacing_line` does not own."""
    from llama import cli as cli_mod
    monkeypatch.setattr(cli_mod, "read_usage", lambda *a, **kw: _usage_reading(65, 7))
    result = cli_invoke(_cfg_file(tmp_path), "pacing")
    assert result.exit_code == 0
    assert "would proceed" in result.stdout


def test_pacing_command_reports_a_pause_verdict_and_names_the_window(
        monkeypatch, tmp_path):
    from llama import cli as cli_mod
    monkeypatch.setattr(cli_mod, "read_usage", lambda *a, **kw: _usage_reading(95, 7))
    result = cli_invoke(_cfg_file(tmp_path), "pacing")
    assert result.exit_code == 0
    assert "would pause: 5h window at 95%" in result.stdout
    assert "would proceed" not in result.stdout


def test_pacing_command_gives_no_verdict_when_it_could_not_read_the_meter(
        monkeypatch, tmp_path):
    """The early return, which `assert "unavailable" in stdout` cannot see:
    without it the command prints the unavailable line AND THEN a verdict
    computed from the reading it just said it did not have."""
    from llama import cli as cli_mod
    monkeypatch.setattr(cli_mod, "read_usage", lambda *a, **kw: None)
    result = cli_invoke(_cfg_file(tmp_path), "pacing")
    assert result.exit_code == 0
    assert "unavailable" in result.stdout
    assert "would proceed" not in result.stdout
    assert "would pause" not in result.stdout


def test_pacing_command_reads_the_learned_cost_from_the_configs_own_root(
        monkeypatch, tmp_path):
    """Two things at once, because one assertion pins both.

    `est 3.0%/show` can only come from tmp_path's pacing-state.json, so the
    command honours the callback's --config rather than the operator's real
    ~/.llama; and `~5` can only come from this config's ceiling of 80 --
    the baked-in 90 would forecast 8 -- so `pace_options(config)` is not
    quietly `pace_options(Config())`.
    """
    from llama import cli as cli_mod
    monkeypatch.setattr(cli_mod, "read_usage", lambda *a, **kw: _usage_reading(65, 7))
    (tmp_path / "pacing-state.json").write_text(
        json.dumps({"per_show_delta": 3.0, "samples": 4}))
    cfg = _cfg_file(tmp_path, "[pacing]\nfive_hour_ceiling = 80\n")

    result = cli_invoke(cfg, "pacing")
    assert result.exit_code == 0
    assert "est 3.0%/show" in result.stdout
    assert "~5 fit before" in result.stdout


def test_pacing_command_names_pacing_being_switched_off_in_the_config(
        monkeypatch, tmp_path):
    """The read-only command that exists to answer "what is my pacing
    situation" must not answer it with the meter-failure sentence: nothing
    failed, and the reactive backstop that sentence promises is off too."""
    from llama import cli as cli_mod
    monkeypatch.setattr(cli_mod, "read_usage",
                        lambda *a, **kw: pytest.fail("meter read with pacing off"))
    cfg = _cfg_file(tmp_path, "[pacing]\nenabled = false\n")

    result = cli_invoke(cfg, "pacing")
    assert result.exit_code == 0
    assert "pacing is off" in result.stdout
    assert "enabled = false" in result.stdout
    assert "unavailable" not in result.stdout


def test_pacing_command_names_the_backend_that_has_no_usage_window(
        monkeypatch, tmp_path):
    from llama import cli as cli_mod
    monkeypatch.setattr(cli_mod, "read_usage",
                        lambda *a, **kw: pytest.fail("meter read on a fake backend"))
    cfg = _cfg_file(tmp_path, '[llm.default]\nbackend = "fake"\n')

    result = cli_invoke(cfg, "pacing")
    assert result.exit_code == 0
    assert "fake" in result.stdout
    assert "claude_cli" in result.stdout        # says which backend it DOES need
    assert "unavailable" not in result.stdout


# --- profile roster: artists / add / show (the strict surface) ---

from llama.errors import ArtistResolutionError, LlamaError  # noqa: E402
from llama.models import Criteria as _Criteria  # noqa: E402
from llama.profiles import Profile, load_profile, save_profile  # noqa: E402


def _roster_env(tmp_path, monkeypatch, mapping=None, index_ids=None):
    """Offline workspace under tmp_path; resolver echoes names (or maps them)."""
    cfg = str(tmp_path / "config.toml")
    (tmp_path / "config.toml").write_text(f'root = "{tmp_path}"\n')
    mapping = mapping or {}
    calls = []

    def fake_resolve(index, names, allowlist=None):
        calls.append(list(names))
        out = []
        for n in names:
            if n == "BOOM":
                raise ArtistResolutionError("cannot pin artist 'BOOM'")
            ident, title = mapping.get(n, (n, n))
            out.append({"identifier": ident, "title": title})
        return out

    monkeypatch.setattr(cli, "resolve_artists", fake_resolve)
    ids = index_ids if index_ids is not None else ["A", "B", "C", "X", "Y", "Z"]
    monkeypatch.setattr(cli, "load_or_build",
                        lambda ia, cache, **kw: [{"identifier": i, "title": i} for i in ids])
    return cfg, calls


def _fixture_profiles():
    full = Profile(name="full", count=9, human_gate=True, criteria=_Criteria(
        query="  hand tuned query ", collection="GratefulDead", artist="Grateful Dead",
        date_from="1970-01-01", date_to="1979-12-31",
        setlist_constraints=[{"sequence": ["Ripple"]}], soft_preferences="warm, loose",
        min_avg_rating=4.25, min_reviews=7, artist_cap=1 / 3, year_cap=0.4,
        min_quality_score=6.75, artists=["A", "B"], exclude_artists=["X"],
        fixed_roster=False, similar_to_pinned=True, similar_limit=3))
    pinned = Profile(name="pinned", count=5, human_gate=True, criteria=_Criteria(
        query="pinned q", artist_cap=0.3333333333333333, soft_preferences="x",
        artists=["A"], similar_to_pinned=False))
    southern = Profile(name="southern", count=1, criteria=_Criteria(
        query="southern rock", collection=None, artist=None, soft_preferences="loose, jammy",
        artist_cap=0.5, year_cap=0.25, min_quality_score=7.0, artists=[]))
    fixed = Profile(name="fixed", count=2, human_gate=True, criteria=_Criteria(
        query="fixed q", soft_preferences="y", artist_cap=0.4, min_quality_score=6.5,
        artists=["A"], fixed_roster=True))
    return {"full": full, "pinned": pinned, "southern": southern, "fixed": fixed}


# (option argv, fixtures it is valid on, fields it may touch)
_ROUND_TRIP = [
    (["--set", "C"], ["full", "pinned", "southern", "fixed"], {"artists"}),
    (["--add", "C"], ["full", "pinned", "southern", "fixed"], {"artists"}),
    (["--remove", "A"], ["pinned", "full"], {"artists"}),
    (["--exclude", "Y"], ["full", "pinned", "southern", "fixed"], {"exclude_artists"}),
    (["--unexclude", "X"], ["full"], {"exclude_artists"}),
    (["--fixed"], ["pinned"], {"fixed_roster"}),
    (["--open"], ["pinned", "full", "southern", "fixed"], {"fixed_roster"}),
    (["--similar"], ["pinned"], {"similar_to_pinned"}),
    (["--no-similar"], ["full", "pinned", "southern", "fixed"], {"similar_to_pinned"}),
    (["--add", "C", "--similar"], ["southern"], {"artists", "similar_to_pinned"}),
    (["--similar-limit", "4"], ["full", "pinned", "southern", "fixed"], {"similar_limit"}),
]
_RT_CASES = [(argv, fx, touched) for argv, fixtures, touched in _ROUND_TRIP for fx in fixtures]


def _without(d: dict, touched: set) -> dict:
    d = {**d, "criteria": {k: v for k, v in d["criteria"].items() if k not in touched}}
    return d


@pytest.mark.parametrize("argv,fixture,touched", _RT_CASES,
                         ids=[f"{' '.join(a)}@{f}" for a, f, _ in _RT_CASES])
def test_profile_artists_round_trip_untouched_fields(tmp_path, monkeypatch, argv, fixture, touched):
    cfg, _ = _roster_env(tmp_path, monkeypatch)
    original = _fixture_profiles()[fixture]
    save_profile(tmp_path, original)
    path = tmp_path / "profiles" / f"{fixture}.toml"
    result = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", fixture, *argv])
    assert result.exit_code == 0, result.output
    after = load_profile(tmp_path, fixture)
    # every field outside the touched set (top level included) is untouched
    assert _without(after.model_dump(), touched) == _without(original.model_dump(), touched)
    # and the touched field(s) hold exactly what the option implies
    o, a = original.criteria, after.criteria
    expect = {
        "--set": {"artists": ["C"]}, "--add": {"artists": [*o.artists, "C"]},
        "--remove": {"artists": [x for x in o.artists if x != "A"]},
        "--exclude": {"exclude_artists": [*o.exclude_artists, "Y"]},
        "--unexclude": {"exclude_artists": [x for x in o.exclude_artists if x != "X"]},
        "--fixed": {"fixed_roster": True}, "--open": {"fixed_roster": False},
        "--similar": {"similar_to_pinned": True}, "--no-similar": {"similar_to_pinned": False},
        "--similar-limit": {"similar_limit": 4},
    }[argv[0]]
    if argv == ["--add", "C", "--similar"]:
        expect = {"artists": [*o.artists, "C"], "similar_to_pinned": True}
    for field, value in expect.items():
        assert getattr(a, field) == value, field
    for field in touched - set(expect):      # the rest of the touched set is unchanged
        assert getattr(a, field) == getattr(o, field), field
    assert path.exists()


def test_profile_artists_noop_leaves_bytes_and_mtime(tmp_path, monkeypatch):
    cfg, _ = _roster_env(tmp_path, monkeypatch)
    save_profile(tmp_path, _fixture_profiles()["pinned"])
    path = tmp_path / "profiles" / "pinned.toml"
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "pinned", "--add", "A"])
    assert r.exit_code == 0, r.output
    assert "already pinned: A" in r.output
    assert load_profile(tmp_path, "pinned").criteria.artists == ["A"]
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_profile_artists_set_drops_similar_only_when_asked(tmp_path, monkeypatch):
    # --set to a new non-empty list keeps similar_to_pinned (still valid)
    cfg, _ = _roster_env(tmp_path, monkeypatch)
    save_profile(tmp_path, _fixture_profiles()["full"])
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "full", "--set", "C"])
    assert r.exit_code == 0, r.output
    got = load_profile(tmp_path, "full").criteria
    assert got.artists == ["C"] and got.similar_to_pinned is True


def test_profile_artists_echoes_resolution(tmp_path, monkeypatch):
    cfg, _ = _roster_env(tmp_path, monkeypatch,
                         mapping={"Tedeschi": ("TedeschiTrucksBand", "Tedeschi Trucks Band")})
    save_profile(tmp_path, _fixture_profiles()["southern"])
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "southern",
                                "--exclude", "Tedeschi"])
    assert r.exit_code == 0, r.output
    assert "Tedeschi -> Tedeschi Trucks Band (TedeschiTrucksBand)" in r.output
    assert load_profile(tmp_path, "southern").criteria.exclude_artists == ["TedeschiTrucksBand"]


def _refused(tmp_path, monkeypatch, fixture, argv, mapping=None):
    cfg, calls = _roster_env(tmp_path, monkeypatch, mapping=mapping)
    save_profile(tmp_path, _fixture_profiles()[fixture])
    path = tmp_path / "profiles" / f"{fixture}.toml"
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", fixture, *argv])
    assert r.exit_code != 0, r.output
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    return r


def test_profile_artists_exclude_pinned_refused(tmp_path, monkeypatch):
    r = _refused(tmp_path, monkeypatch, "pinned", ["--exclude", "A"])
    assert "--remove" in r.output and "--unexclude" in r.output


def test_profile_artists_remove_nonmember_error(tmp_path, monkeypatch):
    r = _refused(tmp_path, monkeypatch, "pinned", ["--remove", "Z"])
    assert "not pinned" in r.output


def test_profile_artists_unexclude_nonmember_error(tmp_path, monkeypatch):
    r = _refused(tmp_path, monkeypatch, "full", ["--unexclude", "Z"])
    assert "not excluded" in r.output


def test_profile_artists_add_unexclude_moves(tmp_path, monkeypatch):
    cfg, _ = _roster_env(tmp_path, monkeypatch)
    save_profile(tmp_path, _fixture_profiles()["full"])
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "full",
                                "--add", "X", "--unexclude", "X"])
    assert r.exit_code == 0, r.output
    got = load_profile(tmp_path, "full").criteria
    assert "X" in got.artists and "X" not in got.exclude_artists


def test_profile_artists_dedupes_within_option(tmp_path, monkeypatch):
    mapping = {"Allman Brothers": ("AllmanBrothersBand", "Allman Brothers Band"),
               "allman brothers band": ("AllmanBrothersBand", "Allman Brothers Band")}
    cfg, _ = _roster_env(tmp_path, monkeypatch, mapping=mapping)
    save_profile(tmp_path, _fixture_profiles()["southern"])
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "southern",
                                "--set", "Allman Brothers, allman brothers band"])
    assert r.exit_code == 0, r.output
    assert "duplicate: allman brothers band -> AllmanBrothersBand" in r.output
    assert load_profile(tmp_path, "southern").criteria.artists == ["AllmanBrothersBand"]


def test_profile_artists_invalid_writes_nothing(tmp_path, monkeypatch):
    r = _refused(tmp_path, monkeypatch, "full", ["--set", ""])
    assert "--no-similar" in r.output
    r = _refused(tmp_path, monkeypatch, "full", ["--remove", "A,B"])
    assert "--no-similar" in r.output
    r = _refused(tmp_path, monkeypatch, "full", ["--add", "X"])
    assert "exclude" in r.output


def test_profile_artists_clearing_fixed_pins_names_open(tmp_path, monkeypatch):
    r = _refused(tmp_path, monkeypatch, "fixed", ["--set", ""])
    assert "--open" in r.output


def test_profile_list_invalid_row_is_one_clean_line(tmp_path, monkeypatch):
    import tomli_w
    cfg, _ = _roster_env(tmp_path, monkeypatch)
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "bad.toml").write_text(tomli_w.dumps(
        {"name": "bad", "criteria": {"query": "q", "artists": ["A"], "exclude_artists": ["A"]}}))
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "list"])
    assert r.exit_code == 0, r.output
    rows = [l for l in r.output.splitlines() if l.startswith("bad")]
    assert len(rows) == 1 and "(invalid:" in rows[0]
    assert "exclude_artists" in rows[0] and "'A'" in rows[0]
    assert "errors.pydantic.dev" not in r.output and "validation error" not in r.output


def test_profile_artists_escape_hatches_succeed(tmp_path, monkeypatch):
    cfg, _ = _roster_env(tmp_path, monkeypatch)
    for fixture, extra, expect in (
            ("full", "--no-similar", {"artists": [], "similar_to_pinned": False}),
            ("fixed", "--open", {"artists": [], "fixed_roster": False})):
        original = _fixture_profiles()[fixture]
        save_profile(tmp_path, original)
        r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", fixture,
                                    "--set", "", extra])
        assert r.exit_code == 0, r.output
        after = load_profile(tmp_path, fixture)
        touched = set(expect)
        assert _without(after.model_dump(), touched) == _without(original.model_dump(), touched)
        for field, value in expect.items():
            assert getattr(after.criteria, field) == value, field


def test_profile_artists_fixed_without_pins_names_open(tmp_path, monkeypatch):
    r = _refused(tmp_path, monkeypatch, "southern", ["--fixed"])
    assert "--open" in r.output


def test_profile_artists_fixed_with_similar_falls_to_validator(tmp_path, monkeypatch):
    r = _refused(tmp_path, monkeypatch, "full", ["--fixed"])
    assert "similar_to_pinned cannot be combined with fixed_roster" in r.output
    assert "Traceback" not in r.output and "pydantic" not in r.output
    assert "validation error" not in r.output


def test_profile_artists_similar_limit_out_of_range(tmp_path, monkeypatch):
    # typer's own range check (max=20) rejects it with usage exit code 2
    r = _refused(tmp_path, monkeypatch, "full", ["--similar-limit", "99"])
    assert r.exit_code == 2


def test_profile_artists_resolution_failure_writes_nothing(tmp_path, monkeypatch):
    r = _refused(tmp_path, monkeypatch, "full", ["--exclude", "BOOM"])
    assert "cannot pin artist" in r.output
    r = _refused(tmp_path, monkeypatch, "full", ["--add", "C", "--exclude", "BOOM"])
    assert "cannot pin artist" in r.output


def test_profile_artists_add_existing_is_noop(tmp_path, monkeypatch):
    cfg, _ = _roster_env(tmp_path, monkeypatch)
    save_profile(tmp_path, _fixture_profiles()["full"])
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "full", "--add", "A"])
    assert r.exit_code == 0, r.output
    assert "already pinned: A" in r.output
    assert load_profile(tmp_path, "full").criteria.artists == ["A", "B"]


def test_profile_artists_remove_literal_stale_key(tmp_path, monkeypatch):
    cfg, calls = _roster_env(tmp_path, monkeypatch)
    prof = _fixture_profiles()["pinned"]
    prof.criteria.artists = ["A", "ts-gone"]
    save_profile(tmp_path, prof)
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "pinned",
                                "--remove", "ts-gone"])
    assert r.exit_code == 0, r.output
    assert load_profile(tmp_path, "pinned").criteria.artists == ["A"]
    assert calls == []


def test_profile_artists_option_order_fixed(tmp_path, monkeypatch):
    cfg, _ = _roster_env(tmp_path, monkeypatch)
    save_profile(tmp_path, _fixture_profiles()["pinned"])
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "pinned",
                                "--remove", "A", "--add", "A"])
    assert r.exit_code == 0, r.output
    assert load_profile(tmp_path, "pinned").criteria.artists == []   # add, then remove


def test_profile_artists_clears_pins_echo(tmp_path, monkeypatch):
    cfg, _ = _roster_env(tmp_path, monkeypatch)
    save_profile(tmp_path, _fixture_profiles()["pinned"])
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "pinned", "--set", ""])
    assert r.exit_code == 0, r.output
    assert "cleared pins" in r.output and "LLM matcher" not in r.output


def test_profile_artists_show_marks_unknown(tmp_path, monkeypatch):
    cfg, _ = _roster_env(tmp_path, monkeypatch, index_ids=["A", "B"])
    save_profile(tmp_path, _fixture_profiles()["full"])
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "full"])
    assert r.exit_code == 0, r.output
    assert "pins: A, B" in r.output
    assert "excluded: UNKNOWN: X" in r.output
    assert "fixed_roster=False  similar_to_pinned=True  similar_limit=3" in r.output

    def boom(ia, cache, **kw):
        raise LlamaError("no index")
    monkeypatch.setattr(cli, "load_or_build", boom)
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "artists", "full"])
    assert r.exit_code == 0, r.output
    assert "excluded: X" in r.output and "UNKNOWN" not in r.output
    assert "(index unavailable; unknown identifiers not checked)" in r.output


def test_profile_show_lists_excludes_and_flags(tmp_path, monkeypatch):
    cfg, _ = _roster_env(tmp_path, monkeypatch)

    def boom(*a, **k):
        raise AssertionError("profile show must not load the index")
    monkeypatch.setattr(cli, "load_or_build", boom)
    save_profile(tmp_path, _fixture_profiles()["full"])
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "show", "full"])
    assert r.exit_code == 0, r.output
    assert "pins: A, B" in r.output and "excluded: X" in r.output
    assert "fixed_roster=False  similar_to_pinned=True  similar_limit=3" in r.output


def _add_provider(monkeypatch, called):
    from herder import FakeProvider

    class Boom(FakeProvider):
        def complete(self, *a, **k):
            called.append(1)
            return super().complete(*a, **k)

    monkeypatch.setattr(cli, "make_providers",
                        lambda config: {"interpret": Boom(completes=[json.dumps({"query": "q"})])})


def test_profile_add_similar_without_pins_refused_before_interpret(tmp_path, monkeypatch):
    cfg, _ = _roster_env(tmp_path, monkeypatch)
    called: list = []
    _add_provider(monkeypatch, called)
    for flags, text in ((["--similar"], "--similar needs --artists"),
                        (["--fixed"], "--fixed needs --artists"),
                        (["--similar", "--fixed", "--artists", "A"],
                         "--fixed and --similar cannot be combined")):
        r = runner.invoke(cli.app, ["--config", cfg, "profile", "add", "p", "q", *flags])
        assert r.exit_code != 0, r.output
        assert text in r.output
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "add", "p", "q",
                                "--artists", "A", "--exclude", "A"])
    assert r.exit_code != 0 and "exclude" in r.output
    assert called == []
    assert not (tmp_path / "profiles" / "p.toml").exists()


def test_profile_add_exclude_fixed_similar(tmp_path, monkeypatch):
    cfg, _ = _roster_env(tmp_path, monkeypatch)
    _add_provider(monkeypatch, [])
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "add", "p", "q",
                                "--artists", "A", "--exclude", "X", "--similar"])
    assert r.exit_code == 0, r.output
    c = load_profile(tmp_path, "p").criteria
    assert (c.artists, c.exclude_artists, c.similar_to_pinned, c.fixed_roster) == (
        ["A"], ["X"], True, False)
    r = runner.invoke(cli.app, ["--config", cfg, "profile", "add", "q2", "q",
                                "--artists", "A", "--fixed"])
    assert r.exit_code == 0, r.output
    assert load_profile(tmp_path, "q2").criteria.fixed_roster is True


def test_profile_add_help_no_longer_says_exactly_these():
    r = runner.invoke(cli.app, ["profile", "add", "--help"])
    assert "search exactly these" not in " ".join(r.output.split())
