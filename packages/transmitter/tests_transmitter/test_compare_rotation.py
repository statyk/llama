"""The before-and-after counter of scripts/compare_rotation.py: figures come from the
chosen shows alone, by start time, block and profile, never from recorded bends."""

import importlib.util
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tests_transmitter.helpers import library_pieces
from transmitter.clock import BlockConfig, ClockConfig, OpenConfig
from transmitter.grid import iso_to_us, us_to_iso
from transmitter.workspace import Workspace

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "compare_rotation.py"
NY = ZoneInfo("America/New_York")
MIN = 60_000_000
CLOCK = ClockConfig(timezone="America/New_York", block=[
    BlockConfig(name="am", start="07:00", profiles=["bluegrass"]),
    BlockConfig(name="var", start="13:00"),
    BlockConfig(name="mon", start="16:30", days=["mon"], profiles=["southern"]),
    BlockConfig(name="rest", start="16:30", days=["tue", "wed", "thu", "fri", "sat", "sun"], profiles=["funk"])])


@pytest.fixture(scope="module")
def cr():
    spec = importlib.util.spec_from_file_location("compare_rotation", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def ny(day, hhmm):
    """2026-11-<day> (the 2nd is a Monday), local time, in microseconds."""
    h, m = map(int, hhmm.split(":"))
    return int(datetime(2026, 11, day, h, m, tzinfo=NY).timestamp()) * 1_000_000


def s(slug, start, *, artist=None, profile="jam", block="var", nominal=None, miss=None, fill=None):
    return {"slug": slug, "start_us": start, "frames": 441_000, "artist": artist or slug, "year": 1980,
            "profile": profile, "block": block, "nominal_start": us_to_iso(nominal or ny(2, "13:00")),
            "miss": miss, "fill": fill}


def test_returns_are_counted_by_elapsed_time(cr):
    late = ny(2, "22:00")
    def got(artist, after_min):
        r = cr.count_shows([s("a1", late, artist=artist), s("a2", late + after_min * MIN, artist=artist)], CLOCK, [])
        return r["artist_returns_under_18h"], r["artist_returns_across_midnight"]
    assert got("A", 18 * 60 - 1) == (1, 1)
    assert got("A", 18 * 60) == (0, 0)
    assert got("A", 60) == (1, 0)                         # the same date
    assert got("Grateful Dead", 60) == (0, 0)


def test_history_counts_against_a_show_but_not_itself(cr):
    before = [s("a1", ny(2, "10:00"), artist="A", profile="jam"), s("b1", ny(2, "11:00"), artist="A")]
    r = cr.count_shows([s("a1", ny(2, "14:00"), artist="A")], CLOCK, before)
    assert r["shows"] == 1 and r["artist_returns_under_18h"] == 1 and r["repeats_by_profile"] == {"jam": 1}


def test_adjacent_profiles_follow_the_day(cr):
    mon, tue = ny(2, "13:00"), ny(3, "13:00")
    shows = [s("m1", mon, profile="southern", nominal=mon), s("t1", tue, profile="southern", nominal=tue),
             s("t2", tue + 60 * MIN, profile="bluegrass", nominal=tue)]
    assert cr.count_shows(shows, CLOCK, [])["adjacent_profile_shows"] == 2         # m1 and t2


def test_repeated_profiles_are_counted_per_variety_block(cr):
    var, am = ny(2, "13:00"), ny(2, "07:00")
    r = cr.count_shows([s("b1", am, profile="bluegrass", block="am", nominal=am),
                        s("b2", am + 60 * MIN, profile="bluegrass", block="am", nominal=am),
                        s("j1", var), s("j2", var + 30 * MIN), s("j3", var + 60 * MIN),
                        s("f1", ny(3, "13:00"), profile="folk", nominal=ny(3, "13:00"))], CLOCK, [])
    assert (r["variety_blocks"], r["variety_shows"], r["variety_blocks_repeating_profile"]) == (2, 4, 1)


def test_misses_and_fill(cr):
    r = cr.count_shows([s("a", ny(2, "13:00"), miss=True), s("b", ny(2, "14:00"), miss=False, fill="structural"),
                        s("c", ny(2, "15:00"))], CLOCK, [])
    assert r["missed_starts"] == 1 and r["fill_minutes"] == pytest.approx(441_000 * 1024 / 44_100 / 60, abs=0.1)


def test_projects_on_from_a_plan_with_profiles_overridden(cr, tmp_path):
    (tmp_path / "epoch.json").write_text(
        '{"epoch_id": "e", "epoch": "2026-11-02T05:00:00Z", "d": 10.24}')
    (tmp_path / "aired.jsonl").write_text("")
    pool = library_pieces()
    first = pool[0]
    (tmp_path / "plan.jsonl").write_text(
        '{"seq": 0, "slug": "%s", "dir": "x", "key": "k", "start_frame": 0, "frames": 441000, '
        '"block": "var", "nominal_start": "2026-11-01T18:00:00.000Z"}\n' % first.slug)
    clock = ClockConfig(timezone="America/New_York", open=OpenConfig(exclude_profiles=["dead"]),
                        block=[BlockConfig(name="moved", start="07:00", profiles=["moved"]),
                               BlockConfig(name="var", start="13:00")])
    moved = {p.slug: "moved" for p in pool if p.profile == "jam"}
    res = cr.run_projection(cr.with_profiles(pool, moved), pool, clock, Workspace(tmp_path), weeks=1, seed=0)
    shows = res["shows"]
    assert shows[0]["start_us"] > iso_to_us("2026-11-02T05:00:00Z") and first.slug not in {x["slug"] for x in shows[:3]}
    assert {x["profile"] for x in shows if x["block"] == "moved" and not x["fill"]} == {"moved"}
    assert "jam" not in res["never_aired_left"] and res["counts"]["shows"] == len(shows) > 20


def test_refuses_the_live_workspace(cr):
    with pytest.raises(SystemExit):
        cr.workspace_copy(Path.home() / ".transmitter")
