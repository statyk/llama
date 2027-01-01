# The show package

The package is a folder on disk, and the only contract between the tools that handle
it. `llama` writes it, `emcee` voices it in place, and anything that airs it reads it:
transmitter here, or a playout system of your own. This file describes what is in the
folder and what a consumer may rely on.

- **llama** finds concerts on archive.org's Live Music Archive, scores and researches
  them, and delivers audio and text only, no speech. Anything suspicious (unresolved
  titles, duration mismatches, a briefing that contradicts the setlist, ungrounded
  research) holds the show until a human clears it, so a delivered package has passed
  every check llama can make. Titles are never guessed. See [llama.md](llama.md).
- **emcee** runs afterwards, against the folder llama delivers into. It writes a DJ
  script from the briefing, checks it against the manifest, speaks it, and adds the
  result to the package. Everything else in the package is llama's and stays untouched.
  See [emcee.md](emcee.md).

llama will not process or deliver the same performance twice. How often a package airs
is the station's decision.

## How a package arrives

Two separate tools write into the watched folder, in sequence:

1. `llama deliver <name>` (name or unique substring; a path still works)
   copies the package directory into the watched folder (`delivery_path`
   in llama's config, or `--dest`), named by the slugified performance id,
   then records the delivery in llama's ledger. `llama status --packaged`
   shows what's ready to hand off. Immediately after this step the package
   has audio and text only:

   ```
   <delivery_path>/gratefuldead-1973-06-10/
   ├── manifest.json
   ├── playlist.m3u
   ├── audio/
   │   ├── 01 - Morning Dew.mp3
   │   ├── 02 - Beat It On Down the Line.mp3
   │   └── ...
   ├── research.md
   ├── reviews.md
   ├── briefing.md            # neutral vetted briefing (always present, manifest v3)
   └── briefing.json          # same content, structured
   ```

   The copy is **not atomic**, and there is no completion marker. A consumer that
   watches the folder should wait until a manifest has been quiet for a while
   (transmitter waits `quiet_minutes`, 10 by default).

2. Separately (typically on its own schedule, e.g. a cron entry a few
   minutes behind llama's), `emcee run` scans the **same folder** — its
   `[station] root` should point at llama's `delivery_path` — for packages
   that aren't yet broadcast-ready and voices each one in place, adding:

   ```
   <delivery_path>/gratefuldead-1973-06-10/
   ├── manifest.json          # dj_notes/dj_audio blocks rewritten in place
   ├── ...                    # (everything llama wrote, unchanged)
   ├── broadcast.m3u          # NEW: playlist with DJ audio interleaved
   ├── dj-notes.md            # NEW
   └── dj-audio/              # NEW
       ├── set1-intro.mp3     (also opens the show)
       ├── set2-intro.mp3
       ├── ...                (one per non-encore set; the encore has none)
       └── 99-outro.mp3       (recaps the encore when there is one)
   ```

   emcee writes each file to a temporary name and renames it. A package is fully done
   when the manifest's `dj_notes` and `dj_audio` are both non-null. emcee holds
   [the station lock](emcee.md#the-station-lock) while it works on a package; run one
   `emcee run` at a time.

## Package format — `manifest.json`, schema_version 3

The manifest is the machine-readable contract; everything else is
supporting material. Field-by-field:

```jsonc
{
  "schema_version": 3,
  "show": {
    "artist": "Grateful Dead",
    "date": "1973-06-10",                  // ISO, always YYYY-MM-DD
    "venue": "RFK Stadium",                // may be null
    "city": "Washington, DC",              // may be null
    "context": "Peak 1973, RFK weekend"    // one-line era/tour context, vetted
  },
  "source": {
    "performance_id": "GratefulDead/1973-06-10",
    "identifier": "gd73-06-10.sbd.hollister.174.sbeok.shnf",  // archive.org item
    "url": "https://archive.org/details/gd73-06-10.sbd.hollister.174.sbeok.shnf",
    "lineage": "SBD > Master Reel > ...",  // recording lineage when known, may be null
    "profile": "prime-dead"                // the llama profile that produced this
  },                                       // show, or null for a one-off `llama get`;
                                           // emcee's [assign] config maps this to a
                                           // presenter + on-air title, see below
  "tracks": [
    {
      "index": 1,                          // play order, 1-based
      "set": "1",                          // "1" | "2" | "3" | "encore"
      "title": "Morning Dew",
      "filename": "01 - Morning Dew.mp3",  // relative to audio/
      "duration_sec": 733.4,               // measured from the delivered file
                                           // (source metadata only as fallback)
      "segue": true                        // runs directly into the NEXT track —
    },                                     // do not talk or crossfade over it
    ...
  ],
  "set_breaks": [
    { "after_track": 8 }                   // physical set boundary only: set 1
  ],                                       // ends after track 8. The DJ talk for
                                           // that gap rides the NEXT set's lead-in
                                           // (set_intros["2"]), not the break.
  "briefing": {              // llama's scriptwriter-facing text deliverable
    "file": "briefing.md",   // neutral vetted briefing (prose)
    "json": "briefing.json", // same content, structured (per-set talking points, cautions)
    "narration": "full",     // "vague": assert no songs/set structure downstream
    "vetted": true           // research passed the grounding check
  },
  "dj_notes": null,                        // llama ALWAYS writes this null --
                                           // it is an emcee-written passthrough
                                           // block. `emcee run`/`emcee voice`
                                           // rewrites it in place once the show
                                           // has a script; shape below under
                                           // "The other files".
  "dj_audio": null,                        // same story: always null out of
                                           // llama, rewritten by emcee once the
                                           // show is voiced; shape below.
  "research": "research.md",               // relative pointer, null if absent
  "reviews": "reviews.md",
  "research_vetted": true,                 // grounding check passed with zero flags
  "total_duration_sec": 10231.7,
  "set_durations_sec": { "1": 4110.2, "2": 5390.1, "encore": 731.4 },
  "dropped_tracks": null                   // optional: junk-titled files kept out of
}                                          // the package; absent, null and [] all mean none
```

### The other files

- **`awaiting_fix`** — an optional top-level manifest block, `{"reason", "marked_at"}`,
  put on a delivered package that was found to need re-processing. Any non-null value
  means **do not voice it and do not air it**. Delivering the fixed show clears it.
- **`audio/`** — `NN - Title.mp3` (or `.flac`; format is per-run config,
  mp3 default). Every file is md5-verified against archive.org, then tagged:
  ID3v2.3 for mp3 (`TIT2` title, `TPE1` artist, `TALB` album =
  `"<date> <venue>, <city>"`, `TRCK` track number, `TDRC` date, `COMM` =
  source archive.org identifier) or the equivalent Vorbis comments for FLAC.
  Durations in the manifest are measured from the actual files; a >5 s
  disagreement with source metadata blocks delivery instead of shipping.
- **`playlist.m3u`** — minimal `#EXTM3U` with relative `audio/…` paths in
  play order. Music only. Convenience only; the manifest is authoritative
  (the m3u has no set-break or segue information).
- **`broadcast.m3u`** — **written by emcee, not llama** (absent immediately
  after `llama deliver`; present once `emcee run`/`emcee voice` has
  processed the package): the same `#EXTM3U` format as `playlist.m3u`, but
  with the `dj-audio/…` clips interleaved into play order (each set's
  lead-in before that set's first track, the outro last), so it can be
  played top-to-bottom without reconstructing the sequence from the
  manifest. This is exactly the interleaving described under "Spoken DJ
  audio" below.
- **`research.md`** — web-researched show notes in four fixed sections:
  `## Reputation`, `## Performance highlights`, `## Context`,
  `## Recording notes`. Grounding-checked before packaging; `research_vetted`
  in the manifest tells you whether it passed with zero flags.
- **`reviews.md`** — trimmed listener-review digest (top 5 reviews,
  ≤800 chars each) from the source archive.org item.
- **`briefing.md`** / **`briefing.json`** — the always-neutral, vetted
  briefing: era/tour/venue context, why the show is worth airing, per-set
  talking points, notable moments, review sentiment, and cautions for
  whoever writes on-air copy. Always present (manifest v3, no opt-out) and
  factually guarded against the setlist the same way emcee's `dj_notes`
  guard is; under `narration: "vague"` it names no songs and asserts no
  set structure. `briefing.md` is a deterministic render of
  `briefing.json` — the two can never disagree. This is now **the**
  recommended text source for a station-side scriptwriter: it is neutral
  (no in-house persona baked in) and structured for programmatic
  consumption.
- **`dj-notes.md`** — **written by emcee, not llama.** Human-readable
  rendering of the manifest's `dj_notes` block once emcee has filled it in:
  a verbatim, ready-to-air DJ script (neutral narrator, or a presenter's
  persona if the show's profile has one assigned in emcee's `[assign]`
  config). Absent immediately after `llama deliver`; the manifest's
  `dj_notes` block takes this shape once written:

  ```jsonc
  "dj_notes": {
    "context": "one-line era context",
    "set_intros": { "1": "…", "2": "…" },  // one combined lead-in per
                                           // non-encore set; the encore has none
    "outro": "verbatim sign-off …",        // recaps the encore when there is one
    "mentioned_songs": ["Morning Dew", "..."]  // every song the script names
  }
  ```

- **`dj-audio/`** — **written by emcee, not llama.** Spoken-word MP3 clips
  of the DJ script (hosted or local TTS; see [emcee.md](emcee.md)), present once the show has been voiced by `emcee run`/`emcee
  voice`. When the show's profile is assigned a **presenter** (a reusable
  host: voice + authored character, `presenters/<id>.toml`, managed by
  `emcee presenter add/list/show/remove`), `dj-notes`/`dj-audio` speak in
  that host's persona rather than a neutral narrator — concert facts stay
  grounded either way. One file per path in the manifest's `dj_audio`
  block, which takes this shape once emcee has voiced the show:

  ```jsonc
  "dj_audio": {
    "set_intros": { "1": "dj-audio/set1-intro.mp3",
                    "2": "dj-audio/set2-intro.mp3" },
    "outro": "dj-audio/99-outro.mp3",
    "presenter": "casey",            // presenter id; null = the house narrator
    "profile": "dead",               // the profile emcee voiced it as -- usually
                                     // source.profile, but an operator move or an
                                     // artist rule can change it
    "profile_source": "llama",       // "llama" | "artist" | "move"
    "tts": { "backend": "voxtral",   // how the clips were synthesized
             "model": "voxtral-mini-tts-2603",
             "voice": "clone:3f2a9c1d0b7e4a65" }, // preset name, or a clone hash
    "voiced_on": "2026-12-01",       // local date the newest clip was rendered, or null
    "voiced_before": null,           // a date the voicing is known to predate, or null
    "title": "The Primal Dead Hour"  // the profile's on-air title, or null
  }
  ```

  Packages voiced by older versions lack some of these keys; treat a missing key as
  unknown. `profile`
  is informational for consumers: what airs is `broadcast.m3u`.

  When a station default bed (or the host's own bed override) is
  configured, each clip already has a low instrumental bed mixed in
  underneath — pre-roll, then the bed continues quietly under the voice,
  then a short tail — so there's nothing further for the station to layer
  on. Bed WAVs must be 24kHz mono 16-bit; a mismatched or missing bed file
  hard-fails that show for emcee. Mixing is pure PCM math via `numpy`; no
  `ffmpeg` involved. Because mixing needs PCM, bed-active clips are
  re-encoded to MP3 (24kHz mono, ~64 kbps) rather than shipping the
  provider's native MP3 like unbedded clips do — a small, expected bitrate
  difference.

### Contract details worth knowing

- **The `narration` directive is binding on any downstream scriptwriter.**
  `briefing.narration` (and `manifest.briefing.narration`) is `"full"` or
  `"vague"` — under `"vague"` the setlist genuinely couldn't be resolved,
  and the briefing itself names no songs and asserts no set structure
  (`briefing.per_set` is empty). Any script generated from the briefing
  must honor the same constraint: no song names, no set-structure claims,
  under `"vague"`. `manifest.briefing.vetted` mirrors `research_vetted` at
  package time.
- **`llama deliver` never ships a script — consumers must handle a null
  `dj_notes`/`dj_audio` as the normal, expected state**, not an error: every
  package is `dj_notes: null` / `dj_audio: null` the moment llama delivers
  it, and stays that way until (if ever) `emcee run`/`emcee voice`
  processes it station-side. Research, vetting, reviews, and all structural
  data are complete and final at delivery regardless — voicing changes
  nothing upstream of it. If the station reads on-air speech straight from
  `briefing.md`/`briefing.json` (recommended if you don't want to run
  emcee) or generates its own from `research.md`/`reviews.md`, it inherits
  the obligation to stay grounded in them — llama vets its research against
  the setlist and factually guards the briefing, and a downstream generator
  (whether that's emcee or something station-built) should not reintroduce
  hallucinated claims.
- **Segues matter on air.** `segue: true` means the audio flows directly
  into the next track (Dead notation "China Cat > Rider"); insertions
  between segued tracks will sound broken.
- **Set breaks are real intermissions.** `set_breaks` marks where a station
  can insert station IDs or ads; the DJ's own between-set talk is already
  voiced as the next set's lead-in. Typical Dead shows have 1–2 breaks plus
  an encore boundary.
- **`show.context`** is a vetted one-liner designed for quick on-air
  framing when there's no script.
- Filenames are filesystem-safe (unsafe characters replaced), zero-padded,
  and unique within a package.
- **Spoken DJ audio is additive and emcee-only.** `dj_audio` (and
  `dj-audio/`) exist only once emcee has voiced a show. `dj_notes` and
  `dj_audio` appear together or not at all: emcee writes both manifest
  blocks in a single call, as its success marker. A **failed** emcee run can
  leave stray `dj-notes.md` / `dj-audio/*.mp3` / `broadcast.m3u` files on
  disk while both manifest blocks stay `null` — treat the manifest, not the
  filesystem, as the source of truth for whether a show is voiced. There is
  exactly one spoken clip per gap between music blocks, so nothing plays
  back-to-back: slot each `dj_audio.set_intros["<key>"]` before that set's
  first track (the first set's lead-in also opens the show), and
  `dj_audio.outro` after the last track. An **encore has no lead-in** — it
  plays straight after the final set, and the outro (which recaps it) is
  the only talk after it. A `set_breaks` entry is a physical marker
  (`after_track`) only; it carries no audio, because the between-set talk
  lives in the next set's lead-in.
- **`schema_version` is bumped on breaking changes**, with no migration: packages from
  before a bump are regenerated with `llama redo` and delivered again.
