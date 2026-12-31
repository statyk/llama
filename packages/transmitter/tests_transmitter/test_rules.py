from datetime import date

import pytest

from tests_transmitter.helpers import show_piece
from transmitter import rules
from transmitter.clock import BlockConfig, ClockConfig, Occurrence, Prefer, RotationConfig
from transmitter.grid import iso_to_us
from transmitter.history import Recency

TZ = "America/New_York"
DAY = 86_400_000_000
HOUR = 3_600_000_000
SLOT = iso_to_us("2026-11-03T01:00:00Z")          # 20:00 on 2026-11-02 in New York


def clock(**rotation):
    return ClockConfig(timezone=TZ, rotation=RotationConfig(**rotation),
                       block=[BlockConfig(name="b", start="20:00")])


def occ(prefer=()):
    b = BlockConfig(name="b", start="20:00", profiles=["dead"], prefer=list(prefer))
    return Occurrence(b, SLOT, SLOT - 15 * 60_000_000, SLOT + 15 * 60_000_000, SLOT + 4 * HOUR,
                      date(2026, 11, 2))


def aired(rec, piece, us):
    return rec.with_piece(piece, us)


def test_never_aired_outranks_recently_aired():
    a = show_piece("a", artist="A", date="1980-01-05")
    b = show_piece("b", artist="B", date="1980-01-06")
    rec = aired(Recency(), a, SLOT - DAY)
    ck = clock()
    assert rules.score(b, occ(), rec, ck, SLOT) == 1.0
    assert rules.score(a, occ(), rec, ck, SLOT) == pytest.approx(0.9 / 45)
    # past the gap the term saturates at 0.9: never aired still ranks first
    rec_old = aired(Recency(), a, SLOT - 90 * DAY)
    assert rules.score(a, occ(), rec_old, ck, SLOT) == pytest.approx(0.9)


def test_gap_zero_disables_the_gap_rule_without_dividing():
    a = show_piece("a", artist="A", date="1980-01-05")
    rec = aired(Recency(), a, SLOT - HOUR)
    ck = clock(concert_gap_days=0)
    # gap 0: the recency term grows over GAP0_RECENCY_HORIZON_DAYS (an hour ago: almost nothing)
    assert rules.score(a, occ(), rec, ck, SLOT) == pytest.approx(0.9 * (1 / 24) / 365)
    assert rules.score(show_piece("n", date="1980-01-06"), occ(), rec, ck, SLOT) == 1.0
    assert rules.violations([a, a], None, occ(), rec, ck, [SLOT, SLOT + HOUR])[1] == 0


def test_gap_zero_ranks_least_recently_aired_first():
    assert rules.GAP0_RECENCY_HORIZON_DAYS == 365
    ck = clock(concert_gap_days=0)
    rec = Recency()
    shows = {}
    for days in (1, 60, 400):
        p = shows[days] = show_piece(f"s{days}", artist=f"A{days}", date="1980-01-05")
        rec = aired(rec, p, SLOT - days * DAY)
    never = show_piece("n", artist="N", date="1980-01-05")
    score = {k: rules.score(p, occ(), rec, ck, SLOT) for k, p in shows.items()}
    assert rules.score(never, occ(), rec, ck, SLOT) == 1.0 > score[400] > score[60] > score[1]
    assert score[400] == pytest.approx(0.9)                     # saturates past the horizon
    assert score[60] == pytest.approx(0.9 * 60 / 365) and score[1] == pytest.approx(0.9 / 365)
    # gap > 0 is unchanged
    assert rules.recency_term(SLOT - 60 * DAY, SLOT, 45) == 0.9
    assert rules.recency_term(SLOT - 9 * DAY, SLOT, 45) == pytest.approx(0.9 * 9 / 45)


def test_huge_gap_loads_and_scores_without_overflow():
    a = show_piece("a", artist="A", date="1980-01-05")
    rec = aired(Recency(), a, SLOT - 400 * DAY)
    ck = clock(concert_gap_days=1e300)
    assert 0.0 <= rules.score(a, occ(), rec, ck, SLOT) < 1e-290
    assert rules.violations([a], None, occ(), rec, ck, [SLOT])[1] == 1


def test_on_this_day_boost_uses_the_slot_local_date():
    ck = clock()
    local = show_piece("l", date="1977-11-02")      # local month-day at SLOT
    utc = show_piece("u", date="1977-11-03")        # the UTC date at SLOT: no boost
    assert rules.score(local, occ(), Recency(), ck, SLOT) == 1.0 + 3.0
    assert rules.score(utc, occ(), Recency(), ck, SLOT) == 1.0
    # the block's own on_this_day overrides the rotation default
    o = occ([Prefer(on_this_day=5.0)])
    assert rules.score(local, o, Recency(), ck, SLOT) == 1.0 + 5.0
    assert rules.score(local, occ(), Recency(), clock(on_this_day_weight=0.5), SLOT) == 1.5


def test_years_preference_adds_its_weight():
    ck = clock()
    o = occ([Prefer(years="1972-1977", weight=1.5), Prefer(years="1977", weight=0.25)])
    assert rules.score(show_piece("a", date="1977-05-08"), o, Recency(), ck, SLOT) == 1.0 + 1.5 + 0.25
    assert rules.score(show_piece("b", date="1972-01-01"), o, Recency(), ck, SLOT) == 1.0 + 1.5
    assert rules.score(show_piece("c", date="1978-05-08"), o, Recency(), ck, SLOT) == 1.0
    assert rules.score(show_piece("d", date=None), o, Recency(), ck, SLOT) == 1.0


def test_huge_weights_score_infinite_not_nan():
    o = occ([Prefer(years="1977", weight=1e308), Prefer(years="1970-1980", weight=1e308)])
    s = rules.score(show_piece("a", date="1977-05-08"), o, Recency(), clock(), SLOT)
    assert s == float("inf")


def test_violations_count_each_rule():
    ck = clock()
    earlier = show_piece("e", artist="Day", date="1977-05-08")
    gapped = show_piece("g", artist="Gap", date="1990-01-01")
    rec = aired(aired(Recency(), earlier, SLOT - 2 * HOUR), gapped, SLOT - 3 * DAY)
    o = occ()
    # adjacency: same artist as prev_artist, then as the show before it
    adj = [show_piece("a1", artist="Prev", date="1980-01-01"), show_piece("a2", artist="Prev", date="1981-01-01")]
    assert rules.violations(adj, "Prev", o, rec, ck, [SLOT, SLOT + HOUR]) == (2, 0, 1, 0, 0)
    # gap: aired 3 days ago, and twice in the sequence
    assert rules.violations([gapped], None, o, rec, ck, [SLOT]) == (0, 1, 0, 0, 0)
    x = show_piece("x", artist="X", date="1980-02-02")
    y = show_piece("y", artist="Y", date="1980-02-03")
    assert rules.violations([x, y, x], None, o, rec, ck, [SLOT, SLOT + HOUR, SLOT + 2 * HOUR]) == (0, 1, 1, 1, 0)
    # artist_window: the artist aired 2 h ago; era: same artist and year 2 h ago
    other_year = show_piece("d1", artist="Day", date="1980-01-01")
    same_year = show_piece("d2", artist="Day", date="1977-12-31")
    assert rules.violations([other_year], None, o, rec, ck, [SLOT]) == (0, 0, 1, 0, 0)
    assert rules.violations([same_year], None, o, rec, ck, [SLOT]) == (0, 0, 1, 1, 0)
    # past local midnight but 7 h later: still inside the window; 18 h later is clean
    assert rules.violations([same_year], None, o, rec, ck, [SLOT + 5 * HOUR]) == (0, 0, 1, 1, 0)
    assert rules.violations([same_year], None, o, rec, ck, [SLOT + 16 * HOUR]) == (0, 0, 0, 0, 0)


def test_violations_single_artist_exemption():
    # spec "What counts as a bend": a single-artist pool cannot avoid the same artist in a
    # pair or within the window, so for its shows (`exempt`) those two rules are not applied;
    # gap and era (same artist and year: avoidable within the pool) still are
    ck = clock()
    earlier = show_piece("e", artist="GD", date="1972-01-01")
    gapped = show_piece("g", artist="GD", date="1990-01-01")
    rec = aired(aired(Recency(), earlier, SLOT - 2 * HOUR), gapped, SLOT - 3 * DAY)
    o = occ()
    a1 = show_piece("a1", artist="GD", date="1980-01-01")
    a2 = show_piece("a2", artist="GD", date="1972-06-01")       # era: 1972 aired 2 h before
    a3 = show_piece("a3", artist="GD", date="1980-05-05")       # era: 1980 earlier in the sequence
    seq, starts = [a1, a2, a3, gapped], [SLOT + i * HOUR for i in range(4)]
    assert rules.violations(seq, "GD", o, rec, ck, starts) == (4, 1, 4, 2, 0)
    mono = frozenset(p.slug for p in seq)
    assert rules.violations(seq, "GD", o, rec, ck, starts, exempt=mono) == (0, 1, 0, 2, 0)
    # a show outside the exempt set (fill by the same artist) is counted as always,
    # against the exempt shows before it and the history alike
    fill = show_piece("f", artist="GD", date="1985-01-01")
    assert rules.violations([a1, fill], "GD", o, rec, ck, starts[:2], exempt=frozenset({"a1"})) == (1, 0, 1, 0, 0)
    # the default is no exemption
    assert rules.violations([a1, fill], "GD", o, rec, ck, starts[:2]) == (2, 0, 2, 0, 0)


def test_artist_window_is_18_elapsed_hours():
    ck, o, us = clock(), occ(), 1
    mine = show_piece("m", artist="A", date="1980-01-01")

    def v(ago, year="1990"):
        rec = Recency().with_piece(show_piece("e", artist="A", date=f"{year}-05-05"), SLOT - ago)
        return rules.violations([mine], None, o, rec, ck, [SLOT])

    assert rules.ARTIST_WINDOW_HOURS == 18
    assert v(18 * HOUR) == (0, 0, 0, 0, 0)                  # exactly 18 h: fine
    assert v(18 * HOUR - us) == (0, 0, 1, 0, 0)
    assert v(18 * HOUR - us, year="1980") == (0, 0, 1, 1, 0)
    assert v(18 * HOUR, year="1980") == (0, 0, 0, 0, 0)


def test_artist_window_crosses_midnight_and_ignores_the_date():
    ck, o = clock(), occ()
    late = show_piece("dtb04", artist="DTB", date="2004-12-30")
    again = show_piece("dtb08", artist="DTB", date="2008-12-31")
    t0, t1 = iso_to_us("2026-12-31T03:31:57Z"), iso_to_us("2026-12-31T19:24:00Z")     # 22:31, then 14:24
    assert rules.violations([again], None, o, Recency().with_piece(late, t0), ck, [t1]) == (0, 0, 1, 0, 0)
    # the same local date but over 18 h apart: 00:15 and 22:45
    t0, t1 = iso_to_us("2026-12-31T05:15:00Z"), iso_to_us("2027-01-01T03:45:00Z")
    assert rules.violations([again], None, o, Recency().with_piece(late, t0), ck, [t1]) == (0, 0, 0, 0, 0)


def test_artist_window_is_elapsed_time_over_the_autumn_change():
    # 22:31 EDT on 2026-10-31; clocks go back at 02:00; 18 h later is 15:31 EST
    ck, o = clock(), occ()
    rec = Recency().with_piece(show_piece("a", artist="A", date="1980-01-01"), iso_to_us("2026-11-01T02:31:00Z"))
    b = show_piece("b", artist="A", date="1990-01-01")
    assert rules.violations([b], None, o, rec, ck, [iso_to_us("2026-11-01T20:30:00Z")])[2] == 1
    assert rules.violations([b], None, o, rec, ck, [iso_to_us("2026-11-01T20:31:00Z")])[2] == 0


def test_artist_window_within_a_sequence():
    ck, o = clock(), occ()
    a, x, b = (show_piece("a", artist="A", date="1980-01-01"), show_piece("x", artist="X", date="1970-01-01"),
               show_piece("b", artist="A", date="1980-09-09"))
    at = [SLOT, SLOT + HOUR, SLOT + 17 * HOUR]
    assert rules.violations([a, x, b], None, o, Recency(), ck, at) == (0, 0, 1, 1, 0)
    at[2] = SLOT + 18 * HOUR
    assert rules.violations([a, x, b], None, o, Recency(), ck, at) == (0, 0, 0, 0, 0)


def test_profile_repeat_counts_only_in_variety_blocks():
    ck = clock()
    variety = Occurrence(BlockConfig(name="v", start="20:00"), SLOT, SLOT, SLOT, SLOT + 4 * HOUR,
                         date(2026, 11, 2))

    def s(slug, profile):
        return show_piece(slug, artist=slug, date="1980-01-01", profile=profile)

    seq = [s("j1", "jam"), s("f", "funk"), s("j2", "jam"), s("j3", "jam")]
    at = [SLOT + i * HOUR for i in range(4)]
    assert rules.RULES[-1] == "profile_repeat"
    assert rules.violations(seq, None, variety, Recency(), ck, at) == (0, 0, 0, 0, 2)
    assert rules.violations(seq, None, occ(), Recency(), ck, at) == (0, 0, 0, 0, 0)
    assert rules.violations(seq[:2], None, variety, Recency(), ck, at[:2],
                            placed_profiles={"funk"}) == (0, 0, 0, 0, 1)
    none = [s("n1", None), s("n2", None)]
    assert rules.violations(none, None, variety, Recency(), ck, at[:2]) == (0, 0, 0, 0, 0)


def test_violations_ignore_unknown_artists_and_years():
    ck = clock()
    a = show_piece("a", artist=None, date=None)
    b = show_piece("b", artist=None, date=None)
    assert rules.violations([a, b], None, occ(), Recency(), ck, [SLOT, SLOT + HOUR]) == (0, 0, 0, 0, 0)


def test_rules_are_hardest_first():
    assert rules.RULES == ("adjacency", "gap", "artist_window", "era", "profile_repeat")


def test_tie_rank_is_stable_and_seeded():
    assert rules.tie_rank(7, "alpha") == rules.tie_rank(7, "alpha")
    assert rules.tie_rank(7, "alpha") != rules.tie_rank(8, "alpha")
