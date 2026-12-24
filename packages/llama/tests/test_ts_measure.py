from datetime import date

import pytest

from llama.ts_measure import (
    FRESH_EARLY_DAYS,
    FRESH_UPLOAD_DAYS,
    MIN_FRESH_COHORT,
    NO_EVIDENCE_AGE_DAYS,
    catalogue_rates,
    cohort_populations,
    is_fresh_show,
    show_percentile,
    parse_title_venue,
    percentile,
    rate,
    show_rate,
)

TODAY = date(2026, 11, 9)


def test_rate_none_under_75_days():
    assert NO_EVIDENCE_AGE_DAYS == 75
    assert rate(0, "2026-10-01", TODAY) is None
    assert rate(500, None, TODAY) is None
    assert rate(500, "garbage", TODAY) is None


def test_rate_boundary_74_vs_75():
    d75 = date.fromordinal(TODAY.toordinal() - 75).isoformat()
    d74 = date.fromordinal(TODAY.toordinal() - 74).isoformat()
    assert rate(150, d74, TODAY) is None
    assert rate(150, d75, TODAY) == 2.0


def test_rate_steady_and_formats():
    assert rate(100, "2026-01-09 14:03:11", TODAY) == pytest.approx(100 / 304)
    assert rate(100, "2026-01-09T14:03:11Z", TODAY) == pytest.approx(100 / 304)
    # evidence-bearing but downloads missing/None counts as zero downloads
    assert rate(None, "2026-01-09T14:03:11Z", TODAY) == 0.0
    # future addeddate: no evidence
    assert rate(5, "2027-01-01", TODAY) is None


def test_show_rate_takes_best():
    items = [
        {"identifier": "a", "downloads": 10, "addeddate": "2026-01-09"},
        {"identifier": "b", "downloads": 400, "addeddate": "2026-01-09"},
        {"identifier": "c", "downloads": 0, "addeddate": "2026-11-01"},
        {"identifier": "d", "downloads": 9, "addeddate": None},
    ]
    assert show_rate(items, TODAY) == pytest.approx(400 / 304)
    assert show_rate([items[2], items[3]], TODAY) is None
    assert show_rate([], TODAY) is None


def test_percentile_bounds():
    pop = [1.0, 2.0, 3.0, 4.0]
    assert percentile(1.0, pop) == 25.0
    assert percentile(1.0, pop) > 0
    assert percentile(4.0, pop) == 100.0
    assert percentile(2.5, pop) == 50.0


def test_percentile_empty_population_is_none():
    assert percentile(1.0, []) is None


def test_catalogue_rates_drops_nones():
    store = {
        "1997-11-22": [{"identifier": "a", "downloads": 304, "addeddate": "2026-01-09"}],
        "1998-01-01": [{"identifier": "b", "downloads": 0, "addeddate": "2026-11-01"}],
        "1999-01-01": [{"identifier": "c", "downloads": 3, "addeddate": None}],
    }
    assert catalogue_rates(store, TODAY) == [pytest.approx(1.0)]


def test_parse_title_venue_three_forms():
    assert parse_title_venue(
        "Phish - 1999-07-12 - Tweeter Center - Mansfield, MA"
    ) == ("Tweeter Center", "Mansfield, MA")
    assert parse_title_venue("Phish Live at The Centrum on 1993-12-30") == ("The Centrum", None)
    assert parse_title_venue("Phish 1977-05-08 @ Old Waldorf, SF") == ("Old Waldorf", "SF")
    assert parse_title_venue(
        "PHiSH 2009-08-08 @ The Gorge Amphitheatre - George, WA - Nakamichi CM700/CP702"
    ) == ("The Gorge Amphitheatre", "George, WA")
    assert parse_title_venue("Phish @ Old Waldorf, SF") == ("Old Waldorf", "SF")


@pytest.mark.parametrize("title", [
    "Phish 1997-11-22",
    "Phish - 1997-11-22",
    "Phish - 1997-11-22 - Set 1",
    "Jerry Garcia live at 1980-03-04",
    "Jerry Garcia Live on 1980-03-04",
    "Phish Live at on 1993-12-30",
    "Phish @ 1997-11-22",
    "",
])
def test_parse_title_venue_rejects(title):
    assert parse_title_venue(title) == (None, None)


def test_venue_never_a_date():
    v, c = parse_title_venue("Phish - 1999-07-12 - 1999-07-12 - Mansfield, MA")
    assert v is None


def test_live_at_splits_city():
    assert parse_title_venue(
        "Jerry Garcia live at Keystone, Berkeley, CA on 1974-01-17"
    ) == ("Keystone", "Berkeley, CA")


@pytest.mark.parametrize("title", [
    "Phish 1997-11-22 mk4 hv-32p @ 9624.fixed",
    "Phish 1997-11-22 Schoeps @ 24/96",
    "Phish 1997-11-22 Schoeps @ 2496",
])
def test_at_sign_rejects_bitrate(title):
    assert parse_title_venue(title) == (None, None)


@pytest.mark.parametrize("title", [
    "Phish - 1999-07-12 - Unknown Venue - Somewhere, NY",
    "Phish - 1999-07-12 - unknown Date & Location",
    "Phish - 1999-07-12 - Demo",
    "Phish Live at Demo Tape on 1999-07-12",
])
def test_placeholder_venues_are_none(title):
    assert parse_title_venue(title) == (None, None)


def test_city_trailing_format_tag_stripped():
    assert parse_title_venue(
        "Phish - 2018-10-20 - Hampton Coliseum - Hampton, VA[FLAC 24-48]"
    ) == ("Hampton Coliseum", "Hampton, VA")


def test_percentile_all_ties_is_100():
    assert percentile(5.0, [5.0, 5.0, 5.0]) == 100.0


def _it(added, downloads=100):
    return {"identifier": "x", "downloads": downloads, "addeddate": added}


def _plus(d, n):
    return date.fromordinal(date.fromisoformat(d).toordinal() + n).isoformat()


def test_is_fresh_show_boundaries():
    assert (FRESH_UPLOAD_DAYS, FRESH_EARLY_DAYS, MIN_FRESH_COHORT) == (60, 7, 30)
    s = "2025-06-01"
    assert is_fresh_show(s, [_it(_plus(s, 60))])
    assert not is_fresh_show(s, [_it(_plus(s, 61))])
    assert is_fresh_show(s, [_it(_plus(s, -7))])
    assert not is_fresh_show(s, [_it(_plus(s, -8))])
    assert is_fresh_show(s, [_it(_plus(s, 400)), _it(_plus(s, 3))])   # any recording
    assert not is_fresh_show("1997-11-xx", [_it("1997-11-25")])
    assert not is_fresh_show(s, [_it(None)])
    assert not is_fresh_show(s, [])


def test_fresh_flag_ignores_rate_age():
    # The fresh upload is too young for a rate; an older upload under the same
    # date key carries the show's rate. The show still counts as fresh.
    s = "2026-09-20"
    items = [_it("2026-09-25", 50)]           # 5 days after: fresh, but < 75 days old
    assert is_fresh_show(s, items)
    store = {s: items + [_it("2025-01-01", 900)]}  # mis-keyed old upload carries the rate
    pops = cohort_populations(store, TODAY)
    assert pops.fresh == [pytest.approx(900 / (TODAY - date(2025, 1, 1)).days)]
    assert pops.other == []


def _cohort_store(n_fresh):
    """n_fresh fresh shows (2025, uploaded 2 days after, 200+i downloads) plus
    archival 1990s shows uploaded 2024-01-01 with 10..90 downloads. Every fresh
    show's raw rate (about 0.30/day) beats every archival one (at most 0.086)."""
    st = {}
    for i in range(n_fresh):
        s = _plus("2025-01-01", i)
        st[s] = [_it(_plus(s, 2), 200 + i)]
    for i in range(9):
        st[f"199{i}-05-05"] = [_it("2024-01-01", 10 * (i + 1))]
    return st


def test_cohort_populations_split():
    pops = cohort_populations(_cohort_store(30), TODAY)
    assert pops.split is True
    assert len(pops.fresh) == 30 and len(pops.other) == 9
    assert sorted(pops.all) == sorted(pops.fresh + pops.other)
    assert pops.all == catalogue_rates(_cohort_store(30), TODAY)
    assert cohort_populations(_cohort_store(29), TODAY).split is False


def test_show_percentile_ranks_within_cohort():
    st = _cohort_store(30)
    pops = cohort_populations(st, TODAY)
    top_archival = "1998-05-05"   # 90 downloads: the best archival show
    weakest_fresh = "2025-01-01"  # 200 downloads: the weakest fresh show, yet a higher raw rate
    assert show_rate(st[weakest_fresh], TODAY) > show_rate(st[top_archival], TODAY)
    assert show_percentile(top_archival, st[top_archival], pops, TODAY) == 100.0
    assert show_percentile(weakest_fresh, st[weakest_fresh], pops, TODAY) == pytest.approx(100 / 30)


def test_below_min_cohort_matches_today():
    st = _cohort_store(29)
    pops = cohort_populations(st, TODAY)
    whole = catalogue_rates(st, TODAY)
    for s, items in st.items():
        assert show_percentile(s, items, pops, TODAY) == percentile(show_rate(items, TODAY), whole)


def test_show_percentile_none_without_rate():
    pops = cohort_populations(_cohort_store(30), TODAY)
    assert show_percentile("2026-10-01", [_it("2026-10-03")], pops, TODAY) is None
