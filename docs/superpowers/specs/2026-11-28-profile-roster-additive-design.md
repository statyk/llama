# Additive profile rosters, deterministic artist excludes, "like these" seeding

Date: 2026-11-28. Status: reviewed (one Opus round, 2026-11-28; foundation SOUND, 4 Important + 8 Minor accepted); awaiting Shawn's approval. Owner: Shawn. Planning notes: memory
`llama-profile-roster-additive`.

## Kickoff

- **Review mode:** Opus (approved by Shawn 2026-11-28).
- **Stakes:** low. Nothing here deletes or overwrites shows, audio, the ledger or a
  station package; nothing touches money or security; no migration. One mildly
  strict surface: **`llama profile artists` (and `profile add`) rewriting a profile
  TOML** in `~/.llama/profiles/`. Those files hold hand-tuned criteria (queries,
  caps, floors); a rewrite that drops or alters a field the command was not asked to
  change loses Shawn's tuning silently. Every reviewer weighs that surface strictly
  and the rest normally.

## Why

`llama get --profile` picks a profile's artists one of two mutually exclusive ways
(`cli.py` ~491): a non-empty `criteria.artists` is a fixed roster (no LLM matching
at all), otherwise discover asks the LLM matcher to pick up to `max_matched` (20)
artists from the artist index using the verbatim `query`. Shawn wants:

1. **Additive pins.** Name a few artists the matcher misses (the Allman Brothers
   Band in `southern`, a Taper's Section artist now that the allowlist exists)
   without losing everything discover already surfaces. Today pinning one artist
   collapses the profile to that one artist.
2. **A deterministic exclude.** Tedeschi Trucks Band surfaces under `funk`. The
   funk `query` already says "Not ... southern rock (e.g. Tedeschi Trucks Band)" and
   the prompt calls exclusions hard constraints, but a prose exclusion is only as
   good as the LLM's compliance on that run. (Whether TTB has come back since that
   wording was added is unknown; the point is to stop depending on it.)
3. **"Like these" seeding, strictly additive.** Optionally use the pinned artists
   as examples to find more artists like them, ADDING those to what already
   surfaces. Adding one pin to a profile that had none must never narrow the
   profile to "artists like that one".

Context: the Taper's Section allowlist (`[[taperssection.artists]]`, spec
`2026-11-09-taperssection-allowlist-design.md`) admits artists with no LMA
collection, but `~/.llama/config.toml` has no entries yet. This work is what makes
using it in a genre profile practical: today a `ts-` artist reaches a profile only
if the matcher happens to pick it, or by pinning, which throws discover away.

## Goals

- A profile's roster = discover's matches ∪ (optional) similar-to-pins matches ∪
  pins, minus excludes, deduped.
- Per-profile exclude list, applied deterministically (no LLM in the loop).
- Seeding behind a per-profile flag, as a separate LLM call with its own small
  budget, merged in.
- `llama profile artists` can add/remove pins and excludes and toggle the flags
  without hand-editing TOML, touching nothing else in the file.

## Non-goals

- Not changing one-off `llama get "query"` runs or the `llama artists` preview.
  Seeding and excludes are profiles only.
- No global (config-wide) exclude list for now: deferred (see "Deferred").
- Not changing interpret, `soft_preferences`, winnow scoring, `artist_cap`/
  `year_cap`, search, or anything downstream of the roster.
- Not writing or editing `[[taperssection.artists]]` entries (they stay manual
  config, by design).
- Not excluding by genre, era or show; artist identity only.
- No fuzzy artist identity (one band under several LMA collection identifiers needs
  each identifier excluded or pinned; see "Known limitations").

## Anti-goals (would be a failure even if it works)

- Pinning or seeding that shrinks what discover would have returned.
- An exclude that silently does nothing: a typo'd key, a name that resolved to the
  wrong artist without saying so, or a field an old binary dropped.
- A `profile artists` edit that loses or rewrites any criteria field it was not
  asked to change.
- A seeded run that is no longer resumable/idempotent (a resume re-asking the LLM
  and getting a different roster mid-run).

## How it works today (relevant facts)

- `Criteria` (`models.py`) is a lax pydantic model (unknown keys are ignored);
  `Profile` (`profiles.py`) wraps it with `name`, `count`, `human_gate`.
  `save_profile` dumps the whole model with `tomli_w` (comments and unknown keys are
  lost on every save; this is already true of `profile artists --set`).
- No live profile pins artists today (all ten have `artists = []`).
- Discover runs only when `collection` and `artist` are None and
  `soft_preferences` is set. It builds the pool with `load_or_build` +
  `filter_artists` (the backyard-band gate; allowlisted rows bypass it), calls
  `find_matching_artists` (task `find_artists`, tier `medium`) and joins
  identifiers back against the pool, so an invented identifier never escapes. It
  writes `ws.artists` and is skipped on resume when that artifact exists.
- A non-auto run then offers an interactive prune of the matched list.
- `resolve_artists` maps typed names to index rows (allowlist name/creator first,
  then exact identifier/title, then a unique substring among LMA rows) and raises
  on a miss or ambiguity; `profile add --artists` and `profile artists --set` use it.
- The replay `config_fingerprint` does not include `[artists]`, so nothing here
  changes replay fingerprints.

## Approaches considered

**Seeding.**
- **(A) One matcher call with the pins added to the prompt as examples.** Cheapest
  (no extra call), but the examples steer the whole pick: the matcher's 20 slots
  drift toward "like the pins", which is exactly the narrowing Shawn ruled out.
- **(B, chosen) A separate second call, results unioned.** The normal call is
  byte-for-byte today's, so what surfaced before still surfaces; the seed call can
  only add, under its own budget. Costs one extra `medium` LLM call per run, only on
  flagged profiles.
- **(C) Deterministic similarity** (shared reviewers/tags/years from the index).
  No such signal exists in the index; out of scope.

**Exclude.**
- **(A) Prose in `query`** (today). Not deterministic. Rejected.
- **(B, chosen) Identifier list filtered out of the pool before the LLM sees it,
  and out of the final roster.** The matcher can never pick an excluded artist
  because it is not in the inventory it is shown.

**Pinned-only (fixed) profiles.** `query` is a required field and every profile
has one, so "a profile with pins and no query" cannot be the test. Chosen: an
explicit `fixed_roster` flag (default false). With no live pinned profiles there is
nothing to migrate.

## Design

### Criteria fields (all default to today's behaviour)

| Field | Type, default | Meaning |
|---|---|---|
| `artists` | `list[str]`, `[]` | Pins (index identifiers: LMA collection ids or `ts-` keys). **Now additive** unless `fixed_roster`. |
| `exclude_artists` | `list[str]`, `[]` | Identifiers never in this profile's roster. |
| `fixed_roster` | `bool`, `false` | `true` = today's pinned behaviour: roster is exactly `artists`, no LLM. |
| `similar_to_pinned` | `bool`, `false` | Run the seed call (below). |
| `similar_limit` | `int`, `6`, 1..20 | Max artists the seed call may add. |

Validation (a `Criteria` model validator, so `load_profile`, `profile add` and run
`criteria.json` all enforce it; message names the field). **`model_copy(update=...)`
skips validators**, and both existing write paths use it (`cli.py` ~5508, ~5533,
~5539), so: every write builds the new value with
`Profile.model_validate({**old.model_dump(), ...updates})`, and `save_profile`
re-validates the `Profile` it is given before writing, as a backstop for any caller.
The rules:
- `artists` ∩ `exclude_artists` non-empty → error naming the identifiers.
- `fixed_roster` with empty `artists` → error.
- `similar_to_pinned` with `fixed_roster` → error; with empty `artists` → error.
- Duplicate identifiers in either list are an error (the CLI never writes them).
- `similar_to_pinned` with `collection` or `artist` set is allowed but inert
  (step 4 is skipped with a note); not an error.

Old profiles load unchanged; behaviour is identical for a profile that sets none of
the new fields (the empty-pins path is today's discover).

### Profile files fail loudly on unknown keys

Because a deterministic exclude must not silently vanish on a typo
(`exlude_artists`), `load_profile` refuses any key in the TOML (top level or
`[criteria]`) that is not a model field, raising `ProfileError` naming the key and
the file. `Criteria` itself stays lax (it is also built from LLM JSON and run
`criteria.json`); the check lives in `load_profile` only. It covers the top level
and `[criteria]`; keys inside nested tables (`[[criteria.setlist_constraints]]`) are
out of scope. The legacy top-level `voice` key (from the retired DJ-voice feature) is still
dropped silently, as `test_profile_legacy_voice_key_is_ignored` requires. `llama profile list`
already prints `(invalid: ...)` rows, which is the rollout check (below).

### Roster build (profile runs and query runs)

Replaces the `if criteria.artists: ... elif ...discover` branch in `_execute` with
one function (proposed `stages/discover.py: build_roster`), returning rows
`{identifier, title, source}` where `source` ∈ `matched | similar | pinned`:

1. `fixed_roster` → rows = pins (`source: pinned`), exactly today's pinned path
   (same echo, no LLM, no prune). Done.
2. Exclude set E = `exclude_artists`.
3. If discover's preconditions fail (`collection`/`artist` set, or no
   `soft_preferences`): no pins → return **None** (no roster), so `run_search` takes
   today's single-artist/collection branch (`search.py` ~141 tests `if artists:`);
   this is the live `dead` profile (`collection = "GratefulDead"`, no
   `soft_preferences`) and every one-off single-artist query. With pins → rows =
   pins, as today's pinned path. Neither LLM call runs. Otherwise
   (preconditions hold): pool = `filter_artists(index)` minus E minus pins; run today's
   `find_matching_artists` with today's composed query and `max_matched` →
   `matched`. Removing pins from the pool keeps pins from consuming matcher
   slots: pinning an artist can only add to the roster.
4. If `similar_to_pinned` and step 3 ran discover: seed pool = the same pool minus `matched`; one call to
   a new task `find_similar_artists` (tier `medium`: added to the task-tier table
   in `config.py` and to `pipeline.TASK_KEYS`; the provider is looked up only when
   the flag is on, so existing hand-built provider dicts in tests keep working)
   with the seeds (pins' rows from the **unfiltered** `load_or_build` index:
   identifier, title, years; a pin absent from it is seeded with its identifier and
   `display_label` only), the
   same composed query, and limit `min(similar_limit, 3 × len(pins))`; joined back
   against the seed pool exactly as `find_matching_artists` does → `similar`.
5. Rows = `matched`, then `similar`, then pins, deduped by identifier (first wins),
   then a final defensive filter of E (pins are never in E: validation forbids the overlap).
6. Only when discover ran: an empty roster (no pins, nothing matched) → today's
   `no matching artists found` stop and `mark_complete`. With pins, an empty
   `matched` is not a stop.

Step 3 with no pins and no excludes is byte-for-byte today's discover call (same
pool, same prompt, same budget).

**Unknown identifiers.** Today's only pre-flight (`cli.py` ~432-436) checks `ts-`
pins against the allowlist; an LMA pin not in the index is simply searched. That
stays. For excludes, an exclude can silently do nothing only if its identifier
matches no artist, so: every exclude identifier not in the unfiltered index
(including a `ts-` key whose allowlist entry was renamed or removed) is printed on
stdout in the run's roster echo as `excluded: ...; UNKNOWN: <id>` and also logged;
it never fails the run (failing because something to be excluded is gone would be
perverse). `profile artists <name>` loads the index to mark unknown pins and excludes
the same way; if the index cannot load it prints the lists unmarked and says so.

**Artifact and resume.** `ws.artists` holds the final rows (with `source`), written
once after step 5; on resume the existing artifact is reused and neither LLM call
re-runs (today's `should_run` semantics). Interrupted between the two calls, both
re-run (nothing was written); acceptable. Consumers of `ws.artists` read
`identifier`/`title` only and ignore `source`.

**Prompt `find_similar_artists.md`.** Same inventory table and JSON shape as
`find_artists`. Asks for up to N artists from the inventory similar in style and
era to the seed artists AND fitting the request; exclusions in the request are hard
constraints; never return a seed artist; empty list if nothing fits. Seeds are
listed in their own block, never in the inventory.

**Interactive prune (non-auto runs).** The listing shows every row with its source
(`[matched]`, `[similar]`, `[pinned]`); pins are listed but not selectable and are
always kept; the prune selects among matched and similar. The rewrite of
`ws.artists` keeps pins.

**Echo.** Replace `pinned artists: ...` (non-fixed runs only) with one line per
source, e.g. `roster: 18 matched, 4 similar, 1 pinned (Allman Brothers Band)`, and
the excludes on the same stdout block (`excluded: Tedeschi Trucks Band`, plus any
`UNKNOWN:` as above).

### CLI: `llama profile artists <name>`

No option: print pins, excludes, `fixed_roster`, `similar_to_pinned` and
`similar_limit`, using `display_label`.

Options (combinable in one call; applied in the order listed; one save):
- `--set "A, B"` (existing; `""` clears pins), `--add "A, B"`, `--remove "A, B"`
- `--exclude "A, B"`, `--unexclude "A, B"`
- `--fixed/--open` (sets `fixed_roster`), `--similar/--no-similar`,
  `--similar-limit N`

Names resolve with `resolve_artists` (the same resolver as `--set`; network index
load), echoing `name -> Title (identifier)` for each so a wrong resolution is
visible. `--remove`/`--unexclude` first match a literal identifier already in the
list (so a stale `ts-` key whose allowlist entry is gone can still be removed), then
fall back to resolution; a name matching nothing in the list is an error. `--add`/
`--exclude` of an entry already in that list is echoed (`already pinned: ...`) and
skipped, never duplicated. Options apply in the fixed order listed above, whatever
the argv order; validation runs once, on the final state. Adding
a pin that is in the excludes (or vice versa) is refused with a message naming the
other list. Edits that would fail validation (e.g. `--set ""` while
`similar_to_pinned` is on) are refused before writing, with the flag to clear named
in the message. `profile add` gains `--exclude "A, B"`, `--fixed` and `--similar`
for parity.

User-facing text that still describes pins as fixed is in scope: the `profile add
--artists` help ("runs skip the LLM matcher and search exactly these", `cli.py`
~5485), the `--set ""` echo ("reverts to the LLM matcher", ~5534), and `profile
show`'s "pinned roster" line (~5573).

**The strict surface: what a write may change.** Every `profile artists` write:
- loads the profile, changes only the fields named by the options, validates, and
  saves through `save_profile` (atomic write, as today);
- must round-trip every other field exactly: a test loads each fixture profile,
  applies each option, reloads, and asserts every field outside the touched set is
  equal to the original (including floats like `artist_cap = 0.3333333333333333`
  and `soft_preferences`). The fixtures include today's shapes AND one profile with
  every new field at a non-default value (pins, excludes, `fixed_roster` false,
  `similar_to_pinned = true`, `similar_limit = 3`) plus non-default `date_from`,
  `collection` and `setlist_constraints`, so a write that rebuilds criteria from the
  old fields only (resetting a new one to its default) fails;
- refuses (writes nothing: file bytes and mtime unchanged) on any resolution or
  validation failure; a test covers an invalid combination (`--set ""` with
  `similar_to_pinned` on).

TOML comments and key order are lost on save; that is today's behaviour, noted in
the `profile artists` help text.

### `profile show`

Adds `excluded:` and the three flags.

## Rollout

1. After install, run `llama profile list`: any `(invalid: ...)` row is a profile
   with an unknown key from the new strict load; fix it with the named key.
2. Funk: `llama profile artists funk --exclude "Tedeschi Trucks Band"` (and decide
   whether to trim the prose exclusion from `query`; leaving it is harmless).
3. Southern: add the Allman Brothers Band allowlist entry to `config.toml` (manual;
   creator spellings in memory), then `llama profile artists southern --add
   "Allman Brothers Band" --similar`.
4. Watch the next scheduled runs' roster echo.

## Testing (offline, fake backend)

- Today's paths unchanged: no new fields → discover call receives the identical
  pool, query and budget (assert the rendered prompt equals today's); `fixed_roster`
  → no LLM call, same echo.
- Additive: pins + discover → roster ⊇ matched; pins removed from the matcher's
  inventory; an empty `matched` with pins proceeds.
- Seeding: flag off → exactly one LLM call; flag on → second call with seeds absent
  from its inventory, matched absent from its inventory, limit
  `min(similar_limit, 3×pins)`; an invented or seed identifier in its reply is
  dropped; matched rows are never removed by it.
- Exclude: excluded identifiers absent from both inventories and the roster; an
  unknown exclude identifier appears as `UNKNOWN:` on stdout and the run proceeds.
- Single-artist path: the `dead` shape (`collection` set, no `soft_preferences`, no
  pins) reaches `run_search` with `artists=None`; with `similar_to_pinned` set and
  `collection` set, no seed call runs.
- Resume: existing `ws.artists` → no LLM call.
- Validation and the profile-write round-trip (the strict surface) as above;
  unknown TOML key → `ProfileError`.
- Mutation-check the two load-bearing filters (pins out of the pool; E out of the
  pool) per the repo's mutation practice.

## Known limitations

- One band under several identifiers (e.g. a band's LMA collection and a separate
  Taper's Section entry, or two LMA collections) needs each one excluded/pinned.
- The seed call is an LLM call: its additions can be spurious, which is why it is
  flagged and budgeted. Seeds influence only that call.
- An older llama binary loading a new-style profile ignores the new fields
  (lax `Criteria`), and an older `profile artists --set` would drop them on save.
  Single installed version; noted, not guarded.

## Deferred

- A global `[artists] exclude` in `config.toml`. The need is per-profile (TTB in
  funk), and a global list brings a second, hand-edited identifier namespace that
  config load cannot resolve offline, a pin-versus-global precedence rule, and
  changes to one-off runs and `llama artists`. Revisit if the same artist needs
  excluding from several profiles.

## Left to the builder

Function and module names, the exact echo wording, the prompt's wording within the
constraints above, and whether `build_roster` lives in `discover.py` or its own
module.
