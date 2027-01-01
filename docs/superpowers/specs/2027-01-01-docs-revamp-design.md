# Documentation and help-text revamp

## Why

The README is 1,075 lines, about 700 of them emcee detail, and it describes one
operator's machines. The repo is public. A stranger should learn in a few
minutes what the four components do and how they fit together, and an operator
should find the details in linked docs. `--help` has the same problem:
`emcee run --help` is 905 words.

**Review mode:** Opus. **Stakes:** documentation and help strings; every change
is recoverable from git. Two strict surfaces: (1) a warning about an
irreversible action must not get lost (list below); (2) nothing personal may be
added to the public repo.

## Goals

- README of about 120-150 lines covering llama, emcee, transmitter and antenna.
- Every fact an operator needs has one home, linked from the README.
- No public doc assumes the author's machines.
- Help that answers "what does this do, and which flag do I want" on one screen.

Non-goals: `docs/superpowers/` (untouched in this pass, including links into
it), rewriting git history, any behavior change, new features, the content of
the census, genre survey and `docs/releasing.md`.

Anti-goal: a shorter set of docs that lost something an operator needs.

## Approaches

1. **Short README plus one `docs/` folder** (picked).
2. One README per package. Rejected: emcee and transmitter setup cross packages
   (delivered folder, announcement pieces, the TTS server).

## Phase 1: docs

| File | Contents |
|---|---|
| `README.md` | What it is; flow diagram; a paragraph per component; quick start; doc index; tests; license and vendored-data attribution |
| `docs/llama.md` | `docs/workflow.md` renamed (`git mv`), plus the README's config notes, `reapply` and replay harness, and artist search |
| `docs/emcee.md` | Setup, bed files, presenters, assignment, voicing, `--keep-script`, status, moves, pronunciations, `say`, the station lock |
| `docs/local-tts.md` | The mlx-audio server, calibrated models and sampling, server lock and unloading, memory, moving a presenter and rolling back, `emcee pieces` and its scheduled job |
| `docs/playout-setup.md` | Same structure and **same section numbers** (the runbook, code and `CLAUDE.md` files cite them), made generic and trimmed |
| `docs/playout-incident-runbook.md` | Same structure and alert keys, made generic |
| `docs/station-brief.md` | The only description of the package format |
| `docs/ux-review.md` | Deleted: a finished one-off review |

**Make generic.** hugo becomes "the playout host"; "this Mac" becomes "the Mac
running emcee" where a Mac is really required (mlx-audio, launchd), otherwise
nothing. Real paths, hostnames, bucket names, launchd labels, presenter ids and
named shows become placeholders. Applies to the docs above, the `CLAUDE.md`
files, and comments and strings in shipped source. Left alone: tests, one-off
scripts, and values a deployment reads (`antenna/wrangler.jsonc`). Names that
are part of the product, such as `.lma-station.lock`, stay.

**Cut.** The pre-split upgrade notes, completed rollout steps, dated rulings and
measurements. Keep the rule a measurement supports, in one line, with a link to
its evidence doc when one exists.

**Private notes.** Real values removed from the docs that the operator still
needs (host, paths, labels, presenter specifics) go to
`~/lma-radio-ops/station-notes.md`, outside the repo.

**References.** Every link and "see README ..." mention in docs, `CLAUDE.md`
files, source and scripts points at the new home.

## Phase 2: help text

Scope: `llama` and `emcee`. transmitter's help is already short.

- Command help: one summary line, then at most a few lines on what the reader
  must know to use it. Limit 80 words.
- Option help: one phrase or sentence. Limit 20 words.
- A command whose details live in a doc ends with `Details: docs/emcee.md` (or
  `docs/llama.md`).
- Exact messages, lock mechanics and selection rules move to the docs if they
  are not already there. Notes useful only to maintainers become a code comment,
  or go if the component's `CLAUDE.md` has them.
- One test per CLI walks every command and enforces both limits, so the text
  does not grow back.

Existing tests that assert help wording change only where the wording did.

## Warnings that must survive

In the docs, and in help where the command is the one that does it:

- `llama deliver --replace-voiced` discards the station's DJ script and audio.
- `llama rm` deletes a show; what `--suppress` and `--forget` do.
- A failed re-voice takes the show off the air until it is retried.
- `emcee lock clear` only when the writer is gone.
- One `emcee run` at a time against a station root.
- From an agent, `--yes` only after the operator approves the plan.
- Back up `moves.json`.
- transmitter: never truncate `plan.jsonl`, never delete `epoch.json`, no
  `plan` or `render` by hand while the service runs, remove new config and clock
  keys before a rollback.
- antenna: never toggle the kill-switch rule while the Worker runs; the order of
  steps when the Worker is broken.

## Done when

- Each README section removed is accounted for: moved (where) or cut (why), in a
  table in the handback.
- A search of the in-scope files finds no hugo, personal path, hostname or name
  outside license, authorship and deployed config.
- Every relative link and anchor in the in-scope docs resolves.
- Each warning above is found in its new home.
- The offline test suite passes, including the two help-limit tests.

## Left to the builder

Wording, section order within the new docs, the diagram's form (plain text or
Mermaid), and which measurements are worth a line.
