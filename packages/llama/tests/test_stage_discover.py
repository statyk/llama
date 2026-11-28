import json
from pathlib import Path

from herder import FakeProvider
from llama.models import Criteria
from llama.stages.discover import build_roster, run_discover
from llama.workspace import RunWorkspace

COLLECTIONS = [
    {"identifier": "DocWatson", "title": "Doc and Merle Watson", "downloads": 800000},
    {"identifier": "JoanBaez", "title": "Joan Baez", "downloads": 900000},
    {"identifier": "GratefulDead", "title": "Grateful Dead", "downloads": 226766373},
    {"identifier": "TinyBand", "title": "Tiny Band", "downloads": 20},
]

ITEMS = [{"identifier": f"jb{i}", "collection": ["JoanBaez"], "year": "1965"} for i in range(3)]


class StubIA:
    def __init__(self, collections=COLLECTIONS, items=ITEMS):
        self._collections = collections
        self._items = items
        self.queries = []

    def scrape(self, query, fields, count=10000):
        self.queries.append(query)
        if "mediatype:collection" in query:
            return self._collections
        return self._items


def crit() -> Criteria:
    return Criteria(query="well-known folk/acoustic performer 60s-70s",
                    soft_preferences="folk/acoustic, well known",
                    date_from="1960-01-01", date_to="1979-12-31")


def matches(*pairs):
    return json.dumps({"matches": [{"identifier": i, "reason": r} for i, r in pairs]})


def test_discover_matches_orders_and_writes(tmp_path: Path):
    ws = RunWorkspace(tmp_path, "r1")
    fake = FakeProvider(completes=[matches(("JoanBaez", "60s folk icon"),
                                           ("DocWatson", "flatpicking legend"))])
    got = run_discover(ws, fake, StubIA(), crit(), cache_dir=tmp_path / "cache")
    assert got == [
        {"identifier": "JoanBaez", "title": "Joan Baez"},
        {"identifier": "DocWatson", "title": "Doc and Merle Watson"},
    ]  # LLM ranking kept; reasons not persisted in the artifact
    assert json.loads(ws.artists.read_text()) == got
    prompt = fake.calls[0][1]
    assert "well-known folk/acoustic performer 60s-70s" in prompt  # verbatim request
    # interpret's soft_preferences paraphrase must NOT ride along: it restates
    # the request and paraphrase loses exclusions ("not blues-rock")
    assert "folk/acoustic, well known" not in prompt
    assert "1960-01-01" in prompt                     # era reaches the LLM
    assert "TinyBand" not in prompt                   # junk-filtered out of the table


def test_discover_caps_at_max_artists(tmp_path: Path):
    cols = [{"identifier": f"A{i}", "title": f"Artist {i}", "downloads": 60000}
            for i in range(15)]
    ws = RunWorkspace(tmp_path, "r1")
    fake = FakeProvider(completes=[matches(*((f"A{i}", "fits") for i in range(15)))])
    got = run_discover(ws, fake, StubIA(collections=cols, items=[]), crit(),
                       cache_dir=tmp_path / "cache", max_artists=10)
    assert len(got) == 10


def test_discover_default_budget_matches_llama_artists(tmp_path: Path):
    # test-driving a query with `llama artists` (limit 20) must preview the
    # same slate a profile/find discovery sees
    cols = [{"identifier": f"A{i}", "title": f"Artist {i}", "downloads": 60000}
            for i in range(25)]
    ws = RunWorkspace(tmp_path, "r1")
    fake = FakeProvider(completes=[matches(*((f"A{i}", "fits") for i in range(25)))])
    got = run_discover(ws, fake, StubIA(collections=cols, items=[]), crit(),
                       cache_dir=tmp_path / "cache")
    assert len(got) == 20


def test_zero_matches_writes_empty(tmp_path: Path):
    ws = RunWorkspace(tmp_path, "r1")
    fake = FakeProvider(completes=[matches()])
    assert run_discover(ws, fake, StubIA(), crit(), cache_dir=tmp_path / "cache") == []
    assert json.loads(ws.artists.read_text()) == []


def test_skip_if_exists(tmp_path: Path):
    ws = RunWorkspace(tmp_path, "r1")
    run_discover(ws, FakeProvider(completes=[matches(("JoanBaez", "x"))]),
                 StubIA(), crit(), cache_dir=tmp_path / "cache")
    again = run_discover(ws, FakeProvider(), StubIA(), crit(),
                         cache_dir=tmp_path / "cache")
    assert again[0]["identifier"] == "JoanBaez"


# --- build_roster -----------------------------------------------------------

KW = dict(min_recordings=25, min_downloads=50000, max_artists=20)


def roster(tmp_path, fake, criteria, ia=None, ws=None, similar=None, **kw):
    ws = ws or RunWorkspace(tmp_path, "r1")
    ia = ia or StubIA()
    providers = {"find_artists": fake} if fake is not None else {}
    if similar is not None:
        providers["find_similar_artists"] = similar
    return ws, ia, build_roster(ws, providers, ia, criteria,
                                cache_dir=tmp_path / "cache", **{**KW, **kw})


def crit_with(**kw) -> Criteria:
    return crit().model_copy(update=kw)


def test_roster_no_new_fields_matches_today(tmp_path: Path):
    fake = FakeProvider(completes=[matches(("JoanBaez", "x"), ("DocWatson", "y"))])
    ws, _, res = roster(tmp_path, fake, crit())
    assert [r["identifier"] for r in res.rows] == ["JoanBaez", "DocWatson"]
    assert {r["source"] for r in res.rows} == {"matched"}
    assert res.discovered is True
    ref = FakeProvider(completes=[matches(("JoanBaez", "x"), ("DocWatson", "y"))])
    run_discover(RunWorkspace(tmp_path / "other", "r1"), ref, StubIA(), crit(),
                 cache_dir=tmp_path / "cache2")
    assert fake.calls[0][1] == ref.calls[0][1]
    assert json.loads(ws.artists.read_text()) == res.rows


def test_roster_pins_added_and_absent_from_inventory(tmp_path: Path):
    fake = FakeProvider(completes=[matches(("JoanBaez", "x"))])
    _, _, res = roster(tmp_path, fake, crit_with(artists=["DocWatson"]))
    assert "DocWatson" not in fake.calls[0][1]
    # the unfiltered index is already loaded on this path, so the pin echoes its title
    assert res.rows[-1] == {"identifier": "DocWatson", "title": "Doc and Merle Watson",
                            "source": "pinned"}
    assert res.rows[0]["identifier"] == "JoanBaez"


def test_roster_pinned_and_matched_dedupes(tmp_path: Path):
    fake = FakeProvider(completes=[matches(("DocWatson", "x"))])
    _, _, res = roster(tmp_path, fake, crit_with(artists=["DocWatson"]))
    # pins are removed from the matcher pool, so the stray id is dropped as
    # unknown and the pin appears exactly once
    assert [(r["identifier"], r["source"]) for r in res.rows] == [("DocWatson", "pinned")]


def test_roster_excludes_absent_from_inventory_and_rows(tmp_path: Path):
    fake = FakeProvider(completes=[matches(("JoanBaez", "x"), ("DocWatson", "y"))])
    _, _, res = roster(tmp_path, fake, crit_with(exclude_artists=["JoanBaez"]))
    assert "JoanBaez" not in fake.calls[0][1]
    assert "JoanBaez" not in [r["identifier"] for r in res.rows]
    assert res.excluded == ["JoanBaez"]
    assert res.excluded_titles == ["Joan Baez"]
    assert res.unknown_excludes == []


def test_roster_unknown_exclude_reported(tmp_path: Path, caplog):
    fake = FakeProvider(completes=[matches(("JoanBaez", "x"))])
    with caplog.at_level("WARNING", logger="llama"):
        _, _, res = roster(tmp_path, fake, crit_with(exclude_artists=["NoSuchBand"]))
    warns = [r for r in caplog.records if r.getMessage() == "exclude: unknown identifier NoSuchBand"]
    assert len(warns) == 1
    assert res.unknown_excludes == ["NoSuchBand"]
    assert res.excluded == []
    assert [r["identifier"] for r in res.rows] == ["JoanBaez"]


def test_roster_empty_matched_with_pins_is_not_empty(tmp_path: Path):
    fake = FakeProvider(completes=[matches()])
    _, _, res = roster(tmp_path, fake, crit_with(artists=["DocWatson"]))
    assert [(r["identifier"], r["source"]) for r in res.rows] == [("DocWatson", "pinned")]


def test_roster_single_artist_path_returns_none(tmp_path: Path):
    ia = StubIA()
    c = Criteria(query="the dead", collection="GratefulDead")
    ws, _, res = roster(tmp_path, None, c, ia=ia)
    assert res is None
    assert ia.queries == []
    assert not ws.artists.exists()


def test_roster_single_artist_path_with_pins(tmp_path: Path):
    ia = StubIA()
    c = Criteria(query="the dead", collection="GratefulDead", artists=["DocWatson"])
    ws, _, res = roster(tmp_path, None, c, ia=ia)
    assert [(r["identifier"], r["source"]) for r in res.rows] == [("DocWatson", "pinned")]
    assert json.loads(ws.artists.read_text()) == res.rows
    assert res.discovered is False
    assert ia.queries == []


def test_roster_fixed_returns_pins_no_llm(tmp_path: Path):
    ia = StubIA()
    _, _, res = roster(tmp_path, None, crit_with(artists=["DocWatson"], fixed_roster=True), ia=ia)
    assert [r["identifier"] for r in res.rows] == ["DocWatson"]
    assert res.discovered is False
    assert ia.queries == []


def test_roster_fixed_resume_not_discovered(tmp_path: Path):
    ws = RunWorkspace(tmp_path, "r1")
    ws.artists.parent.mkdir(parents=True, exist_ok=True)
    ws.artists.write_text(json.dumps([{"identifier": "Old", "title": "Old"}]))
    _, _, res = roster(tmp_path, None, crit_with(artists=["DocWatson"], fixed_roster=True), ws=ws)
    assert json.loads(ws.artists.read_text()) == res.rows
    assert res.discovered is False
    assert [r["identifier"] for r in res.rows] == ["DocWatson"]


def test_roster_resume_reuses_artifact_without_source(tmp_path: Path):
    ws = RunWorkspace(tmp_path, "r1")
    ws.artists.parent.mkdir(parents=True, exist_ok=True)
    ws.artists.write_text(json.dumps([{"identifier": "A", "title": "A"}]))
    fake = FakeProvider(completes=[])
    _, _, res = roster(tmp_path, fake, crit(), ws=ws)
    assert res.rows == [{"identifier": "A", "title": "A", "source": "matched"}]
    assert res.discovered is True
    assert fake.calls == []


def test_roster_resume_recomputes_exclude_report(tmp_path: Path):
    ws = RunWorkspace(tmp_path, "r1")
    ws.artists.parent.mkdir(parents=True, exist_ok=True)
    ws.artists.write_text(json.dumps([{"identifier": "A", "title": "A"}]))
    fake = FakeProvider(completes=[])
    _, _, res = roster(tmp_path, fake, crit_with(exclude_artists=["JoanBaez", "NoSuchBand"]), ws=ws)
    assert fake.calls == []
    assert res.excluded == ["JoanBaez"]
    assert res.unknown_excludes == ["NoSuchBand"]


# --- seeding (find_similar_artists) ---

def seed_crit(**kw) -> Criteria:
    return crit_with(similar_to_pinned=True, artists=["DocWatson"], **kw)


def test_seed_flag_off_one_call(tmp_path: Path):
    fake = FakeProvider(completes=[matches(("JoanBaez", "x"))])
    sim = FakeProvider(completes=[])
    roster(tmp_path, fake, crit_with(artists=["DocWatson"]), similar=sim)
    assert sim.calls == []


def test_seed_call_inventory_excludes_seeds_and_matched(tmp_path: Path):
    fake = FakeProvider(completes=[matches(("JoanBaez", "x"))])
    sim = FakeProvider(completes=[matches(("GratefulDead", "z"))])
    roster(tmp_path, fake, seed_crit(), similar=sim)
    prompt = sim.calls[0][1]
    inv = prompt.split("Inventory:")[-1]
    assert "JoanBaez" not in inv and "DocWatson" not in inv
    assert "GratefulDead" in inv
    seed_block = prompt.split("Inventory:")[0]
    assert "DocWatson" in seed_block
    assert "Pick up to 3 artists" in prompt  # min(6, 3 * 1)


def test_seed_results_added_after_matched_before_pins(tmp_path: Path):
    fake = FakeProvider(completes=[matches(("JoanBaez", "x"))])
    sim = FakeProvider(completes=[matches(("GratefulDead", "z"))])
    _, _, res = roster(tmp_path, fake, seed_crit(), similar=sim)
    assert [(r["identifier"], r["source"]) for r in res.rows] == [
        ("JoanBaez", "matched"), ("GratefulDead", "similar"), ("DocWatson", "pinned")]
    assert res.rows[1]["title"] == "Grateful Dead"


def test_seed_drops_invented_and_seed_identifiers(tmp_path: Path, caplog):
    fake = FakeProvider(completes=[matches(("JoanBaez", "x"))])
    sim = FakeProvider(completes=[matches(("Invented", "a"), ("DocWatson", "b"),
                                          ("JoanBaez", "c"), ("GratefulDead", "d"))])
    with caplog.at_level("WARNING", logger="llama"):
        _, _, res = roster(tmp_path, fake, seed_crit(), similar=sim)
    assert [(r["identifier"], r["source"]) for r in res.rows] == [
        ("JoanBaez", "matched"), ("GratefulDead", "similar"), ("DocWatson", "pinned")]
    msgs = [r.getMessage() for r in caplog.records if "find_similar_artists: dropping" in r.getMessage()]
    assert len(msgs) == 3
    assert "find_similar_artists: dropping seed identifier 'DocWatson'" in msgs
    assert "find_similar_artists: dropping unknown identifier 'Invented'" in msgs


def test_seed_pin_missing_from_index_uses_label(tmp_path: Path):
    fake = FakeProvider(completes=[matches(("JoanBaez", "x"))])
    sim = FakeProvider(completes=[matches()])
    roster(tmp_path, fake, crit_with(similar_to_pinned=True, artists=["NotInIndex"]), similar=sim)
    seed_block = sim.calls[0][1].split("Inventory:")[0]
    assert "NotInIndex | NotInIndex | ?" in seed_block


def test_seed_inventory_excludes_excluded(tmp_path: Path):
    fake = FakeProvider(completes=[matches(("GratefulDead", "x"))])
    sim = FakeProvider(completes=[matches()])
    roster(tmp_path, fake, seed_crit(exclude_artists=["JoanBaez"]), similar=sim)
    assert "JoanBaez" not in sim.calls[0][1]


def test_seed_skipped_when_discover_did_not_run(tmp_path: Path, caplog):
    sim = FakeProvider(completes=[])
    c = Criteria(query="the dead", collection="GratefulDead", artists=["DocWatson"],
                 similar_to_pinned=True)
    with caplog.at_level("INFO", logger="llama"):
        _, _, res = roster(tmp_path, None, c, similar=sim)
    assert sim.calls == []
    assert any(r.getMessage() == "similar_to_pinned: skipped, discover did not run"
               for r in caplog.records)


def test_seed_limit_uses_similar_limit_when_smaller(tmp_path: Path):
    fake = FakeProvider(completes=[matches(("JoanBaez", "x"))])
    sim = FakeProvider(completes=[matches()])
    roster(tmp_path, fake, seed_crit(similar_limit=2), similar=sim)
    assert "Pick up to 2 artists" in sim.calls[0][1]


def test_roster_fixed_with_excludes_survives_index_outage(tmp_path: Path, caplog, monkeypatch):
    from llama.ia_client import IAError
    import llama.stages.discover as disc

    def boom(*a, **k):
        raise IAError("archive.org down")
    monkeypatch.setattr(disc, "load_or_build", boom)
    with caplog.at_level("WARNING", logger="llama"):
        _, _, res = roster(tmp_path, None, crit_with(artists=["DocWatson"], fixed_roster=True,
                                                     exclude_artists=["JoanBaez"]))
    assert [r["identifier"] for r in res.rows] == ["DocWatson"]
    assert res.excluded == [] and res.unknown_excludes == []
    assert any("exclude report skipped" in r.getMessage() for r in caplog.records)
