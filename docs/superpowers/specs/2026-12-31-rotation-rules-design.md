# Rotation rules: rolling artist window and more varied variety blocks

Amends the scheduler (`2026-10-25-scheduler-design.md`, "Selection score and
rotation rules"). Touches `packages/transmitter` only.

**Review mode:** Opus, one reviewer, one round.

**Stakes.** A personal, non-commercial station. The plan is append-only and
rows already planned are never rewritten, so the worst ordinary outcome is a
poorly chosen show, fixed by the next deploy. No surface is strict (nothing
here deletes or overwrites user data). The one outcome to guard against is
planning that raises or stops, because that ends in dead air. Everything else
is judged proportionately.

## Why

- **Artists come back too soon across midnight.** The same-artist rule compares
  the local calendar dates of the shows' starts, so it resets at midnight. On
  2026-12-30 Derek Trucks Band started at 22:31 and again at 14:24 the next
  day. Since October, 31 returns under 18 hours crossed midnight, 14 of them in
  December (Grateful Dead not counted).
- **Variety blocks are less varied than they should be.** Of December's 152
  variety-block shows, 22 came from the profile of the block next door
  (bluegrass just before "Bluegrass in the Morning"). 14 of 90 variety blocks
  played two shows from one profile, 8 of them in Overnight Variety.

## Goals

1. An artist does not return within 18 hours, whatever the date.
2. A variety block can leave out the profiles of the blocks either side of it,
   without listing them per weekday.
3. A variety block avoids a second show from one profile.

**Non-goals:** a per-block profile list (exclude-adjacent covers the need);
changing the 45-day gap, the on-this-day or year weights; keeping artists apart
beyond 18 hours; changing which shows fill a short profile block.

**Anti-goals:** more missed block starts; a scheduler that can fail to plan;
clock settings that need editing when blocks move.

## Terms

A **variety block** is an open block: one with no `profiles`. A block with
profiles that has none of its own shows left (a degraded block) is not one.

## Approaches

The rolling window has one sensible form: compare start times. For the two
variety pieces:

1. **Filter adjacent profiles; make one-per-profile a rule. (Picked.)** Matches
   the request: adjacent profiles are excluded, a second show is discouraged.
   Reuses the clock-wide exclusion and the ranked rules. Cost: the filter is
   firm, so even a strong on-this-day pick from an adjacent profile won't play.
2. **Rules for both.** More flexible, but would sometimes play bluegrass right
   before the bluegrass block, and adds a sixth rule to rank.
3. **Score penalties for both.** Weights to tune, and picks harder to explain.

## Design

### 1. Rolling same-artist window

- The same-artist rule is broken when the artist has a show that started less
  than 18 hours before this one's start. Exactly 18 hours apart is fine.
- The artist-and-year rule (`era`) uses the same window for the same artist and
  show year.
- "Has a show" covers everything the current rules cover: aired history,
  persisted plan rows, and shows chosen earlier in the same projection or
  candidate sequence.
- Elapsed time, not wall-clock time, so daylight-saving changes don't matter.
- 18 hours is a constant, not a clock setting.
- The rule `artist_day` is renamed `artist_window`. No recorded row carries the
  old name.
- Unchanged: rule ranking, and the single-artist exemption (a block whose own
  pool holds one artist is not judged on the same-artist rule, but still on
  `era`).

Two effects to expect. A same-date pair 18 or more hours apart (00:15 and 22:45)
is no longer discouraged. And `era` now links Evening Dead to the next Mid-morning
Dead, about 15 hours later, so those avoid sharing a year; previously the date
change separated them.

### 2. `exclude_adjacent`

```toml
[[block]]
name = "afternoon-variety"
exclude_adjacent = true      # default false
```

- The block's pool is the open pool (everything except `[open]
  exclude_profiles`) minus the `profiles` of the block occurrence immediately
  before it and the one immediately after it.
- "Before" and "after" come from the clock's schedule for that date, not from
  what actually played. A neighbor that is itself a variety block contributes
  nothing; the lookup does not go past it.
- The neighbors depend only on the clock and the occurrence: never on where a
  projection started, and never on the block's name alone (one Afternoon Variety
  block has different neighbors each weekday). Otherwise `schedule` and the
  comparison would not match what airs.
- Allowed only on a variety block. On a block with `profiles` the clock is
  invalid, which already alerts and plans on the last good clock.
- **When nothing is left**, the exclusions give way in order: first the
  adjacent one, then the clock-wide one as today. A show drawn after the
  adjacent exclusion gave way records the bend `exclude_adjacent`, in the same
  way `exclude_profiles` is recorded. If both gave way, both are recorded, in the
  order rules, `exclude_adjacent`, `exclude_profiles`. `schedule` and `status`
  must show the new names; `report.py` keeps its own list today and should share
  the scheduler's.
- Fill for a short profile block, and a degraded block's pool, stay as they are.
- A show already announced as coming up still plays, even from a profile now
  excluded. Its row must not be labelled as fill: a variety block has none. Nor
  does it join the block's own pool afterwards, so the live planner and a longer
  projection see the same pool.
- Leaving the flag out gives exactly today's pool.

With the current clock and the flag on all three variety blocks:

| Block | Newly left out |
|---|---|
| Early Variety | bluegrass, daily |
| Afternoon Variety | Mon southern; Tue, Thu americana; Wed, Fri indie; Sat funk; Sun bluegrass |
| Overnight Variety | nothing (its neighbors are Dead blocks, already excluded clock-wide) |

### 3. One show per profile

- A new rule, `profile_repeat`, ranked last: adjacency, gap, artist_window, era,
  profile_repeat.
- It is broken once for each show whose profile already appears earlier in the
  same variety-block occurrence, including shows already persisted for that
  occurrence. A show with no profile neither breaks it nor counts.
- It applies to every variety block with no setting, and never to other blocks,
  degraded ones included.
- Like every rule, it yields to landing in the next block's window and outranks
  score. So it can cause a rested repeat (45 or more days) to be picked over a
  second never-aired show from one profile, but never an early repeat or an
  artist clash.

**The rule must never be able to stop planning.** The search has the rule count
written out as four in several places, including a second, inlined copy of the
rules for pairs of shows. Missing one either raises when a repeat can't be
avoided or silently ignores the rule for pairs. Everything as wide as the rule
list takes its width from the rule list, and the shows already placed in the
block are part of what the search is given.

**Known limits, accepted:**

- The block search considers a bounded shortlist of highest-scoring shows that
  fit the time. If one profile ever holds nearly all the never-aired shows, the
  shortlist can be all that profile and the rule will be broken. The comparison
  below shows whether it matters.
- A plan row does not record its profile. If a show already placed in the block
  drops out of the library scan (being re-voiced, say), its profile is not
  counted.
- When a block needs more shows than there are profiles, options with fewer,
  longer shows win. Only the all-day open block used without a clock is that
  long.

## Checking it

**Automated tests** cover at least:

- the window either side of 18 hours, across midnight, and across a
  daylight-saving change; from history, from persisted rows, and within one
  candidate pair;
- neighbors by weekday, at the week's wrap, beside another variety block, and
  the fallback order when pools are empty;
- the flag rejected on a profile block;
- `profile_repeat` with a persisted first show, with no profile, and in
  profile and degraded blocks;
- planning completes when a repeat can't be avoided (a variety pool with one
  profile);
- the search's rule counts agreeing with `rules.violations` for every option
  offered, pairs included, in a variety block with mixed profiles;
- an announced show from a newly excluded profile;
- the live planner, adding one show at a time, choosing the same shows as one
  long projection (the scheduler's existing guarantee), over several days of a
  clock whose neighbors change by weekday, with the flag on.

The recorded golden plan for the concert-off case will change, probably mostly
from `profile_repeat` in its open block. It is regenerated on purpose, once, after
checking that the differences come from the new rules, and its test keeps pinning
"concert off changes nothing".

**Before-and-after comparison**, offline and read-only, on the real clock,
library and airing history, over the same 8 weeks and the same seed:

- **A:** today's code and clock. **B:** new code and clock with the flag on Early
  and Afternoon Variety. Run both twice: voiced shows only, and all delivered
  shows as if voiced.
- Counted directly from the chosen shows by one counter used for A and B, never
  from recorded bends: a bend is recorded only when an option that kept the
  rule was available.
- Report: artist returns under 18 hours, adjacent-profile shows, variety blocks
  with a repeated profile, missed block starts, fill minutes, repeats of aired
  shows, never-aired shows left per profile, and planning time.
- **Expected:** adjacent-profile shows at 0, artist returns and repeated
  profiles clearly down, missed starts no worse, planning time not noticeably
  longer. Repeats may rise a little. Variety draws less on bluegrass and more
  evenly on the rest, so the profiles to watch for running down faster are the
  smaller 16:30 ones. Shawn judges the result before deploying.
- Run over December's real airings, the counter should reproduce the figures
  under "Why".

## Rollout

1. Deploy the code to hugo with the clock unchanged. Pieces 1 and 3 start with
   the next shows planned; rows already planned play as they are.
2. Check a draft clock with `transmitter schedule --clock draft.toml`, then put
   `exclude_adjacent = true` on Early and Afternoon Variety.

**Rolling back.** Older code rejects the new setting. Remove it from `clock.toml`
before installing an older build; the saved `clock.last-good.toml` then updates
itself. If it is left in, neither file loads and the station plans all-day open
time.

The setting, the new rules and this rollback step go into
`docs/playout-setup.md` 7.2 and `packages/transmitter/CLAUDE.md`.

## Left to the builder

How recent airings are indexed, how the neighbor lookup is carried, and whether
the comparison extends `packages/transmitter/scripts/measure_scheduler.py`
(which today starts from an empty history).
