# llama: the operator's guide

`llama` finds, vets, researches and packages archive.org concerts, ending at
`llama deliver`. Writing a DJ script and voicing it is a separate tool,
[emcee](emcee.md). This guide covers configuration, what the pipeline does, what
lands on disk, the two human gates, every command and review flag, and a
[troubleshooting table](#troubleshooting-message--meaning--action) from "message
you saw" to "what to do next". Start there if a run didn't do what you expected.

## Configuration

llama runs without a config file. To change a default, seed a fully commented
`~/.llama/config.toml` and edit it:

    llama config init              # refuses to overwrite an existing file
    llama config init --stdout     # print it instead

The settings most people touch:

    root = "/path/to/workdir"        # default ~/.llama
    delivery_path = "/station/inbox" # where `llama deliver` copies packages
    audio_format = "mp3"             # or "flac"

    [setlistfm]
    api_key = "..."                  # or the SETLISTFM_API_KEY env var; optional.
                                     # Without it, set structure comes from LMA
                                     # descriptions only

    [llm.default]
    backend = "claude_cli"           # needs the `claude` CLI on PATH
    # backend = "openrouter"         # HTTP alternative; set OPENROUTER_API_KEY

    [llm.brief]
    # tier = "medium"                # low/medium/high, per task
    # model = "claude-opus-4-8"      # exact pin; bypasses tiers

    [llm.tiers.openrouter]
    # medium = "deepseek/deepseek-chat-v3"  # what a tier means on a backend

- **Values replace the built-in defaults; nothing merges.** Adding any
  `[selection.tapers.<Band>]` table replaces the whole taper set (the
  GratefulDead bonuses vanish unless restated), and any
  `[[selection.lineage_eras]]` block replaces the built-in era list. One level
  down, an era's `scores` map replaces the whole lineage table: an omitted class
  (`sbd`/`matrix`/`aud`/`unknown`) scores 0.0, not its global value. The seeded
  file writes every default out, so additive edits keep them.
- **Deleting a seeded table or block restores its default.** To clear one, set it
  empty, e.g. `lineage_eras = []` under `[selection]`.
- **Model tiers:** low/medium/high are haiku/sonnet/opus on `claude_cli`, and
  gemini-2.5-flash / claude-sonnet-5 / claude-opus-5 on `openrouter`. Most tasks
  use medium; `interpret`, `deep_research` and `brief` use high; `vet_research`
  uses low. If a task's output fails validation twice, the final retry runs one
  tier up (an exact `model` pin never escalates).
- **Backends can be mixed per task.** With `openrouter` as the default, pin
  `[llm.deep_research] backend = "claude_cli"`: openrouter research is a single
  web-grounded call, weaker than the CLI's multi-step research, and research
  quality is audible on air.
- **Recording selection ships tuned for the Grateful Dead.** Taper bonuses match
  identifier substrings; among revisions by one taper the newest gets the full
  bonus. `lineage_eras` replace the base scores inside a date window (early-80s
  Dead boards are rough, so there MTX > AUD > SBD).
- **`[pacing]`** decides what happens when an LLM usage window runs out: wait for
  the reset, or checkpoint the run. `llama pacing` shows the meters and whether a
  run would fit.
- **`[[taperssection.artists]]`** allowlists an artist whose recordings are in
  archive.org's Taper's Section, outside the Live Music Archive. None by default.

## Everyday commands

    llama get "GD shows 73-74 with a china>rider"
    llama get "top 10 Grateful Dead shows of the 1980s" --auto
    llama get "well-known folk/acoustic performer, 1960s-70s, highly rated"
                                     # no artist named: the artist index is searched
                                     # first, and you can prune the list
    llama get "GD 1972" --plan       # stop after the shortlist; approve it later
    llama status                     # every show and its state
    llama triage                     # walk the held shows and resolve each
    llama deliver --packaged         # ship everything that is ready

Standing profiles, for segments you refill regularly:

    llama profile add sunday-dead-hour "classic Grateful Dead" --count 1 --human-gate
    llama profile add jazz "well-regarded jazz-adjacent live sets" --count 13 --artist-cap 0.25
    llama profile add funky "funk, soul, R&B" --count 13 \
        --artists "Galactic, Lettuce, Soulive, Dumpstaphunk"
    llama get --profile sunday-dead-hour

To keep interrupted runs moving unattended:

    while true; do llama run resume --all; sleep 600; done

## The big picture

```
llama get "query"          llama get --profile <name>
        │                           │
        ▼                           ▼
   interpret ──► search ──► winnow ──► [gate 1: llama run approve]
                                              │
                              per approved show│
                                              ▼
             select-recording ──► gather ──► research ──► vet
                                              │
                            [gate 2: needs-review can halt here]
                                              │
                                       brief (always on)
                                              │
                                              ▼
                                          package ──► llama deliver
                                                            │
                                                            ▼
                                               (separate tool, station-side)
                                                        emcee run
                                            DJ script + TTS + broadcast.m3u
```

`llama pipeline` prints llama's half of this flow (plus the derived states and a redo
cheat-sheet) as a static teaching command — reach for it any time you want a
refresher without leaving the terminal.

Every stage reads and writes plain files. Run-level artifacts (criteria,
candidates, shortlist) live in a per-run directory under `~/.llama/runs/`;
show-level artifacts live in a canonical **shows library** at
`~/.llama/shows/<slug>/` — one directory per performance, shared across
runs. Stages **skip work whose output file already exists**, so any command
that touches a run or show is cheap to re-execute — this is the core
mechanic behind resuming, and behind most of the answers in this guide.
Because the library is shared, a performance that surfaces again in a later
run lands on the same directory and reuses the expensive work (research,
package) already done.

Day to day, the workspace is show-centric: `llama status` is the triage
view (what's held, what's packaged and ready to deliver), and
`llama redo <show> --from <stage>` re-runs one show's pipeline tail without
touching its run or any other show.

There are two modes, both under the one `get` verb:

- **One-off:** `llama get "GD shows 73-74 with a china>rider"` — interprets
  the query, runs the whole pipeline.
- **Standing profiles:** `llama profile add` then `llama get --profile
  <name>` — a saved query re-run for recurring segments, deduplicated
  against the library and the history ledger so the same performance is
  never offered (or shipped) twice.

## The on-disk workspace

Everything lives under `~/.llama/` (configurable as `root` in
`~/.llama/config.toml`):

```
~/.llama/
├── config.toml                  # optional; see Configuration
├── ledger.jsonl                 # broadcast history (dedup + audit)
├── cache/                       # archive.org responses + artist index
├── profiles/<name>.toml         # standing profiles
├── runs/<session-id>/            # session-level artifacts only
│   ├── criteria.json            # interpreted query (interpret stage)
│   ├── candidates.json          # every performance found (search stage)
│   ├── shortlist.json           # ranked + scored top shows (winnow stage)
│   ├── session.json             # lifecycle marker: awaiting-approval |
│   │                            # complete | incomplete, plus the run's
│   │                            # outcome and one {show, error} per show it
│   │                            # lost (missing/unreadable = incomplete) —
│   │                            # read by `llama run list`'s
│   │                            # attention-list
│   └── artists.json             # artist-less queries only: matched artists
└── shows/<slug>/                # canonical shows library: one dir per
    │                            # performance, slug = slugified performance id
    │                            # (gratefuldead-1973-06-10), shared across runs
    ├── provenance.json          # which run processed it, the profile name
    │                            # (if any), winnow dossier — what `redo`
    │                            # replays from
    ├── overrides.json           # written by `fix`, `triage` and `adjudicate`, durable:
    │                            # excluded tracks, narration mode, and metadata
    │                            # corrections (venue/city/date/titles/set_breaks);
    │                            # read by gather/brief, survives every redo
    ├── selection.json           # which recording won and why
    ├── show.json                # tracks, sets, flags — THE show state file
    ├── reviews.json             # raw listener reviews
    ├── research.md              # deep-research output
    ├── vetting.json             # grounding-check results
    ├── briefing.md/.json        # neutral vetted briefing (always on) — brief stage
    ├── llm-failure.txt          # raw LLM output if a task failed validation
    └── package/                 # the deliverable llama hands to `llama deliver`
        ├── manifest.json        # schema v3: tracks, sets, durations, context,
        │                        # briefing, and null dj_notes/dj_audio blocks
        │                        # (emcee-written passthrough — llama never
        │                        # populates them)
        ├── playlist.m3u         # music-only play order
        ├── audio/               # verified, tagged tracks
        ├── research.md
        ├── reviews.md
        └── briefing.md/.json    # always present (manifest v3)
```

llama's package has no `dj-notes.md`, `dj-audio/`, or `broadcast.m3u` — those,
and the manifest's `dj_notes`/`dj_audio` content, are written station-side by
`emcee` **after** `llama deliver` copies this directory into the station's
watched folder; see [emcee.md](emcee.md).

Session ids default to `YYYY-MM-DD-<slugified-query>` for a one-off `get`
and `YYYY-MM-DD-<profile-name>` for `get --profile`, with `-2`, `-3`, …
appended on same-day collisions (`--name` overrides it explicitly). Show
slugs come from the performance identity (artist + date), so they are
stable across runs by construction.

Three files deserve a callout:

- `show.json` carries `needs_review` and `review_flags`, and it is what
  gate 2 reads. When a show is held, this file says why.
- `provenance.json` is written every time a show is processed: which run
  caused it, the profile name it came from (if any — `package` stamps this
  into the manifest's `source.profile`, which emcee later reads to pick a
  presenter), and the winnow dossier and quality assessment. It is what
  lets `llama redo` re-run a show standalone — the originating run
  directory doesn't even need to exist.
- `overrides.json` is the opposite of both: it is never written by a stage,
  only by `llama fix`, `llama triage` and the adjudicator (never edit it or
  `show.json` by hand), and it is never derived away. It holds
  excluded source filenames, the narration mode (`full`/`vague`), and
  metadata corrections — `venue`, `city`, `date`, `titles` (track number →
  forced title), and `set_breaks` (track numbers a break falls after,
  numbered sets only). `gather` reads the exclude/titles/venue/city/date/
  set_breaks fields; `brief` reads `narration` and stamps it onto its own
  output (the LLM's own opinion of it is never trusted); it survives every
  `redo`, including ones that drop everything else downstream of a stage.

## Names and states: the catalog

Every command that takes a show or session accepts a **name, a unique
substring, or a path**: exact match wins, otherwise a substring that
matches exactly one candidate resolves to it, otherwise the command fails
loudly and lists the matches. `llama show 1973-06-10` is the typical form;
`llama run resume countryish` resolves `2026-07-16-countryish`.

A show's **state** is never stored — it is derived from which artifacts
exist plus the ledger, so it cannot go stale:

| State | Derived from | Meaning |
|---|---|---|
| `held` | `show.json` has `needs_review: true` | Gate 2 hold; sorts first in `llama status`, flags shown inline |
| `delivered` | ledger has a `delivered` entry for the performance | Shipped to the station |
| `packaged` | `package/manifest.json` exists | Ready to deliver |
| `briefed` / `vetted` / `researched` / `gathered` / `selected` | deepest stage artifact present | In-flight (or abandoned mid-pipeline) |

`llama status` is the triage table over these states; `llama status
--by-run` summarizes per-session show counts. Both are in the command
reference below.

## The stages

| Stage | LLM? | Writes | What it does |
|---|---|---|---|
| interpret | yes | `criteria.json` | Query → structured criteria (artist, era, count, constraints) |
| discover | yes | `artists.json` | Artist-less queries only: match style against the LMA artist index |
| search | no | `candidates.json` | Wide-net archive.org search via the cursor-paginated scrape API — every matching recording, uncapped; groups recordings by performance identity (artist + date + venue). Complete recording lists matter downstream: siblings feed set-structure recovery and recording selection |
| winnow | yes ×2 | `shortlist.json` | Ledger dedup → mechanical floors (rating/review count, setlist constraints) → LLM review scoring → quality floor (`min_quality_score`, default 6.0: lower-scored shows are dropped with a warning, so a thinning pool comes back short and loud instead of quietly mediocre) → light web research on the top 12+. When survivors exceed the review-fetch budget (`[winnow] max_metadata_fetch`, default 40), it samples the best-evidenced, bounded by `artist_cap`/`year_cap`. The shortlist cut is best-score-first with per-artist share capped at `artist_cap` (default 1/3) and per-year share capped at `year_cap` (default 1.0 = off — scores decide the year mix); equal scores tie-break on review evidence, not date |
| select-recording | no | `selection.json` | Picks the best *recording* of the performance: lineage (SBD > MTX > AUD, era-overridable — early-80s GD inverts to MTX > AUD > SBD), ratings, completeness (scales the score: fragments lose to fuller tapes), and `[selection.tapers]` reputation bonuses (miller/seamons for GD; newest revision of a taper preferred), sibling-relative download popularity, and embedded-title coverage (both small tie-breaker-sized terms) |
| gather | maybe | `show.json`, `reviews.json` | Junk-filters files, resolves track titles (`sibling-format` tags recovered from a different-format copy of the same item → own tags → setlist → siblings → `setlist-gap`, which fills only count-forced runs between independently-matched anchors and is excluded from coverage as tautological), builds canonical set structure from all recordings + setlist.fm, aligns it onto tracks; LLM only as alignment/extraction fallback |
| research | yes | `research.md` | Deep web research on the specific performance |
| vet | yes | `vetting.json` | Extracts the research's factual claims; deterministic grounding check against the setlist and date |
| brief | yes | `briefing.*` | Neutral vetted briefing for scriptwriters — llama's sole text stage (always on, no flag/config gate) |
| package | no | `package/` | Downloads audio (md5-verified), tags it, checks durations, writes manifest v3 + m3u + digests (hard-fails if `briefing.*` is missing); stamps the manifest's `source.profile`; leaves `dj_notes`/`dj_audio` as `null` for emcee to fill in later |

Winnow's philosophy: the LMA archives everything, so mere presence means
nothing, and LMA reviews skew toward people who attended the show. The
scoring prompt demands merit-based praise, and light research looks for the
show's reputation *outside* the archive.

Quality earns the slots; caps only bound dominance. The shortlist cut and
the final auto-pick fill best-score-first with two optional bounds: while
other artists still have candidates, no artist may hold more than a share
of the batch (`--artist-cap` on `get`/`profile add`, default 1/3 — at
most ⌈n×cap⌉ slots), and `--year-cap` does the same per year (on
multi-artist runs, within each artist's own slots). `year_cap`
defaults to 1.0 (off): an unranged Dead query comes back 70s-heavy if
that's what the scores say. Set it for an era tour — `--year-cap 0.25`
keeps any year to a quarter of the batch; at or below 1/count it's strict
one-per-year rotation ("1969-1977" as a spread). Either cap at 1.0
restores pure top-N; a dominant artist or year is bounded, not rationed,
and if everything else runs out the cap relaxes rather than
under-delivering. The review-fetch sampling honors the same caps, and
equal scores tie-break on review evidence rather than date (score bands
cluster, and a date tie-break would quietly favor the earliest years).

Variety guarantees exist within a single batch only — nothing rotates
across runs, and the history ledger's job is dedup, not rotation. Want no
artist repeated across your next N shows? Generate the N in one run.
Explicit `llama run approve` picks are never capped; your picks are your
picks.

## The two human gates (don't confuse them)

This is the single most confusing part of the system, so here it is plainly:

|  | Gate 1: shortlist approval | Gate 2: needs-review |
|---|---|---|
| **Question it asks** | "Which of these shows should we spend money processing?" | "Is this processed show clean enough to air?" |
| **Granularity** | The session's shortlist | One show |
| **Lives in** | `runs/<session>/shortlist.json` (`approved: true/false/null`) | `shows/<slug>/show.json` (`needs_review` + `review_flags`) |
| **Set by** | You (interactive prompt, or `llama run approve`) | The pipeline (gather/vet/brief/package flags) |
| **Cleared by** | `llama run approve <session>` | `llama fix`/`llama triage` (after you inspect) |
| **Surfaced by** | `llama run list` (the attention-list) | `llama status --held` |
| **What it blocks** | Processing starting at all | Packaging (or delivery, if flagged during packaging) |

**Gate 1** appears interactively during `llama get` ("Process which
ranks?"), or — with `--plan`, or a `--human-gate` profile run with `--auto`
— as a parked session showing up in `llama run list`'s attention-list as
`awaiting approval`; approve it with `llama run approve <session-id>`. `llama run
approve` records your picks and then offers to process them on the spot;
decline and it prints the resume command (`llama run resume <session-id>`)
instead.

**Gate 2** fires per show, any time a stage records a review flag in
`show.json`. The pipeline checks it at three points (after vet, after brief,
after package) and prints `needs-review, skipped: <show>`
during first-time processing (`llama get`), or `still held: <show>` when a
`redo`/`fix`/`triage` re-run comes back held. The flags that can be
set, and by which stage:

| Flag | Stage | Meaning |
|---|---|---|
| `unresolved track titles` | gather | Some filenames could not be mapped to song titles by any source |
| `low-confidence setlist` | gather | The best setlist parse is shaky |
| `low-confidence structure alignment` | gather | Setlist found, but it doesn't line up with the actual tracks (even after LLM fallback) |
| `setlist evidence shows multiple sets but alignment found none` | gather | Sources say multi-set; the aligned tracks came out flat |
| `single-set structure for a long show (N min)` | gather | 150+ minutes (configurable `guard_min_minutes`) with zero set breaks — past the plausible length of one uninterrupted set |
| `no playable tracks` | gather | Junk filtering left nothing |
| `research asserts unknown song: X` | vet | Most of the research's song assertions don't match this show's tracks (≥2 unknown and more than a third of all assertions — the wrong-show signal). Titles match loosely: segue chains ("A > B") check per-song, and prose variants ("Caution", "One More Saturday Night") match tracks by containment. One or two strays never block |
| `research asserts wrong date: X` | vet | Research names a date that isn't this show's date (year-less forms like "December 2" or "3/2" compare against the show's month and day) |
| ~~unparseable date~~ | vet | No longer blocks: a date the checker can't parse is recorded in `vetting.json` but can't-verify is not a contradiction |
| `briefing mentions unknown song` / `references nonexistent set` / claims the wrong set count / vague-narration violation (names songs or asserts set structure under `narration: vague`) / has no per-set talking points under `full` | brief | The briefing contradicts the setlist, the real set structure, or the vague-narration contract; retried once with feedback before holding |
| `duration mismatch on <file>` | package | Downloaded audio's real length disagrees with metadata |

(emcee's own scriptwriting has its own, separate factual guard — a bad DJ
script never holds a llama show, since llama never generates one; see [emcee.md](emcee.md).)

**Clearing gate 2.** There is deliberately no bypass anywhere else: a
flagged show stays held until `llama fix` or `llama triage` resolves it —
`llama deliver` has no hold override at all (§ below). Looking means
`llama show <show>` — strictly read-only: it prints the flags, state, a
table of which stage artifacts exist, the archive URL, and (if non-default)
the current `overrides.json`, plus a hint pointing at `llama fix <show>
--overrule` if it looks like a false alarm. From there you're choosing one
of these resolutions, either flag-by-flag with `llama fix <show> <flags>`
(auto-runs the correct redo) or interactively with `llama triage` (walks
every held show with an `[e]xclude / [m]etadata / [v]ague / [o]verrule /
[s]kip / [q]uit` prompt — a hold flagged `unresolved track titles` gets a
`[t] suggest titles` option in the same slot too):

| Resolution | When | Do (`fix`) | Do (`triage`) | Clears the hold? |
|---|---|---|---|---|
| **Correct** | The flag is real and fixable — e.g. junk tracks slipped past the filter, a setlist source is missing, or the venue/date/a title/a set break is wrong | `llama fix <show> --exclude 9,10` (track numbers or filenames; `--unexclude` to undo one; `--include xN` re-admits a file the junk filter dropped) or `--set-venue`/`--set-city`/`--set-date`/`--set-title N="..."`/`--set-breaks "9,17"` | `[e]xclude` or `[m]etadata` | No — a clean re-gather self-clears by producing structure with no flags |
| **Suggest titles** | The hold is `unresolved track titles` specifically, and the setlist correspondence can propose titles for some of the unresolved tracks — it declines whenever the setlist cannot be pinned to the tape by tracks that already carry titles of their own, which is the common case, and a wholly untagged tape can never qualify | `llama fix <show> --suggest-titles` — renders the proposal table, then a single confirmation writes the proposed titles into `overrides.titles` at once | `[t] suggest titles` — same proposal/confirm, only offered under this flag | No — like **Correct**, a clean re-gather self-clears once every track has a resolved title and nothing else is flagged |
| **Accept as vague** | The setlist genuinely can't be resolved, but the show is otherwise fine to air without naming songs | `llama fix <show> --narration vague` | `[v]ague` | Yes, immediately (narration mode also survives future redos) |
| **Overrule** | The flag is a false alarm | `llama fix <show> --overrule` | `[o]verrule` | Yes, immediately |
| **Untitled** | No track has a resolved title: an improvised set tagged `Track 01`..., or a tape with no setlist anywhere | `llama fix <show> --untitled` | `[u]` (offered only on such a show) | Yes, on confirmation |

`--untitled` lists every filename first, so a tape whose filenames carry the titles is
not thrown away unseen. On one confirmation it titles every track `Untitled (track N)`,
sets narration to vague, puts the tape in a single set, overrules whatever flags remain
and builds the package. It takes no other edit flag. For a show already delivered with
placeholder tags, run `llama redo <show> --from gather`, then
`llama fix <show> --untitled`, then `llama deliver <show>`.

If the adjudicator left a proposal on a held show, `triage` also offers `[a]` to accept
it; see `llama adjudicate` in the [command reference](#command-reference).

`llama show <show> --tracks` lists the numbered track table first if you
need the numbers for `--exclude`/`--set-breaks`/`--set-title`.

Each resolution edits `overrides.json` (except overrule, which only clears
`show.json`'s flags) and, on `fix`, runs the correct redo automatically —
`--no-run` stages the edit and prints `next: llama redo <show> --from
<stage>` instead, for batching several edits before one redo. Stage
precedence when multiple flags are combined on one `fix` call: an exclude
or metadata edit redoes from `gather`, a narration edit (with neither)
redoes from `brief` (regenerating the briefing and the package too), and
`--overrule` alone redoes from `package`.

## Voicing packages

A delivered package has audio, a manifest and a vetted briefing, but no DJ script or
speech; llama has no presenter or TTS settings. emcee adds those on the station side:
see [emcee.md](emcee.md), and [station-brief.md](station-brief.md) for the package format.

## Command reference

In every command below, `<show>` and `<session>` mean "name, unique
substring, or path" — see [Names and states](#names-and-states-the-catalog).

### The shared selector vocabulary

`status`, `triage`, `redo`, `deliver`, and `rm` all accept the same
filter flags, reconciled by one implementation (`llama.cli_select`):

```
--held                 selector: shows in state held
--packaged             selector: packaged, undelivered shows
--state NAME           selector: one derived state (repeatable; validated
                       enum: held|selected|gathered|researched|vetted|
                       briefed|packaged|delivered)
--artist SUBSTR        selector: case-insensitive substring on artist
--run NAME             selector: shows processed by this session
--profile NAME         selector: shows acquired by this standing profile
                       (exact name, from provenance.json; one-off
                       `llama get "..."` shows never match; repeatable)
```

All filters AND together; repeated `--state` or `--profile` values OR
together. A `--profile` that names no file under `profiles/` prints
`note: no profile named '…' (profiles: …)` on stderr and still filters —
a profile removed after it ran still owns its shows. `--profile` tab-
completes profile names once `llama --install-completion` is set up. A
positional show name and any selector flag are mutually exclusive ("give a
show OR selectors, not both"). Neither given is an error naming an example
selector, except `status` (defaults to every show) and `triage` (defaults
to `--held`). A batch action (`triage`/`redo`/`deliver`/`rm`) prints
a plan and asks `Proceed? [y/N]` (`--yes` skips); per-show failures print
`FAILED <slug>: …` and the sweep continues.

**The held opt-in rule:** for an *acting* command (`triage`, `redo`,
`deliver`, `rm` — not the read-only `status`/`show`), a selector's
matches in state `held` are dropped unless the selector explicitly included
held (`--held` or `--state held`); when any are dropped the plan prints
`note: N held show(s) excluded (add --held to include them)`. `triage`'s
default selector *is* held, so no opt-in applies there. Naming a single
show positionally is itself explicit opt-in — `redo gd73 --from gather` on
a held show runs (that's how holds self-clear); `deliver gd73` on a held
show reaches the per-show gate and is refused there with the reason.

### `llama get "query" [--limit N] [--auto] [--plan] [--name NAME] [--artist-cap F] [--min-score F] [--year-cap F] [--full-rationale]`
### `llama get --profile NAME [--auto] [--plan] [--full-rationale]`
The acquisition command; it spends LLM calls. Exactly one of `"query"` / `--profile` is required.

- **Query mode** interprets the query, prunes artist-less matches
  interactively (discovery path), searches, winnows, prints the shortlist,
  and prompts which ranks to process (empty answer = top picks); `--auto`
  skips all prompts and takes the top-ranked shows. Winnow
  knobs: `--artist-cap`, `--year-cap`, `--min-score` (see the winnow
  discussion above). `--full-rationale` prints each shortlisted show's
  complete selection rationale instead of the first few lines (also
  available on `run approve`/`run resume`). Query-mode-only flags error on
  profile mode ("set these on the profile"). 
- **Profile mode** (`--profile NAME`) loads the profile and runs it as a new
  session, stamping its count and profile name (read from the manifest's
  `source.profile` by emcee's `[assign]` config); only `--auto`,
  `--plan`, `--full-rationale` apply.
- **`--plan`** stops after the shortlist prints — winnow's LLM scoring and
  light research still spend (that's what produces the shortlist), but
  nothing is downloaded, researched further, or packaged. The session parks
  `awaiting-approval` and llama prints:

  ```
  shortlist ready — nothing processed.
  to approve & process:  llama run approve <session-id>
  to discard:            llama run rm <session-id>
  ```

  `--plan` composes with `--auto` (`--auto --plan` = "spend on winnow,
  never prompt, park it").
- **Usage limits** (also on `run approve` and `run resume`): when the LLM's usage
  window runs out, the run pauses between shows and sleeps until the reset.
  `--no-wait` checkpoints and exits instead; `--max-wait 30h` raises the longest
  sleep (default 6h; a longer wait checkpoints); `--no-pacing` fails the show as
  any other error would.
- `--name` gives the session an explicit id instead of the auto-unique
  `YYYY-MM-DD-<slug>` (mainly for tests/scripting).
- Shows already in the library or the history ledger are never offered again
  ([Dedup](#dedup-library--history)).

### `llama artists ["query"] [--limit N] [--include-junk] [--min-recordings N] [--min-downloads N] [--refresh]`
Search the LMA artist index with a natural-language query, or with no query
list the deepest catalogs. `--include-junk` skips the junk-filter floors
entirely (`--min-recordings`/`--min-downloads` override them instead).

This is the **test-drive** for a `get`/profile query: it calls the same LLM
matcher on the same request text with the same budget (20; `[artists]
max_matched` in config governs the pipeline side), so its list previews what
a run would search. The matcher is still an LLM — two calls can rank
differently — so when you've settled on a roster, pin it (`profile
artists --set`) and runs stop consulting the matcher at all.

### `llama status [SELECTOR] [--all] [--no-flags] [--by-run] [--json]`
The show table. Read-only — never prompts, never writes. **Shows only**:
sessions needing attention are `llama run list`'s, so stdout is one row per
show and pipes cleanly — `llama status --packaged --profile funk | awk
'{print $1}'` lists slugs. A held show also prints its review flags as
indented lines beneath its row; `--no-flags` drops them, for a strict one
line per show (`--json` always carries them).
`no shows`/`no runs` go to stderr, so an empty match pipes as empty.
`--json` is `{"shows": [...]}` (or `{"runs": [...]}` with `--by-run`).

- **Selectors:** the shared vocabulary above (read-only class — no held
  opt-in needed; every show is shown). `--all` includes every delivered
  show instead of the recent-5 tail.
- **`--by-run`** prints one row per session: id, per-state show counts,
  query. Exclusive with selectors/`--all`.
- **`--awaiting-fix`** selects shows marked for re-processing and not yet fixed.
- Show rows: state, artist, date, session, held-for-review first, flags
  indented beneath; inline annotations for anything non-default
  (`[vague, 3x-excl]`). Whether a delivered
  package is voiced is `emcee status`'s to say.

### `llama show <show> [--tracks] [--json]`
Inspect one show. **Strictly read-only — never prompts, never edits.** Use
`llama fix` to edit overrides or resolve a hold, and `llama triage` for the
interactive walkthrough.

Prints artist/date/venue, the chosen recording **with its archive.org URL**,
a `considered:` block of every other recording weighed (identifier + score,
descending — omitted when there was only one candidate), derived state, a
table of stage artifacts (present + age, or missing), the current
`overrides:` line (only shown when non-default), and the needs-review
flags. On a held show it also prints `to overrule after inspecting: llama
fix <slug> --overrule`. `--tracks` appends the numbered track table (index,
set, title, title source, duration, filename) — the numbers `fix`'s
`--exclude`/`--set-title`/`--set-breaks` take. `--json` emits the full
machine-readable record (`archive_url`, `considered`, `stages`, `overrides`,
etc.). A show that hasn't reached `gather` yet (state `selected`) still
prints what exists instead of erroring. 

### `llama pipeline`
Teaching command: prints the stage flow with both gates marked, the eight
derived `--state` values, and a redo cheat-sheet (which `fix` flag redoes
from which stage). Static text, read-only — no config, no I/O, never
prompts, never writes. Reach for it as a refresher any time.

### `llama pacing`
Read-only: the usage meters, the learned cost per show, how many shows fit before the
reset, and the verdict (`would proceed`, or `would pause: <reason>`). Run it before
starting a large run.

### `llama triage [<show>|SELECTOR]`
The interactive resolution walkthrough — always interactive, requires a
TTY (`triage is interactive; use status/show for scripted reads` off a
TTY). Default selector `--held`; a broader selector walks held shows for
resolution and just prints-and-skips non-held matches. Per held show,
prints the full inspection block (as `show <name>`, including the archive
URL) then prompts:

```
[e]xclude tracks / [m]etadata / [v]ague / [o]verrule / [s]kip / [q]uit
```

Two options are CONDITIONAL, offered only when they have something to act on,
so four prompt variants are reachable. On a hold flagged `unresolved track
titles` the prompt gains `[t] suggest titles`; on a show whose `show.json`
carries any `excluded_files` it gains `[i]nclude dropped`, next to
`[e]xclude tracks` because the two are halves of one decision about the file
list:

```
[e]xclude tracks / [i]nclude dropped / [m]etadata / [v]ague / [o]verrule / [t] suggest titles / [s]kip / [q]uit
```

- **`[e]xclude`** — numbered track list, pick indices to add to
  `overrides.exclude`, redo from `gather`. The listing ends with the
  `excluded (N):` block, so play-order numbers and `xN` handles appear
  together; typing a handle here is answered with a pointer to `[i]nclude`
  rather than a silent "nothing selected".
- **`[i]nclude dropped`** (only offered when files were dropped) — the same
  listing, then pick `x`-handles or filenames to re-admit. Resolution goes
  through the same producer `fix --include` uses, so a handle means the same
  thing in both places, and a row whose reason is `operator-excluded` is
  un-excluded rather than added to `overrides.include` — the identical routing
  `fix --include` applies, shared rather than reimplemented. A bad handle
  reports and returns to the prompt instead of abandoning the show. Redoes
  from `gather`.
- **`[m]etadata`** — a mini-editor over `venue`, `city`, `date
  (YYYY-MM-DD)`, `title overrides (N=Title, comma-separated)`, `set breaks
  after tracks (e.g. 9,17)` — each shows the current effective value, empty
  input keeps it; any change writes the overrides and redoes from `gather`.
- **`[v]ague`** — sets `overrides.narration = "vague"`, clears the hold,
  redoes from `brief` (regenerating the briefing, any script, and the
  package too).
- **`[o]verrule`** — clears the hold, redoes from `package`.
- **`[t] suggest titles`** (only offered under `unresolved track titles`)
  — builds a canonical setlist via `build_canonical(..., provider=None)`,
  which never fires the `extract_setlist` LLM fallback a `gather` redo
  itself may use (`provider=None` is precisely what suppresses it — an
  unrankable setlist here yields an infeasible proposal, not a silently
  weaker canonical), and renders a title proposal for the tracks the
  setlist correspondence can propose for — the same DP and the same
  render/confirm helper `fix --suggest-titles` uses below, so the two
  surfaces can't silently diverge. It declines whenever the setlist cannot
  be pinned to the tape by tracks that already carry titles of their own
  (the common case in practice) — a wholly untagged tape, the exact shape
  an `unresolved track titles` hold usually is, can never qualify. A single
  confirmation writes the proposed titles into `overrides.titles` at once
  (a filler row gets no proposal and stays `(unresolved - hand-edit)`; a
  track that already carries a title is never overwritten) and redoes
  from `gather`.
  Declining, or a proposal with nothing left to adopt (every proposable
  track already titled), returns to the same prompt for the same show
  rather than skipping it — the proposal is **never** adopted without
  that confirmation.
- **`[s]kip`** / **`[q]uit`** — next show / stop the walk.

After each action it reports `packaged: <path>` or `still held: <slug>`
before advancing to the next show.

### `llama fix <show> <edit-flags...> [--no-run]`
The flag-driven editor for `overrides.json` and hold resolution — **runs
the correct redo automatically** by default (earliest-affected stage wins
when flags are combined: `gather` < `brief` < `package`); `--no-run`
stages the edit and prints `staged; next: llama redo <show> --from <stage>`
instead, for batching several edits before one redo. At least one flag is
required (bare `fix <show>` errors, pointing at `show`/`triage`). Works on
non-held shows too — overrides are general inputs, not hold-only.

| Flag | Effect | Redo stage |
|---|---|---|
| `--exclude FILE\|N` (repeatable, comma groups) | add to `overrides.exclude` (filename or track number) | gather |
| `--unexclude FILE\|N` | remove from `overrides.exclude` | gather |
| `--include xN\|FILE` (repeatable, comma groups) | add to `overrides.include` — re-admit a file the junk filter dropped; on a row whose reason is `operator-excluded` it un-excludes instead | gather |
| `--set-venue V` / `--set-city C` / `--set-date YYYY-MM-DD` | force the field | gather |
| `--set-title N="Song"` / `--clear-title N` | force/drop a track title | gather |
| `--set-breaks "9,17"` / `--clear-set-breaks` | force/drop set breaks (the track numbers a break falls *after*; numbered-sets-only) | gather |
| `--suggest-titles` | propose titles for the unresolved tracks the setlist correspondence can propose for, print the proposal table, and on confirmation write the proposed titles into `overrides.titles` at once | gather |
| `--narration vague\|full` | set `overrides.narration`; `vague` also clears the hold | brief |
| `--set-encore N` / `--clear-encore` | the encore begins after track N. On a multi-set show combine it with `--set-breaks`: a structure override replaces the alignment entirely, so `--set-encore` alone flattens every earlier set into set 1. Any structure override loses every segue | gather |
| `--clear-include N\|FILE` | remove a file from `overrides.include` | gather |
| `--recording ID` / `--clear-recording` | pin which recording to use, by archive.org identifier (`llama show` lists the candidates) | select |
| `--untitled` | resolve a tape with no titles at all (see [the two gates](#the-two-human-gates-dont-confuse-them)); combines with no other edit flag | its own |
| `--overrule` | clear `needs_review`/`review_flags`: "I've reviewed it, ship it" | package |
| `--allow-download` | for a delivered show whose station copy cannot be reused: download the audio instead | (any) |

`--suggest-titles` is not a plain metadata edit like the others: it builds
its canonical setlist via `build_canonical(..., provider=None)`, which —
unlike a `gather` redo (`gather` row above: "LLM only as alignment/
extraction fallback") — never fires the `extract_setlist` LLM fallback; an
unrankable setlist here yields an infeasible proposal rather than a
silently weaker one. The DP behind the proposal is **proposal-only** — it
is never auto-adopted, only ever offered for a human confirmation, and
only for tracks it can propose for (a filler row stays `(unresolved -
hand-edit)`, and a track that already has a title is never overwritten) —
and it **refuses to combine** with `--exclude`/`--unexclude`/`--include`
in the same invocation (any of those three edits a file list in the same
call and renumbers tracks before the proposal's numbering would apply; run
the file edit first, as its own `fix` call that actually redoes — not
staged with `--no-run` and left there — then `--suggest-titles`
separately; `--suggest-titles` itself refuses to run at all against a
`show.json` that is stale relative to a pending file-list override, rather
than risk numbering the proposal over the wrong track list). An explicit
`--set-title N="..."` on the same invocation always wins over the proposal
for that track. Declining, or a proposal with nothing left to adopt, falls
through to any other edit flag given in the same invocation rather than
exiting early.

Excludes/metadata do **not** pre-clear a hold (the re-gather decides,
self-clearing only if the derivation comes out clean); `--narration vague`
and `--overrule` clear immediately. On a jerrybase-covered (Garcia-universe)
show, `--set-breaks` still runs the jerrybase cross-checks against your
breaks (closer tripwire, set-count guard), so a manual break that
contradicts jerrybase can still raise a flag rather than self-clearing.
`--overrule` on a non-held show is a no-op + note. Single-show only — bulk
blind edits to per-show overrides are a foot-gun, so batch resolution is
`triage`, not `fix`.

#### Seeing what was dropped

`llama show <show> --tracks` includes an `excluded (N):` section — one line
per file missing from the track list, *whatever removed it*: most often
the junk filter, but a file dropped earlier via `--exclude` shows up here
too, tagged `operator-excluded` (that's the row `--include` folds into an
un-exclude rather than an `overrides.include` addition). Each row carries
an `x`-handle, its duration and the reasons, and the section is followed by
a re-admit hint, e.g.:

```
excluded (3):
   x1    0:37  dm1969-08-08t13.mp3  implausibly short
   x2    1:12  FOLLOW-ME @BYPIKENO.mp3  filename convention mismatch
   x3    4:02  dm1969-08-08t07.mp3  duplicate-listing
  re-admit one with: llama fix <show> --include x1
```

Duration comes before the filename (same convention as the track rows
above it), the filename is never padded or truncated — `--include` needs it
verbatim — and a row with no recorded reason simply ends after the
filename. A re-admitted track carries a `+` in the track table, with its
own legend line. The count also appears on the always-visible `recording:`
line (`(24 tracks, 3 dropped)`) — again counting every missing file, not
just junk-filter drops.

No exclusion reason is refused: re-admitting a `duplicate-listing` row will
ship that track twice — it's one file listed twice on the archive.org item,
not the whole recording. The reason is printed next to the handle so the
choice is made with it in view.

### `llama redo <show> | --run SESSION | SELECTOR --from STAGE [--redo-research] [--yes]`
The single re-execution verb. `--from` is required. Three addressing forms
(exactly one):

1. **Single show:** `llama redo <show> --from STAGE` — drops that stage's
   artifacts and everything downstream, then re-runs the tail using
   `provenance.json` (candidate, winnow dossier) — the originating session
   doesn't need to exist. Stage ∈
   `select | gather | research | vet | brief | package`. A
   show without `provenance.json` errors — reprocess it via its session
   once.
2. **Selector batch:** `llama redo SELECTOR --from STAGE` — shared
   vocabulary above, acting class (held opt-in), plan + confirm + per-show
   `FAILED <slug>: …` isolation.
3. **Session scope (`--run`):**
   `llama redo --run <session> --from STAGE`.
   - `STAGE ∈ {search, winnow}` (valid **only** with `--run`): rebuilds the
     session's shortlist from that stage — deletes the stale downstream
     artifacts (`candidates.json`+`shortlist.json` for `search`,
     `shortlist.json` for `winnow`), then replays `get`'s processing tail
     with the session's own criteria. If the doomed shortlist carries
     approvals, confirms first ("this rebuilds the shortlist and discards
     the approvals recorded on it"). 
   - Any show-level stage: batch-redo the session's shows — identical to
     the selector form with `--run` as the only filter.

`--redo-research` **deletes `research.md`** and researches again when redoing from
`select`/`gather` — kept by default otherwise (it's the expensive
performance-level call; vet's grounding check is the safety net if a
structural fix leaves it slightly stale). Result per show: `packaged:
<path>` or `still held: <slug>`. 

### `llama deliver <show> | SELECTOR [--dest DIR] [--replace-voiced] [--yes]`
Copies a show's `package/` into the station's watched folder (`delivery_path` from
config, or `--dest`) and records a `delivered` history row.

**Requires a clean package**: packaged, file-complete, and not held for review. None
of the three can be overridden. Resolve a hold with `fix`/`triage`, and missing audio
with `llama redo <show> --from package`. Refusals print the reasons and a pointer,
e.g. `refusing to deliver <slug>: held for review — resolve with llama triage`.

- **A batch** takes the shared selectors. `llama deliver --packaged` ships everything
  ready; add `--profile <name>` for the shows one standing profile acquired
  (one-off `llama get "..."` shows never match). It prints the plan and asks
  (`--yes` skips). `llama status --packaged` lists the same shows first.
- **A destination emcee has already voiced is refused**, because a new copy would
  un-voice it. **`--replace-voiced` overrides that and discards the station's DJ
  script and audio**: the show is off the air until emcee voices it again. It takes
  one named show only, never a selector.
- **A failed `emcee voice --keep-script` attempt counts as unvoiced.** llama looks
  only at `dj_audio`, which that attempt leaves empty, so a plain `llama deliver` can
  replace the kept script without `--replace-voiced`. Finish the retry before
  re-delivering such a show.
- **After delivering, llama drops its own copy of the audio**, once it has verified
  that the station holds every track at the same size in a different file. The
  station copy is the one that airs, and archive.org is the source for a re-fetch.
- **Re-packaging a delivered show reuses the station's audio**, so mount the station
  folder before you `redo`, `fix`, `triage` or `reapply` one. If the station copy does not
  match, the command refuses rather than download (`<slug>: station copy does not
  pair: …`, `<slug>: station copy unreadable: …`). `--allow-download` on `redo`, `fix`
  or `reapply`, for one named show, downloads what is missing.
- **Shows awaiting a fix** are refused until they are re-processed: `refusing to
  deliver <slug>: awaiting fix (marked …)`, followed by the command to run. Once
  re-processed, `llama deliver --fixed` selects them. Delivery then replaces the marked
  station copy whole, which clears the mark. If the re-processed show equals a voiced
  station copy, `--replace-voiced` refuses; keep the voicing with `llama clear-mark`.

Each package is written under the station lock. If emcee or another command holds it,
deliver stops and says who does; see [the station lock](emcee.md#the-station-lock).

### `llama clear-mark <show> [--accept-change]`
A delivered show found to be wrong can be marked `awaiting_fix` on the station, which
keeps it from being voiced or aired (`scripts/bulk_apply.py` writes the marks). After you re-process such a
show, `clear-mark` removes the mark from a **voiced** station copy without
re-delivering it, so the voicing is kept.

It writes nothing unless all of this is true:

- the station copy is marked and voiced (an unvoiced one is re-delivered instead);
- the show was re-processed after it was marked, is not held, and the library package
  is the one that processing built;
- library and station agree on recording, venue, city, date, track list, titles, set
  labels, segues and set breaks;
- no emcee is running.

`--accept-change` clears it despite a difference, when you judge the difference
cosmetic: the station copy airs as it is. Afterwards the library audio is dropped as
after a delivery, except that a different track list keeps it.

### `llama adjudicate [<show>... | SELECTOR] [--dry-run] [--force] [--accept [--yes]] [--no-pacing]`
Judges held shows with one LLM call each (every held show by default). A verdict that
passes a fixed policy gate is applied and the show re-processed, and undone if the
re-check fails. Anything else is stored as a proposal in `<show>/adjudication.json`.

- `llama get`, `run approve`, `run resume` and `redo` already do this for a show that
  ends held. Turn it off with `--no-adjudicate`, or `[adjudicate] enabled = false`.
- `--dry-run` records verdicts and gate outcomes and applies nothing. It still makes
  the LLM calls.
- `--accept <show>` applies the stored proposal after asking (`--yes` skips the
  question); `llama triage` offers the same as `[a]`. Changes of date, untitled tapes,
  vague narration, removals and re-research are only ever proposed, never applied by
  themselves.
- A show is judged again only when its state changes, or with `--force`.
- It pauses for usage limits like `reapply`; re-run the same command to continue.

### `llama audio-prepass --out DIR [--slug S ...] [--arm FILE] [--from-skips FILE]`
Preparation for a bulk clean-up of junk-titled tracks, not an everyday command. It
classifies each junk-titled track as music or not and caches the verdict, so a later
replay does not have to. It uses the station's audio when that matches the library,
else downloads from archive.org. It writes only `<show>/audio-check.json` and
`DIR/summary.json`, and a re-run skips verdicts that are current.

- `--arm` also checks the drops listed in a replay arm; `--from-skips` the files a
  `reapply` skipped as `unchecked drop`.
- Run it **before** making the replay arm: a verdict written afterwards changes the
  show's inputs, and `reapply` skips it (`skipped: inputs changed`).
- It exits 3, writing nothing, when the classifier cannot load.

### `llama rm <show> | SELECTOR [--forget | --suppress] [--yes]`
Deletes `shows/<slug>/` — the one irreversible local operation, so it
confirms by default (`--yes` skips). Leaves history in an intentional,
*stated* state rather than a stale row:

| Mode | Ledger effect | Net effect |
|---|---|---|
| default (no flag) | untouched | held/pre-package show (no ledger row): **re-eligible**. Packaged/delivered show: **stays excluded** (history dedup) |
| `--forget` | purge all history rows for this performance | fully re-eligible, a clean slate |
| `--suppress` | additionally append a `rejected` row (`run="manual"`) | guaranteed out, reversibly (`llama unsuppress`) — the only way to keep a *held* show (which has no keep-out row) from returning |

Echoes what it did to history, e.g. `removed shows/gd1972-08-27 — no
history rows; this show can be re-offered` / `… — history kept (selected,
delivered): stays excluded from future gets` / `… — forgot 2 history rows:
re-eligible` / `… — suppressed: will not be offered again (undo: llama
unsuppress …)`. Selector form: shared vocabulary, acting class (`rm --held`
is the legitimate "purge my junk holds" sweep, and must be spelled
explicitly). Delivered copies already at the station are out of scope —
`rm` only touches the workspace.

### `llama suppress <show-or-performance-id>` / `llama unsuppress <show-or-performance-id>`
The standalone deliberate reject / undo. `suppress` appends a `rejected`
history row (repeats are harmless); the show, if on disk, is left
untouched. `unsuppress` removes this performance's `rejected` rows only
(0 removed is a clean no-op message). Both resolve an on-disk show like
other acting commands, or accept a raw performance id
(`collection/date[/eN]`) for a performance that isn't (or is no longer) on
disk — the only way to keep "never offer me this again" usable for shows
long gone. No confirmation prompts (reversible by construction).

### `llama config init [--stdout] [--config PATH]`
Seed `~/.llama/config.toml` (or `--config PATH`) with the baked-in
defaults as a fully-commented TOML file. Refuses to overwrite an existing
file; `--stdout` prints the template instead. Exists because config
values **replace** defaults rather than merging: any
`[selection.tapers.*]` or `[[selection.lineage_eras]]` you add replaces
the built-in GD tuning unless the defaults are restated — which the
seeded file does for you. (This is the one `--config` that means *target
file to write*, not *config to load* — the app-wide `llama --config PATH
<command>` spelling is unaffected.)

### `llama run list [--profile NAME ...] [--json]`
The session **attention-list**: sessions awaiting approval or incomplete,
newest first (complete sessions never show here — their dirs remain on
disk harmlessly). Columns: session id, state, age (from the
`session.json` marker, else dir mtime), next step (`run approve` or
`run resume`, to run with the session id), criteria (`profile: <name>` or the
truncated query), and the run's outcome when it recorded one.
`--profile NAME` keeps only that standing profile's sessions (exact name;
repeatable). `--json` rows carry `next` as the full command
(`llama run resume <id>`).
`llama run rm <id>` discards a session instead.

**A run that lost shows ends `incomplete`, not `complete`**, so it stays on
this list until a `llama run resume` finishes cleanly. Per-show failures
(usage limit, dropped connection, archive.org error) never abort a run —
each is caught, the rest of the shortlist still processes — and is recorded, one per line, beneath the
session:

```
SESSION                              STATE               AGE   CRITERIA
2026-08-29-dead                      incomplete          14h  profile: dead   5 packaged, 3 held, 5 failed
      - GratefulDead/1968-02-14: usage limit reached
      - GratefulDead/1973-02-09: usage limit reached
```

The failure list lives in the session marker, so a clean resume clears it
by rewriting the marker — there is nothing to tidy up separately. Shows
lost this way are not gone: they sit in the library at whatever stage they
reached (usually `gathered`), and `llama redo --state gathered --from
research` picks up every one of them.

The `usage limit reached` rows above are what **`--no-pacing`** gives.
With pacing on (the default), the run pauses at the show boundary instead, the
session state becomes `paused` rather than `incomplete`, and the marker
carries a `resume_after` instant (the reset the refusal named, or a
default wait when it named none) instead of a failure line. `llama run
list` shows `paused` sessions on the same attention list, and `run resume`
picks the wait back up.

### `llama run approve <session> [--full-rationale]`
Gate 1: prints the session's persisted shortlist, prompts `Approve which
ranks?` (unnamed ranks stay undecided), then confirms `Process approved
shows now? [Y/n]`. Declining keeps `awaiting-approval` and prints `next:
llama run resume <session-id>`. The shortlist approval **persists**
(winnow is non-deterministic — a deferred approval must approve the exact
list shown).

### `llama run resume <session> | --all [--auto/--interactive] [--full-rationale]`
Resume a crashed or incomplete session from its artifacts — stages skip
work already done. To force a stage re-run (run-wide or per-show), use
`llama redo --run`. Defaults to `--auto` (no prompts).

`--all` makes one unattended pass over every run that is safe to resume, oldest
first: paused past its reset, or incomplete from a download or archive failure or a
crash. It defaults to `--no-wait` and stops at the first usage pause. A run another
process is working shows as `running` in `run list`. A run that failed any other
way, was started without `--auto`, or is human-gated waits for an explicit
`llama run resume <id>`.

### `llama run rm <session> [--yes]`
Discard a session directory (`runs/<id>/`, after a y/N confirmation showing
the id and state). Shows it already processed are untouched — they live in
`shows/` and carry `provenance.json`; sessions have no ledger history of
their own.

### `llama profile add <name> "query" [--count N] [--human-gate] [--artist-cap F] [--min-score F] [--year-cap F] [--artists "..."]`
Interprets the query once and saves it as a standing profile.
`--human-gate` makes `get --profile --auto` stop at gate 1 instead of
self-approving. `--artist-cap`/`--min-score`/`--year-cap` set this
profile's own winnow knobs (same meaning as `get`'s, see the winnow
discussion above). `--artists "Galactic, Lettuce, ..."` pins the roster:
names resolve against the artist index at add time (typos and ambiguity
fail immediately), and every run of the profile adds them to what the LLM matcher finds
(pins are additive). `--fixed` gives the exact-roster behaviour instead:
only those artists, no LLM matching, no prune prompt. `--exclude "A, B"`
drops artists from every run's roster, and `--similar` also searches
artists like the pins. Change any of it later with `profile artists`.
A profile's *name* is all emcee needs to choose its presenter and on-air title; see
[Assigning presenters to profiles](emcee.md#assigning-presenters-to-profiles).

### `llama profile list`
One line per profile: name, count, query (truncated).

### `llama profile show <name>`
Inspect one profile's fields — query, count, human_gate, pins, excluded artists, roster flags,
and the interpreted criteria highlights. Strictly read-only — never
prompts, never edits, no LLM call.

### `llama profile remove <name> [--yes]`
Delete `profiles/<name>.toml` with a y/N confirmation. Sessions and shows
already created are untouched.

### `llama profile artists <name> [--set "A, B, C"] [--add ..] [--remove ..] [--exclude ..] [--unexclude ..] [--fixed|--open] [--similar|--no-similar] [--similar-limit N]`
View or edit a profile's artist roster settings (stored under `[criteria]` in
the profile TOML). A profile's roster is the LLM matcher's picks, plus
artists similar to the pins when `--similar` is on, plus the pins, minus the
excluded artists. With no options, prints the pins, the excluded artists and
the flags, marking `UNKNOWN:` any identifier missing from the artist index.
`--set "Galactic, Lettuce"` replaces the pins (`--set ""` clears them);
`--add`/`--remove` change them one at a time; `--exclude`/`--unexclude`
manage the excluded list; `--fixed` makes the pins the whole roster (no LLM
matcher, no prune prompt) and `--open` turns that off; `--similar` (with
`--similar-limit N`) adds a second LLM call for artists like the pins and
`--no-similar` turns it off. Names resolve against the local artist index
(typos or ambiguity fail loudly) and echo as `name -> Title (identifier)`.
Options apply in a fixed order, are validated once and saved once; a
refusal writes nothing. Comments in the profile file are not preserved.

### `llama history list [--log] [--json]`
Dispositions for shows no longer on disk — the library covers what's on
disk.  Default: one row per
performance, its latest disposition:

```
2026-07-25  delivered  GratefulDead/1977-06-09      (2026-07-20-china-rider)
2026-07-26  rejected   DelMcCouryBand/2003-04-19    (manual)
```

`--log` prints the full append-only trail instead. `--json` emits the
corresponding rows.

## Dedup: library ∪ history

A performance is excluded from future `get`s if it's **in the library**
(any show currently on disk, in any state — held, mid-pipeline, packaged,
delivered) **or** it has a `played`/`delivered`/`rejected` row in the
history ledger. `redo`/`fix`/`triage`/`deliver`/`rm` don't run winnow,
so none of them are affected — only `get` and a `redo --run --from
search|winnow` re-winnow. Gone from *both* the library and the ledger (the
`rm` default for a held show) is genuinely re-eligible — that's deliberate.

## Recipes

**What's the state of everything? / What came in overnight?**
`llama status` — held shows with their flags, then packaged (ready to
deliver), then in-flight; `llama run list` for sessions awaiting approval
or incomplete. `llama status --packaged` is the ship-it
worklist; `llama deliver <show>` each one (or `llama deliver --packaged` to
ship the whole worklist at once).

**What's actually ready to go on air right now?**
`emcee status`: `ready` means scripted, voiced and playable. `llama status
--packaged` only means a package is built and not yet delivered.

**Clear my overnight holds.**
`llama triage` — walks every held show one at a time with the interactive
prompt (`[e]xclude tracks / [m]etadata / [v]ague / [o]verrule / [s]kip /
[q]uit`), resolving and re-processing each one on the spot as you answer.
`s` to leave one for later, `q` to stop the walk early.

**A run printed `needs-review, skipped` for a show I want.**
`llama show <show>` to read the flags (strictly read-only). If a flag is a
false alarm, `llama fix <show> --overrule`. If it's real (e.g. unresolved
titles), fix the cause with the matching `llama fix` flag (it auto-runs the
redo) — see the resolutions in
[Clearing gate 2](#the-two-human-gates-dont-confuse-them) above, or drive
it interactively with `llama triage`.

**This show has junk announcement tracks.**
`llama show <show> --tracks` to see the numbered track list, then `llama
fix <show> --exclude 9,10` (track numbers or filenames both work,
comma-lists ok, repeatable too) — adds them to `overrides.exclude` and
re-gathers immediately; gather drops them with reason `operator-excluded`
and warns if an entry doesn't match any source file. A clean re-gather with
the junk gone self-clears the hold.

**Wrong venue, city, date, a track title, or where a set break falls.**
`llama fix <show> --set-venue "Winterland" --set-city "San Francisco, CA"
--set-date 1973-06-10 --set-title 4="Dark Star" --set-breaks "9,17"` — give
only the flags you need; each forces the matching `overrides.json` field
and (once, for the combined edit) re-gathers. `--clear-title N` drops one
forced title, `--clear-set-breaks` drops the forced break list.
`--set-breaks` takes the track numbers a break falls *after*,
numbered-sets-only (no way to name an encore this way). Same self-clearing
rule as excludes: a clean re-gather drops the hold on its own.

**This show's setlist is unknowable.**
`llama fix <show> --narration vague` — sets `overrides.narration =
"vague"`, clears the hold, and redoes from `brief` immediately (regenerating
the briefing and the package); the briefing names no songs and asserts no
set structure, but is otherwise normal. Any script emcee later writes from
it inherits the same constraint.

**I ran `get --plan` (or a human-gate profile) — now what?**
`llama run list` shows it in the attention-list as `awaiting approval`;
`llama run approve <session-id>` it. Approve, say yes when it offers to
process, or `llama run resume <session-id>` later if you decline.

**A stage failed with an LLM error.**
The raw output is in `shows/<slug>/llm-failure.txt`. Just
`llama run resume <session>` — completed stages are skipped, the failed one
retries.

**I want a different recording of the same show.**
`llama redo <show> --from select` — the drop cascades, so gather through
package rebuild from the newly picked recording. `research.md` is kept
(it's about the performance, not the recording); add `--redo-research` if
you want it redone too.

**Re-research a show.**
`llama redo <show> --from research` — this also deletes `vetting.json`,
so the new research gets re-vetted.

**I want to voice a delivered package, or give it a new host.**
That is emcee's job: see [Voicing](emcee.md#voicing).

**Change a profile's artist roster.**
`llama profile artists funky --add Soulive --exclude Phish` pins and
excludes artists (typos/ambiguity fail loudly, same as `profile add
--artists`); pins are added to the LLM matcher's picks unless `--fixed`.
`llama profile artists funky` alone shows pins, excludes and flags;
`--set ""` clears the pins.

**The same show keeps coming back in every `get`.**
It's neither in the library nor the history ledger. Deliver it, or `llama
suppress <performance-id>` to reject it without touching disk (works even
for a show that's no longer on disk, given a raw `collection/date[/eN]`
id).

**A search or winnow decision looks wrong (session-level, not one show).**
`llama redo --run <session> --from winnow` rebuilds the shortlist
(confirming first if approvals would be lost); `--from search` re-searches
and drops the shortlist with it.

**I want to clean up a stale or abandoned session.**
`llama run list` to see what's awaiting attention; `llama run rm <session>`
discards the session directory (shows it already processed live on in
`shows/`, untouched).

## Exploring artists

    llama artists "jangly 80s college rock"     # natural-language search, with stats
    llama artists                               # deepest catalogs, no LLM call
    llama artists --include-junk "obscure tape scene"    # include the long tail
    llama artists --refresh                     # force an index rebuild

The first call builds a local artist index (one collections request plus about 30
scrape pages over all LMA items, roughly a minute). It refreshes itself after 30
days. Small collections are hidden unless they clear the `[artists]` thresholds in
config (defaults: 25 recordings or 50,000 downloads); `--min-recordings`,
`--min-downloads` and `--include-junk` override them for one call.

## Re-checking held shows

After an upgrade that narrows a guard, many held shows may no longer deserve their
hold. Two tools re-check them without spending LLM calls on guesswork.

**The replay harness**, `scripts/replay_holds.py`, needs a source checkout. It is
read-only against `~/.llama`: it recomputes every held show's flags offline, from
the stored files and the archive.org cache, under the code of the tree you run it
from. Use that tree's own interpreter, and keep the output outside the library:

    ./.venv/bin/python scripts/replay_holds.py run --out ~/.llama-harness/base.json
    ./.venv/bin/python scripts/replay_holds.py compare ~/.llama-harness/base.json \
        ~/.llama-harness/cand.json --out ~/.llama-harness/cmp

Make `base.json` from the old code and `cand.json` from the new. `compare` writes
reports (`summary.txt`, a hand-check sample, closest calls, title and structure
changes, packaged or delivered shows a redo would change, and
`narration_candidates.html`) and three lists for `reapply`: `predicted_list.json`,
`structure_changed_list.json` and a 10-show `pilot_list.json`. A show that would
need any other LLM call is listed as needs-LLM and left alone.

**`llama reapply`** re-processes shows in place with the harness's own
computation. It reuses a stored briefing when that still holds (otherwise one
fresh brief, its only LLM work: up to two attempts), downloads missing audio, and
writes `show.json` last, so an interrupted show is still held and a re-run finishes
it. It never delivers: a delivered show that clears prints
`re-deliver with: llama deliver <name>`.

    llama reapply <show>...                                   # named shows
    llama reapply --from-list predicted_list.json --dry-run   # first: writes nothing
    llama reapply --from-list pilot_list.json                 # then a 10-show pilot
    llama reapply --from-list predicted_list.json             # then the rest

1. Always dry-run first and read the summary: fresh briefs, downloads and their
   size.
2. Run the pilot, and compare each show's outcome and cost with the prediction.
   Only then run the full list.
3. Re-running the same list resumes where it stopped. A usage-limit pause prints
   the command to continue.
4. Afterwards re-run the harness. Any difference on a predicted clear is a defect.

A list is accepted only from the same commit and config that wrote it, and a show
edited since the harness ran is skipped.

| Option | Effect |
|---|---|
| `--allow-structure-change` | Also apply shows whose replay changes sets, segues or breaks (otherwise `skipped: structure changed`, retryable). Use it with `structure_changed_list.json` only after hand-checking each row |
| `--with-gather-llm` | Also re-process shows whose replay needs gather's own LLM calls (otherwise reported `needs-llm` and left untouched). Never research; a dry run never makes the calls |
| `--allow-download` | One named delivered show only: download audio when the station copy cannot be reused |
| `--seven-day-ceiling PCT` | List only: pause when the weekly meter passes this |
| `--stop-at-points N` | List only: stop once the 5-hour meter has moved N points in one window |

Outcomes worth knowing: `label-only` and `unchanged` mean nothing on air changes
(only `show.json` is written); `skipped: re-selection` means the replay would pick
another recording, which `reapply` never does: use `llama redo <show> --from select`.

## Running several jobs at once

Several `llama` processes can safely share one `~/.llama/` on one machine: start a
few `llama get` or profile runs in parallel, or fan them out from cron. If two runs
pick the same performance, one builds it and the others wait and reuse the result;
runs never wait for each other on shows they don't share. The workspace must be on
a local filesystem; a network-shared workspace is not supported. (`emcee run` is
different: one at a time per station. See [emcee.md](emcee.md#the-station-lock).)

## Troubleshooting: message → meaning → action

| You see | It means | Do |
|---|---|---|
| `shortlist ready — nothing processed.` (`get --plan`) | Session parked awaiting approval | `llama run approve <session-id>`, or `llama run rm <session-id>` to discard |
| `awaiting approval` / `incomplete` / `paused` (on `run list`) | A session is awaiting approval, lost shows, or is waiting out a usage limit | `llama run approve <id>` for the first, `llama run resume <id>` for the others |
| `needs-review, skipped: <show>` | Gate 2: a flag was set during first-time processing | `llama show <show>` to read the flags; `llama fix <show> --overrule` if a false alarm, or the matching `fix` flag if real, or `llama triage` interactively |
| `still held: <slug>` (from `redo`/`fix`/`triage`) | Gate 2: the show came back held after a re-run | Same as above |
| `skipping <show>: needs review (…)` (log line) | Same as above, with the flags inline | Same |
| `holding <show>: flagged during packaging (…)` | Package built but audio verification flagged it | `llama show <show>`; `llama fix <show> --overrule` if acceptable |
| `refusing to deliver <slug>: held for review — resolve with llama triage` | Delivering a held show | `llama triage`/`llama fix <slug> --overrule`, then `llama deliver` again — there is no delivery-time override |
| `FAILED <show>: …` | LLM/network failure mid-show | `llama run resume <session>` retries just the missing pieces; see `llm-failure.txt` |
| `'x' is ambiguous` + a list | Substring matched several shows/sessions | Use a longer substring or a full name from the list |
| `no show matches 'x'` / `no session matches 'x'` | Resolver found nothing | `llama status` / `llama run list` (or `llama status --by-run`) to see what exists |
| `no provenance.json in … - reprocess it via its run` | `redo` on a hand-built show with no provenance | Reprocess once via its session to write `provenance.json` |
| `No shows survived winnowing.` | Nothing passed dedup + mechanical floors + scoring | Broaden the query, lower floors, or check the library/history |
| `winnow: N candidates -> M after library+ledger -> K after mechanical` | Dedup + mechanical-floor progression | Informational; a big drop at the first arrow means most candidates are already on disk or in history |
| `winnow: N of M scored shows fell below the quality floor` | LLM scores under `min_quality_score` (default 6.0) were dropped | Expected while a pool is healthy; if it recurs and runs come back short, the well is drying — broaden criteria, or lower `--min-score` if you'd rather ship marginal shows |
| `no matching artists found on the LMA` | Artist-less query matched nothing in the index | Name an artist or broaden the style terms |
| `winnow: sampling N of M survivors for review fetch` | More candidates than the review-fetch budget; the best-evidenced are scored, bounded by `artist_cap`/`year_cap` | Fine for most runs; raise `[winnow] max_metadata_fetch` in config to score more |
