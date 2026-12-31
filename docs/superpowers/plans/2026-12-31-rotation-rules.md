# Rotation Rules Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep an artist from returning within 18 hours, let a variety block leave out its neighbors' profiles, and discourage two shows from one profile in a variety block.

**Architecture:** The ranked rule list in `rules.py` gains a rolling window (replacing local dates) and a fifth rule; the bounded search in `_blocksearch.py` mirrors both. Exclude-adjacent is a pool filter in `scheduler._Pools`, fed by neighbor profiles that `clock.occurrences` attaches to each occurrence. A standalone script compares old and new code on the real library.

**Tech Stack:** Python 3.11+, pydantic, pytest. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-31-rotation-rules-design.md`

## Global Constraints

- All work is in the worktree `.claude/worktrees/rotation-rules`; paths below are relative to `packages/transmitter/` unless they start with `docs/`.
- Code must run on Python 3.11 (hugo).
- **Planning must never raise or stop.** Anything as wide as the rule list takes its width from `len(rules.RULES)`.
- Rule order, hardest first: `adjacency`, `gap`, `artist_window`, `era`, `profile_repeat`.
- The window is 18 hours of elapsed time, a constant. Exactly 18 hours apart is fine.
- A variety block is `Occurrence.is_open`. A degraded profile block is not one.
- `exclude_adjacent` defaults to false, and leaving it out gives today's pool.
- Nothing writes to hugo or to the station library. Deployment is Shawn's.
- Keep the module docstrings true: `rules.py`, `_blocksearch.py`, `history.py` and `scheduler.py` describe the rules in prose.

## Review Focus

1. A variety pool where every show is one profile, so the repeat can't be avoided: planning completes and picks shows. (Task 2)
2. A show starting before midnight, or on a daylight-saving night: the 18 hours are elapsed time. (Task 1)
3. A clock whose neighbors differ by weekday, projected over several days: each day gets its own neighbors, live and projected alike. (Task 3)
4. The flag added while a block is on air, or after a now-excluded show was announced: the show plays, is not labelled fill, and nothing raises. (Task 3)
5. Exclusions that empty the pool: the block still plays something, and says which exclusion gave way. (Task 3)

## Files

| File | Change |
|---|---|
| `src/transmitter/history.py` | `Recency` indexes shows by start time instead of local date |
| `src/transmitter/rules.py` | the window constant, `RecentShows`, renamed and added rules |
| `src/transmitter/_blocksearch.py` | the same rules in the search; widths from `RULES` |
| `src/transmitter/clock.py` | `BlockConfig.exclude_adjacent`, `Occurrence.adjacent_profiles` |
| `src/transmitter/scheduler.py` | per-occurrence open pool, the new bend, fill label for announced shows |
| `src/transmitter/report.py` | uses the scheduler's bend order |
| `scripts/compare_rotation.py` | new: project and count, for the before-and-after |
| `docs/playout-setup.md`, `packages/transmitter/CLAUDE.md` | the rules, the setting, the rollback step |

---

### Task 1: Rolling same-artist window

**Files:**
- Modify: `src/transmitter/history.py` (`Recency`, `_index`, `recency`), `src/transmitter/rules.py`, `src/transmitter/_blocksearch.py`, `src/transmitter/scheduler.py` (`with_piece` calls), `src/transmitter/pipeline.py` and `src/transmitter/service.py` (`recency` calls)
- Test: `tests_transmitter/test_history.py`, `test_rules.py`, `test_scheduler_block.py`, and the `with_piece` calls in `test_scheduler.py`, `test_scheduler_concert.py`

**Interfaces:**
- Produces:
  - `history.Recency.with_piece(piece, start_us: int) -> Recency` (the `local_date` argument is gone)
  - `history.Recency.shows_within(slot_us: int, window_us: int) -> frozenset[tuple[str, int | None]]`: `(artist, year)` of every show with a known artist and `0 <= slot_us - start_us < window_us`. Replaces `artists_on` and `artist_years_on`.
  - `history.recency(aired, rows, epoch, meta_of) -> Recency` (the unused `tz` argument is gone)
  - `rules.ARTIST_WINDOW_HOURS = 18`, `rules.ARTIST_WINDOW_US`
  - `rules.RecentShows(rec).get(slot_us) -> tuple[frozenset[str], frozenset[tuple[str, int]]]`: artists, and `(artist, year)` pairs with a known year; cached per slot. Replaces `RecDays`.
  - `rules.RULES == ("adjacency", "gap", "artist_window", "era")` (Task 2 adds the fifth)

- [ ] **Step 1: Set up the worktree's own venv and get a green baseline**

From the worktree root:
```bash
python3 -m venv .venv && ./.venv/bin/pip install -q -e packages/herder -e "packages/llama[dev]" -e packages/emcee -e "packages/transmitter[dev]"
./.venv/bin/python -c "import transmitter; print(transmitter.__file__)"
./.venv/bin/python -m pytest -q packages/transmitter
```
Expected: the printed path is inside `.claude/worktrees/rotation-rules`; the suite passes. Note any failure that is there before you start (the Mac's ffmpeg 9.1 is known to fail one 24 kHz decode test).

- [ ] **Step 2: Write the failing tests**

`test_rules.py`:
```python
def test_artist_window_is_18_elapsed_hours():
    ck, o, us = clock(), occ(), 1
    mine = show_piece("m", artist="A", date="1980-01-01")
    def v(ago, year="1990"):
        rec = Recency().with_piece(show_piece("e", artist="A", date=f"{year}-05-05"), SLOT - ago)
        return rules.violations([mine], None, o, rec, ck, [SLOT])
    assert rules.ARTIST_WINDOW_HOURS == 18
    assert v(18 * HOUR) == (0, 0, 0, 0)                  # exactly 18 h: fine
    assert v(18 * HOUR - us) == (0, 0, 1, 0)
    assert v(18 * HOUR - us, year="1980") == (0, 0, 1, 1)
    assert v(18 * HOUR, year="1980") == (0, 0, 0, 0)


def test_artist_window_crosses_midnight_and_ignores_the_date():
    ck, o = clock(), occ()
    late = show_piece("dtb04", artist="DTB", date="2004-12-30")
    again = show_piece("dtb08", artist="DTB", date="2008-12-31")
    t0, t1 = iso_to_us("2026-12-31T03:31:57Z"), iso_to_us("2026-12-31T19:24:00Z")   # 22:31, then 14:24
    assert rules.violations([again], None, o, Recency().with_piece(late, t0), ck, [t1]) == (0, 0, 1, 0)
    # the same local date but over 18 h apart: 00:15 and 22:45
    t0, t1 = iso_to_us("2026-12-31T05:15:00Z"), iso_to_us("2027-01-01T03:45:00Z")
    assert rules.violations([again], None, o, Recency().with_piece(late, t0), ck, [t1]) == (0, 0, 0, 0)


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
    assert rules.violations([a, x, b], None, o, Recency(), ck, [SLOT, SLOT + HOUR, SLOT + 17 * HOUR]) == (0, 0, 1, 1)
    assert rules.violations([a, x, b], None, o, Recency(), ck, [SLOT, SLOT + HOUR, SLOT + 18 * HOUR]) == (0, 0, 0, 0)
```
Change the existing `test_violations_count_each_rule` ending: `SLOT + 5 * HOUR` is now inside the window, `(0, 0, 1, 1)`; `SLOT + 16 * HOUR` is clean. Update the `RULES` assertion.

`test_history.py`: replace `test_artists_on_uses_the_clock_timezone` and `test_a_datetime_for_a_local_date_raises` with:
```python
def test_shows_within_looks_back_only(): 
    h = 3_600_000_000
    r = Recency()
    for slug, artist, date_, start in (("b", "B", "1990-01-01", 5 * h), ("a", "A", "1977-05-08", 1 * h),
                                       ("n", None, "1980-01-01", 5 * h), ("u", "U", None, 5 * h)):
        r = r.with_piece(show_piece(slug, artist=artist, date=date_), start)      # out of order on purpose
    assert r.shows_within(6 * h, 18 * h) == {("A", 1977), ("B", 1990), ("U", None)}
    assert r.shows_within(6 * h, 5 * h) == {("B", 1990), ("U", None)}             # A is exactly 5 h back
    assert r.shows_within(4 * h, 18 * h) == {("A", 1977)}                         # later shows don't count
```
and move the other `artists_on` / `artist_years_on` assertions to `shows_within`, keeping what each test is about (persisted unaired rows count; a non-string date gives no year).

- [ ] **Step 3: Run them and see them fail**

Run: `./.venv/bin/python -m pytest -q packages/transmitter/tests_transmitter/test_rules.py packages/transmitter/tests_transmitter/test_history.py`
Expected: failures on `ARTIST_WINDOW_HOURS`, `shows_within` and `with_piece()`'s arguments.

- [ ] **Step 4: Implement**

- `Recency` keeps shows with a known artist as one tuple of `(start_us, artist, year)` sorted by `start_us`; `shows_within` bisects it. `with_piece` appends when the piece is newest (the usual case), else inserts in order. Drop `tz` from `recency()`, its two callers and `test_history.py`.
- In `rules.violations`, a show counts against earlier shows of the sequence by the same `0 <= difference < ARTIST_WINDOW_US` test.
- In `_blocksearch`, `_Seq.day_a` and `day_ay` become one tuple of `(start_us, artist, year)` for the added shows, used by `_Ctx.viol` and by the inlined copy in `pairs` (where the first show of the pair counts only if it started inside the window before the second). `_Ctx.day` still supplies the local month-day for on-this-day.
- Remove `_check_date`, `history._local_date` and any `local_date` helper left without a caller.

- [ ] **Step 5: Run the transmitter suite**

Run: `./.venv/bin/python -m pytest -q packages/transmitter`
Expected: all pass, the golden plan unchanged. `test_every_offered_option_counts_and_scores_as_rules_does` must pass: it is what ties the inlined pair rules to `rules.violations`. Rename `artist_day` in the remaining tests to `artist_window`.

- [ ] **Step 6: Commit** `transmitter: same-artist and era rules use a rolling 18 h window`

---

### Task 2: One show per profile in a variety block

**Files:**
- Modify: `src/transmitter/rules.py`, `src/transmitter/_blocksearch.py`
- Test: `tests_transmitter/test_rules.py`, `tests_transmitter/test_scheduler_block.py`, `tests_transmitter/test_pipeline_concert.py`, `tests_transmitter/fixtures/concert_off_golden.jsonl`

**Interfaces:**
- Consumes: `rules.RULES` and the search as Task 1 leaves them.
- Produces:
  - `rules.RULES == ("adjacency", "gap", "artist_window", "era", "profile_repeat")`
  - `rules.violations(..., *, exempt=frozenset(), placed_profiles: Set[str] = frozenset()) -> tuple[int, ...]`, one count per rule; `placed_profiles` are the profiles already in the block
  - `_Ctx.base(start_frame, prev, profiles: frozenset[str] = frozenset())`

- [ ] **Step 1: Write the failing tests**

`test_rules.py` (existing 4-tuple expectations in this file gain a trailing `0`; its `occ()` is a profile block):
```python
def test_profile_repeat_counts_only_in_variety_blocks():
    ck = clock()
    ob = BlockConfig(name="v", start="20:00")
    variety = Occurrence(ob, SLOT, SLOT, SLOT, SLOT + 4 * HOUR, date(2026, 11, 2))
    def s(slug, profile):
        return show_piece(slug, artist=slug, date="1980-01-01", profile=profile)
    seq = [s("j1", "jam"), s("f", "funk"), s("j2", "jam"), s("j3", "jam")]
    at = [SLOT + i * HOUR for i in range(4)]
    assert rules.RULES[-1] == "profile_repeat"
    assert rules.violations(seq, None, variety, Recency(), ck, at) == (0, 0, 0, 0, 2)
    assert rules.violations(seq, None, occ(), Recency(), ck, at) == (0, 0, 0, 0, 0)
    assert rules.violations(seq[:2], None, variety, Recency(), ck, at[:2],
                            placed_profiles={"funk"}) == (0, 0, 0, 0, 1)
    assert rules.violations([s("n1", None), s("n2", None)], None, variety, Recency(), ck, at[:2])[4] == 0
```

`test_scheduler_block.py`:
```python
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
```
Extend `test_every_offered_option_counts_and_scores_as_rules_does`: give `_offers_of` a `placed=()` argument passed to `fill`; add one more variety case whose block already holds one placed `jam` show; pass `placed_profiles` to `rules.violations` for it (and account for the placed show as previous artist and in `rec`, as the search does); and assert that at least one offered pair has a non-zero last count.

- [ ] **Step 2: Run them and see them fail**

Run: `./.venv/bin/python -m pytest -q packages/transmitter/tests_transmitter/test_rules.py packages/transmitter/tests_transmitter/test_scheduler_block.py`
Expected: failures on the missing rule and tuple widths.

- [ ] **Step 3: Implement**

- `_CLEAN` and `_Tier.kept` are built from `len(rules.RULES)`; `_Tier.offer` marks kept rules in a loop; the additions of rule counts in `extend`, `singles` and `pairs` go through one helper that adds two counts elementwise.
- `_C` gains `profile`. `_Seq` gains `profiles: frozenset[str]`. `_Ctx` learns from its occurrence whether the rule applies (`occ.is_open`), so profile blocks, their fill and degraded blocks always count 0.
- `_choose` seeds `ctx.base` with the profiles of `placed`.
- The inlined copy in `pairs` counts the partner against the sequence's profiles and the first show's.

- [ ] **Step 4: Run the transmitter suite and repair the tests the rule rightly changes**

Run: `./.venv/bin/python -m pytest -q packages/transmitter`
Expected: exactly these fail, because their variety pools hold only one or two profiles. Any other failure is a bug in the code.

| Test | Repair |
|---|---|
| `test_scheduler_block.py::test_single_artist_pool_prefers_a_fresh_pair_over_a_recent_single`, both `open` cases | The same pair must still win; expect `bends == ("profile_repeat",)` in the open cases and `()` in the others |
| `test_scheduler_block.py::test_value_is_the_score_surplus_minus_the_distance_term` | Give the placed show and the candidates different profiles; the expected picks stay as they are |
| `test_pipeline_concert.py`: `test_appends_a_concert_row_with_the_assembled_clip`, `test_pass2_bucket_only_difference_keeps_pass1_wording`, `test_named_shows_are_placed_by_later_steps`, `test_render_replan_keeps_an_earlier_promise` | Give the fixture library (`library(8)`, only indie and jazz) enough profiles that its open blocks need no repeat; keep the assertions |
| `test_scheduler_concert.py::test_concert_off_is_today` | Step 5 |

The bucket test was seen making 12 assemblies for 11 breaks under this rule. If that survives the wider fixture, find out why and say so in the commit; don't relax the count to make it pass.

(`test_fill_block_is_fast_on_a_3000_piece_pool` guards the hot loops; if it fails, make the helper cheaper rather than loosening the test.)

- [ ] **Step 5: Regenerate the golden plan, once**

Compare old and new rows first: the first difference must fall in open block `c`, where the old plan repeated profile `o` with `p` or `q` shows available; later differences may follow from it. Then write the fixture with the exact expression the test uses for `got`, one row per line, and re-run the suite: all pass.

- [ ] **Step 6: Commit** `transmitter: discourage a second show from one profile in a variety block`

---

### Task 3: `exclude_adjacent`

**Files:**
- Modify: `src/transmitter/clock.py`, `src/transmitter/scheduler.py`, `src/transmitter/report.py`, `docs/playout-setup.md` (7.2), `packages/transmitter/CLAUDE.md`
- Test: `tests_transmitter/test_clock.py`, `tests_transmitter/test_scheduler.py`, `tests_transmitter/test_report.py`

**Interfaces:**
- Consumes: `rules.RULES` (five rules).
- Produces:
  - `BlockConfig.exclude_adjacent: bool = False`
  - `Occurrence.adjacent_profiles: frozenset[str] = frozenset()` (last field), the profiles of the occurrences just before and after it, set by `occurrences()` for every occurrence whether or not the flag is on
  - `scheduler.ADJACENT_BEND = "exclude_adjacent"`, and `scheduler.BEND_ORDER = rules.RULES + (ADJACENT_BEND, EXCLUDE_BEND)` (renamed from `_BEND_ORDER`; `report.BEND_ORDER` becomes this same tuple)
  - `_Pools.own(occ)` honors the flag; `_Pools.adjacent_bent(occ) -> bool`

- [ ] **Step 1: Write the failing clock tests**

```python
def _week():
    return clock({"name": "var", "start": "13:00", "exclude_adjacent": True},
                 {"name": "south", "start": "16:30", "days": ["mon"], "profiles": ["southern"]},
                 {"name": "funk", "start": "16:30", "days": ["sat"], "profiles": ["funk"]},
                 {"name": "late", "start": "22:00"},
                 {"name": "am", "start": "07:00", "profiles": ["bluegrass"]})


def test_adjacent_profiles_follow_the_weekday():
    t0 = us(datetime(2026, 11, 2, tzinfo=NY))                       # a Monday
    got = {o.local_date.strftime("%a"): o.adjacent_profiles
           for o in occurrences(_week(), t0, t0 + 7 * 86_400_000_000) if o.block.name == "var"}
    assert got["Mon"] == {"bluegrass", "southern"} and got["Sat"] == {"bluegrass", "funk"}
    assert got["Tue"] == {"bluegrass"}                              # its next neighbor is a variety block


def test_adjacent_profiles_do_not_depend_on_where_the_span_starts():
    t0 = us(datetime(2026, 11, 2, tzinfo=NY))
    day = 86_400_000_000
    whole = {o.key: o.adjacent_profiles for o in occurrences(_week(), t0, t0 + 14 * day)}
    for i in range(14):
        for o in occurrences(_week(), t0 + i * day + day // 2, t0 + i * day + day // 2 + 1):
            assert o.adjacent_profiles == whole[o.key]


def test_exclude_adjacent_is_only_for_variety_blocks(tmp_path):
    bad(tmp_path, HEAD + BLK + 'profiles = ["dead"]\nexclude_adjacent = true\n')
    ok = load_clock(write(tmp_path, HEAD + BLK + "exclude_adjacent = true\n"))
    assert ok.block[0].exclude_adjacent and not load_clock(write(tmp_path, VALID)).block[0].exclude_adjacent
```
Also assert that a neighbor collapsed by the spring change (the setup of `test_spring_forward_collapses_and_drops`) contributes nothing: the lookup uses the occurrences that exist.

- [ ] **Step 2: Write the failing scheduler tests** in `test_scheduler.py`

```python
ADJ = clk({"name": "am", "start": "06:00", "profiles": ["blue"], "max_shows": 1},
          {"name": "var", "start": "09:00", "exclude_adjacent": True},
          {"name": "mon", "start": "13:00", "days": ["mon"], "profiles": ["south"], "max_shows": 1},
          {"name": "tue", "start": "13:00", "days": ["tue", "wed", "thu", "fri", "sat", "sun"],
           "profiles": ["funk"], "max_shows": 1},
          {"name": "eve", "start": "16:00"})


def adjpool():
    return [sp(f"{p}{i}", 118 + i * 0.5, f"{p} act {i}", profile=p)
            for p in ("blue", "south", "funk", "jam", "indie") for i in range(12)]


def test_exclude_adjacent_by_weekday_live_and_projected():
    inp = mk(adjpool(), ADJ, start=fr(6 * 60))
    until = fr(4 * 24 * 60)
    pieces = project(inp, until_frame=until)
    for day, out in ((0, {"blue", "south"}), (1, {"blue", "funk"}), (2, {"blue", "funk"})):
        got = {p.piece.profile for p in shows_of(pieces, occ(ADJ, "var", day))}
        assert got and not got & out
    rows = live(inp, until)
    want = [to_row(p, i) for i, p in enumerate(pieces)]
    n = min(len(rows), len(want))
    assert n > 20 and rows[:n] == want[:n]
```
And, with the same helpers, one test each for:
- **flag off:** the same clock without `exclude_adjacent`, and a pool of only `blue` and `jam`, does play `blue` in `var`.
- **adjacent gives way:** pool of only `blue` and `south`; Monday's `var` plays, and its first show's `bends` is `("exclude_adjacent",)` with no later show in the block repeating it.
- **both give way:** the same pool with `exclude=("blue", "south")`; `bends` on that first show is `("exclude_adjacent", "exclude_profiles")`.
- **an announced excluded show:** a persisted concert row on Monday naming a `blue` show for `var` (build it as the promise tests in `test_scheduler_concert.py` do). The show is placed, with `fill is None` and `degraded` false; continuing live from there equals one projection.
- **the flag arriving mid-block:** a persisted `blue` show already in Monday's `var`, `fill` None; the projection continues the block without raising. Make the test depend on the flag: every never-aired show in the pool is `blue` or `south`, and the `jam` and `indie` shows aired 100 days ago. The added shows are `jam` or `indie` with the flag, and `south` without it.

`test_report.py`: `report.BEND_ORDER is scheduler.BEND_ORDER`, and a row with `bends=("profile_repeat", "exclude_adjacent")` shows both names in `block_views` and in the summary line.

- [ ] **Step 3: Run them and see them fail**

Run: `./.venv/bin/python -m pytest -q packages/transmitter/tests_transmitter/test_clock.py packages/transmitter/tests_transmitter/test_scheduler.py packages/transmitter/tests_transmitter/test_report.py`
Expected: failures on the unknown key and missing names.

- [ ] **Step 4: Implement**

- `occurrences()`: drop starts collapsed by a clock change first, then take neighbors from what is left. The existing 8-day padding on each side already guarantees both neighbors for every returned occurrence.
- `_Pools.own(occ)` for a flagged variety block: the open pool minus `occ.adjacent_profiles`, cached by that set and **never by block name**. If that is empty, or the clock-wide exclusion already gave way (`open_bent`), it returns `self.open`, and `adjacent_bent(occ)` is true (never true without the flag, or with no adjacent profiles).
- `_run_fields` adds `ADJACENT_BEND` when `adjacent_bent(self.occ)`, beside `EXCLUDE_BEND`.
- `_promised_show`: `fill` is None for any variety block.
- `_new_run`: do not add `extra_own` for a variety block. It exists to keep placed own shows from being taken for fill, which a variety block doesn't have, and it would make the live pool differ from the projection's.

- [ ] **Step 5: Run the transmitter suite**

Run: `./.venv/bin/python -m pytest -q packages/transmitter`
Expected: all pass, the golden unchanged.

- [ ] **Step 6: Document**

- `docs/playout-setup.md` 7.2: `exclude_adjacent = true` on the example's `late-open` block with a one-line comment; a bullet explaining the setting and its fallback; a bullet for the 18-hour window and one-show-per-profile; and the rollback step: remove `exclude_adjacent` from `clock.toml` **before** installing a build older than this one, or neither clock file loads and the station plans all-day open time.
- `packages/transmitter/CLAUDE.md`, scheduler paragraph: the five rules in order, that rule widths come from `RULES`, that neighbors come from the clock per occurrence, and the same rollback note.

- [ ] **Step 7: Commit** `transmitter: exclude_adjacent keeps neighboring blocks' profiles out of a variety block`

---

### Task 4: Before-and-after comparison

**Files:**
- Create: `scripts/compare_rotation.py`, `tests_transmitter/test_compare_rotation.py`, `docs/superpowers/2026-12-31-rotation-rules-comparison.md`

**Interfaces:**
- Consumes: only names that exist in **both** the old code (`69d5f7f6`) and the new: `clock.load_clock`, `clock.occurrences`, `scheduler.SchedulerInput`, `scheduler.project`, `workspace.Workspace`, `workspace.load_epoch`, `history.load_aired`, `history.recency`, `planner.read_plan`, `pieces`, `station`, `grid`. `recency` lost its `tz` argument in Task 1, so the script passes it only when `inspect.signature` has it. It must not import `transmitter.rules` for counting.
- Produces:
  - `project` mode: writes the chosen shows as JSONL, one object per show with `start_us, frames, slug, artist, year, profile, block, nominal_start, miss, fill`, plus a sidecar JSON with `transmitter.__file__`, the clock file name, library mode, planning seconds and never-aired shows left per profile
  - `count_shows(shows: list[dict], clock, prior: list[dict]) -> dict` with keys `shows, artist_returns_under_18h, artist_returns_across_midnight, adjacent_profile_shows, variety_blocks, variety_blocks_repeating_profile, missed_starts, fill_minutes, repeats_by_profile`; `prior` is history used for returns and repeats but not counted itself. Grateful Dead returns are left out of the two return counts. Neighbors are worked out inside the script from the sorted occurrences.

- [ ] **Step 1: Write the failing tests** for `count_shows` with hand-made show dicts (load the script by path with `importlib`, as `measure_scheduler.py`'s test does if it has one): a return at 17 h 59 min across midnight counts in both return keys, at exactly 18 h in neither, a Grateful Dead return in neither; a `southern` show in Monday's afternoon variety block counts as adjacent and on Tuesday does not; two `jam` shows in one variety occurrence count one repeating block and in a profile block none; a show in `prior` makes a later airing a repeat for its profile.

- [ ] **Step 2: Run and see it fail**, then implement. `project` mode takes `--root --clock --library eligible|delivered --workspace --profiles --weeks 8 --seed --scan-cache --out`, and continues from the end of the persisted plan. `--workspace` is a folder holding copies of `aired.jsonl`, `plan.jsonl` and `epoch.json`, because the loaders take a `Workspace`; refuse `~/.transmitter` itself. `--profiles` is `emcee status --json` output (`slug`, `profile`); it overrides each piece's profile, because a pending package does not yet record the profile emcee will voice it as. Reuse `load_pool` from `measure_scheduler.py`. Library access is read-only.

- [ ] **Step 3: Fetch the inputs and check the counter on real airings**

Copy from hugo, read-only: `mkdir -p ~/.llama-harness/rotation-rules/inputs/ws && scp hugo:.transmitter/{aired.jsonl,plan.jsonl,epoch.json,clock.toml} ~/.llama-harness/rotation-rules/inputs/ws/`. `aired-2026-12-30.jsonl` and `emcee-status.json` are already in `inputs/`.

Count with that clock (`count` mode reads any JSONL of aired rows). Over `aired-2026-12-30.jsonl`, shows with `start > "2026-12-01"` (string comparison, UTC) and profiles from `emcee-status.json`, expect: 152 variety shows in 90 variety blocks, 22 adjacent-profile shows, 14 blocks repeating a profile. A difference is a counter bug or an error in the spec's "Why": find out which before going on.

- [ ] **Step 4: Run the comparison**

- Use the seed from hugo's `config.toml` `[planner]` (default if absent); print only that value, since the file may hold other settings.
- Make `clock-b.toml` from that clock with `exclude_adjacent = true` on `early-variety` and `afternoon-variety`.
- Old code: `git archive 69d5f7f6 packages/transmitter/src | tar -x -C <scratch>/old`, then run with `PYTHONPATH=<scratch>/old/packages/transmitter/src ./.venv/bin/python ...`. The sidecar's `transmitter.__file__` must point into `<scratch>/old`, or the A runs measured the new code.
- Scan once per library mode with `--scan-cache`, then do the four projections (A and B, eligible and delivered) in parallel. A 50-week projection took about 13 s in October, so this is quick; the scan over NFS is the slow part.

- [ ] **Step 5: Write up** `docs/superpowers/2026-12-31-rotation-rules-comparison.md`: the commands, one table of A against B for both libraries, never-aired shows left per profile, and planning time. State plainly whether each expectation in the spec holds: adjacent-profile shows 0; artist returns and repeating blocks clearly down; missed starts no worse; planning time not noticeably longer. If one doesn't, report it; don't tune rules to fit.

- [ ] **Step 6: Full suite and commit**

Run: `./.venv/bin/python -m pytest -q` from the worktree root. Expected: pass, apart from anything already failing in Task 1 Step 1.
If Docker is available, also run `packages/transmitter/scripts/test-in-debian12.sh` (Python 3.11 and ffmpeg 5.1, as on hugo); if it isn't, say so in the write-up.
Commit: `transmitter: compare rotation before and after on the real library`

---

## After the plan (Shawn)

Review the comparison, merge, and deploy to hugo with the clock unchanged. Then preview a draft clock with `transmitter schedule --clock draft.toml`, and add `exclude_adjacent = true` to Early and Afternoon Variety.
