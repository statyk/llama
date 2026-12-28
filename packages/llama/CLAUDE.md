# llama

Commands, pipeline internals and domain rules for `llama` (`packages/llama/`). The repo overview is the root `CLAUDE.md`; campaign and replay tooling is `scripts/CLAUDE.md`.

## Commands

- Judge held shows: `llama adjudicate` (see `## Adjudicator`).
- Run (llama, acquisition): `llama get "..."`, `llama get --profile <name>`,
  `llama get` takes `--wait/--no-wait`, `--max-wait <dur>` and `--no-pacing`
  (also on `run approve`/`run resume`): when the claude_cli backend refuses
  because a usage window is exhausted, the run pauses at the show boundary
  rather than failing every remaining show — sleeping until the reset the
  refusal names, or checkpointing the session as `paused` when the wait
  exceeds `--max-wait` (default 6h). Resuming costs nothing for shows already
  packaged: stage-level `should_run` skips them.
  `llama artists "..."`, `llama status` (shows only, one row per show so it pipes — sessions
  needing attention are `llama run list`'s; `--by-run` for
  session rollups), `llama show <name>` (read-only), `llama pipeline`
  (static stage/state teaching command), `llama pacing` (read-only:
  the usage meters, the learned per-show cost, how many shows fit
  before the reset, and the verdict — `would proceed`, or
  `would pause: <reason>`), `llama triage` (interactive
  held-show walkthrough -- `[t] suggest titles`, offered only on a hold
  flagged "unresolved track titles", proposes a full set of titles from
  the setlist correspondence and writes them all on confirmation;
  `[i]nclude dropped`, offered only when the show has `excluded_files`,
  re-admits by x-handle or filename and shares `fix --include`'s
  operator-excluded routing via `_split_include_targets`; each edit is one
  unit like `fix`'s -- a failure prints `error: …` (no "updated" line: those print only after the unit succeeds), restores the show and
  returns to the same show's prompt -- except `changed by another command`, which re-captures the view, then re-resolves, and re-prints the show before its prompt, so a retry works -- and Ctrl-C ends the walkthrough after the
  restore), `llama
  fix <name> <edit-flags>` (overrides/hold editor, auto-redoes;
  `--suggest-titles` is the same title-proposal resolution, one
  invocation, one confirmation, refuses to combine with
  `--exclude`/`--unexclude`/`--include`). **One unit (2026-10-21):** `fix`, triage's edits and `redo` (single and batch, per show) each run as one unit under the show lock. `fix` and triage ask any prompts first with no lock held, then take the lock and refuse with `changed by another command; run it again` if `overrides.json`/`show.json` changed since (or `the show was removed`). `redo` shows nothing, so it reads the show once it holds the lock: it waits behind another writer rather than refusing, and refuses only a show removed meanwhile. Each unit snapshots every file outside `package/audio/` into `<show>/.txn/`, then does the work. Any exception, including Ctrl-C, restores those files byte-identical and removes new audio. A single `fix`/`redo` then exits 1 with the error. A stale `.txn/` (SIGKILL) is deleted, never restored, by the next unit. With no `show.json`, `fix` still accepts `--set-venue`/`--set-city`/`--set-date`, the three `--clear-*` flags (`--clear-title` by filename only) and filename `--exclude`/`--unexclude`; a positional `--set-title`/`--set-breaks`/`--set-encore`, `--suggest-titles` or a track-number `--clear-title` needs `show.json` (piece 4: a number means `show.json`'s numbering). Every other flag refuses and names `llama redo <show> --from gather`, which is also the repair for any show left part-way. `--no-run` validates nothing: a later redo that refuses the overrides rolls back and names the field.
  `llama redo <name> --from <stage>` (one unit, above),
  `llama deliver <name>` (refuses to overwrite an emcee-voiced destination
  unless `--replace-voiced`, which replaces the destination wholesale and
  discards its DJ script and audio, takes ONE named show and refuses with any batch
  selector (`--held`, `--state`, …); a selector batch refuses a voiced destination and
  names the by-name route; after a successful copy it **purges the library's
  `package/audio/*`** — only once `catalog.purge_package_audio` verifies the
  station copy holds every manifest track at the same size and as a different
  file (a hardlink or a `delivery_path` inside the library deletes nothing);
  a skipped or partial purge only warns. Every station file is written 0644
  (`_copy_readable`): library artifacts are 0600, and the playout host reads the
  station over NFS as another user. An overlay delivery renames fresh copies in
  (`_overlay_package`): over NFS, SMB-made files refuse a chmod. **A purged (delivered) show no longer re-downloads (bulk-apply, strict station reuse):** `llama redo <name> --from package`, `reapply` and any `fix`/`triage` auto-redo of a delivered show re-package by copying audio from the STATION copy (pairing by index + title + `source.identifier`, each file length-checked) and REFUSE rather than download: `<slug>: station copy does not pair: <detail>` / `<slug>: station copy unreadable: <detail>` (details `no copy pairs`, `a different recording`, `<file> has no metadata length`, `<file> failed its length check`, `no delivery_path in config`), then the hint `  if the station copy cannot be fixed: re-run this one show with --allow-download`. `--allow-download` (ONE named show only, on `reapply`/`redo`/`fix`; with a selector or list: `--allow-download takes one named show`) downloads whatever no copy pairs. `redo`/`fix`/triage check the station before any LLM spend, so with the station unreadable every such edit of a delivered show refuses up front (nothing spent, the unit rolls back), even one whose re-gather would end held: triage held delivered shows with the station mounted. A newly kept file the station never held downloads alone (per-show line `audio reused N, downloaded 1`). A redo `--from select` of a delivered show is not strict (it re-selects the recording). The verification also requires the station manifest's `tracks` to
  equal the library's (same-size files are not the same package: a retag
  keeps sizes) and flushes each station file to disk (`F_FULLFSYNC`) before
  the first delete. A voiced-destination refusal is checked BEFORE the gate,
  so a purged show is not sent to re-package only to be refused anyway.
  **Awaiting fix (bulk-apply):** a show whose LIBRARY campaign record is awaiting fix (an unreadable record included) is refused by `deliver`, by name and in every selector; a STATION copy carrying `awaiting_fix` whose library show has been processed is not refused but always replaced wholesale on delivery, which clears the mark: `refusing to deliver <slug>: awaiting fix (marked <marked_at>: <reason>)` then `  re-process it first: llama reapply <slug> --allow-structure-change` (` --with-gather-llm` appended when the slug is on the frozen needs-LLM list) or `  re-process it first: llama redo <slug> --from select`; a batch line ends `  (refused: awaiting fix)`. `llama deliver --fixed` is the selector for shows re-processed since their station copy was marked (always replaced wholesale, which clears the mark). On a voiced marked destination `--replace-voiced` refuses when the re-processed show equals the voiced copy: `refusing to replace <slug>: the re-processed show equals the voiced station copy; keep the voicing with: llama clear-mark <slug>`
  **Piece 4:** `_destination_is_voiced` treats only a missing manifest as unvoiced,
  and any other read error or a malformed manifest refuses that show (a batch
  preflight marks it refused and continues); an unvoiced destination whose track
  list differs from the package's is replaced wholesale (`_replace_destination`),
  so no old-numbered file survives beside the new manifest; `reapply`'s
  `re-deliver with` hint is suppressed for a voiced destination),
  `llama clear-mark <slug> [--accept-change]` (one named show; clears a VOICED station copy's `awaiting_fix` without re-delivery, printing `mark cleared; the voicing is kept`: refused unless the show's campaign record is processed after `marked_at`, it is not held, the library manifest's sha256 equals the record's, and the library and station manifests are equal as raw JSON on `source.identifier`, venue, city, date, the track list (filenames, durations), titles, set labels, segues and set breaks; `--accept-change` clears despite a difference, then the library keeps its audio; an emcee process running refuses; spec `docs/superpowers/specs/2026-10-25-bulk-apply-design.md`),
  `llama status --awaiting-fix` (selector: marked and not yet fixed; the status row carries an `awaiting-fix` mark),
  `llama rm <name>`, `llama suppress`/
  `llama unsuppress <performance-id>`, `llama run list/approve/resume/rm`
  (session namespace; a run that lost shows to a failure ends
  `incomplete`, not `complete`, so it stays on `run list`'s attention list
  — with the per-show reasons recorded in `session.json` — until a
  `run resume` finishes cleanly; `run list` prints those reasons indented
  under the session row, and `--no-flags` drops them for one line per
  session, like `status --no-flags`; a run another process is working shows as
  `running`, derived and never written). **`llama run resume --all`** is the
  unattended sweep (spec `docs/superpowers/specs/2026-10-21-download-retry-and-run-sweep-design.md`
  §6): one pass, then exit; a positional session plus `--all` is an error. Eligible:
  `paused` past its `resume_after` (or with none) and `incomplete`, either with no
  recorded failures or only `download`/`archive` ones; a run with no `session.json`
  reads `incomplete` and is eligible when its `request.json` has `auto: true` or no
  `auto` key. Skipped, one line each: `running`, `paused until HH:MM`, `awaiting
  approval`, `needs attention` (any `transport`/`llm`/`rate-limited`/`other`
  failure, so a loop never re-spends on a run that fails the same way every time;
  no `criteria.json` and no `request.json`; an `auto: false` request in ANY state,
  i.e. an interactive `get` that may have stopped before a prompt; a human-gated
  run — `request.json` records `human_gate` (the profile's, `false` for a query
  run) and a profile request written before that loads its profile, an unloadable
  one counting as gated; a malformed or non-string `updated_at`, skipped rather
  than crashing the sort — the sweep makes no human decisions, operator ruling
  2026-10-21); `complete` runs are not listed. Oldest
  `updated_at` first, one at a time, always `--auto`, **`--no-wait` by default**
  (unlike plain `run resume`: a usage pause checkpoints `paused` instead of napping
  inside the loop; `--max-wait`/`--no-pacing` pass through). A run that ends `paused`
  stops the sweep (the window is account-wide) and the rest print `not reached:
  <id>`. Per-run results: the run's state, `running` (turned live since the listing),
  `gone` (removed since), or `error: <msg>`; the summary lists each. Exit 0 only when
  every resumed run ended `complete` (`running`/`gone` don't count against it) or
  nothing was eligible (`nothing to resume`); else 1. **Crash marker:** an exception
  escaping a swept run (a non-zero `typer.Exit` included, as `exit <code>`) writes
  `incomplete` with one run-level failure `{show: null, kind: "other", error: <msg>}`
  while the run lock is still held; `run list` prints it under `(run)` and the next
  sweep skips the run as `needs attention`. `KeyboardInterrupt` stops the sweep and
  records nothing. Operator loop: `while true; do llama run resume --all; sleep 600;
  done`. `llama get`'s `no matching artists found` now marks the run `complete`. A
  run that cannot be locked prints `run <id> is in progress in another process` (or
  `run <id> no longer exists`) and exits 1. Shows/sessions are addressed by name or unique
  substring; paths still work. `llama config init` seeds a commented config
  of the baked-in defaults (config values replace defaults; nothing
  merges). **An unknown key in `config.toml` is now an ERROR, not a silent
  drop** (`extra="forbid"`, 2026-09-07): a typo'd knob used to parse to its
  default and leave the operator's edit with no effect and no message. It is
  set on a shared strict base because pydantic does NOT propagate
  `model_config` to nested models — on `Config` alone every section below it
  stays permissive, which is most of the value. Mapping KEYS stay free-form
  (task names under `[llm.*]`, backend names under `[llm.tiers.*]`); only
  their values are strict. `herder`'s `TaskConfig` is deliberately left
  permissive (cross-package blast radius), and so are the PERSISTED state
  artifacts — `Criteria`/`criteria.json`, `session.json`, `show.json`, the
  manifest — where permissiveness is load-bearing forward compatibility:
  strictness there would break `llama run resume` on run dirs written by a
  different version, which is the thing T6b exists to protect. emcee has the
  same treatment on its own six models via its own base (it must never import
  llama). No `voice`/`presenter` commands — that's emcee's job now.
- Run (held-backlog tooling; spec
  `docs/superpowers/specs/2026-10-19-held-backlog-guard-fixes-design.md`):
  `llama reapply <show>...` / `--from-list <list> [--dry-run]` re-processes shows in
  place in EVERY state (held, briefed, packaged, delivered; bulk-apply Task 9 built what piece 4 filed as spec 5.2) with exactly the replay harness's computation
  (`llama/reapply.py`, `llama.replay`): gather LLM-free from the cache (a stored
  alignment of `"llm"` is needs-llm), vet from the stored `vetting.json`
  extraction (none = needs-llm, nothing written), the stored briefing reused
  when `briefing_reusable` holds (else one fresh brief task of up to two
  attempts, its only LLM work), then package. **It holds the show lock from the
  still-held check through the last write and writes `show.json` LAST as the
  commit marker**: until then the show is still held, so a failure part-way
  leaves it on every held list and a re-run completes it. It never writes
  `reviews.json`/`provenance.json`/`research.md`/the ledger and **never
  delivers**: a delivered show that cleared prints `re-deliver with: llama
  deliver <name>` (piece 4: not for a voiced destination, and an unreadable one prints
  deliver's refusal instead). A held outcome whose replay changed shipped fields (and ran
  no brief) drops the now-stale briefing (`drop:brief`; `briefing.md` alone
  counts), so the eventual `fix --overrule` regenerates it rather than shipping
  it unchecked. A show whose replay is structure-changed is refused unless
  `--allow-structure-change` (names form and `--from-list` alike; the row is
  `skipped: structure changed`, retryable); the dry-run predicts that skip
  (`would: <slug> -> skipped: structure changed`; names form `-> dry-run:
  skipped: structure changed`) and counts no brief or download for it, and the
  `--from-list` dry-run's summary line counts `downloads` (incl. purged-audio
  re-downloads). `--from-list` takes a `predicted_list.json` and refuses it
  whole unless its `sha` equals `replay.code_identity()` and its
  `config_fingerprint` the running config's; **a `-dirty` identity is refused on
  either side**. A row whose `input_digests` changed since the harness ran is
  skipped. Batch state is `<root>/reapply/<sha256(list bytes)[:16]>/`
  (`list.json`, append-only `progress.jsonl`; outside `runs/`): re-running the
  same list resumes, skipping rows with `retryable: false`. Replay rows carry `junk_drops` (one dict per junk-title drop) and their `cascade` positions are remapped to the kept tracks. A pacing gate (list
  form only) runs before each show's lock; a pause or `RateLimited` prints the
  resume command; `STOP_AFTER_LLM_FAILURES = 3` consecutive LLM failures stop
  the batch. **The learned per-show EWMA cannot size this batch (spec
  "Re-processing cost"): the gate still pauses at a ceiling but cannot project a
  show's cost, so size waves from the pilot's `meter: 5h A% -> B%` lines, not
  `llama pacing`.**
  **Bulk-apply additions** (spec `docs/superpowers/specs/2026-10-25-bulk-apply-design.md`, plan `docs/superpowers/plans/2026-10-26-bulk-apply.md`): outcomes `label-only` (only `title_source`/`structure.alignment` changed: `show.json` only) and `unchanged` join the old ones, plus `skipped: processed` (the show's campaign record already holds a processed stamp) and `skipped: re-selection (llama redo <slug> --from select)` (the replay would pick another recording; reapply never re-selects). A delivered show re-uses the station copy's audio and refuses rather than downloads (strict station reuse, `deliver` bullet; `--allow-download`, one named show). A marked, unvoiced delivered show that comes out unchanged is still re-packaged so `deliver --fixed` can re-deliver it. `--with-gather-llm` also re-processes a show whose replay needs gather's own LLM touchpoints (`extract_setlist`, `align_structure`; never research; a dry run never calls them). List form only: `--seven-day-ceiling <pct>` (pause when the weekly meter passes it, overriding `[pacing] seven_day_ceiling`) and `--stop-at-points <n>` (stop once the 5-hour meter has moved n points in one window: a trial block; the printed resume line repeats it; reset instants within `herder.usage.RESET_JITTER_S` (120 s) count as one window, because `/usage` prints the same reset a minute early now and then, and `trial-report` applies the same rule). Every list batch takes a per-batch snapshot `<root>/reapply/<hash>/snapshot/` (undo: `bulk_apply.py restore`, plan Appendix B).
- `llama fix <show> --untitled` / triage `[u]`: offered only when EVERY track is
  `unresolved`; lists filenames, then ONE confirmation writes `Untitled (track
  N)` titles, `narration=vague`, `set_breaks=[]`, clears any
  `overrides.encore_after`, redoes from `gather`, overrules any remaining flag
  and continues from `brief`. It refuses every other edit flag. Route for a
  delivered all-`Track NN` tape (`eotoband-2007-10-09`): `llama redo <show>
  --from gather` (2b demotes the tags), `llama fix <show> --untitled`, `llama
  deliver <show>`.
- `notes.json` (written by gather, and by vet for 4a; `reapply` rewrites it):
  operator notes. **They never reach the briefing LLM** (`run_brief` passes the
  whole `show.json`, so a note there would); only `llama show` and triage read
  them, and each gather replaces the file.

## Architecture

- **Parallel-safe workspace:** multiple `llama` processes may run concurrently
  against one local `~/.llama/`. Coordination is advisory `fcntl.flock`
  (`packages/llama/src/llama/locks.py`) at two scopes — a short **ledger lock**
  (`ledger.jsonl.lock`) around every ledger mutation, and a long **per-show
  lock** (`shows/<slug>/.lock`) around `process_show` and every single-show
  mutator (`redo`/`fix`/`deliver`/`rm`). Locks auto-release on
  process death (no stale-lock reaping). Same-performance runs serialize
  (first builds, others wait and reuse); independent shows run fully in
  parallel. Readers (`show`/`status`/winnow dedup) never lock. All atomic
  writes use unique temp names. POSIX-only; non-POSIX degrades to no-op
  locking. **`emcee` does not share this flock scheme** — see
  `packages/emcee/CLAUDE.md`.
  **Station lock (shared with emcee):** emcee and llama share the station lock
  (`<delivered>/.lma-station.lock`, `llama/station_lock.py`), taken per show by
  `deliver` and `clear-mark` (and `bulk_apply` mark/unmark) inside the show lock,
  never across `_confirm_plan`'s prompt. A held lock refuses, naming the holder
  (a batch stops and lists the rest). Clear it with `emcee lock clear`. A delivery
  during an emcee run may need a retry after the current package.
  **Run lock (third scope, spec §4):** the commands that work a run — `get`,
  `run resume`, `run approve`, the run-level `redo --run <id> --from search|winnow`
  and `run rm` — take an exclusive flock on `runs/<id>/.lock` exactly once, at
  command entry, held to exit, **never inside `_execute`** (`locks.run_lock`). Lock
  order is **run ⊃ show ⊃ ledger**; `process_show` stays lock-free. A held lock means
  live: all but `get` try non-blocking and refuse. `get` on a dir it just created
  locks blocking (only a reader's probe can hold a fresh dir's lock, briefly);
  `get --name <existing>` refuses a live run. The helper never creates a missing run
  dir (`RunMissing`), and after acquiring checks the locked fd is still
  `run_dir/.lock` (inode and device) — that check is what stops a fresh `get` whose
  dir was removed under it from working an unlocked dir. `run rm` holds the lock
  through `rmtree`. Readers (`run list`, `status --by-run`, `--json`) probe with
  `run_is_live`: a non-blocking acquire released at once, no `O_CREAT`, and report
  `running`. **Rollout caveat:** a run started by a pre-v2.14 binary holds no lock and
  is invisible to the sweep; don't sweep while one is going. **Known limitations:**
  a lock attempt landing inside `run rm`'s `rmtree` recreates `.lock`, so `rm` fails
  and leaves a `.lock`-only dir, listed as needs attention (a second `run rm`
  removes it); a `run list` probe colliding with a resume starting that instant makes
  the resume refuse; the milliseconds between a fresh `get` creating its dir and
  locking it are unguarded against `run rm`. None of the remaining windows can
  produce two workers.
  **Download cap:** at most `download_slots.DOWNLOAD_SLOTS = 8` concurrent audio
  downloads per workspace, across processes, via flock slot files
  `<root>/.download-slots/0..7.lock` (non-blocking polls with jitter; one `waiting
  for a download slot` line per file; the slot is held for one attempt and released
  before any inter-attempt sleep; module constant, not config). **Known limitation:**
  not FIFO — with more than 8 downloading processes a waiter may wait until a
  holder's show finishes downloading.
- **`overrides.json`:** the one durable, app-edited per-show input —
  excluded source-track filenames, `narration` (`full`/`vague`), and
  metadata corrections (`venue`, `city`, `date`, `titles`: track#→forced
  title, `set_breaks`: track numbers a break falls after, numbered-sets-only,
  `encore_after`: track number past which every remaining track relabels
  "encore") — that survive every `redo`. `gather` drops excluded files (reason
  `operator-excluded`), forces `venue`/`city`/`date`/track titles/set
  breaks when their fields are set (bypassing structure alignment entirely
  for `set_breaks`/`encore_after`; `encore_after` must exceed every
  `set_breaks` entry), and `brief` reads `narration=vague` to write a
  briefing that names no songs and asserts no set structure (the LLM's own
  opinion of `narration` is never trusted — stamped from `overrides.json`
  after generation); `show.json` stays purely derived and is never itself
  hand-edited. **Piece 4:** `titles`, `set_breaks` and `encore_after` are STORED as
  filenames under the same key names (`{"<file>": "<title>"}`, `["<file>", ...]`,
  `"<file>"`); the "track#" wording above and the `fix`/triage flags are the
  OPERATOR syntax: a number means `show.json`'s numbering (what `show --tracks`
  shows), translated through `show.json` (see the piece-4 bullet). `llama show` is strictly read-only; `llama fix <show>
  <edit-flags>` (flag-driven, single show, auto-runs the correct redo) and
  `llama triage` (interactive walkthrough over held shows, default
  `--held`) are the only ways to edit it — `--exclude`/`--unexclude`
  (filename or track number, `--tracks` on `show` lists them) and
  `--set-venue`/`--set-city`/`--set-date`/`--set-title N=…`/`--set-breaks`/
  `--set-encore` (plus their `--clear-*` counterparts) all redo from
  `gather`, and a hold **self-clears** whenever the re-gather no longer
  reproduces the flag that caused it (gather recomputes
  `needs_review`/`review_flags` from scratch every run). `--exclude`/
  `--unexclude` are joined by **`--include xN|FILE`** (`overrides.include`),
  which re-admits a file the junk filter dropped and redoes from `gather`
  like the other two — applied inside
  `filter_files` after the junk arms and after duplicate-listing dedupe and the derivative dedupe (an included copy wins its group) but
  **before** play-order derivation, so the floor cannot move and order is
  derived over the final set (a re-admitted file with no track tag reverts
  the recording to filename order). A file in both lists is excluded; the
  CLI keeps the lists mutually exclusive so that never happens through it.
  `--include` on an `operator-excluded` row un-excludes instead. **Do not
  loosen the junk constants instead** — this override is why they stay put.
  A hold flagged "unresolved track titles" additionally gets **`--suggest-titles`**
  (`fix`) / **`[t] suggest titles`** (`triage`, same helper, offered only
  under that flag): both build a canonical setlist via
  `build_canonical(..., provider=None)` — deliberately **not** the same
  call `gather` itself makes: `run_gather` passes gather's real provider
  (`gather.py:616-618`), and `provider=None` is precisely what stops this
  CLI-side proposal path from ever firing the `extract_setlist` LLM
  fallback. The difference is benign, not weaker — an unrankable setlist
  yields an infeasible proposal rather than a silently worse one — and
  then render a per-track proposal table, for tracks the DP can propose
  for, via the correspondence DP (`llama/correspondence.py` —
  **proposal-only, never auto-adopted**; unanchored monotone
  correspondence measured 45-52% wrong, so a human confirmation is the
  only thing standing between a proposed title and adoption). **The DP is
  gated by an accountability guard that declines rather than renders**
  (`correspondence._unaccounted` / `_contradicts_forced_gaps`): each
  maximal run of still-`unresolved` tracks — the only adoptable ones —
  must be **count-forced between anchors**, exactly as `setlist-gap`
  requires, and the DP's own solution must not contradict a forced gap.
  Both checks are exact structural counts, never a margin/score/coverage
  threshold; they reuse `structure.anchor_spans`/`gap_span`/
  `unresolved_runs`, extracted from `adopt_gap_titles` so the silent rung
  and the confirmed one cannot drift apart on what an anchor is. What
  they do NOT share is the `_hygienic` veto — an operator reads this
  table — which is the command's whole residual value over `setlist-gap`.
  **Consequence, deliberate and load-bearing: a WHOLLY UNTAGGED tape is
  no longer proposable at all**, since nothing anchors the setlist to it.
  That is the population this feature was aimed at, and the M3 gate
  measured it 13-of-22 wrong via a uniform off-by-one with nothing in the
  table saying so. **A whole-tape count comparison cannot substitute for
  the per-run one**: `yondermountainstringband-2005-12-31` (declines) and
  `trampledbyturtles-2007-07-20` (renders, correctly) are both 24
  song-like tracks against 23 canonical items — measured, don't retry it.
  On
  confirmation, the proposed titles for still-`unresolved` tracks are
  written into `overrides.titles` at once (a filler row gets no proposal
  and stays `(unresolved - hand-edit)`; a track that already carries a
  title is never overwritten), then redo from `gather` like every other
  metadata edit. `--suggest-titles` refuses to combine with
  `--exclude`/`--unexclude`/`--include` in the same `fix` invocation (any
  of the three renumbers tracks before the proposal's numbering would
  apply), and an
  explicit `--set-title N="..."` on the same invocation always wins over
  the proposal for that track. On a multi-set show,
  `--set-encore` must be combined with `--set-breaks` to keep set labelling
  correct — the override path skips alignment entirely rather than layering
  on it, so `--set-encore` alone flattens every set into `"1"`. Any
  structure override (`--set-breaks` and/or `--set-encore`) takes that same
  path and loses every segue regardless — combining the flags fixes set
  labelling but does not bring segues back. The other
  two gate-2 resolutions: **accept-vague** (`fix
  --narration vague` → redo from `brief`, regenerating the briefing and
  package too, clears the hold immediately), and **overrule** (`fix
  --overrule` → redo from `package`, clears the hold without touching
  overrides).
- **`overrules` in `overrides.json`** (bulk-apply, spec "Overrules persist"): `Overrides.overrules: list[Overrule] = []`, each `{identifier, kind, subject, flag, source, at}` (`subject` a list of strings or null; `source` `fix`|`triage`|`untitled`|`backfill`; the optional `note` names the basis, mostly on backfill records). `fix --overrule`, triage's overrule and `fix --untitled` record every flag they clear; `overrules.flag_key` maps a flag to its kind and subject (first match wins, table in the plan's Contracts; `duration mismatch on …` is not overrulable). Gather/vet/brief then turn a flag matching a rule (same `identifier` = the show's `source.identifier`, same kind, equal subject; `titles` matches when the new unresolved set is a subset) into the operator note `overruled: <flag>` in `notes.json` instead of a hold; any non-matching flag still holds. A re-selection makes every record on the old identifier inert (never deleted). `source: backfill` records come from `bulk_apply.py backfill`. 2.18.0's `fix` drops the key, which is why the campaign installs the new release first.
- **App-managed instead of hand-edited:** `llama profile artists <name>`
  views a profile's pins, excludes and roster flags (marking `UNKNOWN:` any
  identifier missing from the index; with the index unavailable it prints them
  unmarked and says so) and edits them with `--set/--add/--remove`
  (pins), `--exclude/--unexclude`, `--fixed/--open`, `--similar/--no-similar`
  and `--similar-limit N`. Options apply in that order whatever the argv order,
  names echo as `name -> Title (identifier)`, repeats within one option echo
  `duplicate:`, `--remove`/`--unexclude` match a literal identifier in the list
  before resolving (so a stale `ts-` key can still be removed), and the whole
  edit is validated once on the FINAL state and saved once. A write rebuilds the
  profile through `Profile.model_validate` (never `model_copy(update=...)`, which
  skips validators) and changes only the fields named; any refusal (a flag-naming
  pre-check for similar/fixed without pins and pin/exclude overlap, else the
  validator's own message; a resolution error; a non-member `--remove`) writes
  nothing. A no-op (e.g. `--add` of an existing pin) does not rewrite the file.
  `profile add` takes `--exclude`, `--fixed`, `--similar` and refuses bad flag
  combinations before the interpret call. Comments and key order in a profile file
  are not preserved on save.
  Between this, `llama fix`/`llama triage`, and `overrides.json`,
  `config.toml` remains the only file this design expects a human to
  hand-edit — for llama. (emcee has its own equivalent: `emcee presenter
  add/list/show/remove` manages `presenters/<id>.toml`, and its
  `[assign]` config table is the one thing a human hand-edits there.)
- **Tier 1 held-backlog guards** (deterministic, no LLM; spec
  `docs/superpowers/specs/2026-10-19-held-backlog-guard-fixes-design.md` as
  amended by the plan's "Recorded at Checkpoint B-F" blocks,
  `docs/superpowers/plans/2026-10-19-held-backlog-tier1.md`; evidence:
  `docs/superpowers/2026-10-19-held-backlog-tier1-evidence.md`).
  Each removes false holds only where the harness can enumerate the
  effect, and **sits beside the protected predicate, never loosening it**
  (`is_real_title`, `_TRACK_NUM_PREFIX`, `_STRUCTURE_PREFIX` untouched).
  A show whose gather
  would reach an LLM call is needs-LLM and stays held. 1a: a blank jerrybase
  venue is no evidence. 1b: `venues_equivalent` folds spelling and
  `cities_compatible` is the shared city predicate (metro table fixed a
  priori). 1c: on a single-event date only, a same-city name difference ships
  the selected recording's venue and notes jerrybase's. 1d: gather holds
  `recordings of this date disagree on city` when the selected venue is not
  `venues_equivalent` to the vote's and the cities conflict (an operator
  venue/city override suppresses it); step 1 checks cities only for pairs 1b
  newly made equivalent (`_venues_equivalent_pre1b` is the frozen old rule). 2a:
  `accept_short_tags` adopts a still-`unresolved` short tag only when a parse
  that is not the selected recording's own description names the same item
  (cross-source or it does not count). 2b: `placeholders.py` demotes placeholder
  tags (`Track 01`, `tmp`, timestamps, filename residue, one string or the
  item's title on every track) to `unresolved` at the tag rung, never into the
  positional `setlist` rung; the real song `2:22` is a known false demotion. 2c:
  `_GLUED_NUM_PREFIX` strips a glued track number only under the
  `_ENUMERATED_MIN_FILES`/ `_ENUMERATED_MIN_COVERAGE` vote. 2d:
  `_JOINED_NUM_PREFIX` (`^\d{1,3}[-_](?=[^\d\s])`) strips a
  hyphen/underscore-joined track number (`01-Hell In A Bucket`, `01_Song`) under
  the same vote, once, note `stripped joined track number:`; a `7-Up`-style
  title on an enumerated tape is an accepted loss like `100 Years`; `1.02 - `
  and `1-002` forms are not covered. 3a: `normalize_briefing` drops empty sets
  on generation and reuse. 3b: `known_song` is a superset of the old matcher
  (segue components, brief-local `E:` prefix, one trailing parenthetical; no
  fuzzy matching); the parts of a comma-merged title also count, ONLY when every
  top-level comma part ends in its own parenthetical (`Stay With Me (tease),
  Girl Named Sandoz (tease)`) -- a comma inside one title never splits. 3c:
  set-count and ordinal claims are ignored when qualified (`_NOT_SHOW_WIDE`),
  negated or scoped; both set-count regexes' `of` lookahead stops at the
  briefing-field newline, the vague branch's too (operator ruling 2026-10-20).
  4a: `right_show_gate` turns
  `unknown song` flags into a note at `RIGHT_SHOW_MIN_TAPE_FRACTION = 0.5`
  (stays 0.5) and `RIGHT_SHOW_MIN_ASSERTED = 4`, needs 2b and the show's own
  date, and reads date flags before 4b. 4b: an asserted date within
  `ADJACENT_DAY_WINDOW = 1` day of the show's own is context. 4c:
  `normalize_date` range-checks and reads a slash form day-first only when the
  swap is the valid one; `day_unknown_date` keeps a day-`00` date flagging. 4d:
  prompt wording, unmeasured offline; `reapply` never re-extracts, so it
  changes nothing in the backlog. 5a: `evidence_sets` counts numbered sets only,
  except `encore_lost` keeps the flag. 5c.1: a closer is not hard-flagged when
  only `is_filler` tracks follow it (`filler_tail_closers` makes it a note).
  5c.3: a leading-parenthetical fold is a fallback tier of closer matching.
  **5c.2 (numbered-set anchoring when only the encore closer is missing) was
  built, measured wrong on 5 structures and DROPPED at Checkpoint F: do not
  re-add it.**
  **Venue tie-break** (`gather.venue_tie_break`, spec `2026-10-21-held-backlog-small-fixes-design.md` slice B): on a tied grouping vote (raw strings, counted as `grouping._make_candidate` counts) the selected recording's own stripped venue ships, with `sel_city or vote_city`. It applies only when the two strings are `venues_equivalent` (measured 2026-10-21: 58 of 234 ties were not equivalent, e.g. "9:30 Club" vs "Nightclub", where the selected string was no better; those ship the vote, including ~20 unfolded spellings of one venue such as `1st`/`First Avenue`), never under an operator venue override, and only when its city is blank or `cities_compatible` with the vote's, and only in the arms that ship the vote unflagged: no event, unflagged 1a, and step 1 when the selected string passes step 1's full test. It never adds or removes a flag, `venue_source` stays `item`, and `provenance.json` is unchanged.
- **The taper's set/encore markers win** (held-backlog part 1, piece 2; spec `docs/superpowers/specs/2026-10-22-taper-set-markers-design.md`, plan `docs/superpowers/plans/2026-10-22-taper-set-markers.md`, acceptance `docs/superpowers/2026-10-22-taper-set-markers-evidence/acceptance.md`, SDD record `docs/superpowers/2026-10-22-taper-set-markers-sdd/`). `llama/taper.py` (`read_taper_structure` / `place_taper_structure` / `decide_taper`), called by `compute_gather` after step 1 and jerrybase anchoring, which stay the reference for every "was" note. It reads the selected recording's description, else its `notes` when the description has no marker at all (lineage lines place no boundary because they match no track); `parse_setlist` is untouched. Recognised, worded forms only: `Set 1-3`/`one-three`/`I-III`, the ordinals, `Disc N (Set M)`-style joins, a header plus a trailing `(duration|time)` annotation (Checkpoint A), the disc-and-set shapes (`Set 1 Disc 1`, `Disc/Set1`, `Disk 1: Set 1`, `CD1 Set 1`), inline mid-line `Set II:`/`E:`, and encore lines (`Encore`/`Encores`/`ENC`/`E`, `Encore 1:`). It asserts a structure only for two or three consecutive numbered sets, with or without an encore. **Whole-or-nothing:** the taper owns the whole structure with every boundary placed exactly (one track matches each side's boundary song, only filler between, no merged track across, no title repeated across the boundary; never a score or margin) or owns nothing and the show is computed as today. With no encore marker the last set runs to the end of the tape. Vetoes (each owns nothing; attributions in the spec): encore-like text, or an `_ENCORE_MARKER` track title, with no recognised encore marker; set-like text the reader does not recognise (llama-db, Checkpoint A2); ruling (d) keep today's encore (operator, Checkpoint A: no taper encore marker and step 1 has an encore after the last taper break); B4, a numbered step-1 break before the LATEST hit of set 1's first song within set 1's window (llama-db, acceptance defect, `stevekimockband-2000-03-31`); G1, no taper encore marker while today's path would reach the LLM branch (llama-db reading of (d)). **Ownership ships the taper's labels and skips `align_structure`;** jerrybase set-count and closer disagreements become operator notes (`notes.json`, never `conflicts`) and the `set breaks anchored from jerrybase` entry and `merge_conflicts` are dropped; segues and `matched` still come from step 1; the low-confidence flag is kept only when today's path would reach the LLM branch and align() coverage of the taper's items is also under the threshold. Fields: `StructureInfo.taper_owned` (persisted, permissive, absent on old dirs; `alignment` becomes `"taper"` only when the breaks differ from step 1 at song level, with a "was ..." note) and on `GatherResult` `taper_owned`, `taper` (the `TaperDecision`, None on the override path) and `step1_alignment`. **Replay relaxation:** a stored-`llm` show is replayable only when `gathered.taper_owned` (`replay.py`); any other stored-`llm` show stays needs-LLM. **Accepted limitations:** D1, on an owned show whose step 1 is in today's LLM branch the segues the LLM would have restored are lost (143 over 36 shows after G1, operator ruling (c)); an encore the taper did not mark folds into the last set without a hold because the jerrybase closer flag is a note (`furthur-2012-07-08`); an owned low-confidence hold on a correct structure (3 delivered shows); G1 costs `greenskybluegrass-2013-05-04` and `soulive-2001-12-15` a correct taper structure. Harness: `scripts/replay_holds.py run --strip-structure-overrides` replays override shows as if unoverridden (writes no apply lists); `compare` writes `taper_cleared.txt` and `taper_changes.txt` (tiers: songs moved, labels renamed, filler labels only, segues changed, provenance only, needs-llm not owned, unreplayable, stored-llm moved; keep the `segues changed` rows out of non-held re-processing); `scripts/taper_probe.py gate|forms|delta|score` is the read-only yield, form, delta and score probe.
- **Title hygiene** (held-backlog part 1, piece 3; spec `docs/superpowers/specs/2026-10-22-title-hygiene-design.md`, plan `docs/superpowers/plans/2026-10-23-title-hygiene.md`, acceptance `docs/superpowers/2026-10-22-title-hygiene-evidence/acceptance.md` (the (d) table and the measured bar), SDD record `docs/superpowers/2026-10-23-title-hygiene-sdd/`; Checkpoint A/B rulings: `orch-r1/checkpoint-a-rulings.md`, `orch-r2/checkpoint-b-rulings.md` there). Fills unnamed tracks from sources that earn trust and stops the positional rungs shipping junk or shifted titles. `compute_gather` is now two calls: `gather.title_inputs` (the prelude) and `gather.title_cascade` (tag layer through 2a, new slices at their places, each behind `enabled_slices`; `enabled=frozenset()` reproduces the pre-piece-3 title block exactly, gate 0 on 3983/3983 shows). New modules `desc_list.py` (readers, cleaning), `title_hygiene.py` (checks, D, S plan, slice 4), `lossless_titles.py` (C), `title_cosmetics.py` (slice 5); `title_hygiene.ENABLED_SLICES` is all five. **D (slice 2):** `title_source` `desc-position` (always tautological, in `structure.TAUTOLOGICAL_TITLE_SOURCES`; 13 characters fits the `show --tracks` column) fills `unresolved` tracks from the SELECTED recording's own description, by position, when an admissible list's entry count equals the kept track count; after setlist-gap, 2a and slice 4, before `align()`; never touches a resolved track or an override; may fill a 2b-demoted position. Reader (i) reads contiguous numbered blocks (a restart at 1 only after a recognised set/disc or encore header, R16); reader (ii) takes `parse_setlist` items only when every contributing raw line yields exactly one (may admit a list (i) rejected as non-contiguous, Checkpoint A (a)); (i) wins; neither reads a run-on line. **Slice 1, the gate** (`title_hygiene.judge`): check 1 (candidate hygiene after `desc_list` cleaning; never `is_junk_tag`), check 2 (no adjacent duplicate), check 3 (tape agreement, D only), written durations, the agreement check (`AGREEMENT_FLOOR`; not a shift detector). Header, annotation, filename, timestamp, over-length, first-entry `metadata_norms` and `is_junk_title` failures decline every fill that rung would make on the show; only slot placeholders, a later `metadata_norms` hit and a `Filler:` entry decline per track; checks 2 and 3, durations, agreement and the untagged checks are show-level. A declined track stays `unresolved` (the hold catches it); notes go to `notes.json`. New check-1 shapes apply to S and D only; setlist-gap and sibling-align keep `hygienic_title`. **S by canonical source, and Q1:** `plan_setlist_rung` (modes `none`, `today`, `chosen`, `untagged`, `deferred`, `gated`; read it) decides where the whole-tape `setlist` rung fires; with a `chosen` canonical and a count-matched list it is D's job. **Q1: S never fills a wholly untagged tape** (`title_hygiene.wholly_untagged`, under `siblings.MIN_ANCHORS` independent titles); D may, under `block_size_mismatch` and `sibling_disagreement` (inert without evidence). `INDEPENDENT_SOURCES` is a new set; `siblings.INDEPENDENT_TITLE_SOURCES` is unchanged and must never be extended. **C (slice 3):** per-track lossless titles from the same archive item at the TAG LAYER (`lossless_titles.apply_lossless`, before `resolve_titles`), only where `_recover_format_titles`' first gate excluded the item (recovery constants untouched), on the filename-stem bijection, stamped `sibling-format` per track. C1 fills a blank, placeholder or non-real, non-2a-shaped delivered tag with a real, hygienic lossless one that agrees with the same-position list entry or canonical item, or else when `MIN_ANCHORS` comparison stems agree and none disagrees; one target failing all three declines every C1 fill on the show. C2 replaces a real (or 2a-shaped) delivered tag only when the lossless one agrees with the ONE reference (list, else canonical) and the delivered one does not. Never taken: a wholly `[...]` lossless tag, one ending `:`, the delivered title plus only `@ ^ * #`. Show-level skip when two or more lossless tags match the reference at +-1 but not their own position. **C-1, the shifted delivered tag set** (Checkpoint B ruling 1): if two or more delivered real tags disagree with the reference at their own position but agree at +-1, AND at least 2 of those signature positions were themselves confirmed by C with a lossless tag (the 2026-10-23 narrowing, 3751735), C's confirmed changes stand and every other delivered real, non-filler tag not agreeing at its own position is demoted to blank, with the one note `lossless titles: shifted delivered tag set; unconfirmed tags demoted: tracks ...`; every later rung (sibling-align, setlist-gap, 2a, slice 4, D, deferred S) sees it as `unresolved`; it never touches an `overrides.titles` position (`_without_override_positions`). It demotes on `darkstarorchestra-2014-07-31` only (fresh-get view, #3; on the as-is view #3 is an operator override); the signature also holds on `lettuce-2002-07-13` and two `tedeschitrucksband` shows (2019-02-15, 2020-01-15), where every unconfirmed tag already agrees at its own position, so nothing is demoted. **Slice 4** (`title_hygiene.confirm_short_tags`): 2a's relaxation for a short real tag (`J`, `420`, `M80`) failing `is_real_title`: accepted when its core equals the WHOLE entry at the same position of the taper's count-matched list, an independent neighbour within `SHORT_TAG_WINDOW` agrees and none disagrees, a core of at least `STEM_SUBSTRING_MIN` characters is not a substring of the file stem, and 2a's `is_junk_tag`/`metadata_norms` veto still holds (`12.28.99`, `2:22` stay out); runs before D. **Slice 5** (`title_cosmetics.cosmetic_strip`): a pass on the FINAL titles of sources `tags`, `sibling-format`, `setlist`, `setlist-gap`, `desc-position`, `sibling-align`, after every flag and set label, before `Show` is built (leading `m:ss`, embedded `dNtN` stems, `.wav`/`.flac` tails, and per Checkpoint B ruling 5 a leading `<artist> - `, `Encore- ` and a trailing ` H2`; a strip that edits inside a bracket pair is declined, M-6). It never touches an `override` or `unresolved` track, **never strips `E: ` or set markers** (`S2:`, `set1:`) and never `4:20 Polka`, `8 Cylinders`, `1 Samuel 15:23`. **Q2, self-filled tapes ship:** when every song-like track is `desc-position` and D passed every check (`title_hygiene.is_self_filled`, `GatherResult.self_filled`), gather makes no `align_structure` call and raises no `low-confidence structure alignment` on the not-owned branch; a tape with ANY independent song-like title keeps today's coverage rule. The taper never owns a self-filled tape (`taper._counts`; pinned by a test). **Replay relaxation:** a stored-`llm` show is also replayable when `gathered.self_filled` (`replay.py`); `ShowReplay` gains `self_filled`, a `desc-position` count and the per-row `cascade` record (also on needs-LLM rows). **Fixed constants** (do not retune): `AGREEMENT_FLOOR` 0.5, `WRITTEN_DURATION_MIN_SHARE` 0.5, `WRITTEN_DURATION_TOL_SEC` 15, `WRITTEN_DURATION_TOL_FRAC` 0.10, `SHORT_CORE_LETTERS` 3, `SHORT_TAG_WINDOW` 2, `STEM_SUBSTRING_MIN` 2, `_DISC_INDEX`/`_SET_INDEX`, `desc_list._ENTRY_LEADER`; the 2c/2d vote constants, `siblings.MIN_ANCHORS`, `is_real_title`, `_TRACK_NUM_PREFIX`'s `\d{1,3}`, `_STRUCTURE_PREFIX` and `placeholders.py` are untouched. **Dropped at Checkpoint A:** nothing (ruling 1); P1 and P2 were fixed. Checkpoint B ruling 5 extended slice 5 (artist prefix, `Encore- `, ` H2`, M-6), D's cleaning (a leading `--> `, trailing `^`/`$`, a duration glued after `)`) and M-1 (`title_hygiene._LONE_MARKER`). Shipped C titles lose a trailing taper segue/footnote marker (Checkpoint A (h), `desc_list._TRAIL_MARKERS`). **Measured** (acceptance at `c49cdd1`, 3983 shows): holds cleared 7 as-is / 40 fresh-get, added 14 / 15, each in the (d) table; 0 of 900 changed tracks (fills, replacements and slice-5 strips) hand-checked wrong, zero shifted shows; slice 1 holds one good S show (`lotus-2010-06-10`). **Accepted limitations:** (C-1) an uncorroborated shifted delivered set (fewer than 2 C-confirmed signature positions) ships as tagged, as before the fix wave. (C2 and coverage) C2 raises no flag of its own; it moves alignment coverage both ways (measured: 1 hold added, 6 as-is / 9 fresh-get low-confidence holds removed). The one hold added, `kinggizzardandthelizardwizard-2022-10-22` (two right `(part one)` titles drop coverage 12/13 to 10/13, under 0.8), is an accepted cost (operator ruling 2026-10-23). GY!BE `12-28-99` (`godspeedyoublackemperor-2011-03-15`: tag and description agree, the file is mostly another piece). The untagged residual (an untagged tape with no disc structure, no tagged sibling and no written durations can hide a coincidental shift; the spec's sample had 0 such failures, gate R12 0 bad in 8 residual shows). `w/ ...` survives in a count-forced setlist-gap run. The anchor-span limitation on `fix --suggest-titles`/triage `[t]` (`structure.anchor_spans` treats `desc-position` as anchors). P3: 2 false agreement holds, GY!BE 2000-10-30/31 (setlist.fm aliases vs `12.28.99`). P4: `elliottsmith-1997-05-15`, a junk header-fragment tag drives agreement. (g) `rosehilldrive-2008-12-31` `07-8th Wonder` (`desc_list._ENTRY_LEADER` does not cut a leader followed by a digit). `deadandcompany-2016-07-15` ships a shifted-tag delivery (piece-5 class, untouched). Abbreviations shipping the taper's wording (`MRG` via C2, `newmastersounds-2009-06-06` #5; `O` via slice 4, `mymorningjacket-2006-06-04` #14; Checkpoint B ruling 6). Reader gaps that cost holds, not accuracy (a bare trailing `N` line read as a disc label, `lotus-2010-06-10`; a disc header carrying a duration, `railroadearth-2007-01-28`; Checkpoint B ruling 7). The `1 Samuel 15:23` trailing-time edge (R19 strips it; Checkpoint A ruled not to gate). `E: ` kept by slice 5. Delivered-tag conflicts piece 3 does not touch (`greenskybluegrass-2013-05-04` #11/#16). Harness: `scripts/replay_holds.py run --strip-title-overrides`/`--disable-slices` and `scripts/title_hygiene_probe.py` (`scripts/CLAUDE.md`).
- **Junk short-keep** (held-backlog part 1, piece 4; spec `docs/superpowers/specs/2026-10-23-junk-short-keep-design.md`, plan `docs/superpowers/plans/2026-10-24-junk-short-keep.md`, acceptance `docs/superpowers/2026-10-23-junk-short-keep-evidence/acceptance.md` (Checkpoints A-C and the operator's rulings verbatim), SDD record `docs/superpowers/2026-10-24-junk-short-keep-sdd/` (README, ledgers, `verdicts/`, `mutation.md`)). **The rule** is in the Domain gotchas (`junk._apply_short_rule`, `short_keep: bool = True` on `filter_files`, `False` reproducing v2.17.0). **Filename-valued overrides:** `Overrides` parses both forms (`titles: dict[str, str]`, `set_breaks: list[int | str] | None`, `encore_after: int | str | None`), and ONE resolver (`override_keys.resolve_positions`, called by `compute_gather`, so gather, redo, reapply and replay all pass through it) maps filenames onto the final kept list; it refuses with `LlamaError` a legacy (track-number) file (`overrides.json uses track-number keys; run the migration`), a mixed file, and a filename key whose file is not kept (one message names every such key). "Legacy" is v2.17.0's own pydantic lax-int test (`"7"`, `" 7"`, `"07"`, `"7_0"`, `true`, `2.0` are all legacy; a real filename has an extension), pinned against the vendored v2.17.0 model; that model rejects every migrated file with a `ValidationError`, so an old binary or sweep loop fails LOUDLY library-wide. **Writers** (`fix` flags, `--suggest-titles`, `--untitled`, triage) take track numbers meaning `show.json`'s numbering, translate through `show.json`, and refuse a legacy file before any prompt; their staleness check (one shared helper that returns gather's final kept list) refuses with `re-gather under the new rule first (llama redo <show> --from gather)` on any show the rule changed until it is re-gathered (so triage held shows AFTER the bulk apply); `fix --exclude` refuses up front on a file carrying a title, break or encore key and names the `--clear-*` flag; `--clear-title` also takes a filename and the three `--clear-*` flags skip the staleness check, so a dangling key is cleared with `fix`, never by hand; `set_breaks: []` (forced no breaks) is preserved exactly. **Briefing reuse** (`replay.briefing_reusable`): drops the `short_kept` files on both sides, keys each break by the last remaining file at or before it, and (Task 15a, operator ruling at Checkpoint B) refuses a stored briefing that mentions a RESTORED file by name or uses exclusion/absence wording (`_RESTORED_WORDING`, matched on punctuation-normalised copies, bounded negation windows; it only ever refuses MORE): measured 100% regeneration on today's library, because `run_brief` hands the LLM `excluded_files` and the briefing then claims the piece is absent. **Audio reuse** (`audio_reuse.py`, spec 5.4): re-packaging a show whose track list changed moves `package/audio/*` aside into `<show>/.audio-aside/` (put back on a failed unit, deleted on success), pairs the library and station copies to source files BY INDEX against the current `show.json` (same length, same title at every index, AND the manifest's `source.identifier` equal to `show.json`'s; file names repeat across archive items), and reuses a file only when `audio.read_duration` is within `DURATION_TOLERANCE_S` of the source's cached length (library before station); anything else downloads as before. It runs in `redo`, `fix`/triage auto-redos and `reapply`; reapply's path extended to packaged and delivered shows (spec 5.2) is now BUILT (bulk-apply; see the `reapply` bullet). **Deliver:** see the `deliver` bullet (selector refusal, unreadable destinations, a changed track list replaces). **Format choice and doubled derivatives** (FW1, operator rulings 2026-10-25): the winning format is the one with the greatest kept running time (Domain gotchas), and within it `_dedupe_derivatives` keeps at most one derivative per `original` across all kept files (dropped copies: reason `duplicate derivative`); `PREFER_VBR_DERIVATIVE = False` keeps the plain `X.mp3` (the newer file in 2017 of 2017 measured pairs), an `include`d copy wins its group, an `exclude`d copy is never the kept one, and in non-`_vbr` groups the copy named after its original wins (newest 23/23). **Do not flip it to `_vbr` without a duration tie-break first:** the truncated copy is the `_vbr` one in all 13 library / 48 cache duration-mismatched pairs. **Segue donor** (FW3, FW4; unfreezes `blend_segues`' pooling): when setlist.fm wins the canonical, the donor is ranked only among LMA parses carrying at least one segue; `_drop_dangling_segues` (G5) clears a donor item's segue followed by an entry that BEGINS with a `_FILLER` word (`_leads_with_filler`; `is_filler`/`_FILLER` untouched) or by nothing; and `donor_segues` takes a track's segue from the donor's own alignment by position wherever it matches (pooling is the fallback), adding a mark only when the track is not the last AND its SHIPPED set equals the next track's or its title ends in `>`/`->`, skipped when the LLM `align_structure` branch won. **Migration** (`scripts/rekey_overrides.py`, `REKEY_MIN_VERSION = "2.18.0"`; spec 4.3 and plan Appendices A-C are the runbooks): dry run (checks every show, prints each refusal with its v2.17.0 repair route) -> `--snapshot` (verified whole-library copy of everything outside `package/audio/`, `manifest.json` written last) -> install the new release -> `--apply` (per show under the show lock: byte-equal re-check against the snapshot, raw-JSON map of the three keys only, durable write, `rekey-applied.json`) -> post-migration self-check (`short_keep_probe.py repro`) -> restart the sweep loop; `--restore <snapshot-dir>` is the wholesale rollback (empties `package/audio/` first unless the snapshot's manifest is byte-equal, restores every file, deletes files written since, lists the reapply batches, runs created since and station destinations whose manifest changed since (re-delivered or re-voiced); it refuses while a show created after the snapshot exists, on a failing hash, and when `rekey-applied.json` names ANOTHER snapshot or cannot be read). **Process-check limitation:** `--snapshot`/`--apply`/`--restore` refuse while a `llama` process runs, but a sweep loop typed at an interactive prompt and sleeping between passes is INVISIBLE to the check (it prints a note): stop the loop by hand first. A show `--restore` lists as re-delivered only because emcee re-voiced its manifest in place (an mtime test) needs no `--replace-voiced`. **Accepted limitations and filed follow-ups** (full list: spec section 7 and the SDD README): an NFA/crowd-chant tag stays kept (operator, Checkpoint B; pinned by `test_a_not_fade_away_crowd_chant_is_kept_operator_ruling`); typo'd, pluralised or annotated crowd/tuning tags outside the library are kept; a destination with audio but no `manifest.json` still merges (operator, "Leave it"); `ratdog-2007-08-12` and `derektrucksband-2004-11-20` hold after losing positional titles; the 2 re-selections that orphan overrides (`gratefuldead-1970-05-06`, `gratefuldead-1985-11-10`) are fixed by hand after the bulk apply and the 20 GD re-selections re-gather at the apply; segue classes B (run-on chosen descriptions, `parse_setlist`'s merge) and C (`blend_segues` exact-title `Space`/`Jam`) are unfixed, as are the LLM `align_structure` branch (item 2 does not apply, and pooled marks still feed `correspondence._merge_legal` and the prompt), an in-track flow into a non-filler solo (`warrenzevon-1994-02-07` #15) and 4 real gains declined under a wrong shipped set label (upstream); a `_vbr` preference flip needs a duration tie-break; FW2 M2 (a both-excluded pair counted twice in a format's running time, latent). **The bulk apply of pieces 1-4 is the `scripts/bulk_apply.py` campaign (`scripts/CLAUDE.md`)** (needs the migration done, the self-check passed, apply lists built from `migration-post.json`; no e37f670 arm may run after the migration); the 28 voiced-minor shows stay out and refuse positional edits until re-gathered; the 37 voiced-severe shows re-deliver one named `deliver <slug> --replace-voiced` then `emcee voice <slug>` each, after `voiced-precheck`.
- **Artist rosters are additive** (spec `docs/superpowers/specs/2026-11-28-profile-roster-additive-design.md`):
  a profile's roster is (LLM-matched artists ∪ similar artists ∪ pinned `artists`)
  minus `exclude_artists`; pins are never dropped by the matcher or by the
  non-auto prune. `fixed_roster = true` restores the old pinned behaviour (the pins
  are the whole roster, no LLM matcher; requires pins). `similar_to_pinned = true`
  adds up to `similar_limit` (1-20, default 6) artists the `find_similar_artists`
  task (tier medium) judges similar to the pins; it requires pins and excludes
  `fixed_roster`. `Criteria` validates all of this (no duplicates, no pin/exclude
  overlap). `load_profile` refuses unknown keys, top level and `criteria.*`,
  except the legacy top-level `voice` key, which is still dropped silently.
  Excludes missing from the index print as `UNKNOWN:` in the run's roster echo and
  never fail the run.
- **Two modes:** one-off queries, and standing criteria profiles for recurring
  segments, deduped against the on-disk show library ∪ a `ledger.jsonl`
  history keyed by performance identity (artist + date + venue), not
  archive.org item id — winnow skips anything already in the library or
  logged played/rejected. A date carrying two performances (early/late show)
  splits at grouping time into one show per jerrybase event, keyed
  `collection/date/eN` (e1 = first show); single-event dates and dates with
  no jerrybase data are unchanged. There is deliberately NO ledger migration
  and NO legacy-id compatibility for pre-split `collection/date` rows — purge
  and re-run. Run names auto-unique: a same-day collision gets a `-2`/`-3`
  suffix instead of silently resuming the earlier run.
- **Taper's Section allowlist** (spec `docs/superpowers/specs/2026-11-09-taperssection-allowlist-design.md`, plan `docs/superpowers/plans/2026-11-09-taperssection-allowlist.md`; evidence in `docs/superpowers/2026-11-09-taperssection-evidence/`: `premises.md`, `lineage.md`, `scorer.md`, the hand labels): `[[taperssection.artists]]` in `config.toml` (strict model; the build never writes it) admits archive.org Taper's Section (`mediatype:audio`) artists with no LMA collection, beside the etree path. Entry: `name` (display name, the artist everywhere), `creators` (exact spellings after case/"The"/punctuation folding), `lineages` (any of `aud|sbd|matrix|fm|webcast`), optional `exclude` terms (anchored: identifier, title, `source`, description source lines, never prose), `jerrybase`, `setlistfm` (setlist.fm name override), `active_from`/`active_until`, `note` (a `note`-only edit does not change the replay fingerprint). Empty allowlist = today's LMA behaviour and prompts exactly. Code: `taperssection.py` (`Allowlist`, `for_candidate`, `display_label`), `ts_rules.py` (lineage classifier), `ts_measure.py`.
  - **Key and identity:** a `ts-` + `slugify(name)` key (`ts-phish`) flows as `Candidate.collection`; performance id `ts-phish/1997-11-22`, slug `ts-phish-1997-11-22`. **Renaming an entry changes its key and orphans its shows** (no migration); a pinned or stored `ts-` key that is not in the allowlist fails with a `LlamaError` naming it, and every ts-aware site fails closed on a missing allowlist (`Allowlist.for_candidate`), never running the LMA branch. Display sites (`_print_shortlist`, catalog fallbacks, `profile show`, search detail) print the entry's name via `display_label`; it never raises.
  - **Selection policy:** per recording, a lineage the entry forbids or an `exclude` hit is not a candidate; an `unknown` lineage under a restricted entry competes only when no classified allowed sibling remains. Checkpoint A rule (a): still-unknown lineage tapes hold (flag `unclassified lineage for <artist> (allowed: ...): <identifier>`, kind `lineage-unknown`, bar `never`, operator-only), and in-line `Source:`/`Lineage:`/`Transfer:` labels are read. A stored selection forbidden under the current entry is re-selected; gather raises "selected recording ... is forbidden ... re-select with redo --from select" on replay/redo paths. A pin to a forbidden recording raises.
  - **Winnow:** ts shows skip the review floor and are scored in separate batches by age-adjusted download percentile (downloads per day; recordings under `NO_EVIDENCE_AGE_DAYS = 75` give no percentile, so baseline 4, below the 6.0 floor). Shows with an upload made from 7 days before to 60 days after the gig form a separate fresh cohort ranked only against itself, when the artist has at least `MIN_FRESH_COHORT = 30` such shows (spec `docs/superpowers/specs/2026-12-23-ts-fresh-upload-cohort-design.md`); the sample for review fetch orders ts shows by that percentile. A single-date query skips `min_quality_score` for ts only. The ts download index (`TS_INDEX_TTL_DAYS = 7`) failing to build with no same-fingerprint cache raises (operator-confirmed R20). Checkpoint B: the scorer follows the percentile baseline (19/20 within +-0.5), so downloads-per-day is the effective Phish gate in phase 1 (`scorer.md`).
  - **Holds:** `possible misattribution:` (scorer verdict; bar `medium`, but `adjudicate.md` does not advertise it, so in practice these go to the operator); one misattribution overrule silences later misattribution flags on that show (no subject). Both verdicts ride `provenance.json` and replay's `compute_legs`, with `_FAMILIES` and `overrules` kinds.
  - **Known limitations (written down, not solved):** items are per-set for some artists (one performance may span several items), and **no hold catches a per-set item** (acceptance Step 4, offline: `phish1991-02-22.035119.carrboro.aud.set2.flac16`, the date's only aud item, ships set 2 alone with no flag; the structure guard needs 150 min, and only a research `N sets but structure has 1` claim or an unrelated low-confidence parse holds one, as on `phish1990-01-29...aud.set2`; written down, no new mechanism); an artist later gaining an LMA collection would key differently and could duplicate shows; a source line naming no class and no microphone stays unknown; the newest tour is deferred by the 75-day rule; discovery can hand ts artists to `jam`/`dead-family` profiles by design.

## LLM pacing

The provider layer and the usage-limit classification are in `packages/herder/CLAUDE.md`.

- **Pacing has two halves.** *Reactive* (phase 1): the refusal (`packages/herder/CLAUDE.md`) pauses the
  run. *Proactive* (phase 2): a live meter read decides, BEFORE spending
  anything, whether the window can finish the next unit of work. The meter is
  `claude -p "/usage"` via `herder.usage` — a live `GET /api/oauth/usage`, zero
  tokens, NOT an inference call, so it is affordable at every show boundary;
  `~/.claude.json`'s cached utilization is deliberately not read (it was
  measured serving an already-expired window). The meter subprocess gets
  `stdin=DEVNULL`: a headless `claude -p` reads a non-tty stdin as prompt
  input, and an inherited one swallowed an operator's `while read` loop. What a show costs is learned
  from the meter across show boundaries and persisted as an EWMA in
  `pacing-state.json` (`llama.pacing_state`) — **a show records a boundary only if
  an LLM provider was invoked during its `process_show` call**, so a resume that
  merely re-downloads and re-packages (the sweep's population) cannot fold
  near-zero deltas into the EWMA — and `pacing.decide()` turns a
  reading plus that estimate into `Proceed` or `PauseUntil`. Gates sit at the
  top of `_execute` (pre-flight, before the opening burst), before each
  show's lock, and — since T6b — ahead of `run_interpret` at both of its
  in-run call sites (`_get_query`, and `run resume`'s criteria-less
  re-interpret branch). `llama pacing` prints the same picture read-only. `--no-pacing`
  opts out of both halves; a failed meter read degrades to the reactive
  backstop alone and says so.
  **Three boundaries on what that pause guarantee covers, all confirmed in
  review:** **(a) it is `claude_cli`-specific.**
  `packages/herder/src/herder/openrouter.py:37` raises a plain `HerderError` on
  any non-200 response, so an HTTP 429 on the `openrouter` backend is still
  retried three times by `_with_transport_retry` like any other transient
  failure and then fails the show — nothing recognizes an openrouter response
  as a usage-window exhaustion, and `openrouter.py` was deliberately left
  untouched. **(b) `_execute`'s run-level catch covers three stages, not four —
  and `run_interpret`, the fourth, has a catch of its own.** Phase 2
  closed phase 1's per-show-only gap: `cli._execute` wraps `run_discover`,
  `run_search` and `run_winnow` in an `except RateLimited` arm — which must
  stay above any `except HerderError`, since it subclasses it — that
  checkpoints the session `paused` with a `resume_after` instead of exiting 1.
  The resume is recoverable but not cheap: those stages gate on `should_run` at
  WHOLE-STAGE granularity, so the interrupted one re-runs from the top. That
  arm does **not** cover `run_interpret`, which runs outside `_execute`
  entirely. **`interpret` and `discover` are DIFFERENT stages and both exist** —
  the phrase `interpret (run_discover)`, inherited from phase 1's spec, conflated
  them and is the origin of every muddle about what this catch covers; read the
  call sites, not the phrase (`_PIPELINE_RUN_STAGES` is a third, different
  triple that excludes `discover`). **T6b is BUILT**, and `run_interpret` is
  covered by `cli._interpret_with_pause` instead: the pre-flight gate runs
  BEFORE interpret is paid for, and a refusal on the call itself parks the
  session `paused` rather than exiting 1. Both halves apply at both in-run
  call sites — `_get_query` and `run resume`'s criteria-less re-interpret
  branch — because a resume that died on a limit would be the same defect on
  the one command that exists to recover from it, and an account-wide meter
  reading that passed can still be followed by a refusal. What made the
  checkpoint worth writing is the resumability design, not the catch:
  `run_interpret` writes `criteria.json` only on success, so `_get_query`
  persists the raw query and the flags stamped onto criteria as
  `runs/<id>/request.json` at run-claim time, before any LLM call, and
  `run resume` re-interprets from it whenever a session has a request but no
  criteria (`iter_sessions` reads that request too, so a run parked at
  interpret still lists its query).
  **`request.json` is a MODE-AGNOSTIC invocation record (2026-09-07), and
  `--plan` survives a pause in both modes.** It carries an explicit
  `mode: "query"|"profile"` — never inferred from which of `query`/`profile`
  is set, since a reader that infers eventually meets a run where both or
  neither is populated and picks silently — and a MISSING `mode` reads as
  `"query"`, because every artifact written before the field existed was one
  by construction. `_get_profile` writes the record too; without it a
  `--plan` profile run parked by the run-level catch resumed with
  `plan=False` and performed a full acquisition, from the recovery path the
  CLI itself prints, and profiles are the unattended recurring path.
  `run resume` replays the persisted `plan` as
  `bool(req.get("plan")) and not ws.shortlist.exists()`: `--plan` means "stop
  AT the shortlist", so the directive is SATISFIED once one exists — replaying
  it unconditionally is worse than dropping it, because the artifact carries
  `plan: true` for the life of the run and every later resume would re-park
  the session forever, including the one `run approve` recommends.
  **Five readers, not three** (`run_resume`, `_interpret_with_pause`,
  `iter_sessions`, `_by_run_rollup`, and `sessions.sweep_verdict` for `run
  resume --all`, which reads `auto` and `human_gate`); `_by_run_rollup` was
  missed twice in two consecutive features, so check every one when adding a
  key or a reader, and keep a missing key readable (old run dirs). The three SWEEP
  readers go through `sessions.read_request()`, which treats an unreadable or
  non-object file as "no request" so one bad file cannot blind the whole
  triage listing — **`run_resume`'s two reads deliberately do NOT**, because
  there a malformed request must fail loudly rather than silently resume with
  `plan=False`. That asymmetry is pinned by a test asserting the exception
  TYPE (rerouting still exits non-zero, via a downstream `KeyError`), because
  `read_request`'s docstring names the sweep call sites and "unify the
  readers" is the signposted next cleanup. `--no-pacing` restores the pre-pacing
  behaviour here as it does at every other site, though what that MEANS
  differs per site and only two of them literally re-raise: this catch and
  `_execute`'s run-level one do, the per-show loop records a per-show
  failure instead, and the pre-flight gate simply never reads a meter (a
  missing reading proceeds). Note `profile add`
  DOES call `run_interpret`, against a scratch workspace with no session to
  park — so **that one call site still exits 1**, and it is the only
  `run_interpret` call the pause guarantee does not reach; it is `llama get
  --profile`, which reads stored criteria, that never calls it at all.
  **(c) all four pause sites honour
  `--wait`** — the pre-flight gate, the reactive run-level catch above, the
  interpret catch, and the per-show
  loop, through one shared `_render_pause`. This was T7b and is BUILT; the
  asymmetry that preceded it (run-level sites checkpointing even when the wait
  fit inside `--max-wait`, so `llama get --wait` shortly before a reset exited
  having done nothing) is gone. Two things about the run-level sites remain
  worth knowing: after a nap they **re-decide** rather than proceed — the
  pre-flight re-reads the meter, the catch re-runs the stages — because the
  meter is account-wide and the reset may have moved; and they sleep **at most
  once**, since nothing can change between naps at a site where no work has
  completed. That guard is load-bearing rather than tidy: a `when` already in
  the past makes `sleep_until` return without sleeping, so without it the
  second pause is a HOT spin, not a nap — and no sleep-budget guard in a test
  can see it (it hangs rather than failing).

## Structure and setlist evidence

- Set/segue structure is performance-level: gather builds
  a canonical setlist from every recording's description plus setlist.fm
  (optional, key via `SETLISTFM_API_KEY` or `[setlistfm] api_key`; absent key
  = best-effort LMA-only) and aligns it onto the chosen recording's tracks
  (`structure.py`), falling back to the `align_structure` LLM touchpoint for
  messy alignments. Structure evidence for the Garcia universe also comes from
  a vendored, offline jerrybase-derived dataset
  (`packages/llama/src/llama/data/set_breaks.csv`, GPL-3.0 from deadstream; refresh via
  `scripts/refresh_jerrybase.py`): gather uses it after alignment as a
  tripwire (multi-event dates, venue mismatch, contradicted set breaks, wrong
  set count) and a deterministic break-anchoring corrector, never as a setlist
  source (`[jerrybase] enabled`, default on). **Anchoring runs on its own
  evidence and wins whenever it resolves** — it is not gated on
  `align_coverage_threshold`, which now only triggers the LLM realignment
  fallback and the low-confidence flag. Closers match merged tracks on their
  last component and tolerate `&`/`and` and dropped subtitles; a repeated
  closer resolves to its latest occurrence before the next set's closer; a
  trailing encore jerrybase has no row for is preserved, not absorbed. The
  closer tripwire only speaks when anchoring declines. Design:
  `docs/superpowers/specs/2026-08-01-jerrybase-anchoring-design.md`.
  **`align()` matches fuzzily, at the matching layer only**: it normalizes both
  the track and the setlist item at compare time via `fuzzy_norm_title`
  (bypassing the precomputed `SetlistItem.normalized`), folding `&`→`and`, and
  curly apostrophes (`’`/`‘`) to `'` (`structure.fold_curly_apostrophes`, also
  applied by vet_research's and brief's song matchers on both sides),
  tolerating dropped subtitles, matching merged tracks as consecutive runs, and
  dropping credit-only parentheticals. **`songs.normalize_song` and
  `DEFAULT_ALIASES` are deliberately NOT part of this** — folding there would
  also move `grouping`/`vet_research`/`brief`/`setlistfm`, two of which generate
  holds, so don't "simplify" it down a layer. Dead-canon shorthand
  (`songs.GD_SHORTHAND`: `scarlet`→`scarlet begonias`, `chinacat`, …) is
  **gated on artist family** — `jerrybase.is_family_artist`, derived from the
  vendored CSV's own artist keys plus a small extras set — because `scarlet`,
  `help`, `dew`, `eyes` and `saint` are ordinary English words off-family; the
  jerrybase closer path applies it ungated since an event only exists for
  artists in the dataset. `structure._NEVER_EQUAL` blocklists subphrase pairs
  that are genuinely different songs (`It's All Over Now` vs `… Baby Blue`).
  Design: `docs/superpowers/specs/2026-08-01-fuzzy-title-matching-design.md`.
  **`align()`'s lookahead window defaults to 8** (raised from 3), paired with a
  **tail-exhaustion guard** — `structure._tail_guard_declines`, constants
  `TAIL_GUARD_ITEMS=3` / `TRACKS_REMAINING=3` / `MAX_SKIP=6`. `j` advances only
  on a match, so without the guard one far-ahead match can consume the last
  canonical item, exhaust the two-pointer walk and mislabel a show's whole
  tail. The guard declines a hit landing in the final few items while many
  tracks remain unprocessed. **`MAX_SKIP >= lookahead` makes the guard
  structurally unreachable** — that is why it is inert at the old default of 3,
  and `test_align_default_lookahead_is_8` deliberately pins the shipped value
  (reverting it fails that test plus one gather fixture). `TRACKS_REMAINING` is
  measured INERT on both corpora and kept anyway: it is the only thing
  protecting a legitimate tail match on a short tape — do not "simplify" it
  away; its comment records the measurement. Evidence for the change lives in
  `docs/superpowers/2026-08-03-tail-guard-sanity-check.md` and
  `2026-08-04-tail-guard-family-sample.md`.
  **Known gap, filed not fixed:** coverage is matched-tracks over
  song-like-tracks and never inspects UNMATCHED ITEMS, so a partial recording
  can score ~1.0 while missing half the show; `select_recording`'s completeness
  is RELATIVE (best sibling), not absolute.
- **Segue restore** (`gather.restore_segues`, spec `docs/superpowers/specs/2026-11-07-segue-restore-design.md`): an add-only pass after `donor_segues`, on the final shipped set labels; it only ever turns a segue on, never off. Evidence E2, only where the alignment is `llm`: the segue the deterministic path would have shipped (`det_segues`). Evidence E3, on every path but `override`: a setlist.fm song whose `info` ends in an arrow (`setlistfm_marks`, `CanonicalBuild.setlistfm_marked`), matched to the track by its own `align()`. Skipped where the segue donor's own alignment matches the track and says no (the taper's description stands), where the title already ends in an arrow (it renders as a segue), on the last track, across a set break with no `>` of its own, and before a filler track. One `notes.json` line, `segues restored: track <n> '<title>' (<evidence>); ...`, never the structure `notes`. **Known limitation:** a setlist.fm mark lands as a segue into the next TRACK even where the tape skips the next song. Harness: `scripts/segue_restore_measure.py` (`scripts/CLAUDE.md`).
- Ten named touchpoints (one
  per file under `packages/llama/src/llama/prompts/` — `synthesize` is gone,
  emcee has its own separate `scriptwrite` prompt), each with a Pydantic
  output schema. LLM calls live only at stage boundaries — everything else
  is deterministic.

## Adjudicator

Spec `docs/superpowers/specs/2026-11-06-adjudicator-design.md`; code `llama/adjudicator/` (`bundle`, `verdict`, `gate`, `apply`, `record`, `runner`, `report`); prompt `prompts/adjudicate.md`; task `adjudicate`, tier `high`, overridable via `[llm.adjudicate]`.

- `llama adjudicate [<show>...] [--held|--state|--artist|--profile|--run] [--dry-run] [--force] [--accept [--yes]] [--no-pacing]`: judges held shows (the default selector) with one LLM call each, behind the pacing gate. A verdict the gate passes is applied in one `show_unit` (whole-show re-check, restored on any failure) and the show re-processed; anything else is stored as a proposal. A restored apply (any check failure, an exception or interrupt, or a pilot trial) also removes the ledger row its redo added (the `selected` row of the provenance run, removed only when no row of that key existed before the redo, compared parsed; another run's or status's row stays). This assumes the show dir is `shows/<slugify(pid)>`: a hand-renamed show dir (two locks for one pid) is outside the guarantee. `--dry-run` records verdicts and gate outcomes and applies nothing; `--accept` applies a stored proposal (no gate; `set_date`, `untitled`, `narration`, `rm`, `redo_research` stay propose-only everywhere).
- Pipeline step: a show that ends held is adjudicated after its lock is released, at `get`, `run approve`, `run resume` (via `_execute`) and `redo` (single and batch). `[adjudicate] enabled` (default true) sets it; `--adjudicate/--no-adjudicate` overrides per run. `fix`, `triage`, `reapply` and the adjudicator's own apply never adjudicate.
- A junk-title drop held for review (flag `junk-title drop held for review: ... file <filename>`, overrule kind `junk-drop` keyed on the filename, bar `never`) is operator-only; an `include` or `set_title` of a file dropped as `junk title` is propose-only (`REFUSED_INCLUDE_REASONS`, `_title_edit`).
- The gate is deterministic code in `gate.py`, with every constant there only: `SHORT_EDIT_MAX_S = 60.0`, `VERDICT_SUM_MAX_S = 120.0`, `SIBLING_TOL_S = 2.0`, `SIBLING_TOL_FRAC = 0.01`, `COVERAGE_ADDED_MAX_S = 60.0`, `SIBLING_COVERAGE_TOL_S = 60.0` (a boundary is inclusive on the passing side). Bars: short, long (filename stem as a whole token in a quote), title, structure, medium, switch (coverage re-checked after the re-gather), propose-only, never. Evidence kinds are the closed set `taper-description`, `original-tag`, `derivative-tag`, `sibling-tracks`, `setlistfm`, `jerrybase`, `review`; edits name files, never track numbers; overrules carry `source: "adjudicate"`.
- `<show>/adjudication.json` is the record (verdict, gate per edit, applied, result, model, digest). The digest (flags, track table, excluded rows, overrides without overrule timestamps, identifier; never research or briefing text) is the loop guard: a held show is judged again only when it moves. Adjudication is no stage, so `drop_stage_artifacts` never deletes it. A `RateLimited` leaves the record unchanged. A paid call that leaves no other record (the call failed, or the apply raised or hit a transient) writes a `failed` record (error in `result.error`; never in a dry run, and nothing when the show changed meanwhile): the pipeline hooks treat it as current, so `run resume --all`'s sweep does not pay for the same unchanged show again; `llama adjudicate` re-judges it without `--force`, and `--dry-run` may replace it. Triage prints `last adjudication failed: <error>` and offers no `[a]`. A failure before the call (show read, stale check, bundle, no provider, prompt render) costs nothing and writes nothing.
- Triage offers `[a]` to accept a stored proposal (shown == accepted, same predicate as `adjudicate --accept`). Each edit line shows what it writes (`set_title <file> -> "<title>"`, an include/exclude with the file's `(m:ss)` where known) and its `why:` line; a held_proposal's overrule also shows its confidence. `--accept` with nothing acceptable read decides the outcome itself and never calls the accept, so a record written meanwhile is not applied unseen; an accepted station-marked, processed show is listed under `eligible for llama deliver --fixed:` like an auto-applied one. `llama fix <show> --recording <id>` pins the recording (`overrides.json` `recording`; select honours it), `--clear-recording` removes the pin, `--clear-include <file|N>` removes an include entry.
- Sibling-coverage veto: a verdict with no `switch_recording` edit is propose-only while a considered recording keeps more than the current one, like with like: more selection.json `kept_tracks` than the current one's own entry, or, as a tie-break on EQUAL `kept_tracks` only (Shawn's ruling, 2026-11-07), more than 60 s more select-filtered metadata duration (`Bundle.sibling_kept_s` vs `Bundle.current_kept_s`); a sibling with fewer kept tracks never vetoes on duration; it fails closed (no selection.json `scores`, show.json/selection.json identifiers that disagree, or an entry, the current one's included, without a usable `kept_tracks`, vetoes). An operator pin on the current recording exempts the show from it: `overrides.recording_source` `operator` (`fix --recording`, an accepted switch) or absent (an older pin); an auto-applied switch writes `adjudicate` and stays subject to it; `--clear-recording` clears both keys.
- Placeholder veto: a `research-song` overrule is propose-only while any shipped title of the current show is a placeholder (`is_placeholder_title`, or blank, or `title_source` `unresolved`; `gate.is_placeholder_track`), even when the same verdict's `set_title` edits would replace them; and also while any title of the predicted post-verdict kept set is (an included file takes the verdict's `set_title` for it, else its cleaned metadata tag if `is_real_title`, else counts as a placeholder). On every verdict, an include whose predicted title is a placeholder is itself propose-only (`include ships a placeholder title (...)`), and apply's `whole_show_diff` fails (restores) any apply where an included file lands with a placeholder title (`is_placeholder_track`), set_title'd or not.
- Target validation (`gate.validate_targets`): a `set_title` or `structure` edit may target a current track or an excluded file the same verdict includes (include + set_title of one file is no conflict; two set_titles, include + exclude, exclude + set_title still are). Apply's `whole_show_diff` then checks the included file's title landed (`override`) and, when the structure names it, its set label (a consistency check only: the gate makes a structure edit naming an included file propose-only, since its position is not predicted). The bundle lists each distinct review flag once; repeated flag judgements that agree on verdict and confidence collapse to the first (`gate.first_judgements`, whose `why` the proposal and report show), ones differing in either are malformed (`judged twice with different verdicts or confidence`). vet itself can still emit a flag string twice (not changed).
- Limitation: an adjudicator overrule of a subject-less flag kind persists for that recording like an operator overrule, so a later change that makes the problem real is not re-flagged.
- **Rollout caveat:** a llama binary older than this release rewrites `overrides.json` through its own model and DROPS the new `recording` and `recording_source` keys (a pin is lost silently). Install the new binary before pinning, and never run an old one over a library holding pins.
- Tests: `packages/llama/tests/conftest.py`'s autouse fixture patches `cli._adjudicate_enabled` so no test adjudicates on the config default; only an explicit `--adjudicate` (or re-patching to `runner.hook_enabled`) does.
- Pilot: `scripts/adjudicate_pilot.py` (see `scripts/CLAUDE.md`) judges 30 stratified held shows per model, dry-run, before any full sweep.

## Domain gotchas

- archive.org items contain junk: `gd73-06-10.sbd.hollister.174.sbeok.shnf`
  (the canonical test fixture) includes a spam file `FOLLOW-ME @BYPIKENO.mp3`
  that would play on air if file lists were trusted. Filter to originals (or
  derivatives of originals) matching the item's dominant filename convention
  with plausible durations.
  **"Plausible duration" is RELATIVE to the tape, never absolute.** The floor is
  `junk.SHORT_FRACTION_OF_MEDIAN` (0.25) × that tape's own median track length,
  falling back to `MIN_PLAUSIBLE_SEC` (90 s) only below `MIN_MEDIAN_SAMPLE` (5)
  usable durations. The old absolute 90 s floor sat *above* the median track
  length of short-song bands and amputated them: `minutemen1983-03-09` has 38
  audio files matching a 38-song description one-for-one, 27 of them under 90 s,
  so llama kept 11 tracks, aligned at coverage **1.00**, and shipped a
  29%-complete show with **no review flag** — the tape was whole and the filter
  made it partial. The two-pass structure in `_keep_and_exclude` is load-bearing:
  the median is taken over files passing every OTHER junk arm, so an item padded
  with spam clips cannot drag the threshold down and license itself. The 0.25/90/5
  constants were measured over 2,030 cached items (see the comment above them) and
  are the same do-not-retune class as the tail-guard constants.
  **The floor is unchanged, but the short arm no longer drops by duration alone**
  (piece 4, spec `docs/superpowers/specs/2026-10-23-junk-short-keep-design.md`). A file
  whose ONLY drop reason is `implausibly short` is KEPT unless it trips the spam
  tripwire (`junk.short_is_spam`: URL, `www.`, a domain, `@name` in the filename stem
  or either tag; bare `follow`/`download`/`subscribe` in the stem only, `follow me/us`
  in a tag; reason `spam-shaped name or tag`), its cleaned tag is wholly junk
  (`junk.short_tag_is_junk`: tuning, silence, fades, crowd noise, broadcast and
  non-performance material, every part of the tag junk, so `intro/tuning` is kept), or
  its duration is zero. An UNTAGGED short file is kept only when interior (a kept file
  before and after it in play order); edge files and a wholly junk filename stem drop.
  A leaked timestamp or a placeholder (`tmp`, `Track 9`) counts as tagged. The kept
  files are `ordering["short_kept"]` and `Track.short_kept`, and
  `structure._songish_coverage` ignores them (`and not t.short_kept`), so a restored
  `Jam >` neither lowers nor raises coverage. The operator's 239 hand `include`s of
  short files are why none of this loosens the floor constants; an `include` of a file
  the rule now keeps re-admits nothing. `show --tracks` and triage `[i]` still read
  `implausibly short` for the files that stay dropped. **Edge labels (fix-2201):** a TAGGED short file before the first or after the last ORIGINAL kept file (never the tagged keeps) is also dropped when every part of its cleaned tag is a junk part or a spoken-word `junk.EDGE_LABEL` (intro, outro, announcements, MC, banter, stage talk, thank you, goodnight...; `short_tag_is_edge_label`); `Intro Jam`, `Intro > Song`, a tag ending in a segue arrow (`Intro >`, `Intro->`; operator ruling), at the LAST edge only a tag that STARTS with one (`-> Outro`, `>Outro`, `-->outro`; operator ruling, `LEADING_ARROW`; a trailing `-` or `~` such as `intro-` stays dropped) and a song name keep, with no duration cap on the drop, and an interior `Intro` keeps. A dropped label is no neighbour, so an UNTAGGED short file next to one loses that neighbour and can drop as an edge file. `JUNK_PART` also reads set-break wording (`setbreak`, `set-break`, `intermission`, `break`, `between sets`, `end of set (N)`) as junk everywhere.
- **Junk-title drop** (spec `docs/superpowers/specs/2026-11-13-junk-tag-drop-design.md`; rule in `junk_titles.py`, `junk.py` untouched): `compute_gather` drops a kept track on its FINAL title, after slice 5 and before the short-kept note, so every hold check above it (structure guard, closer tripwire, multi-event span, unresolved titles, low-confidence setlist) sees the pre-drop list and structure is not re-run (kept tracks keep their set labels). Rule A (every part `tuning`/`tune up`/`crowd`/`crowd noise`/`silence`) anywhere; B (intro words or A words) at the first track of the show or of a set; C (outro words or A words) at the last track; B and C judged on what A left. A trailing arrow on the final title (or, where slice 2a fired, on the raw tag: `CascadeRecord.short2a_arrowed`), a leading arrow on the last track and `overrides.include` keep. A drop is an `excluded_files` row (`reasons: ["junk title"]`, plus `title`, `set`, `after_track` = kept tracks before it); kept tracks re-index 1..n, a kept track before a dropped one loses its segue unless its title ends in an arrow, `set_breaks` is recomputed, and flags, `notes.json` notes and `structure.conflicts` are renumbered by `junk_titles.renumber_text` (a dropped track reads `dropped track`); `title_paths` keep kept positions only. Breaker: a drop meeting 2 of (> 360 s, > 5% of the show, > 1.0x median; pre-drop stats) still drops and holds the show with `junk-title drop held for review: ...`. Emptying the show adds `no playable tracks`. No drop, no change: `GatherResult.junk_drops == ()`, `kept_positions is None`, the result is today's. The staleness check (`staleness.stale_message`) and `--suggest-titles`' comparison compare `show.tracks` with `staleness.expected_track_files` (gather's `final_kept` names minus the `junk title` rows of `show.json` not in `overrides.include`), so a re-gathered show the rule changed is not stale and `fix --include <dropped file> --no-run` is. **Limitation:** set labels are not renumbered, so a middle numbered set made only of dropped tracks leaves a gap (`1`, `3`); fix it with one `llama fix --set-breaks`. An override title that is a vocabulary word drops too (the opt-out is `--include`), and the piece-4 short-kept "wholly junk" note no longer fires on a vocabulary title (that track is dropped first).
- **Junk-drop audio check** (spec `docs/superpowers/specs/2026-11-14-junk-drop-audio-check-design.md`; plan `docs/superpowers/plans/2026-11-14-junk-drop-audio-check.md`; code `llama/audio_check/`): `compute_gather` classifies every junk-title drop with a bundled YAMNet ONNX model (rule and `rule.VERSION` in `audio_check/rule.py`, constants fixed in code, never config) through `gather._audio_check`, and records the outcome on the drop's `excluded_files` row as `check` (`music` | `junk` | `unchecked`) plus `run_sec`/`frac` (and `check_error` only when unchecked); it never changes the kept track list and never reaches the manifest. A `music` outcome adds the hold flag `junk-title drop sounds like music: ... file <filename>` (`junk_titles.MUSIC_PREFIX`/`music_flag`), overrule kind `junk-music` keyed on the filename (a `junk-drop` overrule does not count; adjudicator bar `never`, so operator-only). Any failure is `unchecked`, never raised. **Verdict cache:** `<show>/audio-check.json` (`workspace.ShowWorkspace.audio_check`) is NOT a stage artifact (not in the stage artifact lists; `run_gather` and `audio-prepass` write it, under the show lock), and replay includes it in `input_digests`, so a pre-pass run after an arm invalidates the arm (`skipped: inputs changed`). Reads are pure JSON (no numpy). `cache.write_verdicts` overwrites a cache whose CONTENT is corrupt (bad JSON, wrong shape, not UTF-8) but an unreadable read (`OSError`: permission, transient SMB) raises `CacheReadError` and writes nothing, so a stored verdict never becomes `unchecked` through a bad read. Replay and `reapply` are cache-only (`ia=None`): a drop with no current-version verdict is `unchecked`, and `reapply` then returns the retryable `skipped: unchecked drop (<files>)` without writing anything (decided after the last recompute, before the `needs-llm` outcome; `--dry-run --with-gather-llm` predicts it from the drops seen before the recompute, which can change them). Online gather fetch-and-classifies and writes the cache (a write failure is a note, not a raise). Commands: `llama audio-prepass --out DIR [--arm A] [--from-skips PROGRESS] [--slug S ...]` fills the caches from the station copies ahead of the rollout arm (runbook: `docs/superpowers/plans/2026-11-14-junk-tag-drop.md` Appendix A, step 2a, and step 7 for the `skipped: unchecked drop` retry loop, its one home; population gate and labelled gate in `scripts/CLAUDE.md`); hidden `llama _audio-check FILE` prints `verdict=<music|junk> run=<n> frac=<f>` (exit 0) or `unchecked: <reason>` on stderr (exit 2) and is the build's smoke step and the labelled gate's probe. `llama status` prints `audio check: <n> show(s) with unchecked junk-title drops` on stderr.
- **Downloads fall back across archive.org servers** (`IAClient.download_file`,
  spec §1; constants module-level in `ia_client.py`, none in config). archive.org
  throttles each connection, so a struggling server is answered by switching, not by
  waiting. Candidates, in order: the redirect URL, then `https://<server><dir>/<file>`
  for each of the item's cached `workable_servers`, or `d1` then `d2` only when that
  list is missing or empty (de-duplicated; a `d1`/`d2` absent from a non-empty list
  is marked not workable). Metadata trouble degrades to fewer candidates or no size
  check, never a crash. Own timeouts (connect `DOWNLOAD_CONNECT_TIMEOUT_S` 10 s,
  stall `DOWNLOAD_STALL_TIMEOUT_S` 20 s; `_get` keeps the client's); there is **no
  total-time bound on a transfer** (normal rate is 50-100 KB/s). First pass: one
  attempt per candidate with a 1-4 s random sleep, never cut short; then repeat
  attempts over candidates whose last error was retryable, until a monotonic
  `DOWNLOAD_DEADLINE_S` (60 s) counted from the end of the first pass (slot wait
  excluded). Retryable: 5xx/429/408 and transport errors; other 4xx moves on but is
  not repeated; `Retry-After` is ignored. **Trickle switch:** throughput below
  `TRICKLE_FLOOR_BPS` (10 KB/s) over `TRICKLE_WINDOW_S` (30 s) abandons that
  candidate once per file, and the next asks `Range: bytes=<held>-`; only a `206`
  whose `Content-Range` starts at that offset (and total matches `size`) is
  appended, anything else (incl. `416`) discards the `.part` and restarts from byte
  0. Continuation needs an md5; with size alone the `.part` is discarded. A stale
  `.part` from a killed process is never continued. **Integrity is over the whole
  finished file, however many servers it came from:** md5 (else byte count equal to
  `size`) before the rename; a mismatch deletes the `.part`, moves on, and that copy
  is not tried again. Exhaustion raises `IADownloadError(IAError)` whose text keeps
  the `download of <filename>` prefix and names every URL tried. **Known
  limitations:** the last non-abandoned candidate is never abandoned, so a server
  dribbling just above the stall timeout holds its slot until it finishes; a file
  whose every copy fails the integrity check (removed or darked item, stale cached
  md5) fails as `download` on every sweep pass, so the sweep keeps listing it and
  exits 1 until cleared by hand.
- **Failure records carry `kind` and `at`** (`sessions.failure_record`, spec §3).
  `kind`, first match wins: `RateLimited` → `rate-limited` (recorded only under
  `--no-pacing`); `TaskFailed` → `llm`; herder `ResearchNotSupported` → `other`;
  any other `HerderError` → `transport`; `IADownloadError` → `download`; any other
  `IAError` → `archive`; else `other`. The order is load-bearing (several subclass
  `HerderError`). `at` is the UTC ISO time. The sweep re-spends only on `download`
  and `archive`. A per-show `LlamaError` (e.g. gather refusing the show's overrides) is a per-show failure of kind `other`, not a run abort. The records are persisted state and stay permissive: a legacy
  record without `kind` reads as `download` when `error` starts with `download of `,
  else `other` (`failure_kind`).
- Track filenames (`gd73-06-10d1t04.mp3`) don't carry song titles; disc/track
  numbering doesn't map to sets. Titles resolve via cascade: recovered-format
  tags → own tags → setlist parsed from the item description → **sibling
  recordings of the same performance (`sibling-align`)** → **setlist-gap** →
  unresolved, with `title_source` recording which fired. Never guess — flag
  unresolved.
  **`setlist-gap`** fills a run of unresolved tracks ONLY when it is
  count-forced (the gap's canonical-item count exactly equals its file count,
  so no shift can hide in it) and anchored by tracks that independently
  matched, plus per-title hygiene; trailing-edge runs are declined outright.
  Measured on 960 cached items it adopts ONCE, so treat it as a slow-burn
  asset: the candidate population (17 items) skews 16:1 toward non-Dead acts,
  where a taper tagging all but a couple of songs is common.
  **Both tautological rungs are excluded from alignment evidence.** A title
  taken from the canonical setlist IS that item's own text, so `align()`
  matching it back is circular — `structure.TAUTOLOGICAL_TITLE_SOURCES`
  (`setlist-gap`, `setlist`) is filtered out of `_songish_coverage`, and those
  tracks carry `matched=None`, not `True`. Without this a mis-adoption raises
  coverage and suppresses the very `low-confidence structure alignment` flag
  that would have caught it.
  **`sibling-align` (v2.4.0) replaced a positional rung, and the old one was
  dangerous.** It aligns the target's tracks against a **tagged sibling
  recording of the same performance** on the *duration sequence*
  (`packages/llama/src/llama/siblings.py`, pure; IO stays in `gather`),
  tolerating merges, splits and filler. The rung it replaced required the
  sibling's track count to equal the target's **exactly** and then transferred
  **by position** — so it declined usable donors, and when it did fire on a
  shifted sibling it shipped the whole tape rotated one song over (pinned by a
  backward mutation in `test_siblings.py`). Adoption is intersected with the
  **unresolved set at application time**, so a real tape tag is never
  overwritten.
  **Three-band anchor-reproduction guard**, of the target's own surviving tags
  ("anchors") that the alignment reproduces: **>= AUTO (0.80)** adopts
  automatically; **FLOOR (0.50) .. AUTO**, or fewer than **MIN_ANCHORS (2)**,
  routes to an operator proposal; **< FLOOR** declines with a show-note. The
  anchor-count clause is evaluated **first** — below `MIN_ANCHORS` the ratio is
  not a measurement, and `declined`'s error basis was never measured there.
  On top of the ratio sits **shape C+**: a run of fills is adopted only when
  agreeing anchors **bracket it on both sides** (`structure.gap_span`'s rule
  reused verbatim, not reimplemented) **and** the span is count-forced; an
  unbracketed run declines **alone** rather than sinking the pair.
  **C+ gates the automatic band and NEVER the proposal display** — applied to
  the renderer it shows a wholly untagged tape nothing, destroying the case the
  work exists for. Do not unify those paths.
  `sibling-align` is deliberately **NOT** in `TAUTOLOGICAL_TITLE_SOURCES`:
  another taper's text assigned by durations is cross-source evidence, not the
  item's own text. Operator-path adoptions land as `override`.
  **The four constants are do-not-retune** and cite
  `docs/superpowers/2026-09-02-sibling-transfer-evidence.md`, which also records
  the honest limits: C+ is **quantified-cost insurance, not measured
  necessity** (it blocks ~28.7 correct titles per error prevented, over a
  population 4x more error-prone), the automatic library yield is **1 track**,
  and the localised-slide class is **real at 136 pairs** but is selected away by
  donor ordering rather than caught by C+. Reviewer verdicts:
  `docs/superpowers/2026-09-02-phase-c-verdicts/`.
  **"Recovered-format tags" is `title_source="sibling-format"`** (the literal
  string a manifest carries), produced by `gather._recover_format_titles` via
  `titles.sibling_format_titles`. Its defining property, and the thing that
  makes it a *different* rung from the "sibling recordings" one four words
  later: the tags come from a **different-format copy of the SAME archive.org
  item** — the FLAC originals beside the MP3 derivatives — matched by a
  **filename-stem bijection** (anything less than a bijection declines rather
  than guessing by position). It is read straight out of cached item metadata:
  **no download, no tag parsing**. The "sibling" rung, by contrast, is a
  *different item* — another taper's recording of the same performance.
  Recovery fires only when the delivered format's `title_fraction` is
  **< 0.5** (`gather._RECOVER_BELOW`) and the other format's clears **>= 0.9**
  (`_RECOVER_SIBLING_ABOVE`). Those two are the values the spec's 166-item
  measurement was taken at and were **not** independently swept — changing
  them invalidates it, the same do-not-retune class as the tail guard's
  constants above. **Recovery is
  wholesale, not gap-filling**: when it fires, the delivered format's own
  tags are not consulted at all, and a recovered title that is still
  unusable falls through to the setlist/sibling cascade rather than back to
  the bad tags. `titles.clean_tag_titles` (the recording-level cleaner;
  `clean_tag_title` remains the per-string one) gates the
  leading-track-number strip on whether the *recording* looks enumerated
  (`>=3` numbered files and `>=80%` coverage) — the `\d{1,3}` bound in
  `titles._TRACK_NUM_PREFIX` is what protects `1952 Vincent Black Lightning`
  and a bare `2001`, and must never be widened to `\d+`. The gate's
  destructive mode — a real numeric title tagged without its own track number
  on an enumerated tape (`100 Years` → `Years`) — is an **accepted, ruled-on
  gap**, pinned by test not fixed; do not tighten the gate.
  `FORMAT_BY_AUDIO`'s values are ordered
  preference tuples, tried in order, never unioned (a
  union would keep every track of a both-formats item twice). The winner is
  the format whose **kept** files have the GREATEST TOTAL RUNNING TIME, the
  list's order breaking ties only (piece 4, operator ruling 2026-10-25; it
  replaced "the first format whose kept set is non-empty", which let a lone
  61 s `Flac` file beat a whole show in `24bit Flac`) — decided *after* junk
  filtering and both dedupes, because one corpus item's every `Flac` entry is
  junk while 15 clean tracks sit under `24bit Flac`; when no format survives
  filtering, the first with any audio at all is returned so `excluded` still
  says why. `filter_files(short_keep=False)` keeps v2.17.0's first-non-empty
  choice (only the overrides migration's consistency check passes it).
  `LOSSLESS_TITLE_FORMATS` is the broader, read-only set used for title
  recovery and deliberately includes `Shorten`, which is not a delivery
  format — measured load-bearing (sole lossless source for 209 of 2,095
  items in a decade-stratified `iacache` sample, not a rate over shows
  llama would select; the numbers and the sample's provenance caveat are
  in its comment), so don't "simplify" it away.
- Setlists in descriptions are convention, not schema; the parser must be
  defensive and report confidence, with an LLM extraction fallback.
  **`parse_setlist`'s items are NOT a reliable "was this song played" oracle,
  and its confidence does not tell you when they aren't.** Plenty of
  descriptions separate non-segued songs with nothing at all — `"Bertha &gt;
  Greatest Story Ever Told West L.A. Fadeaway C.C. Rider ... My Brother Esau"`
  — so only the `&gt;` chains and set markers can be split on; the parser
  merges the rest into one blob, drops it, and still reports
  `confidence="high"` (65 of 67 items in the 1984 GD corpus were "high").
  Anything asking *does this performance contain song X* must therefore match
  the **description text**, via `structure.contains_sequence`, never parsed
  items: on that corpus, of the 27 shows that played "My Brother Esau",
  item equality found **0**, item containment 8, and text containment 27.
  The 0 is not hypothetical — it shipped, as a populated
  `setlist_constraints` that silently emptied the shortlist.
  `contains_sequence` requires order but deliberately **not** adjacency:
  normalization leaves segue markers behind as tokens (`&gt;` → `and gt`), so
  genuinely adjacent songs are almost never adjacent in the normalized text.
  It is a matching-layer function and uses `fuzzy_norm_title` — the same
  `&`/`and` folding as `align()`, for the same reason, and `normalize_song`
  stays untouched (see the fuzzy-matching note above).
- Multiple recordings of the same performance are the norm; show-level merit
  (winnow) and recording-level quality (select-recording) are deliberately
  separate decisions.
- One archive date can hold two performances (early/late show). jerrybase
  `Nevents`/`ievent` is the ground truth; grouping partitions recordings by
  early/late text then description set-closer matching. A tape that spans the
  evening (`.../spans`) or resists assignment (`.../unassigned`) is held for
  review, never split or auto-shipped. gather re-checks the split and flags a
  per-event tape whose tracks actually span both events.
