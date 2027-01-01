# Local TTS with mlx-audio

Presenters, or the house voice, can be spoken by a free local model instead of a hosted
service. The model is served by [mlx-audio](https://github.com/Blaizzy/mlx-audio)'s
`mlx_audio.server`, which needs an Apple Silicon Mac. This guide installs that server as a
background service, moves presenters to it, and covers `emcee pieces`, which voices
transmitter's announcement texts with it. The rest of emcee is in [emcee.md](emcee.md).

An `mlx_audio` voice never falls back to another backend. If the server is down, its packages
fail before any LLM spend and without touching a voiced package, and the rest of `emcee run`
carries on.

**If you have more than one emcee install** (say a release binary plus the venv for
`emcee pieces`), update every one of them before using any config or presenter key described
here. The files are strict, so an older install rejects keys it does not know, and one from
before local TTS would voice the presenter on Voxtral instead.

## Installing the server

You need a checkout of this repo (for the pinned requirements file) and
[uv](https://docs.astral.sh/uv/).

1. **Make a dedicated venv**, pinned to the evaluated mlx-audio: its version is part of the
   evaluated voice. The venv is named for its version, so an upgrade is a new venv beside the
   old one. `torch` is needed by Higgs, not by Qwen.

       mkdir -p ~/.mlx-audio/logs
       uv venv --python 3.12 ~/.mlx-audio/venv-0.6.10
       uv pip install --python ~/.mlx-audio/venv-0.6.10/bin/python \
           "mlx-audio[server,tts,stt]==0.6.10" "torch==2.15.0" \
           -c docs/superpowers/2026-12-11-mlx-audio-requirements.txt

2. **Download the models once, while online.** The service itself runs offline, so a mistyped
   model id fails at once instead of starting a download.

       ~/.mlx-audio/venv-0.6.10/bin/python -c "
       from huggingface_hub import snapshot_download as d
       d('mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16')
       d('mlx-community/whisper-large-v3-turbo-asr-fp16')"

   Higgs is installed differently: see [Calibrated models](#calibrated-models).

3. **Create a launchd agent**, bound to 127.0.0.1. Paste this as it is: the shell fills in your
   home directory, and `plutil` checks the result. (The working and log directories matter:
   launchd starts jobs in `/`, where the server cannot create its default `logs` folder.)

```sh
cat > ~/Library/LaunchAgents/com.example.mlx-audio.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.example.mlx-audio</string>
  <key>ProgramArguments</key>
  <array>
    <string>$HOME/.mlx-audio/venv-0.6.10/bin/python</string>
    <string>-m</string><string>mlx_audio.server</string>
    <string>--host</string><string>127.0.0.1</string>
    <string>--port</string><string>8000</string>
    <string>--log-dir</string><string>$HOME/.mlx-audio/logs</string>
  </array>
  <key>WorkingDirectory</key><string>$HOME/.mlx-audio</string>
  <key>EnvironmentVariables</key>
  <dict><key>HF_HUB_OFFLINE</key><string>1</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$HOME/.mlx-audio/server.log</string>
  <key>StandardErrorPath</key><string>$HOME/.mlx-audio/server.log</string>
</dict>
</plist>
EOF
plutil -lint ~/Library/LaunchAgents/com.example.mlx-audio.plist
```

4. **Start it once.** launchd loads it at every login and restarts it if it dies.

       launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.mlx-audio.plist
       curl -s http://127.0.0.1:8000/      # answers when it is up

5. **Tell emcee about it**, in `~/.emcee/config.toml`:

       [tts.mlx_audio]
       model = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16"
       # needed for verification, --transcribe and `emcee pieces`:
       stt_model = "mlx-community/whisper-large-v3-turbo-asr-fp16"
       # url = "http://127.0.0.1:8000"   timeout_s = 600 (defaults)

Later, only as needed:

    # restart a running server
    launchctl kickstart -k gui/$(id -u)/com.example.mlx-audio
    # stop and unregister it; start it again with `bootstrap`, not `kickstart`
    launchctl bootout gui/$(id -u)/com.example.mlx-audio

Killing the process alone does nothing lasting: KeepAlive restarts it. After `bootout` it still
comes back at the next login, unless you `launchctl disable gui/$(id -u)/com.example.mlx-audio`.

**When something fails**, read `~/.mlx-audio/server.log`. `Bootstrap failed: 5: Input/output
error` is launchd's catch-all: usually the plist does not parse (`plutil -lint` it) or the job
is already loaded (`bootout` first).

**Optional: verification.** emcee can transcribe each new clip, and synthesize it once more on a
gross mismatch. It is off by default.

    [tts.verify]
    backends = ["mlx_audio"]

Turning it on for `mlx_audio` is recommended once a presenter depends on it. It also keeps the
speech-to-text model in memory. Adding `"voxtral"` is not recommended: hosted voicing would then
depend on this server, and the thresholds were not measured well enough for it.

## Calibrated models

emcee accepts only models whose runaway-length guard has been measured:

| Name | Install | Evidence |
|---|---|---|
| `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16` | step 2 above | [calibration](superpowers/2026-10-12-mlx-audio-calibration.md), [re-measured on 0.6.10](superpowers/2026-12-11-mlx-audio-0610-calibration.md) |
| `higgs-audio-v3-4b-8bit` | a local folder, below | [calibration](superpowers/2026-12-12-higgs-calibration.md) |

**Higgs Audio v3** (4B, 8-bit) is loaded from a folder that you build: convert
`bosonai/higgs-audio-v3-tts-4b`, then apply the codec fix. The recipe is in its calibration
document, under "Rebuilding the model folder". Put the result in
`~/.mlx-audio/models/higgs-audio-v3-4b-8bit` and map the name to it:

    [tts.mlx_audio.paths]
    "higgs-audio-v3-4b-8bit" = "~/.mlx-audio/models/higgs-audio-v3-4b-8bit"

The path must be absolute or start with `~`. Everywhere else (`tts_model`, `model`, the sampling
tables) use the name, not the path.

Two limits of Higgs to weigh when you decide about verification:

- The length guard can miss a long chunk that collapses into silence or gibberish; only
  verification caught the measured case.
- The verification thresholds were set for Qwen, so they can reject some clean Higgs takes.

## Sampling

Temperature, `top_p` and `top_k` can be set per render. The first of these that is set wins:

1. `emcee say --temperature / --top-p / --top-k`
2. the presenter's `[tts_sampling]` (`emcee presenter edit <id> --temperature ...`; cleared with
   `--clear-temperature`, `--clear-top-p`, `--clear-top-k`). Allowed only with
   `tts = "mlx_audio"`.
3. the config table `[tts.mlx_audio.sampling."<model name>"]`
4. the built-in default, 0.7 / 0.95 / 40 for both models

Ranges: temperature above 0 and up to 2; `top_p` above 0 and up to 1; `top_k` a whole number of
1 or more. Higgs also takes `top_p = 1.0` and `top_k = 0`, its no-limit values. A value the model
does not allow is refused before any LLM spend. `repetition_penalty` cannot be changed.

Changing sampling re-renders the clips, and `emcee status` shows `(now: new sampling)` on shows
voiced before the change.

**Before using a setting other than 0.7 / 0.95 / 40, re-run the calibration check**,
`scripts/mlx_audio_calibrate.py`: the length guard is measured together with the sampling. Higgs at
1.0 / 1.0 / 0 was measured too, and truncated long unchunked segments.

## The server lock

Only one client may use the server at a time. Two models in memory can crash a 16 GB Mac, and
unloading a model does not stop a render already in flight. So every emcee command that talks to
the server first takes `<emcee root>/mlx-audio.lock`: `voice`, `say`, `pieces`,
`presenter --transcribe`, and `run` (once, after you say yes, until the run ends). The calibration
script and the live tests take it too.

- A busy server refuses with `the mlx-audio server is in use by <holder>; try again when it
  finishes` (exit 1; `run` stops before any package). `emcee pieces` prints `the mlx-audio server
  is in use by <holder>` and exits 0, so a scheduled job catches up at its next interval.
- A crashed holder leaves nothing stale.
- **Never run anything that ignores this lock while emcee is voicing**: a manual `curl`, another
  program using the server, or an emcee older than the lock.

## Unloading and memory

Before using the server, emcee unloads every model except the one it is about to use and the
`stt_model`; if that fails, the command stops (`could not free the mlx-audio server before use`).
Afterwards it unloads what it used. `[tts.mlx_audio] unload_after = false` turns off only the second
half: the server then keeps every model it has served until it restarts, so presenters on different
models hold all of them.

If emcee is killed in the middle of a package, the unload afterwards does not run; the next command
clears it. To get the memory back by hand, restart the server:

    launchctl kickstart -k gui/$(id -u)/com.example.mlx-audio

On a 16 GB Mac, Qwen plus verification runs at the memory limit: the server holds 6.6-7 GB with
spikes of 10-12 GB. Close browsers and other large apps for a voicing run. Measurements are in the
[calibration document](superpowers/2026-10-12-mlx-audio-calibration.md).

## Moving a presenter

You need a reference clip and its exact transcript, saved beside it. The clip may have any sample
rate or channel count.

    emcee presenter edit <id> --tts mlx_audio \
        --voice-clone ~/.emcee/samples/<clip>.wav \
        --voice-clone-text "$(cat ~/.emcee/samples/<clip>.txt)"
    emcee run --dry-run                     # <id>'s rows end [mlx_audio <model>]
    emcee say notes.txt --presenter <id>    # listen to this
    emcee voice <show>                      # then one real package

Add `--tts-model higgs-audio-v3-4b-8bit` for Higgs; without it the presenter uses
`[tts.mlx_audio] model`.

- **Check the transcript by ear.** It is sent with the clip on every request, and a drafted one
  usually has mishearings. `--transcribe` drafts it on the server and writes it only after you confirm.
- **Listen before you rely on the pin.** Do the `emcee say` and listen before the next `emcee run`.
  If it does not pass, unpin with `--clear-tts`. Each cloned voice behaves differently, and this
  listen is the only check it gets.
- **Take a memory reading during the first real `emcee voice`**, from another terminal:
  `footprint -p $(lsof -tiTCP:8000 -sTCP:LISTEN)` and `vm_stat`.

**Moving the house voice.** First pin every presenter to a backend: once the house is on
`mlx_audio`, an unpinned presenter is an error, never a silent move. Then set `[tts] backend =
"mlx_audio"` with `voice_clone` and `voice_clone_text`, and move `[tts] api_key` and `model` into
`[tts.voxtral]` or `[tts.elevenlabs]`. If `[assign] default` names a presenter, every package
already has one, so changing "the default voice" means pinning that presenter, not moving the house.

## Upgrading and rolling back

**Upgrading mlx-audio:** make a new venv beside the old one, point the launchd agent at it,
`bootout` and `bootstrap`. Going back is pointing the agent at the old venv. Re-run the calibration
check first: the length guard was measured on a specific version.

**Upgrading emcee:** update every install back to back (the binary, then the
[pieces venv](#announcement-pieces)). The server lock protects nothing until all of them have it,
so avoid runs that overlap a scheduled pieces run in between. Add new config and presenter keys only
after every install is updated.

**Calibrating or running the live tests**
(`./.venv/bin/python -m pytest -m live packages/emcee/tests/test_mlx_live.py`): stop the scheduled
pieces job first if its install is older than the server lock.

    launchctl bootout gui/$(id -u)/com.example.emcee-pieces
    # ... calibrate ...
    launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.emcee-pieces.plist

**Downgrading emcee to a version from before local TTS.** Do all of this BEFORE installing the older
version, which ignores presenter pins and voices everyone on the house backend:

1. Unpin every presenter on `mlx_audio`, with a clip that suits Voxtral:

       emcee presenter edit <id> --clear-tts --clear-tts-model \
           --voice-clone ~/.emcee/samples/<clip>.wav

2. Give every presenter pinned to `elevenlabs` a Voxtral voice. Otherwise its ElevenLabs id is sent
   to Voxtral and the package fails:

       emcee presenter edit <id> --clear-tts --voice <voxtral voice>

   Only a pin to the house backend itself is harmless to leave.
3. Edit `~/.emcee/config.toml`. Remove `[tts.mlx_audio]` and its sub-tables, `[tts.verify]`,
   `[tts.voxtral]` and `[tts.elevenlabs]`, moving a hosted `api_key` and `model` back to `[tts]`. If the
   house voice was moved, restore `[tts] backend` and remove `voice_clone_text`.

For a smaller step back, to a version that has local TTS but lacks newer keys, remove the keys it does
not know: `[tts.mlx_audio.paths]`, `[tts.mlx_audio.sampling]` and `unload_after` in the config, and
`[tts_sampling]` in each presenter (`--clear-temperature --clear-top-p --clear-top-k`).

Versions before 2.26.0 do not know Higgs either. Before installing one, move every presenter pinned to
Higgs back to Qwen (`emcee presenter edit <id> --clear-tts-model`) or unpin it, and set
`[tts.mlx_audio] model` to the Qwen model; otherwise those presenters' packages fail.

A moved presenter never reuses clips from the other backend, so its next packages re-render.

## Announcement pieces

transmitter writes short announcement texts, `piece-<id>.txt`, into `interstitials/pieces/` in the
station folder. `emcee pieces` voices each one that is still missing, checks the take, and leaves
`piece-<id>.mp3`. What transmitter does with them is in
[playout-setup.md](playout-setup.md#76-concert-announcements).

    emcee pieces <station root>/interstitials/pieces --presenter <id> --dry-run
    emcee pieces <station root>/interstitials/pieces --presenter <id> --limit 5

- Use a presenter pinned to `mlx_audio`. `[tts.mlx_audio] stt_model` must be set.
- A take fails if it runs away in length, has a clipped start, contains no speech, or its transcript
  does not match the text (names may match by sound). After `--max-takes` bad takes (default 4) it
  leaves `piece-<id>.failed`, a JSON file with the reason and the last transcript.
- If the take sounded right and only the transcript differs, write `piece-<id>.expect` with the text to
  compare against, then delete the `.failed` file.
- It touches no package and takes no station lock. A second run prints `another emcee pieces is
  running` and exits 0. With the station folder not mounted it exits 1 (`<dir> does not exist (share
  not mounted?)`).

**Run it on a schedule** from its own venv, so that it does not change with the `emcee` you use by
hand. From a checkout, not editable:

    python3 -m venv ~/.venvs/emcee-pieces
    ~/.venvs/emcee-pieces/bin/pip install ./packages/herder ./packages/emcee

This agent runs it every 15 minutes. Set the two variables on the first lines, then paste it:

```sh
STATION_ROOT="/path/to/station"     # the delivered-packages folder
PRESENTER="casey"                   # a presenter pinned to mlx_audio

cat > ~/Library/LaunchAgents/com.example.emcee-pieces.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.example.emcee-pieces</string>
  <key>ProgramArguments</key>
  <array>
    <string>$HOME/.venvs/emcee-pieces/bin/emcee</string>
    <string>pieces</string>
    <string>$STATION_ROOT/interstitials/pieces</string>
    <string>--presenter</string><string>$PRESENTER</string>
  </array>
  <key>StartInterval</key><integer>900</integer>
  <key>StandardOutPath</key><string>$HOME/.emcee/pieces.log</string>
  <key>StandardErrorPath</key><string>$HOME/.emcee/pieces.log</string>
</dict>
</plist>
EOF
plutil -lint ~/Library/LaunchAgents/com.example.emcee-pieces.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.emcee-pieces.plist
```
