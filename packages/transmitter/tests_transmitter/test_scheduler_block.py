import random
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from tests_transmitter.helpers import library_pieces, show_piece
from transmitter import rules, scheduler
from transmitter.clock import BlockConfig, ClockConfig, Occurrence, Prefer, RotationConfig
from transmitter.errors import PlanError
from transmitter.grid import frame_to_us, iso_to_us
from transmitter.history import Recency
from transmitter.scheduler import BlockPlan, fill_block

TZ = "America/New_York"
E = iso_to_us("2026-11-02T23:00:00Z")          # 18:00 local on 2026-11-02
MIN = 60_000_000
DAY = 86_400_000_000
GAP = 87                                        # 2 s of frames
CLOCK = ClockConfig(timezone=TZ, block=[BlockConfig(name="b", start="18:00")])


def fr(minutes: float) -> int:
    return round(minutes * 60 * 44_100 / 1024)


def at(frame: int) -> int:
    return E + frame_to_us(frame)


def local_date(us: int) -> date:
    return (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=us)).astimezone(ZoneInfo(TZ)).date()


def make_occ(name="b", *, at_min=0.0, profiles=("p",), max_shows=None, early=15.0, late=15.0, prefer=()):
    nominal = E + round(at_min * MIN)
    b = BlockConfig(name=name, start="18:00", profiles=list(profiles), max_shows=max_shows,
                    early_minutes=early, late_minutes=late, prefer=list(prefer))
    return Occurrence(b, nominal, nominal - round(early * MIN), nominal + round(late * MIN),
                      nominal + 6 * 60 * MIN, local_date(nominal))


def nxt(at_min, early=15.0, late=15.0):
    return make_occ("next", at_min=at_min, early=early, late=late)


def sp(slug, minutes, artist=None, *, profile="p", date="1980-01-01"):
    return show_piece(slug, artist=artist or slug.upper(), date=date, profile=profile, frames=fr(minutes))


def fill(occ, next_occ, own, open_pool=(), *, start_frame=0, placed=(), prev_artist=None, rec=None,
         clock=CLOCK, seed=7, used=frozenset(), gap=GAP) -> BlockPlan:
    return fill_block(occ, next_occ, start_frame=start_frame, placed=tuple(placed), own_pool=list(own),
                      open_pool=list(open_pool), boundary_frames=gap, final_boundary_frames=gap,
                      prev_artist=prev_artist, rec=rec if rec is not None else Recency(), clock=clock,
                      epoch_us=E, seed=seed, used=used)


def in_window(plan, next_occ):
    return next_occ.lo_us <= at(plan.landing_frame) <= next_occ.hi_us


def slugs(plan):
    return [p.slug for p in plan.shows]


# --- tier 0 ---------------------------------------------------------------

def test_single_show_landing_in_window_is_tier0():
    own = [sp("s60", 60), sp("s118", 118), sp("s200", 200)]
    n = nxt(120)
    plan = fill(make_occ(), n, own)
    assert slugs(plan) == ["s118"]
    assert plan.tier == 0 and plan.fill_from is None and plan.fill_cause is None and not plan.degraded
    assert plan.landing_frame == fr(118) + GAP and in_window(plan, n)


def test_pair_fills_a_long_block_from_its_own_profile():
    # 4 h jam block, own pool only 2 h and 1.9 h shows -> both chosen, tier 0
    own = [sp("j120", 120, "Moe"), sp("j114", 114, "Panic")]
    n = nxt(240)
    plan = fill(make_occ(), n, own, [sp("f120", 120, "Funk", profile="funk")] + own)
    assert sorted(slugs(plan)) == ["j114", "j120"]
    assert plan.tier == 0 and plan.fill_from is None and in_window(plan, n)
    assert plan.landing_frame == fr(120) + fr(114) + 2 * GAP


def test_own_profile_pair_beats_fill_even_when_pairing_breaks_adjacency():
    # single-artist Dead pool, block needs two shows: tier 0 pair chosen; "adjacency" not in bends
    own = [sp("d1", 120, "Grateful Dead", profile="dead"), sp("d2", 115, "Grateful Dead", profile="dead",
                                                                date="1977-05-08")]
    funk = [sp("f1", 115, "Funk A", profile="funk"), sp("f2", 120, "Funk B", profile="funk")]
    n = nxt(240)
    plan = fill(make_occ(profiles=("dead",)), n, own, own + funk)
    assert sorted(slugs(plan)) == ["d1", "d2"]
    assert plan.tier == 0 and plan.fill_from is None
    assert "adjacency" not in plan.bends and "artist_window" not in plan.bends


def _mono_pool(single_artist="Grateful Dead"):
    """A 4 h block: one single that lands it, aired a day ago (a gap break),
    and a never-aired pair that lands it too; plus an unknown-artist short
    show that lands nothing. History holds the single's airing."""
    single = sp("single", 240, single_artist, profile="dead", date="1966-12-01")
    pair = [sp("p1", 120, "Grateful Dead", profile="dead", date="1986-07-04"),
            sp("p2", 118, "Grateful Dead", profile="dead", date="1977-11-04")]
    unknown = show_piece("unknown", artist=None, date=None, profile="dead", frames=fr(30))
    rec = Recency().with_piece(single, E - DAY)
    return [single, *pair, unknown], rec


@pytest.mark.parametrize("prev", [None, "Grateful Dead"])
@pytest.mark.parametrize("profiles", [("dead",), ()], ids=["profile", "open"])
def test_single_artist_pool_prefers_a_fresh_pair_over_a_recent_single(prev, profiles):
    # spec "What counts as a bend": a rule the pool makes impossible (one artist: the same
    # artist twice a day, or in a pair) is not applied within that pool at all. Counted,
    # the pair's unavoidable adjacency outranked the single's gap break and the few
    # singles that land a block alone repeated daily (Task 10, "Dead-repeat diagnosis").
    own, rec = _mono_pool()
    plan = fill(make_occ(profiles=profiles), nxt(240), own, own, rec=rec, prev_artist=prev)
    assert sorted(slugs(plan)) == ["p1", "p2"] and plan.tier == 0
    # as a variety block the pair also repeats a profile, which the single avoided: the softest
    # rule gives way, never the gap
    assert plan.bends == (() if profiles else ("profile_repeat",))


def test_multi_artist_pool_still_counts_adjacency_before_the_gap():
    # the same block with the single by another artist: two artists, every rule applies,
    # and the pair's adjacency (and artist_window) still loses to the single's gap break
    own, rec = _mono_pool(single_artist="Phish")
    plan = fill(make_occ(profiles=("dead",)), nxt(240), own, own, rec=rec)
    assert slugs(plan) == ["single"] and plan.tier == 0
    assert plan.bends == ("gap",)


def test_fill_after_a_single_artist_pool_counts_its_rules():
    # the exemption is the own pool's: a fill show by the same artist, drawn from the
    # (many-artist) open pool, still breaks adjacency and artist_window, so other fill wins
    # even though the same-artist fill scores higher
    own = [sp("d1", 120, "Grateful Dead", profile="dead", date="1980-01-01")]
    dead_fill = sp("dfill", 118, "Grateful Dead", profile="dead-other", date="1977-05-08")
    other_fill = sp("ffill", 118, "Funk", profile="funk", date="1980-01-01")
    o = make_occ(profiles=("dead",), prefer=[Prefer(years="1977", weight=2.0)])
    plan = fill(o, nxt(240), own, own + [dead_fill, other_fill])
    assert slugs(plan) == ["d1", "ffill"] and plan.tier == 1 and plan.fill_from == 1


def test_open_block_takes_as_many_shows_as_land_it():
    pool = [sp(f"o{i}", 120, f"Band {i}", profile=f"x{i}") for i in range(6)]
    n = nxt(360)
    plan = fill(make_occ(profiles=()), n, pool, pool)
    assert len(plan.shows) == 3 and plan.tier == 0 and in_window(plan, n)


def test_greedy_extension_keeps_the_rules_when_it_can():
    # three shows needed; the best-scoring show shares the previous block's artist
    o = make_occ(profiles=(), prefer=[Prefer(years="1977", weight=2.0)])
    pool = [sp("x1", 120, "X", date="1977-05-08"), sp("a", 120, "A"), sp("b", 121, "B"), sp("c", 119, "C")]
    plan = fill(o, nxt(360), pool, pool, prev_artist="X")
    artists = [p.artist for p in plan.shows]
    assert len(artists) == 3 and "X" in artists and artists[0] != "X" and plan.tier == 0


def test_used_pieces_are_skipped_unless_nothing_else_is_left():
    own = [sp("a", 118, "A"), sp("b", 119, "B")]
    n = nxt(120)
    first = fill(make_occ(), n, own)
    other = fill(make_occ(), n, own, used=frozenset({first.shows[0].slug}))
    assert other.shows[0].slug != first.shows[0].slug
    only = fill(make_occ(), n, own[:1], used=frozenset({"a"}))
    assert slugs(only) == ["a"]


def test_a_block_never_plays_one_piece_twice():
    # one 2 h show and a 4 h block: no (a, a) pair; it plays once and the next block starts early
    own = [sp("a", 120, "A")]
    plan = fill(make_occ(), nxt(240), own)
    assert slugs(plan) == ["a"] and plan.tier == 2


# --- tier 1: fill ---------------------------------------------------------

def test_fill_when_the_own_pool_cannot_reach_the_window():
    # own shows all short (fewer than max_shows of them); tier 1 with fill_cause "pool-short"
    own = [sp("bg1", 60, "Grass A", profile="bluegrass"), sp("bg2", 60, "Grass B", profile="bluegrass")]
    funk = [sp("f1", 110, "Funk A", profile="funk"), sp("f2", 116, "Funk B", profile="funk"),
            sp("f3", 30, "Funk C", profile="funk")]
    n = nxt(240)
    plan = fill(make_occ(profiles=("bluegrass",), max_shows=3), n, own, own + funk)
    assert plan.tier == 1 and plan.fill_cause == "pool-short"
    assert plan.fill_from == 2 and sorted(slugs(plan)[:2]) == ["bg1", "bg2"]
    assert all(p.profile == "funk" for p in plan.shows[2:]) and in_window(plan, n)


def test_fill_with_long_own_shows_that_cannot_combine_is_pool_short():
    own = [sp("o1", 150, "A"), sp("o2", 140, "B")]       # singles land early, the pair overruns
    funk = [sp("f1", 90, "Funk", profile="funk")]
    n = nxt(240)
    plan = fill(make_occ(), n, own, own + funk)
    assert plan.tier == 1 and plan.fill_cause == "pool-short" and plan.fill_from == 1
    assert slugs(plan)[0] in {"o1", "o2"} and in_window(plan, n)


def test_structural_fill_when_block_is_longer_than_max_shows_can_cover():
    own = [sp(f"s{i}", 60, f"Act {i}") for i in range(5)]
    funk = [sp("f1", 120, "Funk A", profile="funk"), sp("f2", 118, "Funk B", profile="funk"),
            sp("f3", 125, "Funk C", profile="funk"), sp("f4", 60, "Funk D", profile="funk")]
    n = nxt(360)
    plan = fill(make_occ(), n, own, own + funk)
    assert plan.tier == 1 and plan.fill_cause == "structural" and plan.fill_from == 2
    assert all(p.profile == "p" for p in plan.shows[:2]) and in_window(plan, n)
    assert len(plan.shows) - plan.fill_from <= 3


def _continue(occ, n, own, open_pool, plan, i, start_frame=0, rec=None):
    """The same block re-filled with plan.shows[:i] placed (rec holding them at their starts)."""
    r = rec if rec is not None else Recency()
    f = start_frame
    for p in plan.shows[:i]:
        r = r.with_piece(p, at(f))
        f += p.frames + GAP
    return fill(occ, n, own, open_pool, rec=r, placed=plan.shows[:i], start_frame=f)


def test_fill_cause_is_judged_on_the_whole_own_pool_from_the_block_start():
    # a, b then fill: the two longest own shows (150 + 140) overrun the window, so the
    # block is pool-short, however many own shows already sit in front of the fill
    # The two 30-min shows make the placed shows matter at i=2: the longest two of
    # the own shows NOT yet placed (c 140 + d 30) would land before the window, i.e.
    # "structural", if "longest" left out the placed a and b.
    a, b, c = sp("a", 60, "A"), sp("b", 150, "B"), sp("c", 140, "C")
    own = [a, b, c, sp("d", 30, "D"), sp("e", 30, "E")]
    funk = [sp("f", 28, "F", profile="funk")]
    occ, n = make_occ(max_shows=2), nxt(240)
    plan = fill(occ, n, own, own + funk)
    assert slugs(plan) == ["a", "b", "f"] and plan.tier == 1 and plan.fill_from == 2
    assert plan.fill_cause == "pool-short"
    for i in (1, 2):
        again = _continue(occ, n, own, own + funk, plan, i)
        assert again.shows == plan.shows[i:] and again.fill_cause == "pool-short"


def test_structural_cause_holds_through_a_continuation():
    own = [sp(f"s{i}", 60, f"Act {i}") for i in range(5)]
    funk = [sp("f1", 120, "Funk A", profile="funk"), sp("f2", 118, "Funk B", profile="funk")]
    occ, n = make_occ(), nxt(360)
    plan = fill(occ, n, own, own + funk)
    assert plan.fill_cause == "structural"
    for i in range(1, plan.fill_from + 1):
        assert _continue(occ, n, own, own + funk, plan, i).fill_cause == "structural"


def test_structural_cause_is_judged_from_the_block_start():
    # two 60-min shows from the block start land before lo (structural); judged from after the
    # first placed show they would not, which must not turn a continuation into "pool-short"
    own = [sp(f"s{i}", 60, f"Act {i}") for i in range(4)]
    funk = [sp("f", 45, "Funk", profile="funk")]
    occ, n = make_occ(), nxt(165)
    plan = fill(occ, n, own, own + funk)
    assert plan.tier == 1 and plan.fill_from == 2 and plan.fill_cause == "structural"
    for i in (1, 2):
        again = _continue(occ, n, own, own + funk, plan, i)
        assert again.shows == plan.shows[i:] and again.fill_cause == "structural"


def test_block_start_counts_the_boundary_after_each_placed_show():
    # a 10-min boundary: from the block's start two 60-min shows land at 140 min, before
    # lo (145): "structural". Dropping the boundary term after the placed show would put
    # the block start 10 min later, land at 150 (inside the window) and say "pool-short".
    gap = fr(10)
    own = [sp(f"s{i}", 60, f"Act {i}") for i in range(4)]
    funk = [sp("f", 20, "Funk", profile="funk")]
    occ, n = make_occ(max_shows=2), nxt(160)
    plan = fill(occ, n, own, own + funk, gap=gap)
    assert plan.tier == 1 and plan.fill_from == 2 and plan.fill_cause == "structural"
    rec, f = Recency(), 0
    for i, p in enumerate(plan.shows[:2], 1):
        rec = rec.with_piece(p, at(f))
        f += p.frames + gap
        again = fill(occ, n, own, own + funk, rec=rec, placed=plan.shows[:i], start_frame=f, gap=gap)
        assert again.shows == plan.shows[i:] and again.fill_cause == "structural"


def test_own_membership_is_the_own_pool_not_the_profile_field():
    # a placed show the caller counts as own (it is in own_pool) is not fill, whatever its profile says
    odd = sp("odd", 60, "Odd", profile="elsewhere")
    own = [odd, sp("b", 58, "B")]
    plan = fill(make_occ(), nxt(120), own, own, start_frame=fr(60) + GAP, placed=(odd,))
    assert slugs(plan) == ["b"] and plan.tier == 0 and plan.fill_from is None


def test_fill_keeps_at_least_one_own_show():
    # a 4 h fill show alone would land on the nominal time; the block still opens with its own show
    own = [sp("o1", 60, "Own")]
    funk = [sp("f240", 240, "Long", profile="funk"), sp("f180", 178, "Mid", profile="funk")]
    n = nxt(240)
    plan = fill(make_occ(), n, own, own + funk)
    assert plan.tier == 1 and slugs(plan) == ["o1", "f180"] and plan.fill_from == 1


def test_no_own_show_follows_fill():
    # the block is already into its fill (a placed show from another profile): fill goes at the end
    a, f = sp("a", 60, "A"), sp("f", 60, "F", profile="funk")
    own = [a, sp("b", 60, "B")]
    funk = [f, sp("g", 58, "G", profile="funk")]
    start = 2 * fr(60) + 2 * GAP
    plan = fill(make_occ(max_shows=3), nxt(180), own, own + funk, start_frame=start, placed=(a, f))
    assert slugs(plan) == ["g"] and plan.fill_from == 0 and plan.tier == 1
    done = fill(make_occ(max_shows=3), nxt(120), own, own + funk, start_frame=start, placed=(a, f))
    assert done.shows == () and done.tier == 1 and done.fill_from is None


def test_open_blocks_have_no_fill_tier():
    pool = [sp("a", 60, "A"), sp("b", 61, "B")]
    plan = fill(make_occ(profiles=()), nxt(240), pool, pool + [sp("f", 120, "F", profile="funk")])
    assert plan.tier == 2 and plan.fill_from is None
    assert set(slugs(plan)) <= {"a", "b"}


# --- tier 2: miss ---------------------------------------------------------

def test_miss_keeps_the_blocks_own_profile():
    # every own show overruns: tier 2, one own show, landing late, no fill
    own = [sp("o190", 190, "A"), sp("o180", 180, "B")]
    funk = [sp("f110", 110, "Funk", profile="funk")]
    n = nxt(120)
    plan = fill(make_occ(), n, own, own + funk)
    assert plan.tier == 2 and slugs(plan) == ["o180"] and plan.fill_from is None
    assert at(plan.landing_frame) > n.hi_us


def test_overlapping_window_plays_late_with_a_miss():
    # the next block's window has already passed at start_frame: one own show still chosen, tier 2, landing late
    own = [sp("a", 100, "A"), sp("b", 90, "B"), sp("c", 95, "C")]
    n = nxt(-60)
    plan = fill(make_occ(), n, own)
    assert plan.tier == 2 and slugs(plan) == ["b"] and at(plan.landing_frame) > n.hi_us


def test_placed_prefix_at_max_shows_has_an_option():
    # placed == max_shows: a BlockPlan with no added own show, no exception
    placed = (sp("p1", 60, "A"), sp("p2", 60, "B"))
    start = fr(60) * 2 + 2 * GAP
    plan = fill(make_occ(), nxt(240), [sp("x", 60, "X")] + list(placed), start_frame=start, placed=placed)
    assert plan.shows == () and plan.tier == 2 and plan.landing_frame == start
    funk = [sp("f", 118, "F", profile="funk")]
    filled = fill(make_occ(), nxt(240), list(placed), list(placed) + funk, start_frame=start, placed=placed)
    assert slugs(filled) == ["f"] and filled.tier == 1 and filled.fill_from == 0


def test_early_landing_block_gets_no_extra_show():
    # placed prefix already lands in window: k = 0 chosen
    placed = (sp("p1", 118, "A"),)
    start = fr(118) + GAP
    n = nxt(120)
    plan = fill(make_occ(), n, [sp("x", 60, "X"), placed[0]], start_frame=start, placed=placed)
    assert plan.shows == () and plan.tier == 0 and plan.landing_frame == start and in_window(plan, n)


def test_placed_shows_supply_the_previous_artist():
    placed = (sp("p1", 60, "Same"),)
    own = [sp("same", 58, "Same"), sp("diff", 58, "Diff"), placed[0]]     # callers pass placed own shows
    start = fr(60) + GAP
    plan = fill(make_occ(), nxt(120), own, start_frame=start, placed=placed, prev_artist="Other")
    assert slugs(plan) == ["diff"]


# --- degraded and scarce pools ----------------------------------------------

def test_empty_pool_block_degrades_to_open_time():
    open_pool = [sp(f"o{i}", 120, f"Band {i}", profile="funk") for i in range(4)]
    n = nxt(360)
    plan = fill(make_occ(profiles=("bluegrass",)), n, [], open_pool)
    assert plan.degraded and plan.tier == 0 and len(plan.shows) == 3     # unbounded, as an open block
    assert plan.fill_from is None and in_window(plan, n)


def test_no_show_anywhere_raises_plan_error():
    with pytest.raises(PlanError):
        fill(make_occ(profiles=("bluegrass",)), nxt(120), [], [])


def test_scarce_pool_repeats_rather_than_degrading():
    # own pool of 2 shows both aired yesterday: still own profile, "gap" not a bend (no option kept it)
    own = [sp("c1", 120, "Hank", profile="country"), sp("c2", 118, "Wayne", profile="country")]
    rec = Recency()
    for p in own:
        rec = rec.with_piece(p, E - DAY)
    funk = [sp("f", 238, "Funk", profile="funk")]
    plan = fill(make_occ(profiles=("country",)), nxt(240), own, own + funk, rec=rec)
    assert not plan.degraded and plan.tier == 0 and sorted(slugs(plan)) == ["c1", "c2"]
    assert "gap" not in plan.bends


# --- rules within a tier ------------------------------------------------------

def _rule_pool():
    day_show = sp("dayshow", 60, "Day", date="1977-05-08")
    gapper = sp("gap", 119, "Gap", date="1990-01-01")
    rec = Recency().with_piece(day_show, E - 120 * MIN).with_piece(gapper, E - DAY)
    opts = {
        "adj": sp("adj", 118, "Prev", date="1985-01-01"),     # adjacency only
        "gap": gapper,                                       # gap only
        "dayera": sp("dayera", 121, "Day", date="1977-01-01"),  # artist_window + era
        "day": sp("day", 122, "Day", date="1980-01-01"),     # artist_window only
    }
    return opts, rec


def test_bend_counted_only_when_a_keeping_option_existed():
    opts, rec = _rule_pool()
    plan = fill(make_occ(), nxt(120), [opts["adj"], opts["gap"]], rec=rec, prev_artist="Prev")
    assert slugs(plan) == ["gap"] and plan.bends == ("gap",)
    alone = fill(make_occ(), nxt(120), [opts["gap"]], rec=rec, prev_artist="Prev")
    assert slugs(alone) == ["gap"] and alone.bends == ()


def test_softest_rule_bends_first():
    # era bends before artist_window, which bends before gap, which bends before adjacency.
    # era implies artist_window (same artist, same window), so its option breaks both.
    opts, rec = _rule_pool()
    order = []
    left = dict(opts)
    while left:
        plan = fill(make_occ(), nxt(120), list(left.values()), rec=rec, prev_artist="Prev")
        assert len(plan.shows) == 1 and plan.tier == 0
        order.append(plan.shows[0].slug)
        del left[plan.shows[0].slug]
    assert order == ["day", "dayera", "gap", "adj"]


def test_value_is_the_score_surplus_minus_the_distance_term():
    # an open block whose placed show lands 30 min early in a +-60 min window (distance term 0.25):
    # a never-aired show landing on the nominal time (surplus 0) is worth adding; one aired 30 days
    # ago (score 0.9 * 30/45 = 0.6, surplus -0.4) is not, so the block stops where it is
    placed = (sp("p", 120, "P", profile="placed"),)
    start = fr(120) + GAP
    n = nxt(150, 60, 60)
    fresh = sp("fresh", 30 - 4 / 60, "F")           # lands within a frame or two of the nominal time
    stale = sp("stale", 30 - 4 / 60, "S")
    rec = Recency().with_piece(placed[0], E)
    assert slugs(fill(make_occ(profiles=()), n, [fresh, placed[0]], start_frame=start, placed=placed,
                      rec=rec)) == ["fresh"]
    rec = rec.with_piece(stale, E - 30 * DAY)
    plan = fill(make_occ(profiles=()), n, [stale, placed[0]], start_frame=start, placed=placed, rec=rec)
    assert plan.shows == () and plan.tier == 0


def test_value_sums_surplus_rather_than_averaging_it():
    # pair (y +0.7, z -0.1: surplus 0.6) lands 60 min early in a +-60 window (distance 0.5);
    # x (never aired, surplus 0) lands 12 min early (0.1). Summed: 0.1 > -0.1, the pair.
    # Averaged it would be -0.2 < -0.1, the single.
    o = make_occ(prefer=[Prefer(years="1977", weight=0.7)])
    x, y, z = sp("x", 228, "X"), sp("y", 90, "Y", date="1977-05-08"), sp("z", 90, "Z")
    rec = Recency().with_piece(z, E - 100 * DAY)
    plan = fill(o, nxt(240, 60, 60), [x, y, z], rec=rec)
    assert sorted(slugs(plan)) == ["y", "z"] and plan.tier == 0


def test_pair_firsts_are_drawn_from_shows_that_can_still_land():
    # the 33 best-scoring shows are too long to start a landing pair; the two that can, do
    o = make_occ(max_shows=2, prefer=[Prefer(years="1977", weight=5.0)])
    long_ = [sp(f"l{i:02d}", 300 + i, f"Long {i}", date="1977-05-08") for i in range(33)]
    short = [sp("s1", 120, "S1"), sp("s2", 116, "S2")]
    plan = fill(o, nxt(240), long_ + short)
    assert sorted(slugs(plan)) == ["s1", "s2"] and plan.tier == 0


def test_a_miss_prefers_late_over_early_at_equal_distance():
    n = nxt(120)
    lo_f = -((-(n.lo_us - E) * 44_100) // 1_024_000_000)
    hi_f = ((n.hi_us - E + 1) * 44_100 - 1) // 1_024_000_000
    d = fr(20)
    early = show_piece("early", artist="A", date="1980-01-01", profile="p", frames=lo_f - d - GAP)
    late = show_piece("late", artist="B", date="1980-01-01", profile="p", frames=hi_f + d - GAP)
    for seed in range(4):
        plan = fill(make_occ(), n, [early, late], seed=seed)
        assert slugs(plan) == ["late"] and plan.tier == 2


def test_deterministic_with_seed_tiebreak():
    pool = [sp(f"t{i}", 118, f"Band {i}") for i in range(6)]
    for seed in (1, 2, 3):
        want = min(pool, key=lambda p: rules.tie_rank(seed, p.slug)).slug
        shuffled = pool[:]
        random.Random(seed).shuffle(shuffled)
        a = fill(make_occ(), nxt(120), pool, seed=seed)
        b = fill(make_occ(), nxt(120), shuffled, seed=seed)
        assert slugs(a) == slugs(b) == [want]


def test_infinite_scores_order_by_tie_rank():
    o = make_occ(prefer=[Prefer(years="1980", weight=1e308), Prefer(years="1979-1981", weight=1e308)])
    pool = [sp(f"t{i}", 118, f"Band {i}") for i in range(4)]
    want = min(pool, key=lambda p: rules.tie_rank(7, p.slug)).slug
    plan = fill(o, nxt(120), pool)
    assert slugs(plan) == [want] and plan.tier == 0


def test_gap_zero_never_counts_a_gap_bend():
    own = [sp("a", 118, "A"), sp("b", 119, "B")]
    rec = Recency().with_piece(own[0], E - DAY)
    ck = ClockConfig(timezone=TZ, rotation=RotationConfig(concert_gap_days=0),
                     block=[BlockConfig(name="b", start="18:00")])
    plan = fill(make_occ(), nxt(120), own, rec=rec, clock=ck)
    assert plan.bends == () and plan.tier == 0


def test_gap_zero_prefers_the_show_aired_longer_ago():
    # equal in everything but recency: aired yesterday vs 200 days ago. The tie rank is
    # arranged to favour yesterday's show, so only the recency term can pick the older one
    first, second = sorted(("x", "y"), key=lambda s: rules.tie_rank(7, s))
    yday, old = sp(first, 118, "A", date="1980-01-05"), sp(second, 118, "B", date="1981-02-06")
    rec = Recency().with_piece(yday, E - DAY)
    rec = rec.with_piece(old, E - 200 * DAY)
    ck = ClockConfig(timezone=TZ, rotation=RotationConfig(concert_gap_days=0),
                     block=[BlockConfig(name="b", start="18:00")])
    plan = fill(make_occ(), nxt(120), [yday, old], rec=rec, clock=ck)
    assert slugs(plan) == [second] and plan.bends == ()


# --- consistency and the fixture --------------------------------------------

def _start_frames(plan_shows, start_frame, gap=GAP):
    out, f = [], start_frame
    for p in plan_shows:
        out.append(f)
        f += p.frames + gap
    return out


def _continue_matches(occ, n, own, open_pool, rec=None):
    """Appending the chosen shows one at a time (as the live planner does) and
    re-filling the block reproduces the rest of the first choice."""
    rec = rec if rec is not None else Recency()
    first = fill(occ, n, own, open_pool, rec=rec)
    starts = _start_frames(first.shows, 0)
    for i in range(1, len(first.shows)):
        placed = first.shows[:i]
        r = rec
        for p, f in zip(placed, starts):
            r = r.with_piece(p, at(f))
        again = fill(occ, n, own, open_pool, rec=r, placed=placed,
                     start_frame=starts[i], used=frozenset())
        assert again.shows == first.shows[i:], (i, slugs(first), slugs(again))
        assert again.landing_frame == first.landing_frame
    return first


def _aired_history(pieces, seed=3):
    """Half the library aired in the last 60 days: recency terms differ."""
    rng = random.Random(seed)
    rec = Recency()
    for p in pieces:
        if rng.random() < 0.5:
            when = E - rng.randrange(1, 60 * 24) * 60 * MIN
            rec = rec.with_piece(p, when)
    return rec


PREFS = [Prefer(years="1972-1977", weight=0.6), Prefer(years="2010-2019", weight=0.3)]


@pytest.mark.parametrize("history", [False, True])
def test_continuing_a_block_reproduces_the_first_choice(history):
    pieces = library_pieces()
    rec = _aired_history(pieces) if history else None
    dead = [p for p in pieces if p.profile == "dead"]
    plan = _continue_matches(make_occ(profiles=("dead",), early=20, late=20, prefer=PREFS),
                             nxt(335, 20, 20), dead, pieces, rec)
    assert len(plan.shows) == 2 and plan.tier == 0
    jam = [p for p in pieces if p.profile == "jam"]
    _continue_matches(make_occ(profiles=("jam",), max_shows=3, prefer=PREFS), nxt(9 * 60), jam, pieces, rec)


@pytest.mark.parametrize("history", [False, True])
def test_continuing_an_open_block_reproduces_the_first_choice(history):
    pieces = library_pieces()
    rec = _aired_history(pieces) if history else None
    for hours, wiggle in ((12, 30), (24, 720)):
        plan = _continue_matches(make_occ(profiles=(), early=wiggle, late=wiggle, prefer=PREFS),
                                 nxt(hours * 60, wiggle, wiggle), pieces, pieces, rec)
        assert len(plan.shows) >= 4 and plan.tier == 0


def test_every_fixture_profile_block_lands_or_compromises():
    pieces = library_pieces()
    profiles = sorted({p.profile for p in pieces})
    for prof in profiles:
        own = [p for p in pieces if p.profile == prof]
        for hours in (2, 3, 4, 5):
            n = nxt(hours * 60)
            plan = fill(make_occ(profiles=(prof,)), n, own, pieces)
            assert plan.shows or plan.tier == 2
            if plan.tier < 2:
                assert in_window(plan, n)
            own_shows = plan.shows if plan.fill_from is None else plan.shows[:plan.fill_from]
            assert own_shows and all(p.profile == prof for p in own_shows)


def test_violation_counts_agree_with_rules():
    pieces = library_pieces()
    rng = random.Random(5)
    rec = Recency()
    for p in rng.sample(pieces, 60):
        when = E - rng.randrange(0, 60) * DAY // 2
        rec = rec.with_piece(p, when)
    for trial in range(200):
        seq = [rng.choice(pieces) for _ in range(rng.randint(1, 5))]
        prev = rng.choice([None, "Grateful Dead", seq[0].artist])
        start = rng.randrange(0, fr(20 * 60))
        got = scheduler._sequence_violations(make_occ(), rec, CLOCK, E, seq, prev, start, GAP)
        starts = [at(f) for f in _start_frames(seq, start)]
        assert got == rules.violations(seq, prev, make_occ(), rec, CLOCK, starts), trial
    # with the single-artist exemption on some of the shows (a mono own pool, then fill)
    rng = random.Random(6)
    dead = [p for p in pieces if p.profile == "dead"]
    for trial in range(200):
        seq = [rng.choice(dead if rng.random() < 0.7 else pieces) for _ in range(rng.randint(1, 5))]
        exempt = frozenset(p.slug for p in seq if p.profile == "dead" and rng.random() < 0.8)
        prev = rng.choice([None, "Grateful Dead", seq[0].artist])
        start = rng.randrange(0, fr(20 * 60))
        got = scheduler._sequence_violations(make_occ(), rec, CLOCK, E, seq, prev, start, GAP, exempt=exempt)
        starts = [at(f) for f in _start_frames(seq, start)]
        assert got == rules.violations(seq, prev, make_occ(), rec, CLOCK, starts, exempt=exempt), trial
        if exempt:
            plain = rules.violations(seq, prev, make_occ(), rec, CLOCK, starts)
            assert got[1] == plain[1] and got[3] == plain[3]        # gap and era stay applied


# --- speed -------------------------------------------------------------------

def _synthetic(n, seed=11):
    rng = random.Random(seed)
    profs = ["dead", "funk", "jam", "bluegrass", "indie", "americana"]
    out = []
    for i in range(n):
        prof = profs[i % len(profs)]
        artist = "Grateful Dead" if prof == "dead" else f"{prof} act {rng.randrange(40)}"
        out.append(sp(f"syn{i:04d}", rng.uniform(60, 220), artist, profile=prof,
                      date=f"{rng.randint(1966, 2019)}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"))
    return out


def test_fill_block_is_fast_on_a_3000_piece_pool():
    pool = _synthetic(3000)
    dead = [p for p in pool if p.profile == "dead"]
    long_dead = [p for p in dead if fr(140) <= p.frames <= fr(165)]      # singles early, pairs late
    t0 = time.perf_counter()
    assert fill(make_occ(profiles=("dead",)), nxt(330), dead, pool).tier == 0
    assert fill(make_occ(profiles=("dead",)), nxt(240), long_dead, pool).tier == 1
    assert fill(make_occ(profiles=()), nxt(12 * 60, 60, 60), pool, pool).tier == 0
    assert fill(make_occ(profiles=()), nxt(24 * 60, 720, 720), pool, pool).tier == 0   # the implicit clock
    assert time.perf_counter() - t0 < 2.0


# --- one show per profile in a variety block --------------------------------

def _jam_heavy():
    """Two never-aired jam shows and a rested funk show, any two of which fill 4 h."""
    j1, j2 = sp("j1", 120, profile="jam"), sp("j2", 119, profile="jam")
    funk = sp("f", 118, profile="funk")
    return j1, j2, funk, Recency().with_piece(funk, E - 100 * DAY)


def test_variety_block_takes_a_rested_show_over_a_second_from_one_profile():
    j1, j2, funk, rec = _jam_heavy()
    plan = fill(make_occ(profiles=()), nxt(240), [j1, j2, funk], [j1, j2, funk], rec=rec)
    assert {p.profile for p in plan.shows} == {"jam", "funk"} and plan.bends == ()


def test_profile_repeat_counts_the_shows_already_placed():
    j1, j2, funk, rec = _jam_heavy()
    plan = fill(make_occ(profiles=()), nxt(240), [j1, j2, funk], [j1, j2, funk], placed=[j1],
                start_frame=fr(120) + GAP, rec=rec.with_piece(j1, E))
    assert slugs(plan) == ["f"]


def test_profile_repeat_never_brings_a_show_back_early():
    j1, j2, funk, _ = _jam_heavy()
    rec = Recency().with_piece(funk, E - 20 * DAY)               # inside the 45-day gap
    plan = fill(make_occ(profiles=()), nxt(240), [j1, j2, funk], [j1, j2, funk], rec=rec)
    assert sorted(slugs(plan)) == ["j1", "j2"] and "profile_repeat" in plan.bends


def test_an_unavoidable_profile_repeat_still_plans():
    pool = [sp(f"j{i}", 118 + i, profile="jam") for i in range(4)]
    plan = fill(make_occ(profiles=()), nxt(360), pool, pool)
    assert len(plan.shows) == 3 and plan.bends == ()             # no option kept the rule


def test_profile_repeat_is_not_applied_to_profile_or_degraded_blocks():
    j1, j2, funk, rec = _jam_heavy()
    own = fill(make_occ(profiles=("jam",)), nxt(240), [j1, j2], [j1, j2, funk], rec=rec)
    gone = fill(make_occ(profiles=("gone",)), nxt(240), [], [j1, j2, funk], rec=rec)
    assert sorted(slugs(own)) == sorted(slugs(gone)) == ["j1", "j2"]
    assert gone.degraded and own.bends == gone.bends == ()


# --- the search's own rule and score arithmetic agrees with rules.py --------

def _offers_of(monkeypatch, occ, n, own, open_pool, *, rec, prev_artist, start_frame=0, clock=CLOCK, placed=()):
    """Every option the first run of fill_block offers to a tier, as
    (shows, viol, terms, landing, fill_from)."""
    seen = []
    orig = scheduler._Tier.offer

    def spy(self, ctx, pre, viol, seq_shows, extra, terms, landing, fill_from):
        if ctx.rec is rec:                                      # the first run: nothing added yet
            seen.append((seq_shows + extra, viol, terms, landing, fill_from))
        return orig(self, ctx, pre, viol, seq_shows, extra, terms, landing, fill_from)

    monkeypatch.setattr(scheduler._Tier, "offer", spy)
    fill(occ, n, own, open_pool, rec=rec, prev_artist=prev_artist, start_frame=start_frame, clock=clock,
         placed=placed)
    monkeypatch.undo()
    return seen


def test_every_offered_option_counts_and_scores_as_rules_does(monkeypatch):
    pieces = library_pieces()
    rec = _aired_history(pieces)
    rng = random.Random(9)
    # recent artists from history and on-this-day matches either side of local midnight
    for p in rng.sample(pieces, 30):
        rec = rec.with_piece(p, E - rng.randrange(1, 18) * 60 * MIN)
    prefs = PREFS + [Prefer(on_this_day=2.5)]
    # on-this-day shows for a partner's slot on either local date (E is 18:00 on 11-02)
    pieces = pieces + [sp(f"otd{i}", 140 + 8 * i, "Grateful Dead", profile="dead",
                          date=f"197{i}-11-0{2 + i % 2}") for i in range(8)]
    dead = [p for p in pieces if p.profile == "dead"]
    jam = [p for p in pieces if p.profile == "jam"]
    long_jam = [p for p in jam if fr(150) <= p.frames <= fr(200)]     # singles early, pairs late
    long_dead = [p for p in dead if fr(150) <= p.frames <= fr(200)]
    cases = [
        (make_occ(profiles=("dead",), early=20, late=20, prefer=prefs), nxt(335, 20, 20), dead, pieces),
        (make_occ(profiles=("dead",), prefer=prefs), nxt(240), long_dead, pieces),             # mono + fill
        (make_occ(profiles=(), prefer=prefs), nxt(10 * 60, 30, 30), pieces, pieces),           # chains
        (make_occ(profiles=("jam",), max_shows=3, prefer=prefs), nxt(8 * 60 + 40), jam, pieces),
        (make_occ(profiles=("jam",), prefer=prefs), nxt(240), long_jam, pieces),               # tier 1 fill
        (make_occ(profiles=("jam",), prefer=prefs), nxt(100), long_jam, pieces),               # tier 2
    ]
    # a variety block whose first show, a jam one, is already placed
    first = next(p for p in jam if fr(100) <= p.frames <= fr(130))
    first_rec, first_end = rec.with_piece(first, E), first.frames + GAP
    cases = [(*c, (), rec, 0) for c in cases]
    cases.append((make_occ(profiles=(), prefer=prefs), nxt(7 * 60, 30, 30), pieces, pieces, (first,), first_rec,
                  first_end))
    kinds = set()
    for occ, n, own, open_pool, placed, rec, start in cases:
        prev = placed[-1].artist if placed else "Grateful Dead"
        have = frozenset(p.profile for p in placed)
        # the single-artist exemption, restated: an own pool with exactly one known artist
        # exempts its own shows (never fill) from adjacency and artist_window
        own_artists = {p.artist for p in own if p.artist}
        exempt = frozenset(p.slug for p in own) if len(own_artists) == 1 else frozenset()
        offers = _offers_of(monkeypatch, occ, n, own, open_pool, rec=rec, prev_artist=prev, placed=placed,
                            start_frame=start)
        assert offers
        for shows, viol, terms, landing, fill_from in offers:
            if not shows:
                continue
            pcs = [c.piece for c in shows]
            starts, f = [], start
            for p in pcs:
                starts.append(at(f))
                f += p.frames + GAP
            assert landing == f - GAP + GAP
            assert viol == rules.violations(pcs, prev, occ, rec, CLOCK, starts, exempt=exempt,
                                            placed_profiles=have), \
                [p.slug for p in pcs]
            if viol[4] and len(pcs) == 2 and placed:
                kinds.add("placed profile repeat")
            if viol != rules.violations(pcs, prev, occ, rec, CLOCK, starts, placed_profiles=have):
                kinds.add("exempt fill" if fill_from is not None else "exempt")
            assert terms == tuple(rules.score(p, occ, rec, CLOCK, s) - 1.0 for p, s in zip(pcs, starts))
            kinds.add("fill" if fill_from is not None else f"own{min(len(pcs), 3)}")
            if len(pcs) >= 2 and pcs[-1].month_day == local_date(starts[-1]).strftime("%m-%d"):
                kinds.add("otd partner")
    assert {"own1", "own2", "own3", "fill", "otd partner", "exempt", "exempt fill",
            "placed profile repeat"} <= kinds


def test_candidate_view_matches_the_piece():
    o = make_occ(prefer=PREFS)
    rec = Recency()
    ctx = scheduler._Ctx(o, nxt(120), rec, CLOCK, E, 7, GAP, GAP)
    for p in library_pieces()[:50] + [sp("nodate", 60, "N", date=None)]:
        c = ctx.cand(p)
        assert (c.year, c.md, c.artist, c.pkg, c.frames) == (p.year, p.month_day, p.artist, p.package, p.frames)
        assert ctx.score(c, at(0), ctx.slot(0)[1]) == rules.score(p, o, rec, CLOCK, at(0))
