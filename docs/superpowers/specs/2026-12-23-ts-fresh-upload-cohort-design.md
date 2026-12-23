# Taper's Section download score: rank fresh uploads separately

Date: 2026-12-23. Status: draft, awaiting review. Size: small change.

## Review mode and stakes

**Review mode: Opus** (the main session's model, so no upgrade is involved).
The operator can overrule this.

**Stakes.** This changes only how Taper's Section (ts) shows are ranked in
winnow. It deletes, overwrites and migrates nothing. Shows already in the library
or at the station are untouched, and nothing re-winnows them. No surface is
strict. **The guarded surface is LMA winnow:** an LMA batch's prompt and payload
stay byte-identical (golden `tests/fixtures/golden/score_reviews_pre_ts.txt`),
and an LMA-only run still never touches the ts index (R20).

## Intent

The operator noticed recent Phish shows are over-represented. Measured on the
live ts index (2026-12-23, 1,856 Phish shows with download evidence):

- **78 of the top 100** Phish shows by today's measure are from 2024-26, which
  make up 9% of the catalogue. **62 of the 84** Phish shows in the library are
  from 2024-26. The Phish profile already sets `year_cap = 0.1` (2 shows per year
  in a 20-show shortlist). Even so, today's shortlist held 6 of 20 from 2024-26:
  the top 2 of each recent year. Earlier runs at looser caps held 12-15 of 20.
- The cause is **fresh uploads**: recordings put up within 60 days of the show.
  Only 2024-26 shows have them (209/556, 363/494 and 418/458 recordings; 2021-23
  has none). At every upload age from 75 days to 4 years they earn 1.3-3.5x the
  downloads per day of recordings uploaded 5 or more years after the show. For
  Phish the gap does not close with age (the data only reaches about 2.5 years). Downloads straight after a gig come largely
  from people who were there and fans following the tour. That is the attendance
  bias the quality philosophy exists to exclude.
- Gov't Mule shows the same effect: 2024-26 holds 42 of its top 100 against an
  18% share of its catalogue.

Today a show's measure is its best recording's lifetime downloads per day since
upload (`ts_measure.show_rate`). It is ranked against every show in the artist's
ts catalogue (`catalogue_rates`, `percentile`), and the scorer follows that
percentile (baseline = percentile / 10). Raw downloads per day also decide which
ts shows reach the scorer when there are more than `max_metadata_fetch` survivors
(`_ts_evidence`). So fresh uploads win twice: in the sample and in the score.

## Approaches (simulated on the live index; operator chose the last)

| Option | 2024-26 in the top 100 | Why not |
|---|---|---|
| Today: best recording's rate | 78 | the problem |
| Sum of rates across recordings | worse | rewards tape count; 1980s fall to 7% |
| Mean or median recording | worse | 1996-2000 collapses to 18% |
| Fresh uploads' rate divided by 2 | 50 | not enough |
| Fresh uploads' rate divided by 4 | 26 | a made-up constant |
| Blend with a within-year percentile | 15-17 | flattens real differences between eras |
| Two cohorts per recording; a show takes its better percentile | 20 (Mule: 23) | uploads made 62-126 days after the show leak back in through the archival side; result moves with the cutoff (30 days: 30, 120: 12) |
| **Upload cohorts per show: a show with any fresh upload is ranked only against other such shows** | **10** (Mule: 20) | **chosen** |

The per-show version holds at 9-11 in the top 100 for cutoffs of 30, 60 or 120
days, close to 2024-26's 9% share of the catalogue. Run through the Phish
profile's shortlist (20 shows, 2 per year, library excluded), 2024-26 goes from
6 of 20 today to 0 of 20. At 5 per year it goes from 15 to 0.

## Design

- `FRESH_UPLOAD_DAYS = 60` and `FRESH_EARLY_DAYS = 7` in `ts_measure.py`. A
  recording is **fresh** when `-7 <= (addeddate - show date).days <= 60`. The
  early slack covers uploads dated a few days before the show by a mis-keyed
  date. (Phish has one at -2 days that would otherwise rank at 99.4 among
  archival shows.) A show whose date does not parse has no fresh recordings.
- A **fresh show** is a show with at least one fresh recording. The flag is
  computed from every recording in the index entry, not only those old enough to
  have a rate.
- A show's rate stays `show_rate`: the best rate across all its recordings, with
  the 75-day minimum age and the missing-count rules unchanged.
- Per artist, two populations built from the whole ts catalogue in the index:
  the rates of fresh shows and the rates of every other show. The show date is
  the index key.
- **A show's percentile** is its rate ranked within its own population. Null
  when it has no rate, so the no-evidence baseline of 4 applies as today.
- **Small fresh cohorts fall back to today's ranking.** When an artist has fewer
  than `MIN_FRESH_COHORT = 30` fresh shows that have a rate, every show of that
  artist is ranked against the whole catalogue, as today. Ranking within a
  handful hands out high percentiles for nothing special (Pavement's 12: one
  show goes from 44 to 92; Garcia's 1 would get 100). On today's index only
  Phish (157 fresh shows) and Gov't Mule (54) are above the minimum. **Known
  limitation:** the smaller artists keep today's fresh-upload advantage until
  their fresh cohorts grow.
- **Sampling:** `_ts_evidence` sorts ts survivors on reviews and then on this
  percentile (-1 when null), not on the raw rate. Reviews still come first.
- **Prompt:** in `TS_PROMPT_BLOCK` (ts batches only), the sentence defining
  `download_percentile` now says how it is computed. Suggested wording: "...ranks
  within this artist's whole Taper's Section catalogue, 0-100; for artists with
  enough of them, shows uploaded within 60 days of the gig are ranked only
  against each other, since attendees and tour followers inflate their
  downloads." Everything else in the
  block, and the LMA template, stays byte-identical.
- `_ts_rates` keeps its `(rates, pct)` shape. `rates` stays `show_rate`, because
  `scripts/taperssection_probe.py` reads it for its tied-zero note (around line
  1049). Nothing ranks on it any more.
- Docs: update the winnow bullet under the Taper's Section allowlist entry in
  `packages/llama/CLAUDE.md`.

## Goals, non-goals, anti-goals

- **Goal:** fresh-upload demand no longer outranks archival demand. Acceptance,
  checked by running the new `ts_measure` code over the live index (read-only):
  (a) the Phish top 100 by percentile holds about 10 shows from 2024-26 (no more
  than 15), and Gov't Mule's about 20; (b) a simulated Phish shortlist (20 shows,
  2 per year, library excluded, ranked by percentile) holds no more than 4 from
  2024-26, against 6 today.
- **Non-goals:** the tape-count effect, and 2021-23 Phish still passing the 6.0
  floor 64% of the time (no fresh uploads there; it may be real popularity).
  Equal shares per year. LMA scoring. Re-winnowing or touching anything already
  in the library or at the station.
- **Anti-goals:** any change to an LMA batch's prompt or payload; a tunable
  divisor; fresh-upload shows becoming unreachable. A great fresh show still tops
  its own cohort and can score 10.

## Left to the builder

The function shapes in `ts_measure.py` (pure helpers, no I/O), test names, and
whether `catalogue_rates`/`show_rate` survive as wrappers. Tests need at least:
the gap boundaries (-8, -7, 60 and 61 days; unparseable show date); a fresh
show whose only fresh recording is too young for a rate still counts as fresh; a
fixture where a fresh show with a higher raw rate gets a lower percentile than a
stronger archival show; the fallback below `MIN_FRESH_COHORT`; sampling ordered
by percentile (update `test_ts_evidence_reviews_then_rate`,
`test_taperssection_winnow.py:233`); the LMA golden unchanged; null with no rate.
