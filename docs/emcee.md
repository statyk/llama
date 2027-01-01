# emcee: voicing delivered packages

`emcee` runs at the station, after `llama deliver`. It scans the folder of delivered
packages, writes a DJ script for each one from its briefing, speaks the script, and
writes the result back into the package. Its only input is the package on disk: it
never reads llama's workspace. The package format is in
[station-brief.md](station-brief.md); running the voices on a local model is in
[local-tts.md](local-tts.md).

Two rules to know before anything else:

- **Run one `emcee run` at a time against a station folder.** See
  [The station lock](#the-station-lock).
- **A failed re-voice takes the show off the air until a retry succeeds.** emcee clears
  the old voicing before it renders the new one, and does not roll back.

## Setup

    pip install -e packages/herder -e packages/emcee    # or a release binary
    emcee config init              # seeds ~/.emcee/config.toml (--stdout prints it)

Then point `[station] root` at the folder llama delivers into:

    [station]
    root = "/station/inbox"    # the same folder as llama's delivery_path

    [llm.scriptwrite]
    backend = "claude_cli"     # needs the `claude` CLI; or "openrouter"

    [tts]
    backend = "voxtral"        # hosted Mistral Voxtral (default), "elevenlabs",
                               # or "mlx_audio" (local; see local-tts.md)
    voice = "..."              # the HOUSE voice: a Voxtral preset or an ElevenLabs
                               # voice id, used when a show has no presenter
    # voice_clone = "..."      # or a 3-25 s reference WAV to clone
    api_key = "..."            # or MISTRAL_API_KEY / ELEVENLABS_API_KEY
    # chunk = false            # one call per segment; default is paragraph-packed
                               # chunks, loudness-normalized
    # chunk_chars = 250        # packing ceiling, 50-1000; a chunk never ends inside
                               # a sentence
    # room_tone = true         # fill exact-silence gaps with the clip's own room tone
    # bed = "/path/to/bed.wav" # instrumental music under every DJ clip

- **Values replace the built-in defaults; nothing merges.** The seeded file comments
  every key.
- Hosted keys and models can also live in `[tts.voxtral]` and `[tts.elevenlabs]`, which
  apply wherever that backend voices. Don't set the same key there and in `[tts]`:
  that is an error.
- `[llm.rephrase]` rewords a sentence the TTS content filter refused. If you change
  `scriptwrite`'s backend, change this one too.
- emcee's own files (config, presenters, moves, pronunciations) live in `~/.emcee`, or
  wherever `EMCEE_ROOT` or `root` points. That is not `[station] root`.
- The config and presenter files are strict: an unknown key is an error. **If you run
  more than one emcee install, add new config or presenter keys only after every
  install is updated**, and see
  [Upgrading and rolling back](local-tts.md#upgrading-and-rolling-back) before a
  downgrade.

Release binaries are signed on macOS and Windows; see [releasing.md](releasing.md).

## Bed files

A bed must be a 24 kHz, mono, 16-bit PCM WAV. emcee mixes it sample for sample with
the voice and does not resample: any other format is refused with an error naming what
it found, and a missing or wrong bed fails the show. Convert with either:

    ffmpeg -i input.mp3 -ac 1 -ar 24000 -c:a pcm_s16le bed.wav
    sox input.mp3 -r 24000 -c 1 -b 16 bed.wav    # needs sox built with mp3 support

Check it with `ffprobe -hide_banner bed.wav` (expect `pcm_s16le, 24000 Hz, mono`).
`bed_gain_db` (default -20) lowers the bed relative to the file's own level, so a loud
source stays loud; `-af loudnorm=I=-16` on the ffmpeg line gives every bed the same
starting point.

## Presenters

A presenter is a reusable on-air host: a TTS voice plus an authored character. It is a
file, `presenters/<id>.toml`, in emcee's own folder.

    emcee presenter add casey --name Casey --sex male --voice american-dj \
        --character "Warm late-night FM veteran, dry humor, deep tape-collector knowledge."
    emcee presenter list
    emcee presenter show casey
    emcee presenter edit casey --tts voxtral      # unspecified fields keep their values
    emcee presenter remove casey                  # refuses while an assignment names it

- A presenter has `name`, `sex`, `character`, exactly one of `voice` (a preset) or
  `voice_clone` (a reference clip), and optionally its own `bed`.
- Three optional keys pin its speech: `tts` (`voxtral`, `elevenlabs` or `mlx_audio`;
  without it the house backend is used, except that `mlx_audio` must always be pinned),
  `tts_model` (`mlx_audio` only) and `voice_clone_text`, the clip's word-for-word
  transcript (required by `mlx_audio`). `[tts_sampling]` tunes a local model; see
  [Sampling](local-tts.md#sampling). Clones work on voxtral and mlx_audio, not
  elevenlabs.
- `edit` validates the whole result before saving; any refusal leaves the file
  untouched. `--clear-tts`, `--clear-tts-model`, `--clear-bed` and
  `--clear-voice-clone-text` remove a field. `--transcribe` drafts `voice_clone_text`
  on the local server and writes it only after you confirm.
- The character may have opinions and paraphrase review sentiment. Concert facts stay
  tied to the package, and emcee checks the script against them.

## Assigning presenters to profiles

`[assign]` maps the llama profile that acquired a show to a presenter and an on-air
title:

    [assign]
    default = "casey"                    # for a profile with no entry below, or no profile

    [assign.profiles.prime-dead]
    presenter = "casey"
    title = "The Primal Dead Hour"

The profile name is stamped in each package as `source.profile`; that is the whole
handoff between the two tools. A show that matches nothing, with no `default`, is read
by the house voice as a neutral narrator. A
[move or artist rule](#moving-shows-between-profiles) can change which profile a show is
voiced as.

Changing a presenter, its TTS pin, or the house voice does not trigger a re-voice.
`emcee retitle` copies a changed `title` onto shows already voiced, without re-voicing
them (`--dry-run` first). It backs up every manifest it writes under
`<emcee root>/title-backups/`, and refuses to start while another emcee or llama process runs.

## Voicing

    emcee run                          # print the plan, ask, then voice everything pending
    emcee run --dry-run                # the rows and the plan; never asks or writes
    emcee run --yes                    # no question; the plan still prints
    emcee run --profile funk           # only that (effective) profile; repeatable
    emcee run --assigned               # only profiles with their own [assign.profiles] entry
    emcee run --force                  # re-render every clip, even if cached
    emcee run --sample 5 --dry-run     # a random 5 of what would be voiced

    emcee voice gratefuldead-1973-06-10                     # one package, by name,
                                                            # unique substring or path
    emcee voice gratefuldead-1973-06-10 --keep-script --fresh set1-intro
                                                            # re-render ONLY this clip

**What `emcee run` picks up.** There is no queue to maintain: every package that is not
yet ready gets a script, speech and a `broadcast.m3u`, written into the package
directory, with the manifest's `dj_notes` and `dj_audio` blocks rewritten in place.

Before any LLM or TTS call it prints a plan (new packages, re-voices by reason, repairs,
the exact clip count, and which presenter and backend voice them) and asks
`Proceed? [y/N]`. With no terminal and no `--yes` it prints the plan and exits 1. After a
yes it voices exactly the packages in the plan.

**What it skips or refuses:**

| Message | Meaning |
|---|---|
| `skip <slug>: N audio file(s) missing; re-deliver from llama` | Voicing cannot fix missing tracks |
| `skip <slug>: kept script awaiting retry (emcee voice <slug> --keep-script)` | A failed `--keep-script` attempt; a sweep would replace the script it kept |
| `skip <slug>: awaiting fix from llama` | Marked for re-processing; re-deliver it from llama first. `emcee voice` refuses it too |
| `unsupported` | A manifest older than version 3. Never modified: re-deliver it from llama |
| `error: <slug>: <message>` | That package failed; the run carries on with the rest |
| `error: <slug>: the station is locked by another writer` | The run stops there and lists `not attempted:`; see [The station lock](#the-station-lock) |
| `error: the mlx-audio server is in use by <holder>; try again when it finishes` | See [The server lock](local-tts.md#the-server-lock) |
| `script was written for <id>; re-voice without --keep-script` | See [below](#re-voicing-with---keep-script) |

A package whose recorded move names a profile with no `[assign.profiles]` entry is an
error row and is not voiced. `run` exits 1 whenever it printed an error row; declining,
or having nothing to voice, exits 0 otherwise.

**When a re-voice fails.** `emcee voice` on a ready package, and `run` on one that needs a
re-voice, clear the manifest's old blocks once the voice has been resolved and checked. If
a later step fails, the show is pending, and **not broadcast-ready until a later `voice` or
`run` on it succeeds**. Nothing restores the previous script and audio.

**Re-rolling a clip.** `--fresh <clip>` (`set1-intro`, `99-outro`; repeatable) discards that
cached clip. On its own, emcee writes a new script first, and new text usually re-renders
every clip; add `--keep-script` to render only the named ones. Without `--keep-script`, the
voice is also resolved again from today's config, so a changed voice re-renders
everything.

**Samples.** `--sample N` is drawn last, after every other filter. The plan opens with
`sampled N of M to voice (seed S)`; pass the same number to `--seed` to voice the sample
you previewed.

**Failed LLM replies** are kept under `<emcee root>/llm-failures/`, and a failed package's
`error:` line names them. Nothing prunes that folder.

## Re-voicing with --keep-script

`emcee voice <show> --keep-script` speaks the script already in the manifest, with no
scriptwriting call. The only LLM call it can make is a content-filter repair, which rewords
the refused sentence and saves it to the manifest.

- Alone, cached clips are compared as usual, so every clip may re-render. With `--fresh`,
  only the named clips render and every other clip on disk is kept. A warning says when the
  recorded TTS backend or model is not today's: the new clips will sound different from the
  kept ones.
- It refuses a script written for another presenter (`script was written for <id>; re-voice
  without --keep-script`, where `?` means the package never recorded one) and a package with
  no usable script, both before changing anything.
- `--force` with `--fresh` and `--keep-script` together is a usage error.
- Use a fresh script instead when the old script itself is the problem, for example one that
  reads out a profane title.

**One presenter's whole catalog:**

    emcee run --keep-script --presenter casey --dry-run
    emcee run --keep-script --presenter casey --drifted    # only shows whose recorded TTS
                                                           # differs from today's

This selects every package that has a script and whose presenter resolves to that id, ready
or pending, failed `--keep-script` attempts included. It also takes `--profile`, `--force`
and `--yes`. `--keep-script` needs `--presenter`; `--presenter` and `--drifted` need
`--keep-script`. The plan says how many clips will re-render (`N of M clips will
re-render`).

- A ready package with nothing to render is skipped untouched (`skip <slug>: every clip is
  already current`) unless you pass `--force`.
- A voiced show with no TTS record counts as drifted.
- Each re-voice clears audio that may be airing, so the batch **stops after 3 consecutive
  failures** (`stopping after 3 consecutive failures`, then `not attempted: ...`). Other
  forms of `run` carry on after a failure.
- An id that no package resolves to prints `note: no package resolves to presenter X`.

**After a failed attempt** the script is safe, but the show is off the air. `emcee status`
says `kept script`, and plain `emcee run` skips it. Retry with `emcee voice <show>
--keep-script`; no `--fresh` is needed. Until you do:

- plain `emcee voice <show>` writes a new script instead;
- `llama deliver` sees the show as unvoiced, and can replace the kept script without
  `--replace-voiced`;
- if you change the show's profile or assignment, the retry voices that script under the new
  presenter.

## Reading emcee status

    emcee status                     # one row per profile
    emcee status --list              # one row per show (--no-header for piping)
    emcee status --state pending     # ready | pending | unsupported | error | awaiting-fix
    emcee status --profile funk
    emcee status --tts voxtral       # shows voiced on that backend (none = unrecorded)
    emcee status --drifted           # shows whose voice now resolves differently
    emcee status --json              # always per show

Any filter switches to the per-show table. Profiles are the effective ones: a recorded move,
else an artist rule, else llama's.

- **The summary** counts ready, pending, other (`unsupported` plus `error`) and awaiting fix per profile,
  with the assigned presenter and `voiced on`, the recorded backends (`?` = no record).
- **Profile column:** a moved show reads `southern (from funk)`, plus `[no assign entry]`
  when the target has none.
- **TTS column:** the recorded backend; `-` is unvoiced, `?` is no record. `(now: <backend>)`,
  `(now: new model)`, `(now: new sampling)` or `(now: unresolved)` means today's settings
  would voice it differently. This is display only: drift never makes a show pending.
- **Reasons column:** `unvoiced`, `kept script`, `no script`, `no m3u`, `N clips missing`,
  `N of M audio missing`.
- **States:** `unsupported` is a manifest older than version 3; `error` is a malformed
  manifest, with its message; `awaiting-fix` is marked for re-processing, and is neither voiced
  nor aired until llama re-delivers it.
- **"Pending" does not always mean off the air.** A show pending only because its profile
  changed keeps airing its old voicing until the new one lands.

`--json` rows carry `slug`, `state`, `reasons`, `profile`, `delivered_profile`,
`profile_source`, `voiced_by`, `assigned_presenter`, `assignment_source`, `tts` (as recorded,
or null), `move_problem`, `tts_now` (`{backend, model, sampling}`, `{unresolved: <message>}` or null), `tts_drifted`, `awaiting_fix`, `voiced_on` and `voiced_before`.

**Voicing dates.** `voiced_on` is the local date the newest clip was rendered;
`voiced_before` is a date the voicing is known to predate. A run that renders a clip sets the
first and clears the second; a run that renders nothing keeps both. Packages voiced before
emcee recorded dates can be dated once from a source checkout:

    python scripts/backfill_voiced_on.py [--station-root P] [--apply]    # dry run without --apply

- It must run **before any re-voice**, and refuses while an `emcee` or `llama` process runs.
- It changes the checksum of voiced manifests that llama marked `awaiting_fix`, so
  `scripts/bulk_apply.py unmark` then refuses them: **that batch can no longer be reversed**.
  `llama clear-mark` still works.
- It keeps each manifest's modification time. Before the first `--apply` on a network mount,
  check on a scratch file that the mount preserves a changed mtime, read back from the playout
  host.

## Moving shows between profiles

Both ways are emcee's alone: llama's records keep the profile that found the show.

**Artist rules**, in `~/.emcee/config.toml`, cover every show by an artist:

    [assign.artists]
    "Tedeschi Trucks Band" = "southern"                         # from any profile
    "JJ Grey and MOFRO"    = { profile = "southern", from = ["funk"] }

Names match loosely: case, `&`/`and`, apostrophes, one trailing `[...]`, a leading "The". A
rule's profile needs its own `[assign.profiles.<name>]` entry, or every emcee command refuses
to start. So create the presenter first, then its `[assign.profiles.<name>]` entry, then the
rule.

**One-off moves:**

    emcee move tedeschitrucksband-2012-11-29 southern      # voice it as southern from now on
    emcee move tedeschitrucksband-2012-11-29 --delivered   # back to llama's profile
    emcee move tedeschitrucksband-2012-11-29 --clear       # forget the move
    emcee move --list                                      # `missing` = no package has it

A move beats a rule; `--delivered` is how you exempt one show from a rule. The target needs
its own `[assign.profiles]` entry unless it is the delivered profile. Moves are keyed by
performance, so they survive `llama deliver --replace-voiced`.

**Back up `~/.emcee/moves.json`.** A move not yet voiced is recorded nowhere else. An
unreadable file stops `run`, `voice`, `status` and `move`, and so does a missing one while
any package was voiced under a move.

A show whose effective profile changes becomes pending and keeps airing its old voicing; the
next `emcee run` lists it under `re-voice`, with the reason, before asking. Each voiced
manifest records the profile it was voiced as, where that came from, and the TTS used.

## Pronunciations

`~/.emcee/pronunciations.csv` has the columns `written,spoken,note`. It adds to and overrides
the built-in respellings, for every presenter and every render except `say --raw`.

- The written form matches whole words or phrases in any case, punctuation included. The
  longest entry wins. An entry containing a comma goes in double quotes.
- An entry that drops a name's own period (`moe.,moe,`) still keeps it where it also ends the
  sentence: before a capitalized word, a paragraph break or the end of the text. So "the moe.
  Halloween show" gets a stray stop.
- Write an abbreviation that usually comes before a name as the whole phrase:
  `St. Louis,Saint Louis,` rather than `St.,Saint,`.
- An entry changes only clips voiced after it is added.

## Ad-hoc narration

`emcee say` reads any text file to an MP3. It touches no package and calls no LLM, so it works
with no `[llm]` backend configured.

    emcee say notes.txt                         # -> notes.mp3, in the house voice
    emcee say notes.txt --presenter casey       # a presenter's voice, and bed
    emcee say notes.txt --voice american-dj     # a preset voice
    emcee say notes.txt --clone ref.wav -o read.mp3        # clone a 3-25 s clip
    emcee say notes.txt --presenter casey --tts mlx_audio  # this render only, elsewhere
    emcee say notes.txt --no-bed                # or --bed FILE / --bed-gain DB
    emcee say notes.txt --raw                   # no symbol expansion, no pronunciations

- At most one of `--clone`, `--voice` and `--presenter`. With none, the house voice reads it.
- The bed is chosen as for a package: the presenter's own, else `[tts] bed`, unless a flag
  overrides it.
- `--tts` changes only the backend. A preset voice does not carry to another backend (use
  `--voice`), nor a clone to elevenlabs. mlx_audio needs a clip and its transcript: with
  `--clone`, add `--clone-text "<transcript>"`. `--tts-model` needs `--tts mlx_audio`.
  `--temperature`, `--top-p` and `--top-k` are [sampling](local-tts.md#sampling) for one
  render.
- Text is read in chunks by default, because a whole file often exceeds the backend's limit
  for one request. `--no-chunk` makes a single call; without a bed, that is the one render that
  is not loudness-normalized.

## The station lock

`emcee run` and `emcee voice` hold a lock, `.lma-station.lock` in the delivered folder, while
they work on each package: from re-reading its manifest through the last write. It is released
between packages and never held across the `Proceed?` question. While emcee holds it, llama's
station writes (`deliver`, `clear-mark`, bulk tools) refuse; while another writer holds it,
`run` stops at that package and `voice` refuses, touching nothing. `move`, `say`, `--dry-run`
and the read-only commands don't take it.

**The lock protects packages, not runs. Never run two `emcee run`s against one station
folder.** Both would voice the same pending packages, one after the other, at double the LLM
and TTS cost. Run it from one place: a single cron entry, or one operator.

**A stuck lock.** An ordinary stop releases the lock, but a kill -9 or a power loss leaves it
behind, and nothing removes it automatically.

    emcee lock show        # who holds it
    emcee lock clear       # show the holder, ask, then remove it

**Clear it only when that writer is gone.**

## Running from an agent

With no terminal, `emcee run` refuses without `--yes`. An agent should:

1. Run `emcee run --dry-run` and show the operator the plan.
2. Pass `--yes` **only after the operator approves that plan**.
3. Keep the gap short and run nothing else against the station meanwhile: the `--yes` run
   scans again, so anything delivered, moved or edited in between is voiced without having
   been shown. With `--sample`, pass the dry run's seed.

The same holds for `emcee lock clear` and `emcee retitle`: show the holder, or the `--dry-run`
plan, and pass `--yes` only once approved.
