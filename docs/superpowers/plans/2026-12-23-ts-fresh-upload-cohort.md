# Taper's Section fresh-upload cohort: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** In winnow, rank a Taper's Section show that has an upload made shortly after the gig only against other such shows, so tour-follower downloads stop pushing recent shows to the top.

**Architecture:** Pure helpers in `ts_measure.py` build per-artist populations (all shows, fresh shows, other shows) plus a split flag, and turn a show's existing `show_rate` into a percentile against the right population. `winnow._ts_rates` uses them, `_ts_evidence` samples on the percentile instead of the raw rate, and the ts-only prompt block says how the percentile is computed.

**Tech Stack:** Python 3, pytest, the `fake` LLM backend.

**Spec:** `docs/superpowers/specs/2026-12-23-ts-fresh-upload-cohort-design.md`

## Global Constraints

- `FRESH_UPLOAD_DAYS = 60`, `FRESH_EARLY_DAYS = 7`, `MIN_FRESH_COHORT = 30`, all in `packages/llama/src/llama/ts_measure.py`.
- A recording is fresh when `-7 <= (addeddate - show date).days <= 60`. A show is fresh when any recording in its index entry is fresh, whether or not that recording is old enough to have a rate. A show date that does not parse means not fresh.
- A show's rate stays `show_rate` (the best rate across its recordings; the 75-day rule is unchanged).
- An LMA batch's prompt stays byte-identical (`tests/fixtures/golden/score_reviews_pre_ts.txt`), and an LMA-only run never loads the ts index.
- `_ts_rates` keeps returning `(rates, pct)`, and `rates` stays `show_rate`: `scripts/taperssection_probe.py` reads both.
- `ts_measure.py` stays pure: no I/O.
- In a worktree, give the worktree its own `.venv` and run `./.venv/bin/pytest` (root `CLAUDE.md`).

## Review Focus

1. A fresh show whose only fresh recording is under 75 days old, while an older archival upload of the same show has a rate: the show is still fresh and is ranked within the fresh population. Pinned in Task 1 (`test_fresh_flag_ignores_rate_age`).
2. A candidate whose date is missing from the index (the `c.recordings` fallback in `_ts_rates`): it gets the same cohort treatment, using its own recordings' addeddates. Pinned in Task 2 (`test_ts_rates_fallback_candidate_uses_cohort`).
3. An artist below `MIN_FRESH_COHORT` (Pavement-sized): its percentiles equal today's exactly. Pinned in Task 1 (`test_below_min_cohort_matches_today`).
4. Index date keys that are not ISO dates (for example `1997-11-xx`): not fresh, no crash. Pinned in Task 1 (`test_is_fresh_show_boundaries`).
5. An LMA-only run: never touches the ts index, and its prompt is byte-identical. Covered by existing tests (`test_ts_payload_and_prompt_block` golden check, R20 tests); Task 2 must leave them green unchanged.

---

### Task 1: Cohort helpers in `ts_measure.py`

**Files:**
- Modify: `packages/llama/src/llama/ts_measure.py` (new constants, `is_fresh_show`, `Populations`, `cohort_populations`, `show_percentile`; existing functions untouched)
- Test: `packages/llama/tests/test_ts_measure.py`

**Interfaces:**
- Produces:
  - `FRESH_UPLOAD_DAYS: int = 60`, `FRESH_EARLY_DAYS: int = 7`, `MIN_FRESH_COHORT: int = 30`
  - `is_fresh_show(show_date: str, items: list[dict]) -> bool`. `items` holds the index dicts (`addeddate` key). A recording counts only when both dates parse (use the existing `_parse_date`).
  - `class Populations(NamedTuple): all: list[float]; fresh: list[float]; other: list[float]; split: bool`
  - `cohort_populations(items_by_date: dict[str, list[dict]], today: date) -> Populations`. Shows with no `show_rate` are left out of every list. `split = len(fresh) >= MIN_FRESH_COHORT`. `all == catalogue_rates(items_by_date, today)` (same order).
  - `show_percentile(show_date: str, items: list[dict], pops: Populations, today: date) -> float | None`: None when `show_rate` is None. When `pops.split` is false, `percentile(r, pops.all)`. Otherwise `percentile(r, pops.fresh if is_fresh_show(show_date, items) else pops.other)`.

- [ ] **Step 1: Write the failing tests** (append to `test_ts_measure.py`; import the new names; `TODAY = date(2026, 11, 9)` already exists)

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `./.venv/bin/pytest packages/llama/tests/test_ts_measure.py -q`
Expected: ImportError on `FRESH_UPLOAD_DAYS` (collection error).

- [ ] **Step 3: Implement the constants, `is_fresh_show`, `Populations`, `cohort_populations` and `show_percentile` in `ts_measure.py`** with the signatures above. Keep `rate`, `show_rate`, `percentile` and `catalogue_rates` unchanged.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `./.venv/bin/pytest packages/llama/tests/test_ts_measure.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add packages/llama/src/llama/ts_measure.py packages/llama/tests/test_ts_measure.py
git commit -m "llama: ts_measure: fresh-upload cohort populations and percentile"
```

---

### Task 2: Wire the cohorts into winnow, the sample order, the prompt and the docs

**Files:**
- Modify: `packages/llama/src/llama/stages/winnow.py` (`TS_PROMPT_BLOCK`, `_ts_evidence`, `_ts_rates`, the `ts_pref` sort in `run_winnow`)
- Modify: `packages/llama/CLAUDE.md` (the **Winnow:** bullet under the Taper's Section allowlist entry)
- Test: `packages/llama/tests/test_taperssection_winnow.py`

**Interfaces:**
- Consumes: `cohort_populations`, `show_percentile`, `Populations`, `FRESH_UPLOAD_DAYS` from Task 1.
- Produces: `_ts_evidence(c: Candidate, pct: dict[str, float | None]) -> tuple` (same shape: `(total reviews, pct or -1)`). `_ts_rates` keeps its signature and `(rates, pct)` return, with `rates[pid] = show_rate(items, today)` and `pct[pid] = show_percentile(c.date, items, pops, today)`, where `pops` is built once per collection from the whole store and `items` is the same as today (store entry, else the candidate's recordings).

- [ ] **Step 1: Write the failing tests**

Replace `test_ts_evidence_reviews_then_rate` with:

```python
def test_ts_evidence_reviews_then_percentile():
    c = ts_candidate("1997-11-22", reviews=2, n=2)
    assert _ts_evidence(c, {"ts-phish/1997-11-22": 87.5}) == (4, 87.5)
    assert _ts_evidence(c, {"ts-phish/1997-11-22": None}) == (4, -1)
    assert _ts_evidence(c, {}) == (4, -1)
```

Add:

```python
def _fresh_store():
    """30 fresh 2025 shows (uploaded 2 days after, 200+i downloads) and nine
    1990s archival shows (uploaded 2024-01-01, 10..90 downloads)."""
    st = {}
    for i in range(30):
        d = date(2025, 1, 1) + timedelta(days=i)
        st[d.isoformat()] = [item(f"f{d}", 200 + i, (d + timedelta(days=2)).isoformat())]
    for i in range(9):
        st[f"199{i}-05-05"] = [item(f"a{i}", 10 * (i + 1), "2024-01-01")]
    return st

def test_fresh_show_ranked_within_its_cohort(tmp_path: Path):
    # 2025-01-01 has the higher raw rate, but it is the weakest fresh show;
    # 1998-05-05 is the strongest archival show.
    ts = [ts_candidate("2025-01-01"), ts_candidate("1998-05-05")]
    ws, led = setup(tmp_path, ts)
    store(tmp_path / "cache", _fresh_store())
    fake = FakeProvider(completes=[assessments([c.performance_id for c in ts])],
                        researches=["r"] * 2)
    run_winnow(ws, fake, fake, FakeIA(), Criteria(query="q", collection="ts-phish"), led,
               cache_dir=tmp_path / "cache", allowlist=AL, today=TODAY)
    p = {x["performance_id"]: x for x in payload_of(scorer_prompts(fake)[0])}
    assert p["ts-phish/1998-05-05"]["download_percentile"] == 100.0
    assert p["ts-phish/2025-01-01"]["download_percentile"] == pytest.approx(100 / 30)

def test_ts_rates_fallback_candidate_uses_cohort(tmp_path: Path):
    # 2025-03-15 is not in the index: its own recordings decide freshness.
    c = ts_candidate("2025-03-15")
    c.recordings[0].addeddate = "2025-03-17"
    c.recordings[0].downloads = 60   # 60/602 = 0.0997/day: above every archival show, below every fresh one
    store(tmp_path / "cache", _fresh_store())
    rates, pct = winnow._ts_rates(FakeIA(), tmp_path / "cache", AL, [c], TODAY)
    assert pct["ts-phish/2025-03-15"] == 0.0   # bottom of the fresh cohort (whole catalogue: 23.08; others: 100)
    assert rates["ts-phish/2025-03-15"] == pytest.approx(60 / (TODAY - date(2025, 3, 17)).days)

def test_ts_sample_prefers_percentile_over_raw_rate(tmp_path: Path):
    # With room for one, the sampler must take the archival show (pct 100),
    # not the fresh one with the higher raw rate (pct 100/30).
    ts = [ts_candidate("2025-01-01"), ts_candidate("1998-05-05")]
    ws, led = setup(tmp_path, ts)
    store(tmp_path / "cache", _fresh_store())
    fake = FakeProvider(completes=[assessments(["ts-phish/1998-05-05"])], researches=["r"])
    run_winnow(ws, fake, fake, FakeIA(), Criteria(query="q", collection="ts-phish"), led,
               max_metadata_fetch=1, cache_dir=tmp_path / "cache", allowlist=AL, today=TODAY)
    assert [x["performance_id"] for x in payload_of(scorer_prompts(fake)[0])] == ["ts-phish/1998-05-05"]
```

Add `timedelta` to the file's `datetime` import. `RecordingSummary` has `downloads: int` and `addeddate: str | None`.

In `test_ts_payload_and_prompt_block`, add after the existing prompt assertions:

```python
    assert "within 60 days of the gig" in ts_prompt
    assert "within 60 days" not in lma_prompt
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `./.venv/bin/pytest packages/llama/tests/test_taperssection_winnow.py -q`
Expected to fail: `test_fresh_show_ranked_within_its_cohort`, `test_ts_rates_fallback_candidate_uses_cohort`, `test_ts_sample_prefers_percentile_over_raw_rate`, and `test_ts_payload_and_prompt_block` (the new prompt assertion). `test_ts_evidence_reviews_then_percentile` already passes (`_ts_evidence` sorts on whatever dict it is given); everything else passes.

- [ ] **Step 3: Implement**

- `_ts_rates`: build `pops = cohort_populations(store, today)` once per collection (in place of `catalogue_rates`), and set `pct[pid] = show_percentile(c.date, items, pops, today)`. `rates[pid]` stays `show_rate(items, today)`.
- `_ts_evidence(c, pct)`: sort key `(total reviews, -1 if pct is None else pct)`; update its docstring.
- `run_winnow`: the `ts_pref` sort passes `ts_pct` instead of `ts_rate`. `ts_rate` may stay as a local for logging, or go if unused.
- `TS_PROMPT_BLOCK`: replace the sentence that defines `download_percentile` so that it reads: where the show's age-adjusted download rate (its best recording's downloads per day since upload) "ranks within this artist's whole Taper's Section catalogue, 0-100; for artists with enough of them, shows uploaded within 60 days of the gig are ranked only against each other, since attendees and tour followers inflate their downloads." Use `FRESH_UPLOAD_DAYS` in the f-string instead of a literal 60. Keep the rest of the block unchanged: rewrap only the lines holding the replaced sentence, keep the phrase "within {FRESH_UPLOAD_DAYS} days of the gig" on one line, and leave `the baseline is {TS_NO_EVIDENCE_BASELINE}.` on one line (asserted at `test_taperssection_winnow.py:406`).
- `packages/llama/CLAUDE.md`, the **Winnow:** bullet: after "age-adjusted download percentile (downloads per day; ...)", add one sentence: shows with an upload made from 7 days before to 60 days after the gig form a separate fresh cohort ranked only against itself, when the artist has at least `MIN_FRESH_COHORT = 30` such shows (spec `docs/superpowers/specs/2026-12-23-ts-fresh-upload-cohort-design.md`); the sample for review fetch orders ts shows by that percentile.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `./.venv/bin/pytest packages/llama/tests/test_taperssection_winnow.py packages/llama/tests/test_ts_measure.py scripts/test_taperssection_probe.py -q`
Expected: all pass, the golden LMA comparison included.

Then the full suite: `./.venv/bin/pytest -q`. Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add packages/llama/src/llama/stages/winnow.py packages/llama/tests/test_taperssection_winnow.py packages/llama/CLAUDE.md
git commit -m "llama: winnow ranks ts fresh-upload shows in their own cohort"
```

---

### Task 3: Acceptance on the live index (read-only, nothing committed)

**Files:**
- Create: a scratch script outside the repo (the orchestrator's scratchpad), never committed.

**Interfaces:**
- Consumes: `cohort_populations`, `show_percentile`, `show_rate`, `percentile`, `catalogue_rates` from the branch's `ts_measure` (import from the worktree's source; prove it with `python -c "import llama; print(llama.__file__)"`).

- [ ] **Step 1: Write the script.** Read `~/.llama/cache/taperssection_index.json` (read-only) with `today = date(2026, 12, 23)`. For `ts-phish` and `ts-gov-t-mule`: compute every show's new percentile, take the top 100 (ties broken by raw rate) and count shows dated 2024-2026. For `ts-phish` also simulate the shortlist: exclude show dates whose slug `ts-phish-<date>` exists under `~/.llama/shows/`, walk shows best-first by new percentile, allow at most 2 per show year, stop at 20, and count 2024-2026 shows. Print the same counts under today's whole-catalogue percentile for comparison.

- [ ] **Step 2: Run it and check**

Expected (spec, Goals): Phish top 100 holds about 10 shows from 2024-26 (fail above 15); Gov't Mule about 20; the Phish shortlist holds at most 4 from 2024-26 (today: 6). Old-scheme figures should reproduce 78 (Phish top 100) and 6 (shortlist) give or take one. If they don't, the script is wrong, not the code.

- [ ] **Step 3: Report the numbers** in the final hand-off. No commit.
