"""The scheduler (spec "Planning"). Pure: no IO, deterministic for given
inputs; ties break on `rules.tie_rank(seed, slug)`.

Part 1, `fill_block`: choose the shows of one block occurrence so the next
block's first show lands inside its window, in the compromise order of Goals
3: tier 0 (own profile only, landing in window), tier 1 (own shows then fill
from the open pool, landing in window), tier 2 (own shows only, a miss).
The search itself lives in `transmitter._blocksearch`.

Part 2, `project`: from the persisted plan, the piece pool, the clock and the
rotation history, every block occurrence in turn (shows via `fill_block`'s
runs) with the station IDs and announcements at its boundaries, laid out
exactly; see `project`."""

import bisect
import logging
import statistics
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final, NamedTuple

from transmitter import concert, promises, rules
from transmitter._blocksearch import (  # noqa: F401  (re-exported: tests reach these)
    FILL_PREFIXES, MAX_FILL, NEAR_EACH_SIDE, PAIR_FIRSTS, PAIR_PARTNERS, _C, _Ctx, _Pool, _Search, _Seq,
    _Step, _Tier, _choose, _dedupe, _excluded, _fill_cause, _has_fill, _sequence_violations)
from transmitter.announce import Form, ann_id, text_for, two_block_ok
from transmitter.concert import BreakContent, ConcertInput
from transmitter.clock import ClockConfig, Occurrence, occurrences
from transmitter.errors import PlanError
from transmitter.grid import frame_to_us, frames_ceil, iso_to_us, samples_for_seconds
from transmitter.history import Recency
from transmitter.layout import CONCERT_ROLE, PlanRow
from transmitter.pieces import Piece
from transmitter.station import Show

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class BlockPlan:
    shows: tuple[Piece, ...]          # the shows this call adds (after `placed`)
    fill_from: int | None             # index into `shows` of the first fill show
    fill_cause: str | None            # "pool-short" | "structural"
    tier: int                         # 0 own in window, 1 with fill in window, 2 miss
    landing_frame: int                # where the next block's first show would start
    bends: tuple[str, ...]            # every rule this block's choice bent (RULES order)
    degraded: bool
    show_bends: tuple[tuple[str, ...], ...] = ()
    # per added show: the bends from that show on, i.e. what `bends` is when the
    # block is continued with the shows before it placed


class _BlockRun:
    """`fill_block`'s runs, computed on demand. Run `i` (`step(i)`) is the
    bounded search with the first `i` added shows placed; its `shows[0]` is
    the `i`-th added show, and the first run whose option is empty ends the
    block (its `landing` is the block's). `fill_block` pulls every run; the
    projection pulls only the runs it reads, so re-planning a block from a
    new start costs a search per show rather than the whole remainder.

    Arguments and contract are `fill_block`'s."""

    def __init__(self, occ: Occurrence, next_occ: Occurrence, *, start_frame: int, placed: Sequence[Piece],
                 own_pool: Sequence[Piece], open_pool: Sequence[Piece], boundary_frames: int,
                 final_boundary_frames: int, prev_artist: str | None, rec: Recency, clock: ClockConfig,
                 epoch_us: int, seed: int, used: frozenset[str], block_start: int | None = None):
        placed = tuple(placed)
        own_all = _dedupe(own_pool)
        degraded = not occ.is_open and not own_all
        if degraded:
            own_all = _dedupe(open_pool)
        if not own_all and not placed:
            raise PlanError("no eligible packages to plan")
        profile_block = not occ.is_open and not degraded
        own_slugs = frozenset(p.slug for p in own_all)
        fill_all = [p for p in _dedupe(open_pool) if p.slug not in own_slugs] if profile_block else []

        dates: dict = {}
        ctx = _Ctx(occ, next_occ, rec, clock, epoch_us, seed, boundary_frames, final_boundary_frames, dates)
        # the block's own start: every run, and every live continuation, judges the cause from it.
        # `block_start` gives it exactly (the projection knows its first show's frame); else it
        # is estimated back from `start_frame` with `boundary_frames` after each placed show
        if block_start is None:
            block_start = start_frame - sum(p.frames + boundary_frames for p in placed)
        self.cause = _fill_cause(ctx, own_all, occ.max_shows, block_start) if profile_block else None
        self.degraded = degraded
        self.profile_block = profile_block
        self.own_slugs = own_slugs
        self.steps: list[_Step] = []
        self._starts: list[int] = []
        self.done = False
        self._args = (occ, next_occ, rec, clock, epoch_us, seed, boundary_frames, final_boundary_frames, dates)
        self._own_all, self._fill_all = own_all, fill_all
        # the single-artist exemption (`_blocksearch`): the own pool's known artists, which
        # include its placed own shows (the projection keeps persisted own rows in it; a
        # placed show outside it is fill, `_has_fill`); unknown artists break no rule
        self.single_artist = len({p.artist for p in own_all if p.artist}) == 1
        self._own = _Pool([ctx.cand(p, self.single_artist) for p in own_all])
        self._fill = _Pool([ctx.cand(p) for p in fill_all])
        self._ctx, self._rec, self._placed, self._start = ctx, rec, placed, start_frame
        self._prev_artist, self._used = prev_artist, used
        self.used = used
        self._limit = len(own_all) + len(fill_all) + 1     # one show per run, never twice

    @property
    def placed(self) -> tuple[Piece, ...]:
        """The placed shows plus every show added by the runs pulled so far."""
        return self._placed

    @property
    def ctx(self) -> _Ctx:
        return self._ctx

    def _advance(self) -> None:
        if len(self.steps) >= self._limit:
            raise AssertionError("fill_block did not converge")     # unreachable: shows never repeat
        occ, next_occ, _, clock, epoch_us, seed, boundary, final, dates = self._args
        ctx, placed, start = self._ctx, self._placed, self._start
        step = _choose(ctx, occ, self._own, self._own_all, self._fill, self._fill_all, placed, start,
                       self._prev_artist, self._used, self.degraded,
                       self.profile_block and _has_fill(self.own_slugs, placed))
        self.steps.append(step)
        self._starts.append(start)
        if not step.shows:
            self.done = True
            return
        first = step.shows[0]
        us, _ = ctx.slot(start)
        self._rec = self._rec.with_piece(first.piece, us)
        self._placed = placed + (first.piece,)
        self._start = start + first.frames + boundary
        self._ctx = _Ctx(occ, next_occ, self._rec, clock, epoch_us, seed, boundary, final, dates)

    def step(self, i: int) -> _Step | None:
        """Run `i`, or None past the block's end."""
        while len(self.steps) <= i and not self.done:
            self._advance()
        return self.steps[i] if i < len(self.steps) else None

    def start_of(self, i: int) -> int | None:
        """Where run `i`'s first show starts, for a run pulled so far or the next one."""
        if i < len(self._starts):
            return self._starts[i]
        return None if self.done or i > len(self.steps) else self._start

    def complete(self) -> list[_Step]:
        while not self.done:
            self._advance()
        return self.steps

    def is_fill(self, i: int) -> bool:
        """Whether run `i`'s show is a fill show (its option starts with fill)."""
        s = self.step(i)
        return s is not None and bool(s.shows) and s.tier == 1 and s.fill_from == 0


def fill_block(occ: Occurrence, next_occ: Occurrence, *, start_frame: int, placed: Sequence[Piece],
               own_pool: Sequence[Piece], open_pool: Sequence[Piece], boundary_frames: int,
               final_boundary_frames: int, prev_artist: str | None, rec: Recency, clock: ClockConfig,
               epoch_us: int, seed: int, used: frozenset[str]) -> BlockPlan:
    """Choose the shows this occurrence adds.

    `placed` are its shows already in the persisted plan: a fixed prefix that
    counts toward `max_shows`, as own shows, and supplies the previous artist;
    `rec` must already include them. `start_frame` is where the first show
    this call adds would start (after `placed` and its boundary); with no show
    added the block lands at `start_frame - boundary_frames +
    final_boundary_frames`. `BlockPlan.shows` holds only the added shows.

    Continuation-closed: `fill_block(placed=P + shows[:i])` from the matching
    frame, with `rec` holding those shows at their starts, returns `shows[i:]`
    (and `show_bends[i:]`)."""
    run = _BlockRun(occ, next_occ, start_frame=start_frame, placed=placed, own_pool=own_pool,
                   open_pool=open_pool, boundary_frames=boundary_frames,
                   final_boundary_frames=final_boundary_frames, prev_artist=prev_artist, rec=rec, clock=clock,
                   epoch_us=epoch_us, seed=seed, used=used)
    steps = run.complete()
    ctx, placed = run.ctx, run.placed
    shows = tuple(s.shows[0].piece for s in steps[:-1])
    fill_from = next((i for i, s in enumerate(steps[:-1]) if s.tier == 1 and s.fill_from == 0), None)
    last = steps[-1]
    if not ctx.LO <= last.landing <= ctx.HI:
        tier = 2
    else:
        tier = 1 if run.profile_block and _has_fill(run.own_slugs, placed) else 0
    show_bends: list[tuple[str, ...]] = []
    acc: set[str] = set()
    for s in reversed(steps):
        acc |= set(s.bends)
        show_bends.append(tuple(r for r in rules.RULES if r in acc))
    show_bends.reverse()
    return BlockPlan(shows=shows, fill_from=fill_from,
                     fill_cause=run.cause if fill_from is not None else None,
                     tier=tier, landing_frame=last.landing, bends=show_bends[0], degraded=run.degraded,
                     show_bends=tuple(show_bends[:-1]))


# --- part 2: the projection -------------------------------------------------

ADJACENT_BEND = "exclude_adjacent"
EXCLUDE_BEND = "exclude_profiles"
BEND_ORDER = rules.RULES + (ADJACENT_BEND, EXCLUDE_BEND)
_CHUNK_US = 14 * 86_400_000_000

# `used` for a run starting at frame F: the shows (persisted or projected) that
# started in [F - USED_WINDOW_FRAMES, F). Anchored to the frame line, never to now.
USED_WINDOW_HOURS = 24
USED_WINDOW_FRAMES = frames_ceil(samples_for_seconds(USED_WINDOW_HOURS * 3600))


@dataclass(frozen=True, eq=False)
class SchedulerInput:
    """What `project` reads. Never hashed (`Recency` and the clock are not).

    `rows` is the persisted plan in order; `start_frame`/`run_start` place the
    next piece. `rec` is the caller's history: aired rows plus every persisted
    row (`history.recency`); `project` adds only the pieces it projects, never
    a persisted row again. Nothing here reads the wall clock: `used` (no repeat
    while the pool has others) is the shows, persisted or projected, that
    started within `USED_WINDOW_HOURS` before a run's start frame."""
    rows: Sequence[PlanRow]
    start_frame: int
    run_start: bool
    pool: Sequence[Piece]
    clock: ClockConfig
    rec: Recency
    epoch_us: int
    gap_frames: int
    seed: int
    concert: ConcertInput | None = None         # None: concert breaks off, today's logic exactly
    promises: bool = True                       # False: the projection starts with no promise


@dataclass(frozen=True)
class PlannedPiece:
    """One projected piece. A boundary interstitial carries the occurrence
    (`block`, `nominal_start`) of the show that follows it, so a `next` carries
    X and a `later` the block it plays in.

    `bends` (show pieces): each rule a block bends is written on exactly one of
    its show rows, the one whose own placement bent it (the rules its run bent
    that the run continuing after it does not), and never twice in a block, so
    a sum of `bends` over a block's rows counts each of the block's bends once.
    `exclude_profiles` is written on the block's first show drawn from the
    open pool when `[open] exclude_profiles` was bent, and `exclude_adjacent`
    on a variety block's first show when its own exclusion was."""
    piece: Piece
    start_frame: int
    run_start: bool
    block: str
    nominal_start: str
    role: str                                   # "show" | "id" | "next" | "later" | "concert"
    miss: bool | None = None                    # set on each occurrence's first show only
    degraded: bool = False
    fill: str | None = None                     # the block plan's fill cause, on fill shows
    bends: tuple[str, ...] = ()
    names: tuple[tuple[str, str], ...] = ()     # announcements: the occurrences named, in order
    concert: BreakContent | None = None         # a concert break's content (role "concert")

    @property
    def end_frame(self) -> int:
        return self.start_frame + self.piece.frames


def to_row(pp: PlannedPiece, seq: int) -> PlanRow:
    p = pp.piece
    c = pp.concert
    if c is not None:
        return PlanRow(seq=seq, slug=p.slug, dir=p.dir, key=p.key, start_frame=pp.start_frame, frames=p.frames,
                       run_start=pp.run_start, kind=p.kind, block=pp.block, nominal_start=pp.nominal_start,
                       role=CONCERT_ROLE, names=c.names, package=p.package, named_shows=c.named,
                       piece_ids=tuple(i for i, _ in c.pieces))
    return PlanRow(seq=seq, slug=p.slug, dir=p.dir, key=p.key, start_frame=pp.start_frame, frames=p.frames,
                   run_start=pp.run_start, kind=p.kind, block=pp.block, nominal_start=pp.nominal_start,
                   role=pp.role, miss=pp.miss, degraded=pp.degraded, fill=pp.fill, bends=pp.bends,
                   names=pp.names, package=p.package)


# the pass-1 stand-in for an assembled concert clip, of the typical length
PLACEHOLDER_SLUG: Final = "concert-pending"


def placeholder(frames: int) -> Piece:
    show = Show(PLACEHOLDER_SLUG, Path("concert"), (), PLACEHOLDER_SLUG, {"role": CONCERT_ROLE})
    return Piece("interstitial", show, "concert", frames, False)


class _Pools:
    """The pool split by use: shows, the open pool, station IDs, announcements."""

    def __init__(self, pool: Sequence[Piece], clock: ClockConfig, gap: int):
        shows = _dedupe([p for p in pool if p.kind == "show"])
        if not shows:
            raise PlanError("no eligible packages to plan")
        self.shows = shows
        self.by_slug = {p.slug: p for p in shows}
        excluded = set(clock.open.exclude_profiles)
        kept = [p for p in shows if p.profile not in excluded]
        self.open_bent = not kept                # the exclusion bends last, only when nothing is left
        self.open = kept or shows
        clips = sorted((p for p in pool if p.kind == "interstitial"), key=lambda p: p.slug)
        self.ids = _dedupe([p for p in clips if p.role == "id"])
        self.anns: dict[str, Piece] = {}
        for p in clips:
            if p.role == "ann" and p.ann_id:
                self.anns.setdefault(p.ann_id, p)
        # the boundary estimate: one gap with no ID pool, else gap, a typical ID, gap
        self.boundary = gap if not self.ids else 2 * gap + statistics.median_low(p.frames for p in self.ids)
        self._own: dict[str, list[Piece]] = {}
        self._open: dict[frozenset[str], list[Piece]] = {}      # the open pool less some profiles

    def own(self, occ: Occurrence) -> list[Piece]:
        if occ.is_open:
            return self._not_adjacent(occ) or self.open
        hit = self._own.get(occ.block.name)
        if hit is None:
            profiles = set(occ.block.profiles)
            hit = self._own[occ.block.name] = [p for p in self.shows if p.profile in profiles]
        return hit

    def _not_adjacent(self, occ: Occurrence) -> list[Piece]:
        """A variety block's pool, less its neighbors' profiles when it asks for that.
        Empty when nothing is left, or when the clock-wide exclusion already gave
        way (this one gives way first). Kept per set of profiles, never per block
        name: one block has different neighbors on different days."""
        out = occ.adjacent_profiles if occ.block.exclude_adjacent else frozenset()
        if not out:
            return self.open
        if self.open_bent:
            return []
        hit = self._open.get(out)
        if hit is None:
            hit = self._open[out] = [p for p in self.open if p.profile not in out]
        return hit

    def adjacent_bent(self, occ: Occurrence) -> bool:
        """Whether a variety block's `exclude_adjacent` had to give way."""
        return occ.is_open and not self._not_adjacent(occ)

    def degraded(self, occ: Occurrence) -> bool:
        return not occ.is_open and not self.own(occ)


class _Occs:
    """The clock's occurrences in order from the first one, expanded on demand."""

    def __init__(self, clock: ClockConfig, first: Occurrence):
        self.clock = clock
        self.seq = [first]
        self.index = {first.key: 0}

    def _grow(self) -> None:
        last = self.seq[-1]
        added = False
        for o in sorted(occurrences(self.clock, last.end_us, last.end_us + _CHUNK_US), key=lambda o: o.nominal_us):
            if o.nominal_us > self.seq[-1].nominal_us:
                self.index[o.key] = len(self.seq)
                self.seq.append(o)
                added = True
        if not added:
            raise AssertionError("the clock yields no occurrence after " + repr(last.key))

    def at(self, i: int) -> Occurrence:
        while len(self.seq) <= i:
            self._grow()
        return self.seq[i]

    def pos(self, occ: Occurrence) -> int:
        return self.index[occ.key]

    def after(self, occ: Occurrence) -> Occurrence:
        return self.at(self.pos(occ) + 1)


class _Stop:
    """`boundary`/`show` past the horizon."""
    __slots__ = ()


_STOP: Final = _Stop()


class _Choice(NamedTuple):
    """A boundary's interstitial: the clip (None: nothing), its role, the
    occurrences it names and, for a two-block `next`, X's run to adopt."""
    clip: Piece | None
    role: str
    names: tuple[tuple[str, str], ...]
    run: "_BlockRun | None"


class _Fixed(NamedTuple):
    """A promised show, shaped like a search candidate (`.piece`)."""
    piece: Piece


class _PromisedRun:
    """An occurrence's shows under a live promise, read like a `_BlockRun`
    (`step`, `start_of`, `complete`) by the concert, `next` and `later`
    judgments: the promised shows in it at their predicted starts (the
    boundary estimate after each), then either the block's end (the promise
    goes on in another occurrence) or `tail`, the run continued with them
    placed (the promise ends inside it).

    Two or more promised shows in one occurrence (`start_of` past the first
    show, a boundary kind of `internal` from a second promised show) are
    unreachable today: only a break's X follows it with no boundary between,
    so by any boundary X is placed and at most one promised show remains per
    occurrence. They are kept general on purpose; they are not dead bugs."""

    def __init__(self, fixed: Sequence[Piece], starts: Sequence[int], tail: _BlockRun | None, end: int,
                 next_offset: int):
        self._steps = [_Step((_Fixed(p),), 0, None, nxt, ())
                       for p, nxt in zip(fixed, list(starts[1:]) + [end])]
        self._starts = list(starts)
        self.tail = tail
        self._end = _Step((), 0, None, end, ())
        self.end = end
        self.next_offset = next_offset          # the promise index after its shows here

    def step(self, i: int) -> _Step | None:
        n = len(self._steps)
        if i < n:
            return self._steps[i]
        if self.tail is not None:
            return self.tail.step(i - n)
        return self._end if i == n else None

    def start_of(self, i: int) -> int | None:
        n = len(self._steps)
        if i < n:
            return self._starts[i]
        if self.tail is not None:
            return self.tail.start_of(i - n)
        return self.end if i == n else None

    def complete(self) -> list[_Step]:
        return self._steps + (self.tail.complete() if self.tail is not None else [self._end])


class _Projection:
    """The projection's state, advanced one piece at a time. Every decision is
    a function of the state alone (the pieces laid out so far, the history
    and `used` they imply, the pool and the clock), which is what a live step
    rebuilds from the persisted rows: so appending the first piece and
    projecting again reproduces the rest."""

    def __init__(self, inp: SchedulerInput):
        self.inp = inp
        self.clock = inp.clock
        self.gap = inp.gap_frames
        self.pools = _Pools(inp.pool, inp.clock, inp.gap_frames)
        # with concert breaks on, a boundary is estimated as gap, a typical assembled clip, gap
        self.B = self.pools.boundary if inp.concert is None else 2 * self.gap + inp.concert.typical_frames
        rows = list(inp.rows)
        self.rec = inp.rec
        # every show laid out so far, persisted or projected, by start frame (for `used_at`)
        shows = sorted((r.start_frame, r.slug) for r in rows if r.kind == "show")
        self._show_starts = [f for f, _ in shows]
        self._show_slugs = [slug for _, slug in shows]
        last_show = next((r for r in reversed(rows) if r.kind == "show"), None)
        hit = self.pools.by_slug.get(last_show.slug) if last_show is not None else None
        self.prev_artist = hit.artist if hit is not None else None
        self.start = inp.start_frame
        self.run_start = inp.run_start
        self.after_show = not inp.run_start and bool(rows) and rows[-1].kind == "show"

        occ = self._continuing(rows[-1]) if rows else None
        placed_rows = [r for r in rows if r.kind == "show" and (r.block, r.nominal_start) == occ.key] if occ else []
        if occ is None:
            occ = self._entry()
        self.occs = _Occs(self.clock, occ)
        self._enter(occ)
        self.placed = [self._row_piece(r) for r in placed_rows]
        self.placed_bends = {b for r in placed_rows for b in r.bends}
        self.block_start = placed_rows[0].start_frame if placed_rows else None
        self.later_done = any(r.role == "later" and (r.block, r.nominal_start) == occ.key for r in rows)
        # its persisted own shows: kept in its own pool even if the pool no longer lists them
        # as own (a moved or vanished package), so they are never mistaken for fill
        self.extra_own = [p for r, p in zip(placed_rows, self.placed) if r.fill is None and not r.degraded]
        # the live promises' unplaced entries, in order (spec "Promises"): derived from the
        # persisted rows exactly as a live step derives them, then kept as pieces are projected
        self.promise: list[concert.Named] = self._initial_promise(rows) if inp.promises else []

    # --- frames, time, pieces ---

    def _us(self, frame: int) -> int:
        return self.inp.epoch_us + frame_to_us(frame)

    def _in_window(self, occ: Occurrence, frame: int) -> bool:
        return occ.lo_us <= self._us(frame) <= occ.hi_us

    def _row_piece(self, r: PlanRow) -> Piece:
        p = self.pools.by_slug.get(r.slug)
        if p is None:
            return Piece("show", Show(r.slug, Path(r.dir), (), r.key, {}), r.dir, r.frames, True)
        return p if p.frames == r.frames and p.exact else replace(p, frames=r.frames, exact=True)

    def _add(self, piece: Piece, frame: int) -> None:
        us = self._us(frame)
        self.rec = self.rec.with_piece(piece, us)
        self.start = frame + piece.frames + self.gap
        self.run_start = False

    # --- occurrences ---

    def _continuing(self, last: PlanRow) -> Occurrence | None:
        """The occurrence the last row names, when the clock still yields it (at
        a run start, only when the run restarts inside it)."""
        if last.block is None or last.nominal_start is None:
            return None
        try:
            nominal = iso_to_us(last.nominal_start)
        except (TypeError, ValueError):
            return None
        for o in occurrences(self.clock, nominal, nominal + 1):
            if o.key == (last.block, last.nominal_start):
                if self.run_start and not o.nominal_us <= self._us(self.start) < o.end_us:
                    return None
                return o
        return None

    def _entry(self) -> Occurrence:
        """The occurrence in progress at the start; the next one when the start is
        already inside its window (its first show then starts on time)."""
        t = self._us(self.start)
        cur = next(o for o in occurrences(self.clock, t, t + 1) if o.nominal_us <= t < o.end_us)
        nxt = next((o for o in occurrences(self.clock, cur.end_us, cur.end_us + 1)
                    if o.nominal_us == cur.end_us), None)
        return nxt if nxt is not None and t >= nxt.lo_us else cur

    def _enter(self, occ: Occurrence) -> None:
        self.occ = occ
        self.placed: list[Piece] = []
        self.placed_bends: set[str] = set()
        self.block_start: int | None = None     # the frame of its first show
        self.later_done = False                 # a `later` already plays in it
        self.extra_own: list[Piece] = []
        self.run: _BlockRun | None = None
        self.run_k = 0

    # --- promises ---

    def _initial_promise(self, rows: Sequence[PlanRow]) -> list[concert.Named]:
        """`promises.remaining` over the persisted rows, every entry checked (a
        slug of the pool, an occurrence key of two strings); anything odd: none."""
        try:
            got = promises.remaining(rows, pool_slugs=frozenset(self.pools.by_slug), clock=self.clock,
                                     run_start=self.inp.run_start)
            out: list[concert.Named] = []
            for slug, key in got:
                if not (isinstance(slug, str) and slug in self.pools.by_slug and isinstance(key, tuple)
                        and len(key) == 2 and all(isinstance(v, str) for v in key)):
                    return []
                out.append((slug, (key[0], key[1])))
            return out
        except Exception:
            _log.exception("live promises unreadable; planning without them")
            return []

    def _head(self) -> tuple[str, Occurrence, Piece] | None:
        """The promise's next entry (slug, occurrence, piece) when it plays in the
        current occurrence, or in the next one once the current one has a show
        placed; otherwise the promise is void (cleared) and None: planning goes
        on as if it never existed. (An occurrence entered with nothing placed is
        the current one for a live step too, so the void is decided the same way
        from the rows; the next one is never reached past an unplaced block.)"""
        if not self.promise:
            return None
        try:
            slug, key = self.promise[0]
            piece = self.pools.by_slug.get(slug)
            if piece is not None:
                if key == self.occ.key:
                    return slug, self.occ, piece
                nxt = self.occs.after(self.occ)
                if key == nxt.key and self.placed:
                    return slug, nxt, piece
        except Exception:
            _log.exception("live promise unusable; voiding it")
        self.promise = []
        return None

    def _run_for(self, occ: Occurrence, start: int, placed: Sequence[Piece], rec: Recency,
                 prev_artist: str | None, offset: int = 0,
                 extra_used: Iterable[str] = ()) -> "_BlockRun | _PromisedRun":
        """`_new_run`, except that the promise's entries from `offset` that play in
        `occ` are its next shows (`_PromisedRun`)."""
        fixed: list[Piece] = []
        i = offset
        while i < len(self.promise) and self.promise[i][1] == occ.key:
            p = self.pools.by_slug.get(self.promise[i][0])
            if p is None:                            # unreachable: every entry is a pool show
                break
            fixed.append(p)
            i += 1
        if not fixed:
            return self._new_run(occ, start, placed, rec, prev_artist, extra_used)
        starts: list[int] = []
        f = start
        for p in fixed:
            starts.append(f)
            us = self._us(f)
            rec = rec.with_piece(p, us)
            f += p.frames + self.B
        tail = None
        if i >= len(self.promise):                  # the promise ends here: the block goes on by the run
            tail = self._new_run(occ, f, tuple(placed) + tuple(fixed), rec, fixed[-1].artist, extra_used)
        return _PromisedRun(fixed, starts, tail, f, i)

    # --- runs ---

    def used_at(self, frame: int, extra: Iterable[str] = ()) -> frozenset[str]:
        """`used` for a run starting at `frame`: the shows laid out so far that
        started in `[frame - USED_WINDOW_FRAMES, frame)`, plus `extra`."""
        lo = bisect.bisect_left(self._show_starts, frame - USED_WINDOW_FRAMES)
        hi = bisect.bisect_left(self._show_starts, frame)
        return frozenset(self._show_slugs[lo:hi]).union(extra)

    def _new_run(self, occ: Occurrence, start: int, placed: Sequence[Piece], rec: Recency,
                 prev_artist: str | None, extra_used: Iterable[str] = ()) -> _BlockRun:
        own = self.pools.own(occ)
        current = occ.key == self.occ.key
        # (a variety block has no fill to mistake them for, and its pool must be the one a longer
        # projection, which never rebuilds `extra_own`, sees)
        if placed and self.extra_own and own and current and not occ.is_open:
            have = {p.slug for p in own}
            own = own + [p for p in self.extra_own if p.slug not in have]
        return _BlockRun(occ, self.occs.after(occ), start_frame=start, placed=placed, own_pool=own,
                         open_pool=self.pools.open, boundary_frames=self.B, final_boundary_frames=self.B,
                         prev_artist=prev_artist, rec=rec, clock=self.clock, epoch_us=self.inp.epoch_us,
                         seed=self.inp.seed, used=self.used_at(start, extra_used),
                         block_start=self.block_start if placed and current else None)

    def _run_at(self, start: int) -> tuple[_BlockRun, int]:
        """The current occurrence's run whose next show starts at `start`: the
        active one when it is what a fresh run would be (its own layout agrees,
        which is continuation-closure, and its `used` excludes the same shows),
        else new."""
        run = self.run
        if run is not None and run.start_of(self.run_k) == start:
            placed = {p.slug for p in self.placed}
            if run.used | placed == self.used_at(start) | placed:
                return run, self.run_k
        self.run = self._new_run(self.occ, start, tuple(self.placed), self.rec, self.prev_artist)
        self.run_k = 0
        return self.run, self.run_k

    # --- interstitials ---

    def _station_id(self) -> Piece | None:
        """Least recently used first (never used before any), tie on `tie_rank`."""
        def key(p: Piece):
            last = self.rec.last_used_us(p.slug)
            return (last is not None, last or 0, rules.tie_rank(self.inp.seed, p.slug))
        return min(self.pools.ids, key=key, default=None)

    def _ann(self, form: Form, x: Occurrence, y: Occurrence | None) -> Piece | None:
        return self.pools.anns.get(ann_id(text_for(form, x, y, self.clock.announce)))

    def _forms(self, x: Occurrence, two: Form, one: Form) -> list[tuple[Form, Occurrence | None]]:
        """The forms to try for X, two-block first when Y may be named at all."""
        if not x.block.title or self.pools.degraded(x):
            return []                            # untitled or degraded X: never announced
        y = self.occs.after(x)
        if two_block_ok(x, y) and y.block.title and not self.pools.degraded(y):
            return [(two, y), (one, None)]
        return [(one, None)]

    @staticmethod
    def _names(x: Occurrence, y: Occurrence | None) -> tuple[tuple[str, str], ...]:
        return (x.key,) if y is None else (x.key, y.key)

    def _try_next(self, x: Occurrence, s: int) -> _Choice | None:
        """`next` before X's first show, its clip at `s`: X must start in its
        window with the clip in place; Y (two-block) where X's run lands it."""
        for form, y in self._forms(x, "next", "next_one"):
            clip = self._ann(form, x, y)
            if clip is None:
                continue                         # missing audio: the one-block clip, then an ID
            x_start = s + clip.frames + self.gap
            if not self._in_window(x, x_start):
                continue
            xrun = None
            if y is not None:
                xrun = self._run_for(x, x_start, (), self.rec, self.prev_artist)
                if not self._in_window(y, xrun.complete()[-1].landing):
                    continue                     # fails only on Y: the one-block form
            return _Choice(clip, "next", self._names(x, y), xrun if isinstance(xrun, _BlockRun) else None)
        return None

    def _try_later(self, s: int) -> _Choice | None:
        """`later` at the current block's last internal boundary, its clip at
        `s`, naming the occurrence after it. Judged with the clip in place:
        the block re-planned from after the clip must play exactly one more
        show (else the boundary is not the last one and gets an ID). X's start
        is that run's landing; Y is judged on X's run from there."""
        x = self.occs.after(self.occ)
        saved = (self.run, self.run_k)
        for form, y in self._forms(x, "later", "later_one"):
            clip = self._ann(form, x, y)
            if clip is None:
                continue
            l_start = s + clip.frames + self.gap
            if self.promise:                     # the promised show is the block's last one
                run, k = self._run_for(self.occ, l_start, tuple(self.placed), self.rec, self.prev_artist), 0
            else:
                run, k = self._run_at(l_start)
            step = run.step(k)
            if not step.shows or run.step(k + 1).shows:
                continue                         # with this clip the block is not one show from its end
            x_start = run.step(k + 1).landing
            if not self._in_window(x, x_start):
                continue
            if y is not None:
                last = step.shows[0].piece
                us = self._us(l_start)
                rec = self.rec.with_piece(last, us)
                xrun = self._run_for(x, x_start, (), rec, last.artist, getattr(run, "next_offset", 0),
                                     extra_used=(last.slug,))
                if not self._in_window(y, xrun.complete()[-1].landing):
                    continue
            return _Choice(clip, "later", self._names(x, y), None)   # the run from l_start is active
        self.run, self.run_k = saved
        return None

    # --- steps ---

    def boundary(self, last_pos: int) -> PlannedPiece | _Stop | None:
        """The interstitial after a show: an announcement, a station ID or
        nothing (None: the next piece is the show). `_STOP` past the horizon.
        At most one `later` per occurrence (`later_done`, from the rows)."""
        s = self.start
        id_clip = self._station_id()
        m = s + (id_clip.frames + self.gap if id_clip is not None else 0)     # the next show, after an ID
        head = self._head()
        if head is not None and head[1].key != self.occ.key:
            kind, target = "into", head[1]           # the promised show opens the next occurrence
        elif not self.placed:
            kind, target = "into", self.occ          # a mid-block entry: this occurrence's first show
        elif head is not None:                       # the promised show plays here: is it the last?
            pr = self._run_for(self.occ, m, tuple(self.placed), self.rec, self.prev_artist)
            kind, target = ("last" if not pr.step(1).shows else "internal"), self.occ
        else:
            run, k = self._run_at(m)
            if not run.step(k).shows:
                kind, target = "into", self.occs.after(self.occ)
            else:
                kind, target = ("last" if not run.step(k + 1).shows else "internal"), self.occ
        if self.occs.pos(target) > last_pos:
            return _STOP
        ci = self.inp.concert
        if ci is not None and s not in ci.no_assembly_at:
            got = self._try_concert(ci, s, last_pos)
            if got is not None:
                return got
        choice = None
        if kind == "into":
            choice = self._try_next(target, s)
        elif kind == "last" and not self.later_done:
            choice = self._try_later(s)
        if choice is None:
            choice = _Choice(id_clip, "id", (), None)    # the decision at m stands
        if target.key != self.occ.key:
            self._enter(target)
        self.after_show = False
        if choice.clip is None:
            return None
        pp = PlannedPiece(choice.clip, s, self.run_start, target.block.name, target.nominal_iso, choice.role,
                          names=choice.names)
        self._add(choice.clip, s)
        if choice.role == "later":
            self.later_done = True
        if choice.run is not None:
            self.run, self.run_k = choice.run, 0
        return pp

    # --- concert breaks ---

    def _try_concert(self, ci: ConcertInput, s: int, last_pos: int) -> PlannedPiece | _Stop | None:
        """A concert break at `s` naming X[, Y][, Z], or None for today's logic
        (state left as it found it: no `_enter`, the active run restored).
        `_STOP` when X's own occurrence (judged with the concert clip's length,
        not the ID's) lies past the horizon."""
        first = ci.first_break if s == self.inp.start_frame else None
        clip_piece = first if first is not None else placeholder(ci.typical_frames)
        x_start = s + clip_piece.frames + self.gap
        saved = (self.run, self.run_k)
        entering = not self.placed
        xocc = self.occ
        head = self._head()
        if head is not None:                     # X[, Y][, Z] start from the promise's entries
            xocc = head[1]
            if xocc.key != self.occ.key:
                entering = True
                if self.occs.pos(xocc) > last_pos:
                    return _STOP
            run, k = self._run_for(xocc, x_start, tuple(self.placed) if not entering else (), self.rec,
                                   self.prev_artist), 0
        else:
            run, k = self._run_at(x_start)
        step = run.step(k)
        if not step.shows:
            if entering:                         # unreachable: a block always gets a first show
                self.run, self.run_k = saved
                return None
            entering = True
            xocc = self.occs.after(self.occ)
            if self.occs.pos(xocc) > last_pos:
                self.run, self.run_k = saved
                return _STOP
            run = self._new_run(xocc, x_start, (), self.rec, self.prev_artist)
            k = 0
            step = run.step(0)
        content = self._content(ci, xocc, run, k, entering, x_start)
        if content is None or not step.shows:
            self.run, self.run_k = saved
            return None
        if entering and xocc.key != self.occ.key:
            self._enter(xocc)
        self.after_show = False
        pp = PlannedPiece(clip_piece, s, self.run_start, xocc.block.name, xocc.nominal_iso, CONCERT_ROLE,
                          names=content.names, concert=content)
        self._add(clip_piece, s)
        # X's run is active, as after `_try_next`/`_try_later` (a promised one is not a run)
        self.run, self.run_k = (run, k) if isinstance(run, _BlockRun) else (None, 0)
        # a new break agrees with the live promise (it may name fewer) and is merged exactly
        # as `promises.remaining` merges persisted breaks, so preview and live agree
        self.promise = list(promises.merge_remainders(self.promise, content.entries))
        return pp

    def _content(self, ci: ConcertInput, xocc: Occurrence, run: "_BlockRun", k: int, entering: bool,
                 x_start: int) -> BreakContent | None:
        """The phrases whose pieces are all present (spec "The announcement
        text"); None when there is no usable Next (today's logic)."""
        title = concert.title_of(xocc.block)
        if title is None or self.pools.degraded(xocc):
            return None
        step = run.step(k)
        if step is None or not step.shows:
            return None
        present = ci.present

        def have(*texts: str) -> bool:
            return all(concert.piece_id(t) in present for t in texts)

        block_text = concert.next_text(title) if entering else concert.continues_text(title)
        if not have(block_text):
            return None
        out: list[str] = []
        phrases: list[str] = []
        if have(ci.id_text):
            out.append(ci.id_text)
            phrases.append("id")
        x = step.shows[0].piece
        entries: list[concert.Named] = [(x.slug, xocc.key)]
        ax = concert.clean(x.artist)
        ystep = run.step(k + 1)
        y = ystep.shows[0].piece if ystep is not None and ystep.shows else None
        y_start = run.start_of(k + 1) if y is not None else None
        ay = concert.clean(y.artist) if y is not None else None
        time_text = concert.time_phrase(self._us(y_start)) if y_start is not None else None
        followed = (ax is not None and ay is not None and ay != ax and time_text is not None
                    and have(concert.with_comma(ax), concert.followed_by(ay), time_text))
        x_text = concert.with_comma(ax) if followed else (concert.with_period(ax) if ax is not None else None)
        if x_text is None or not have(x_text):
            end = concert.next_end_text(title) if entering else concert.continues_end_text(title)
            out.append(end if have(end) else block_text)
            phrases.append("next")
            return self._break(out, entries, (), phrases, None)
        out += [block_text, x_text]
        phrases += ["next", "x"]
        y_time_id = None
        named_y = followed or (y is not None and ax is not None and ay == ax)
        if followed:
            out += [concert.followed_by(ay), time_text]
            phrases.append("followed")
            y_time_id = concert.piece_id(time_text)
        if named_y:
            entries.append((y.slug, xocc.key))
        then = self._then(xocc, run, k + (2 if named_y else 1), x, x_start, y if named_y else None, y_start)
        names: tuple[tuple[str, str], ...] = ()
        if then is not None:
            zocc, z, then_text, z_text = then
            if have(then_text, z_text):
                out += [then_text, z_text]
                phrases.append("then")
                entries.append((z.slug, zocc.key))
                names = (zocc.key,)
        return self._break(out, entries, names, phrases, y_time_id)

    def _then(self, xocc: Occurrence, run: "_BlockRun", after: int, x: Piece, x_start: int, y: Piece | None,
              y_start: int | None) -> tuple[Occurrence, Piece, str, str] | None:
        """Z, when it directly follows the last named show in the next
        occurrence: a different, titled, undegraded block whose predicted start
        (X's run's landing) is in its window. Z is drawn with the named shows in
        the history and `used`, and is never one of them."""
        rest = run.step(after)
        if rest is None or rest.shows:
            return None                          # X's run plays another show after the last named one
        zocc = self.occs.after(xocc)
        z_title = concert.title_of(zocc.block)
        if zocc.block.name == xocc.block.name or z_title is None or self.pools.degraded(zocc):
            return None
        landing = run.complete()[-1].landing
        if not self._in_window(zocc, landing):
            return None
        named = [(x, x_start)] + ([(y, y_start)] if y is not None else [])
        zi = len(named)
        if isinstance(run, _PromisedRun) and zi < len(self.promise) and run.tail is None:
            if self.promise[zi][1] != zocc.key:
                return None                      # the promise goes on elsewhere: no Then
            z = self.pools.by_slug.get(self.promise[zi][0])
            if z is None:
                return None
        else:
            rec = self.rec
            for piece, start in named:
                us = self._us(start)
                rec = rec.with_piece(piece, us)
            last = named[-1][0]
            zrun = self._new_run(zocc, landing, (), rec, last.artist, extra_used=tuple(p.slug for p, _ in named))
            zstep = zrun.step(0)
            if zstep is None or not zstep.shows:
                return None
            z = zstep.shows[0].piece
        az = concert.clean(z.artist)
        if az is None or z.slug in {p.slug for p, _ in named}:
            return None
        return zocc, z, concert.then_text(z_title, zocc.nominal_us), concert.with_period(az)

    @staticmethod
    def _break(texts: list[str], entries: list, names: tuple[tuple[str, str], ...], phrases: list[str],
               y_time_id: str | None) -> BreakContent:
        return BreakContent(pieces=tuple((concert.piece_id(t), t) for t in texts), entries=tuple(entries),
                            names=names, phrases=tuple(phrases), y_time_id=y_time_id)

    def show(self, last_pos: int) -> PlannedPiece | _Stop:
        s = self.start
        head = self._head()
        if head is not None:
            return self._promised_show(head, last_pos)
        while True:
            if self.occs.pos(self.occ) > last_pos:
                return _STOP
            run, k = self._run_at(s)
            step = run.step(k)
            if step.shows:
                break
            self._enter(self.occs.after(self.occ))     # the block re-planned to end here
        occ = self.occ
        piece = step.shows[0].piece
        fill, bends = self._run_fields(run, k)
        pp = PlannedPiece(piece, s, self.run_start, occ.block.name, occ.nominal_iso, "show",
                          miss=None if self.placed else not self._in_window(occ, s),
                          degraded=run.degraded, fill=fill, bends=bends)
        self.run_k = k + 1
        self._placed_show(piece, s, bends)
        return pp

    def _promised_show(self, head: tuple[str, Occurrence, Piece], last_pos: int) -> PlannedPiece | _Stop:
        """The promise's next show at this slot, in its occurrence (entered when it
        is the next one). The run's own pick when it is that show; else its
        fields are derived from the pool (`fill` from membership in the own pool,
        so `extra_own`, rebuilt from the rows, is the same live) and the run is
        dropped, to be re-planned with the show placed."""
        slug, hocc, piece = head
        if hocc.key != self.occ.key:
            self._enter(hocc)
        if self.occs.pos(self.occ) > last_pos:
            return _STOP
        s = self.start
        occ = self.occ
        run, k = self._run_at(s)
        step = run.step(k)
        if step.shows and step.shows[0].piece.slug == slug:     # the run's own pick: its fields
            piece = step.shows[0].piece
            fill, bends = self._run_fields(run, k)
            degraded = run.degraded
            self.run_k = k + 1
        else:
            in_own = any(p.slug == slug for p in self.pools.own(occ))
            # only a profile block has fill: a degraded block writes None for every show (as its
            # run does), and so does a variety block, even for a show its exclusions now leave out
            fill = None if (in_own or occ.is_open or self.pools.degraded(occ)) else (run.cause or "structural")
            bends, degraded = (), self.pools.degraded(occ)
            self.run = None
        pp = PlannedPiece(piece, s, self.run_start, occ.block.name, occ.nominal_iso, "show",
                          miss=None if self.placed else not self._in_window(occ, s),
                          degraded=degraded, fill=fill, bends=bends)
        self.promise.pop(0)
        self._placed_show(piece, s, bends)
        return pp

    def _run_fields(self, run: _BlockRun, k: int) -> tuple[str | None, tuple[str, ...]]:
        """(fill, bends) of run `k`'s show, placed as the run chose it."""
        step = run.step(k)
        is_fill = run.is_fill(k)
        nxt = run.step(k + 1)
        own = set(step.bends) - set(nxt.bends if nxt is not None else ())
        if self.pools.open_bent and (self.occ.is_open or run.degraded or is_fill):
            own.add(EXCLUDE_BEND)
        if self.pools.adjacent_bent(self.occ):
            own.add(ADJACENT_BEND)
        bends = tuple(b for b in BEND_ORDER if b in own and b not in self.placed_bends)
        return (run.cause if is_fill else None), bends

    def _placed_show(self, piece: Piece, s: int, bends: tuple[str, ...]) -> None:
        if not self.placed:
            self.block_start = s
        self.placed.append(piece)
        self.placed_bends.update(bends)
        self._add(piece, s)
        self._show_starts.append(s)
        self._show_slugs.append(piece.slug)
        self.prev_artist = piece.artist
        self.after_show = True

    def clock_horizon(self, until_frame: int, ahead: int) -> int:
        """`ahead` past the occurrence in progress at `until_frame` by the clock."""
        t = self._us(until_frame)
        i = 0
        while self.occs.at(i).end_us <= t:
            i += 1
        return i + ahead


def project(inp: SchedulerInput, *, until_frame: int | None = None, ahead: int = 2) -> list[PlannedPiece]:
    """Every piece from the end of the persisted plan through the continuing
    occurrence and `ahead` more (with `until_frame`, through the occurrence
    in progress at `until_frame` and `ahead` more), in order, laid out
    exactly: the first at `start_frame` (`run_start` as given), each later
    one at the previous end + `gap_frames`. Pure.

    The continuing occurrence is the one the last persisted row names
    (`block`, `nominal_start`) while the clock still yields it, its persisted
    show rows placed; otherwise (phase-1 rows, a fresh run, an edited clock)
    the occurrence in progress at `start_frame`, or the next one when
    `start_frame` already lies in its window. Occurrences follow in sequence,
    never skipped; each gets at least one show. With `until_frame` the
    projection runs until a piece reaches it (blocks that land early put
    fewer frames in a clock day), then `ahead` more occurrences, and at least
    through the occurrence in progress at `until_frame` by the clock plus
    `ahead`. `ahead` must be at least 1 (the boundary into the next
    occurrence belongs to it); piece [0] does not depend on it.

    After a show (not at a run start) comes its boundary: before X's first
    show a `next` for X; at a block's last internal boundary a `later` for
    the occurrence after it; else, or when the announcement is not truthful
    or its audio is missing, a station ID; with no ID clip, nothing. An
    announcement needs X titled, not degraded, and X's first show starting
    in its window with the clip in place; the two-block form also needs
    `announce.two_block_ok(X, Y)` and Y titled, not degraded and landed in
    its window by X's projected run; failing only on Y it falls back to the
    one-block form, a missing clip to the one-block clip, then an ID.

    Shows come from `fill_block`'s runs: each show is the first show of a run
    from its exact start, the boundaries after it estimated as gap, typical
    ID, gap (one gap with no ID pool); a block whose next boundary differs is
    re-planned from the exact start, as a live step would."""
    if ahead < 1:
        raise ValueError(f"ahead must be at least 1, got {ahead}")
    p = _Projection(inp)
    if until_frame is None:
        last_pos = ahead
    else:
        clock_pos = p.clock_horizon(until_frame, ahead)
        last_pos = sys.maxsize                   # until a piece reaches until_frame
    out: list[PlannedPiece] = []
    while True:
        got = p.boundary(last_pos) if p.after_show else None
        if got is None:
            got = p.show(last_pos)
        if isinstance(got, _Stop):
            break
        out.append(got)
        if last_pos == sys.maxsize and got.end_frame >= until_frame:
            last_pos = max(clock_pos, p.occs.index[(got.block, got.nominal_start)] + ahead)
    return out
