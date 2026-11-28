# Additive Profile Rosters Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A profile's roster becomes discover's matches ∪ optional similar-to-pins matches ∪ pins, minus a deterministic per-profile exclude list, editable from `llama profile artists`.

**Architecture:** New `Criteria` fields with a model validator; one `build_roster` function in `stages/discover.py` replaces the pinned-vs-discover branch in `cli._execute`; a second, flagged LLM task `find_similar_artists` adds artists only; `profile artists` grows add/remove/exclude/flag options that rewrite only the fields named.

**Tech Stack:** Python 3, pydantic v2, typer, tomllib/tomli_w, pytest with herder's `FakeProvider`.

**Spec:** `docs/superpowers/specs/2026-11-28-profile-roster-additive-design.md` (read it with this plan; the plan argues from it).

## Global Constraints

- Work in a worktree at `.claude/worktrees/profile-roster`, with its own `.venv`; run tests as `./.venv/bin/python -m pytest` from the worktree (root `CLAUDE.md`: a bare `pytest` tests the main checkout).
- Every test is offline (fake backend, stub IA). Full suite green at every commit.
- New `Criteria` fields and defaults, verbatim: `exclude_artists: list[str] = []`, `fixed_roster: bool = False`, `similar_to_pinned: bool = False`, `similar_limit: int = 6` (1..20). `artists` keeps its type; its meaning becomes additive unless `fixed_roster`.
- Seed budget: `min(similar_limit, 3 * len(artists))`.
- New LLM task name `find_similar_artists`, tier `medium`.
- With no new fields set, the discover LLM call receives exactly today's pool, prompt and `max_results`.
- No global `[artists] exclude` (deferred in the spec). No change to `replay.config_fingerprint`.
- `Criteria` stays lax (extra keys ignored); only `load_profile` refuses unknown keys, except the legacy top-level `voice` key, which is still dropped silently. **This is a deliberate deviation from the spec's "refuses any key"**: the existing `test_profile_legacy_voice_key_is_ignored` requires it.
- Name-resolution echo, used by every CLI write that resolves a name: `<name> -> <title> (<identifier>)`, one line per name.

## Review Focus

1. **`similar_to_pinned` on, then pins cleared with `--set ""` or `--remove`:** the command must refuse and name `--no-similar`, and write nothing. Pinned in Task 5.
2. **A profile file still carrying the legacy `voice` key:** it must keep loading (today's `test_profile_legacy_voice_key_is_ignored`), which the spec's strict load would break if applied literally. Pinned in Task 1 (a named legacy-key allowance).
3. **A resumed run (`llama run resume` on a run dir whose `artists.json` exists, written by today's code without `source`):** it must reuse it with no LLM call and no KeyError on `source`. Pinned in Task 4.
4. **A non-auto run with pins, which the operator prunes:** the pins must survive, an empty answer must keep today's "all" meaning, and an all-pins roster must not prompt. Pinned in Task 4.
5. **An exclude typed in lowercase or misspelled by hand in the TOML:** it must show as `UNKNOWN:` on the run's stdout, not vanish. Pinned in Task 4.

---

### Task 1: Criteria fields, validation on every write, strict profile load

**Files:**
- Modify: `packages/llama/src/llama/models.py` (`Criteria`)
- Modify: `packages/llama/src/llama/profiles.py` (`save_profile`, `load_profile`)
- Test: `packages/llama/tests/test_profiles.py`

**Interfaces:**
- Produces: `Criteria.exclude_artists`, `.fixed_roster`, `.similar_to_pinned`, `.similar_limit`; `Criteria` raises `ValueError` (surfacing as pydantic `ValidationError`) on the rule violations below; `save_profile(root, profile)` re-validates and raises `ProfileError` before touching the file; `load_profile` raises `ProfileError("invalid profile at <path>: unknown key '<k>'")` (for `[criteria]` keys: `unknown key 'criteria.<k>'`).

- [ ] **Step 1: Write failing tests** in `test_profiles.py`:
  - `test_new_roster_fields_default_to_todays_behaviour`: `Criteria(query="q")` has `exclude_artists == []`, `fixed_roster is False`, `similar_to_pinned is False`, `similar_limit == 6`.
  - `test_criteria_rejects_pin_excluded_overlap`: `Criteria(query="q", artists=["A"], exclude_artists=["A"])` raises `ValidationError` whose text contains `'A'` (quoted identifier) and `exclude_artists`.
  - `test_criteria_rejects_fixed_without_pins`, `test_criteria_rejects_similar_with_fixed`, `test_criteria_rejects_similar_without_pins`, `test_criteria_rejects_duplicate_pins` (`artists=["A","A"]`), `test_criteria_rejects_duplicate_excludes`, `test_similar_limit_bounds` (0 and 21 raise; 1 and 20 load).
  - `test_similar_with_collection_is_allowed`: `Criteria(query="q", collection="GratefulDead", artists=["A"], similar_to_pinned=True)` loads.
  - `test_save_profile_revalidates_and_writes_nothing`: write a valid profile, note `path.read_bytes()` and `stat().st_mtime_ns`; build an invalid one via `profile.model_copy(update={"criteria": c.model_copy(update={"artists": []})})` where `c.similar_to_pinned` is true; `save_profile` raises `ProfileError`; bytes and mtime unchanged.
  - `test_load_profile_rejects_unknown_criteria_key`: TOML with `[criteria]` `query="q"` and `exlude_artists=["X"]` → `ProfileError` containing `criteria.exlude_artists`.
  - `test_load_profile_rejects_unknown_top_level_key`: `nmae = "x"` → `ProfileError`.
  - Keep `test_profile_legacy_voice_key_is_ignored` unchanged and passing.

- [ ] **Step 2: Run** `./.venv/bin/python -m pytest packages/llama/tests/test_profiles.py -q`. Expected: the new tests FAIL.

- [ ] **Step 3: Implement.**
  - `Criteria`: the four fields (`similar_limit: int = Field(default=6, ge=1, le=20)`) and one `@model_validator(mode="after")`. Each error message names the field(s) and the identifiers.
  - `save_profile`: `Profile.model_validate(profile.model_dump())` first; on `ValidationError` raise `ProfileError(f"refusing to save profile {profile.name!r}: {exc}")`.
  - `load_profile`: after `tomllib.loads`, compare the top-level keys with `Profile.model_fields` plus `_LEGACY_PROFILE_KEYS = frozenset({"voice"})`, which are dropped silently. Compare `data["criteria"]` keys (when it is a dict) with `Criteria.model_fields`. Nested tables are not checked.

- [ ] **Step 4: Run** the same command plus `./.venv/bin/python -m pytest -q`. Expected: all PASS.

- [ ] **Step 5: Commit** `llama: profile roster fields, validate on save, refuse unknown profile keys`.

---

### Task 2: `build_roster` (pins, excludes, the single-artist path)

**Files:**
- Modify: `packages/llama/src/llama/stages/discover.py`
- Test: `packages/llama/tests/test_stage_discover.py`

**Interfaces:**
- Consumes: Task 1 fields.
- Produces: `build_roster(ws, providers: dict, ia, criteria: Criteria, *, cache_dir: Path, min_recordings: int, min_downloads: int, max_artists: int, force: bool = False, allowlist: Allowlist | None = None) -> RosterResult | None`. Return None when there is no roster, i.e. today's single-artist/collection path. `RosterResult` is a dataclass with these fields:
  - `rows: list[dict]`, each `{identifier, title, source}` with `source` one of `"matched" | "similar" | "pinned"`;
  - `discovered: bool` (true when the discover LLM call ran or its artifact was reused);
  - `excluded: list[str]` (exclude identifiers found in the unfiltered index);
  - `unknown_excludes: list[str]`.

- **Branch order, fixed:**
  1. `fixed_roster` → the pins;
  2. discover preconditions fail → None or the pins (spec step 3);
  3. only then: artifact reuse, then discover.

  The first two branches are deterministic, never reuse `ws.artists`, and still write it. On those two, `discovered` is False. On the discover path it is True, whether the call ran or `ws.artists` was reused. When `ws.artists` exists and `force` is false, `build_roster` returns the stored rows (a missing `source` reads as `"matched"`) with no LLM call.
- **Index loading:** `load_or_build` is called only when discover runs or `exclude_artists` is non-empty. The single-artist and fixed paths with no excludes do no index IO, which keeps the scheduled `dead` profile unchanged.
- **Excludes on resume:** on artifact reuse, `excluded` and `unknown_excludes` are recomputed from the index when `exclude_artists` is non-empty; otherwise they are `[]`. They are always the same on stdout.
- **Unknown excludes:** each is also logged once with `log.warning("exclude: unknown identifier %s", id)`.
- **Providers:** `providers["find_artists"]` is read only when discover runs, and `providers["find_similar_artists"]` only when seeding runs (Task 3).
- **`run_discover`:** production code no longer calls it after Task 4 (`llama artists` calls `find_matching_artists` directly, `cli.py` ~1110). Keep it and keep `cli`'s import of it, because existing tests patch `cli.run_discover`. Task 4 retargets those patches. `build_roster` calls the same helpers (`load_or_build`, `filter_artists`, `find_matching_artists`, `_compose_query`).

- [ ] **Step 1: Write failing tests** (reuse `StubIA`, `crit()`, `matches()` in the file):
  - `test_roster_no_new_fields_matches_today`: providers `{"find_artists": fake}`. Rows are the matched ones in order, all `source == "matched"`. The single prompt `fake.calls[0][1]` equals the prompt today's `run_discover` sends for the same criteria (capture it by running `run_discover` in a second `ws` with an identical fake).
  - `test_roster_pins_added_and_absent_from_inventory`: pins `["DocWatson"]` (in the index). Its identifier does not appear in the inventory section of the prompt. The rows end with `{"identifier": "DocWatson", "source": "pinned"}`.
  - `test_roster_pinned_and_matched_dedupes`: the fake returns a pinned identifier. It appears once, as `matched` (first wins).
  - `test_roster_excludes_absent_from_inventory_and_rows`: `exclude_artists=["JoanBaez"]`. `"JoanBaez"` is not in the prompt and not in the rows; `result.excluded == ["JoanBaez"]`.
  - `test_roster_unknown_exclude_reported`: `exclude_artists=["NoSuchBand"]` → `result.unknown_excludes == ["NoSuchBand"]`, and the run proceeds.
  - `test_roster_empty_matched_with_pins_is_not_empty`: the fake returns no matches; the rows are the pins.
  - `test_roster_single_artist_path_returns_none`: `collection="GratefulDead"`, `soft_preferences=None`, no pins → `None`. Providers `{}` are never touched, and `ia` makes no query (assert the `StubIA` recorded nothing).
  - `test_roster_single_artist_path_with_pins`: `collection` set plus pins → the rows are the pins, with no LLM call and no IA query.
  - `test_roster_fixed_returns_pins_no_llm`: `fixed_roster=True` → the pins and `discovered is False`, with providers `{}` and no IA query.
  - `test_roster_fixed_resume_not_discovered`: an existing `ws.artists` plus `fixed_roster=True` → `discovered is False`, with the rows from the pins.
  - `test_roster_resume_reuses_artifact_without_source`: write `ws.artists` as `[{"identifier": "A", "title": "A"}]`; `build_roster` returns `source == "matched"` with no LLM call.

- [ ] **Step 2: Run** `./.venv/bin/python -m pytest packages/llama/tests/test_stage_discover.py -q`. Expected: the new tests FAIL (ImportError).

- [ ] **Step 3: Implement `build_roster`** following the spec's "Roster build" steps 1-3, 5 and 6. Step 4 (seeding) is a no-op stub until Task 3. Excludes and unknowns are checked against the unfiltered `load_or_build` index.

- [ ] **Step 4: Run** the file, then the full suite. Expected: PASS. Nothing else changes yet, because `_execute` still calls `run_discover`.

- [ ] **Step 5: Mutation-check the two pool filters.**
  - Predict the red tests before each flip: removing "minus pins" should fail `test_roster_pins_added_and_absent_from_inventory`; removing "minus E" should fail `test_roster_excludes_absent_from_inventory_and_rows`.
  - Flip each one, run `./.venv/bin/python -m pytest packages/llama/tests/test_stage_discover.py -q -p no:cacheprovider` with `PYTHONDONTWRITEBYTECODE=1`, and confirm the predicted test fails.
  - Revert, and record the results in the commit message.

- [ ] **Step 6: Commit** `llama: build_roster - additive pins and deterministic excludes`.

---

### Task 3: Seeding (`find_similar_artists`)

**Files:**
- Create: `packages/llama/src/llama/prompts/find_similar_artists.md`
- Modify: `packages/llama/src/llama/artist_index.py` (add `find_similar_artists`)
- Modify: `packages/llama/src/llama/stages/discover.py` (step 4 in `build_roster`)
- Modify: `packages/llama/src/llama/config.py:46` (tier table), `packages/llama/src/llama/pipeline.py:26` (`TASK_KEYS`)
- Test: `packages/llama/tests/test_stage_discover.py`, `packages/llama/tests/test_prompts.py`, `packages/llama/tests/test_config.py`

**Interfaces:**
- Consumes: `build_roster` (Task 2).
- Produces: `find_similar_artists(provider, pool: list[dict], seeds: list[dict], query: str, max_results: int) -> list[dict]` in `artist_index.py`. `seeds` are rows `{identifier, title, year_min?, year_max?}`. It returns pool rows plus a `reason`, joined back against `pool` exactly like `find_matching_artists`; a seed identifier or one outside the pool is dropped with a `log.warning`. It reuses `ArtistMatches`, `render_artist_table` (pool only) and `TS_INVENTORY_NOTE`. The seed block is rendered by a new `render_seed_table(seeds)`, one line per seed: `identifier | title | years`, with years `Y1-Y2` or `?`. It never reads `recordings` or `downloads`, so a label-only seed renders.
- The prompt template variables are `{{query}}`, `{{max_results}}`, `{{seed_table}}`, `{{artist_table}}` and `{{ts_note}}`. The wording follows the spec's prompt paragraph: up to N inventory artists similar in style and era to the seeds AND fitting the request; exclusions in the request are hard constraints; never return a seed; empty list if nothing fits; same JSON shape as `find_artists`.

- [ ] **Step 1: Write failing tests**:
  - `test_seed_flag_off_one_call`: pins plus discover, flag off → `fake_similar.calls == []`.
  - `test_seed_call_inventory_excludes_seeds_and_matched`: flag on, pins `["DocWatson"]`, matched `["JoanBaez"]`. The seed prompt's inventory contains neither; its seed block contains `DocWatson`; `max_results` renders as `min(6, 3)` = `3`.
  - `test_seed_results_added_after_matched_before_pins`: rows order is matched, then similar, then pinned; matched rows unchanged.
  - `test_seed_drops_invented_and_seed_identifiers`.
  - `test_seed_pin_missing_from_index_uses_label`: a pin not in the unfiltered index is seeded with its identifier and its `display_label` as title.
  - `test_seed_inventory_excludes_excluded`: `exclude_artists=["JoanBaez"]` with the flag on → `JoanBaez` is absent from the seed prompt.
  - `test_seed_skipped_when_discover_did_not_run`: `collection` set plus pins plus the flag → no seed call, and `log.info("similar_to_pinned: skipped, discover did not run")` (assert with `caplog`).
  - **Update** `test_prompts.py`'s `EXPECTED` table with `find_similar_artists` and its five placeholders.
  - **Update** `test_config.py::test_default_tiers_vocabulary` with `"find_similar_artists": "medium"`, and assert `"find_similar_artists" in pipeline.TASK_KEYS`.

- [ ] **Step 2: Run** the three test files. Expected: the new tests FAIL.

- [ ] **Step 3: Implement** the prompt, `find_similar_artists`, the tier and `TASK_KEYS` entries, and `build_roster` step 4 (seed pool = the discover pool minus `matched`).

- [ ] **Step 4: Run** the files, then the full suite. Expected: PASS.

- [ ] **Step 5: Commit** `llama: flagged find_similar_artists seeding, additive only`.

---

### Task 4: Wire `build_roster` into `_execute` (echo, prune, stop)

**Files:**
- Modify: `packages/llama/src/llama/cli.py:488-531` (the roster branch in `_execute`)
- Test: `packages/llama/tests/test_get_cmd.py`
- Update (existing tests that patch `cli.run_discover`; retarget them to patch `cli.build_roster` with a stub returning a `RosterResult`, or `None` where they drove the no-discover path, and keep what each asserts):
  - `tests/test_pace_loop.py`: `_drive(discover=...)` (~106), `test_ratelimited_during_discover_checkpoints_too` (~514), and the prune-asked-once-under-retry test (~1505). That test pins the non-idempotent prune guard; it must still prompt exactly once.
  - `tests/test_sweep.py::test_no_matching_artists_marks_the_run_complete` (~535): the stub returns `RosterResult(rows=[], discovered=True, excluded=[], unknown_excludes=[])`.
  - `tests/test_get_cmd.py` (~282) and `tests/test_taperssection_search.py` (~249): replace the `boom` on `run_discover` with a `boom` on the LLM provider, so they still pin "no LLM call".

**Interfaces:**
- Consumes: `build_roster` / `RosterResult` (Tasks 2-3).
- Produces: stdout lines that later docs quote:
  - fixed runs, and pins on the single-artist path: `pinned artists: <labels>`, unchanged;
  - discover runs (including resumes): `roster: <n> matched, <n> similar, <n> pinned`, plus ` (<pinned labels>)` only when there are pins;
  - when `exclude_artists` is non-empty: `excluded: <titles>[; UNKNOWN: <ids>]`. Titles come from the index rows, not `display_label`.
  - None: no roster line (today's single-artist path).

  The `no matching artists found` stop is unchanged and fires only when `result.discovered` and `rows == []`.

- [ ] **Step 1: Write failing tests** (pattern: `test_get_profile_pinned_artists_skip_discover_and_prune` and the `_fuzzy_setup` tests):
  - Change `test_get_profile_pinned_artists_skip_discover_and_prune` to set `fixed_roster=True`, so it still asserts no discover and the `pinned artists:` echo.
  - `test_get_profile_pins_add_to_discover`: profile with `soft_preferences` and `artists=["Galactic"]` on the fuzzy fixtures, `--auto` → `run_search` receives the matched rows plus Galactic; the output has `roster: 3 matched, 0 similar, 1 pinned`.
  - `test_get_profile_exclude_and_unknown_echo`: `exclude_artists=["JoanBaez", "joanbaezz"]` → the output has `excluded:` and `UNKNOWN: joanbaezz`; JoanBaez is not searched.
  - `test_get_prune_keeps_pins`: non-auto, pins `["Galactic"]`, input `"2\n"` → the saved `artists.json` holds the second matched row plus Galactic. With input `"\n"`, all rows are kept. The prune listing tags rows `[matched]` and `[pinned]`, and pins carry no number. With input `"99\n"` (no valid selection) the run aborts as today, even with pins: the prune keeps its meaning.
  - `test_get_no_prune_when_only_pins`: non-auto, discover ran but matched nothing, pins present → no prompt; the run proceeds with the pins.
  - `test_get_dead_shape_reaches_search_with_none`: profile `collection="GratefulDead"`, no `soft_preferences` → `run_search` is called with `artists=None`.
  - `test_get_resume_reuses_legacy_artists_json`: call `cli._execute` directly on a `RunWorkspace` whose `artists.json` is `[{"identifier": "JoanBaez", "title": "Joan Baez"}]` (no `source`), with a `find_artists` provider that raises. `run_search` receives JoanBaez.

- [ ] **Step 2: Run** `./.venv/bin/python -m pytest packages/llama/tests/test_get_cmd.py -q`. Expected: the new tests FAIL.

- [ ] **Step 3: Implement.** Replace the `if criteria.artists: ... elif ...` block with one `build_roster` call (providers dict passed whole). Pass `artists = [{"identifier", "title"} ...]` from the rows, or None, to `run_search`.
  - The prune runs only when `not auto`, `result.discovered` is true, and at least one non-pinned row exists. It numbers only non-pinned rows and keeps pins. An empty answer keeps all; an invalid one aborts as today. (Review Focus 4 is about pins surviving a prune, not about pruning everything.)
  - On a prune, rewrite `ws.artists` with the kept rows including `source`.
  - Keep the `chose_artists` once-only guard and today's retry-loop placement.

- [ ] **Step 4: Run** the file, then the full suite. Expected: PASS.

- [ ] **Step 5: Commit** `llama: get uses build_roster - roster echo, pin-safe prune`.

---

### Task 5: `profile artists` / `add` / `show` (the strict surface) and docs

**Files:**
- Modify: `packages/llama/src/llama/cli.py:5470-5580` (`profile add`, `profile artists`, `profile show`)
- Modify: `packages/llama/CLAUDE.md` (the `profile artists` bullet at ~line 308; add the roster rule beside the "Two modes" bullet)
- Test: `packages/llama/tests/test_cli_commands.py` (new `test_profile_artists_*` tests beside the existing one at ~170; **update** the `profile show` assertions at ~400 and ~414 to the new wording below)

**Interfaces:**
- Consumes: Task 1 (fields, validating `save_profile`), Task 2 (`RosterResult` semantics for the unknown marking).
- Produces the CLI surface. `llama profile artists NAME`:
  - `--set TEXT`, `--add TEXT`, `--remove TEXT`, `--exclude TEXT`, `--unexclude TEXT`;
  - `--fixed/--open`, `--similar/--no-similar`, `--similar-limit INT`.

  The options apply in that order, whatever the argv order, and the command makes one save. `profile add` gains `--exclude TEXT`, `--fixed`, `--similar`.
- Within each option, resolved identifiers are deduped (first wins, echo `duplicate: <name> -> <identifier>`). Cross-list conflicts are judged **on the final state only**, so `--add X --unexclude X` moves X from the excludes to the pins.
- Refusals with flag hints come from a CLI pre-check on the final state, run before `model_validate`. Each of these three rules is checked there and names a flag:
  - `similar_to_pinned` with no pins → `--no-similar`;
  - `fixed_roster` with no pins → `--open`;
  - pin/exclude overlap → `--unexclude` or `--remove`.

  Anything else falls through to the validator's own message.
- `profile add` checks its flag combinations before `run_interpret`, so no LLM call is spent on a refusal.
- `profile show` prints `pins: <labels>` (or `pins: none`), `excluded: <labels>` (or `none`), and `fixed_roster=<b>  similar_to_pinned=<b>  similar_limit=<n>`. It does no index load.
- `profile artists NAME` with no options tries `load_or_build` to mark `UNKNOWN:`. On `IAError` or `LlamaError` it prints the lists unmarked, with `(index unavailable; unknown identifiers not checked)`.

- [ ] **Step 1: Write failing tests.** Use the offline resolver monkeypatch from the existing test. Three fixtures:
  - `full` sets every new field to a non-default value: pins `["A","B"]`, excludes `["X"]`, `similar_to_pinned=True` and `similar_limit=3`. It also sets non-default `date_from="1970-01-01"`, `collection="GratefulDead"` (inert with `similar` per the spec), `setlist_constraints=[{"sequence": ["Ripple"]}]`, `artist_cap=1/3`, and at the top level `count=9` and `human_gate=True`.
  - `pinned` has pins `["A"]`, `similar_to_pinned=False`, `count=5` and `human_gate=True`.
  - a copy of today's `southern.toml` shape.
  - `test_profile_artists_round_trip_untouched_fields`: parametrized over every option, each applied alone to every fixture where it is valid:
    - `--set "C"`, `--add C`, `--remove A`;
    - `--exclude Y`, `--unexclude X`;
    - `--fixed` and `--open` (on `pinned`);
    - `--similar` (`pinned`), `--no-similar` (`full`), `--similar-limit 4`.

    After reload, the whole `Profile.model_dump()` minus the touched field(s) equals the original's, top level included.
  - `test_profile_artists_echoes_resolution`: `--exclude "Tedeschi"` with a resolver stub mapping it to `TedeschiTrucksBand` prints `Tedeschi -> Tedeschi Trucks Band (TedeschiTrucksBand)`.
  - `test_profile_artists_exclude_pinned_refused`: on `pinned`, `--exclude A` is refused with a message naming `--remove`, and the bytes are unchanged.
  - `test_profile_artists_remove_nonmember_error`: `--remove Z` (not pinned, resolver maps to `Z`) → non-zero exit, bytes unchanged.
  - `test_profile_artists_add_unexclude_moves`: on `full`, `--add X --unexclude X` → X is pinned and not excluded.
  - `test_profile_artists_dedupes_within_option`: `--set "Allman Brothers, allman brothers band"`, both resolving to one identifier → one pin, with the `duplicate:` echo.
  - `test_profile_add_similar_without_pins_refused_before_interpret`: the interpret provider raises if called; `profile add p q --similar` exits non-zero.
  - `test_profile_artists_invalid_writes_nothing`: on `full`, `--set ""` exits non-zero, the message contains `--no-similar`, and file bytes and mtime are unchanged. The same holds for `--add X` (excluded): the message names `exclude`.
  - `test_profile_artists_resolution_failure_writes_nothing`: the resolver raises `ArtistResolutionError`; bytes are unchanged.
  - `test_profile_artists_add_existing_is_noop`: `--add A` → output `already pinned: A`, the pins are unchanged, and there are no duplicates.
  - `test_profile_artists_remove_literal_stale_key`: pins include `ts-gone`, and the resolver would raise for it → `--remove ts-gone` succeeds without calling the resolver.
  - `test_profile_artists_option_order_fixed`: `--remove A --add A` in argv → the result follows set, add, remove, exclude, unexclude order (A removed), and validation runs on the final state.
  - `test_profile_artists_show_marks_unknown`: no options, index stub lacks `X` → the output lists excludes with `UNKNOWN: X`, plus the three flags. With `load_or_build` raising `LlamaError`, the lists print with `(index unavailable; unknown identifiers not checked)`.
  - `test_profile_show_lists_excludes_and_flags`: `profile show` prints `excluded:` and `fixed_roster`/`similar_to_pinned`/`similar_limit`. There is no index load.
  - `test_profile_add_exclude_fixed_similar`: `profile add p q --artists A --exclude X --similar` saves those fields.
  - Help and echo text: assert that `--set ""` prints `cleared pins` (not "reverts to the LLM matcher") and that `profile add --help` no longer says "search exactly these".

- [ ] **Step 2: Run** `./.venv/bin/python -m pytest packages/llama/tests/test_cli_commands.py -q -k profile`. Expected: the new tests FAIL.

- [ ] **Step 3: Implement.** Every write builds `Profile.model_validate({**profile.model_dump(), "criteria": {**profile.criteria.model_dump(), **updates}})`, never `model_copy(update=...)`. On `ValidationError` or `ArtistResolutionError`, print the message and `raise typer.Exit(1)` before `save_profile`.
  - `--remove`/`--unexclude` match a literal identifier in the list first, then resolve.
  - The help text notes that comments in the profile file are not preserved.

- [ ] **Step 4: Run** the `-k profile` tests, then `./.venv/bin/python -m pytest -q`. Expected: PASS.

- [ ] **Step 5: Update `packages/llama/CLAUDE.md`.** Cover the roster rule (matched ∪ similar ∪ pinned minus excludes; `fixed_roster` = the old pinned behaviour; the unknown keys `load_profile` refuses, and the legacy `voice` allowance) and the new `profile artists` options. Commit `llama: profile artists add/remove/exclude/flags; roster docs`.

---

## Rollout (operator, after merge and install; from the spec)

1. `llama profile list`: there should be no `(invalid: ...)` rows.
2. `llama profile artists funk --exclude "Tedeschi Trucks Band"`.
3. Add the Allman Brothers Band `[[taperssection.artists]]` entry by hand, then `llama profile artists southern --add "Allman Brothers Band" --similar`.
4. Watch the next scheduled runs' `roster:` and `excluded:` lines.
