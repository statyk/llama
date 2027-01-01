# llama

Tools that turn concert recordings from archive.org's
[Live Music Archive](https://archive.org/details/etree) into a radio station: find a
show worth airing, research it, give it a DJ, and stream it. There are four
components. Use all of them, or stop after any one.

```
 archive.org          "GD shows 73-74 with a china>rider"
      │
      ▼
   llama              finds, vets, researches and packages a show
      │  llama deliver
      ▼
 ┌─────────────────────────────┐
 │ the delivered package       │   a folder: audio, manifest, briefing
 │ (the only contract between  │
 │  the tools)                 │
 └─────────────────────────────┘
      │            ▲
      │            └── emcee     writes a DJ script, speaks it, adds it in place
      ▼
  transmitter         schedules packages and publishes audio segments
      │
      ▼
   antenna            Cloudflare Worker and player page  ──►  listeners
```

**llama** is the acquisition tool. Give it a request in plain English and it searches the
archive, keeps the shows that people who weren't there also praise, picks the best
recording, works out the setlist, researches that night, and checks the research against
the setlist. Anything doubtful is held for you to look at. → [docs/llama.md](docs/llama.md)

**emcee** is the DJ. It runs at the station after delivery, writes a script for each show
from llama's briefing (as a neutral narrator, or as a presenter you define), and speaks it
with a hosted voice or a [local model](docs/local-tts.md). → [docs/emcee.md](docs/emcee.md)

**transmitter** is the playout service. It fills a schedule from the delivered shows,
encodes them, and publishes segments to a storage bucket about a day ahead. It runs on any
Linux host with ffmpeg. → [docs/playout-setup.md](docs/playout-setup.md)

**antenna** is the public side: a small Cloudflare Worker that keeps the live playlist
moving, guards the monthly cost, and serves the player. It is set up together with
transmitter. → [docs/playout-setup.md](docs/playout-setup.md)

The tools never call or import each other. The package on disk is the whole interface, so
you can air llama's packages with your own software:
[docs/station-brief.md](docs/station-brief.md) is the format. A fifth package, `herder`, is
the shared layer that llama and emcee use to call language models.

## Quick start

This gets you from nothing to a packaged show, and a preview of voicing it. You need:

- Python 3.11 to 3.14;
- an LLM: either the [`claude`](https://code.claude.com/docs) CLI, installed and logged in,
  or an [OpenRouter](https://openrouter.ai) key in `OPENROUTER_API_KEY`.

1. **Install from source** (or use a [release binary](#release-binaries)):

       git clone https://github.com/statyk/llama.git && cd llama
       python3 -m venv .venv && source .venv/bin/activate
       pip install -e packages/herder -e "packages/llama[dev]" -e packages/emcee -e "packages/transmitter[dev]"

2. **Configure llama.** Create the config file and a folder for finished shows:

       mkdir -p ~/station
       llama config init

   In `~/.llama/config.toml`, set `delivery_path` to that folder, as a full path
   (`delivery_path = "/home/you/station"`). For OpenRouter, also change
   `[llm.default] backend` to `"openrouter"`.

3. **Get one show.** This makes LLM calls and downloads a concert's worth of audio:

       llama get "a highly rated Grateful Dead show from 1977" --limit 1

   llama prints a shortlist and asks which to process. If the show ends up held for
   review, `llama triage` walks you through it.

4. **Deliver it:**

       llama status
       llama deliver --packaged

   `~/station` now holds a folder with the audio, a playlist, and the briefing.

5. **Preview the DJ.** Create emcee's config:

       emcee config init

   In `~/.emcee/config.toml`, uncomment `[station]` and set `root` to the same folder.
   (For OpenRouter, change the backend under `[llm.scriptwrite]` and `[llm.rephrase]` too.)
   Then see what would be voiced; this spends nothing:

       emcee run --dry-run

   To voice it for real, choose a voice first: see [docs/emcee.md](docs/emcee.md#setup).

To put it on the air, continue with [docs/playout-setup.md](docs/playout-setup.md).

## Release binaries

Each [GitHub release](https://github.com/statyk/llama/releases) has `llama` and `emcee` as
single-file binaries for Linux, macOS and Windows. The macOS builds are signed and notarized
(the first run needs a network connection for Apple's check), and the Windows builds are
signed. The Linux builds are not signed: verify them against the release's `SHA256SUMS`.
transmitter and antenna run from a checkout.

## Documentation

| Document | What it covers |
|---|---|
| [llama.md](docs/llama.md) | Configuration, the pipeline, every command, review flags, troubleshooting |
| [emcee.md](docs/emcee.md) | Presenters, voicing and re-voicing, status, moving shows, the station lock |
| [local-tts.md](docs/local-tts.md) | Running voices on a local model on a Mac; announcement pieces |
| [station-brief.md](docs/station-brief.md) | The package format, for anything that reads it |
| [playout-setup.md](docs/playout-setup.md) | Setting up, scheduling, operating and updating transmitter and antenna |
| [playout-incident-runbook.md](docs/playout-incident-runbook.md) | What each playout alert means and what to do |
| [releasing.md](docs/releasing.md) | Building, signing and publishing the binaries |
| [2026-08-07-lma-census.md](docs/2026-08-07-lma-census.md), [2026-09-12-lma-genre-survey.md](docs/2026-09-12-lma-genre-survey.md) | Surveys of what the archive holds |

Design specs, plans and measurements are under `docs/superpowers/`. They are working
records, not maintained documentation.

## Tests

    pytest -q                    # offline
    pytest -m live -q            # talks to archive.org; no LLM
    cd antenna && npm ci && npm test

## License

GPL-3.0-or-later; see [LICENSE](LICENSE). Vendored data:
`packages/llama/src/llama/data/set_breaks.csv` is from
[eichblatt/deadstream](https://github.com/eichblatt/deadstream) (GPL-3.0), and
`yamnet.onnx` is converted from Google's YAMNet (Apache-2.0). Sources and
attribution are in [the data folder's README](packages/llama/src/llama/data/README.md). The player's fonts
are under the SIL Open Font License (Caveat, Libre Baskerville) and Apache-2.0 (Special
Elite), with the texts in `antenna/public/assets/fonts/`.
