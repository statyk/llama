# Documentation and Help-Text Revamp Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans. The operator chose this shape on 2027-01-01 to save usage, and it overrides the delegate-by-default rule: **one session writes everything inline; no orchestrator, no implementer subagents, no per-task reviews; one Opus review of the whole branch in Task 6.** Tick the checkboxes as you go.

**Usage:** the weekly meter was at 92% at 16:25 on Jan 1, resets Jan 2 at 6am, and an `emcee run` shares it. Run `claude -p "/usage" | sed -n '3,5p'` after each commit. At 97% weekly, commit, write where you stopped under "Progress" at the end of this file, and stop until the reset. Commit after each doc, not only each task.

**Goal:** A short README covering all four components, details in linked docs free of personal setup, and `llama`/`emcee` help that fits on a screen.

**Architecture:** Move first, then cut: the new docs receive the README's content before the README is rewritten, and help text shrinks only after its details have a home. A throwaway checker outside the repo verifies links, step citations and personal references; two permanent tests cap help length.

**Tech Stack:** Markdown, Python/typer, pytest, vitest (antenna).

**Spec:** `docs/superpowers/specs/2027-01-01-docs-revamp-design.md`. Read it first; its "Warnings that must survive" and exemption lists govern every task.

## Global Constraints

- Work only in `.claude/worktrees/docs-revamp`, with its own `.venv`. Do not push, merge or touch hugo.
- `docs/superpowers/` is off limits except this plan and its spec.
- No behavior changes. Output strings change only where they name hugo.
- Command help string: at most 80 words, options not counted. Option help: at most 20 words.
- Every "never", "do not", "before" or "only after" instruction in a source doc is kept, or listed in `moved.md` with the reason it went.
- Section and step numbers in `docs/playout-setup.md` do not change; no numbered step is cut.
- Real hostnames, paths and presenter specifics never appear in commit messages or handbacks.
- Placeholders: `<user>`, `<repo>`, `<station root>`, `<bucket>`, `<host>`, `<id>` for a presenter, `<show>` for a package, `com.example.mlx-audio` and `com.example.emcee-pieces` for launchd labels. Prose says "the playout host", and "the Mac running emcee" only where a Mac is required.
- Commits end with the session's `Co-Authored-By` line.
- Keep a running list in `$SCRATCH/moved.md`: each README section, then moved (where) or cut (why).

## Review Focus

- A reader with only a released binary, no checkout: `Details:` lines must be full GitHub URLs (Task 5 tests this).
- Square brackets in help, such as `[tts]`: rich reads them as markup and drops the text or crashes; keep the `\[` escapes (Task 5 renders every command).
- An operator mid-incident following "section 4 step 4" from the runbook: it must reach the same procedure as before (Task 3, checker).
- A newcomer on Linux following the quick start: no step may need a Mac, the author's folders or a presenter that does not exist (Task 4).
- An operator with config from before the trim: no key, default or strictness rule documented today may vanish from the docs (Tasks 1 and 2, `moved.md`).

---

### Task 1: Groundwork and `docs/llama.md`

**Files:**
- Create: `~/lma-radio-ops/station-notes.md` (outside the repo), `$SCRATCH/check_docs.py` (throwaway; `$SCRATCH` is the session's scratchpad folder)
- Rename: `docs/workflow.md` to `docs/llama.md`, then modify
- Delete: `docs/ux-review.md`

**Interfaces:**
- Produces: `python3 check_docs.py <repo>`, exit 0 when clean, else one line per problem. Checks, over `README.md`, `docs/*.md` and every `CLAUDE.md` outside `docs/superpowers/`: relative links and heading anchors resolve (GitHub slugs); each "section N step M" and "N.M step K" citation, in docs and in `antenna/`, `packages/` and `scripts/` source, names a numbered step that exists in `docs/playout-setup.md` (skip a citation preceded by "spec": it points elsewhere); no match for the personal terms, case-insensitive: whole word `hugo`, `shawn`, `/Users/`, `/Volumes/`, `lma-radio`, `roydemure`, `this Mac`, `~/tts-bakeoff`, and, as words with optional digits or suffix, `phil`, `phil_ex`, `monroe`, `kurt`, `troymcclure`, `billgraham`, `eotoband`, `themotet`, `warrenzevon`. (A hit that is a musician or an example query, not a presenter or a station show, goes on an allow list in the script with its reason.) `--personal-src` applies the personal terms to shipped source as well. Exempt: the spec's list, `LICENSE` files, package author metadata.
- Produces: `docs/llama.md` headings `Configuration`, `Exploring artists`, `Re-checking held shows`, and command sections for `deliver`, `clear-mark`, `adjudicate`, `audio-prepass`.

- [ ] **Step 1:** Create the worktree venv: `python3 -m venv .venv && ./.venv/bin/pip install -e packages/herder -e "packages/llama[dev]" -e packages/emcee -e "packages/transmitter[dev]"`. Check that `./.venv/bin/python -c "import llama; print(llama.__file__)"` prints a path inside the worktree. Run `./.venv/bin/python -m pytest -q` and record the baseline.
- [ ] **Step 2:** Write `station-notes.md` (mode 600): the real value behind each thing the docs will lose, grouped as playout host, Mac, station folder, Cloudflare, launchd jobs, presenters. Sources: `README.md`, `docs/playout-*.md`. No secrets, only where they live.
- [ ] **Step 3:** Write `check_docs.py`. Run it on the unchanged tree and keep the output as the baseline. It must report `hugo` in `docs/playout-setup.md` and no broken "section 4 step 4"; prove the step check works by running it on a copy in which that step is renumbered.
- [ ] **Step 4:** `git mv docs/workflow.md docs/llama.md` and `git rm docs/ux-review.md`. Merge in from the README: Setup config notes (including "values replace defaults"), the `get` and profile examples not already there, the held-show resolutions including `--untitled`, concurrency, the replay harness and `reapply`, artist search. Where both say the same thing, keep one. Replace its "Voicing packages" section with two sentences and a link to `docs/emcee.md`.
- [ ] **Step 5:** Write the missing command sections from `packages/llama/src/llama/cli.py` and `packages/llama/CLAUDE.md`. `deliver` must say that `--replace-voiced` discards the station's DJ script and audio, takes one show only, and that a failed `--keep-script` attempt counts as unvoiced.
- [ ] **Step 6:** Check every `llama` command and flag in the doc against `--help`. Commit.

### Task 2: `docs/emcee.md` and `docs/local-tts.md`

**Files:**
- Create: `docs/emcee.md`, `docs/local-tts.md`
- Modify: `docs/station-brief.md`

**Interfaces:**
- Consumes: the checker.
- Produces: `docs/emcee.md` headings `Setup`, `Bed files`, `Presenters`, `Assigning presenters to profiles`, `Voicing`, `Re-voicing with --keep-script`, `Reading emcee status`, `Moving shows between profiles`, `Pronunciations`, `Ad-hoc narration`, `The station lock`, `Running from an agent`; `docs/local-tts.md` headings `Installing the server`, `Calibrated models`, `Sampling`, `The server lock`, `Unloading and memory`, `Moving a presenter`, `Upgrading and rolling back`, `Announcement pieces`.

- [ ] **Step 1:** Write `docs/emcee.md` from the README's emcee section and the emcee command docstrings (`run`, `voice`, `say`, `retitle`, `move`, `status`), so Task 6 can cut them. Include the exact skip and refusal messages an operator would search for.
- [ ] **Step 2:** Write `docs/local-tts.md` from README "Local TTS on this Mac", "Higgs Audio v3 on air" and "Concert announcement pieces". Keep both plists, paste-as-is and valid XML: placeholder labels, and the station folder and presenter as shell variables set above the heredoc (`STATION_ROOT=...`, `PRESENTER=...`), not angle brackets. Keep the evidence-doc links. Present Qwen and Higgs as two supported models, not as a rollout.
- [ ] **Step 3:** Cut the pre-split upgrade section, the two named shows with profane titles (to `station-notes.md`) and the measurement narrative; keep each resulting rule in a line.
- [ ] **Step 4:** Merge README "Package format (v3)" into `docs/station-brief.md` where it adds anything, and make that file generic (it names a presenter).
- [ ] **Step 5:** Check every `emcee` flag and config key against `--help` and `emcee config init --stdout`. Commit.

### Task 3: Playout docs

**Files:**
- Modify: `docs/playout-setup.md`, `docs/playout-incident-runbook.md`

- [ ] **Step 1:** Save the numbered section and step list of `playout-setup.md` from before the edit.
- [ ] **Step 2:** Make both files generic per Global Constraints, by targeted replacement. Do not rewrite or re-trim the prose. Cut only what is plainly finished history, and no numbered step. 7.4, 7.5, 7.7 and every alert key stay whole.
- [ ] **Step 3:** Point its two launchd/README mentions at `docs/local-tts.md#announcement-pieces`.
- [ ] **Step 4:** Compare the numbered list with Step 1's: no number may name a different step. Run the checker: no broken citation and no personal term in these two files. Commit.

### Task 4: README, references and source mentions

**Files:**
- Modify: `README.md` (rewrite), `CLAUDE.md`, `packages/*/CLAUDE.md`, `antenna/CLAUDE.md`, `scripts/CLAUDE.md`
- Modify: comments and strings naming hugo or the author under `packages/*/src`, `packages/transmitter/systemd` and `antenna/src`, including `transmitter/service.py:589-592` and `antenna/src/clock.ts:347`
- Test: `packages/transmitter/tests_transmitter/test_service.py:584,624`, and any antenna test asserting a changed string

**Interfaces:**
- Consumes: the headings from Tasks 1 and 2.

- [ ] **Step 1:** Update the tests to expect `alerts     host: dead-clock` and `alerts     host: unreadable (...)`. Run them; expect FAIL. Change `service.py`; expect PASS.
- [ ] **Step 2:** Rewrite `README.md` in 120-150 lines: what it is (two or three sentences); a flow diagram from archive.org through llama, the delivered package, emcee, transmitter and antenna to the listener; a paragraph per component with its doc link; the one contract between them (the package on disk); quick start (install, `llama config init`, one `llama get`, `llama deliver`, `emcee config init`, `emcee run --dry-run`); release binaries and `SHA256SUMS`; a doc index covering every file in `docs/`; tests; license and vendored-data attribution. Mention `herder` as the shared LLM layer.
- [ ] **Step 3:** Repoint every README or `workflow.md` mention: `git grep -nE "workflow\.md|ux-review|README" -- . ':!docs/superpowers'`. Leave mentions of `data/README.md`.
- [ ] **Step 4:** Replace hugo and the author's name or paths in the `CLAUDE.md` files and shipped source ("the operator", "the playout host"). The command in `scripts/CLAUDE.md` with a `/Users/` path becomes `<repo>/...`.
- [ ] **Step 5:** Run `check_docs.py --personal-src`: clean. Run the Python suite, and `npm ci && npm test && npm run typecheck` in `antenna/`: both pass. Commit.

### Task 5: Help text

**Files:**
- Modify: `packages/llama/src/llama/cli.py` and the modules that register its commands; `packages/emcee/src/emcee/cli.py`
- Test: `packages/llama/tests/test_cli.py`, `packages/emcee/tests/test_cli_boundary.py`; wording in `test_keep_script.py:656` and `test_status_cmd.py:739` only if it changed

- [ ] **Step 1: Write the failing test** in both test files (each with its own `app`):

```python
def test_help_text_stays_short():
    import typer

    def walk(cmd, path=()):
        yield path, cmd
        for name, sub in getattr(cmd, "commands", {}).items():
            yield from walk(sub, path + (name,))

    long = []
    for path, cmd in walk(typer.main.get_command(app)):
        if (n := len((cmd.help or "").split())) > 80:
            long.append((path, n))
        for p in cmd.params:
            if (n := len((getattr(p, "help", None) or "").split())) > 20:
                long.append((path, p.name, n))
        if "docs/" in (cmd.help or ""):
            assert "https://github.com/statyk/llama/blob/main/docs/" in cmd.help, path
    assert long == []
```

Give emcee `test_every_command_help_renders` too, as in `packages/llama/tests/test_cli.py:70-79`, without its `suppress` assertion.

- [ ] **Step 2:** Run both. Expected: FAIL. llama lists `deliver`, `clear-mark`, `reapply`, `rm` and about a dozen options; emcee lists `run` (739), `voice` (413), `say` (364), `retitle`, `pieces`, `move` and several options.
- [ ] **Step 3:** Trim them, then read the remaining help once and cut what does not help choose or use the command. Add `Details: https://github.com/statyk/llama/blob/main/docs/llama.md` (`emcee.md`, or `local-tts.md` for `pieces`) where a doc says more. Confirm each cut fact is in the doc. Move a fact only maintainers need into a code comment, unless the component's `CLAUDE.md` has it.
- [ ] **Step 4:** Check the warnings that stay in help: `deliver` (`--replace-voiced` discards script and audio), `rm`, `redo`; `run` (prints a plan and asks; one run at a time; a failed re-voice leaves the show off the air), `voice` (the same failure warning), `lock clear` (only when the writer is gone).
- [ ] **Step 5:** Run both suites: PASS. Render `llama fix`, `llama deliver`, `emcee run`, `emcee voice` at `COLUMNS=100` and read them. Commit.

### Task 6: Final check

- [ ] **Step 1:** `check_docs.py --personal-src` is clean; the full Python suite and the antenna suite pass.
- [ ] **Step 2:** Try the README quick start with `HOME` and `EMCEE_ROOT` set to a fresh temporary folder (llama has no root variable; it always uses `~/.llama`). Run the two `config init` commands for real and everything else with `--help` only: `get` and `deliver` have no dry run.
- [ ] **Step 3:** One Opus reviewer over the whole branch, read-only, given the spec, `moved.md` and base commit `b67c487a`. Its main job: for every "never", "do not", "before" and "only after" instruction in the old `README.md`, `docs/workflow.md`, `docs/playout-*.md`, `docs/station-brief.md` and both CLIs' help, find it in the new docs or help, or in `moved.md`. Also: each item in the spec's warnings list, leftover personal details, and anything in the README a newcomer could not follow.
- [ ] **Step 4:** Fix what holds, rerun Step 1, commit, and hand the branch to the operator. Do not merge or push.

## Progress

Nothing started.
