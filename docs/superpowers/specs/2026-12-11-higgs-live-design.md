# Higgs on air: sampling control, model hygiene, Higgs calibration (emcee)

Date: 2026-12-11. Status: draft for review.

## Review mode and stakes

**Review mode: Opus.** The second spec/plan reviewer and the final branch reviewer run on Opus.

**Stakes.** emcee voices DJ clips for a personal, non-commercial station. Nothing in this change
deletes or overwrites user data. Re-voicing already clears and rewrites `dj_audio`, and this change
doesn't alter that path. **No strict surfaces.** Two areas get extra review attention:
- **Machine stability (the server lock and model unloading).** Qwen 1.7B bf16 (~12 GB peak while
  generating) and Higgs 8-bit (~9–9.5 GB peak) cannot both stay loaded on this 16 GB Mac. A recent system crash was partly caused by
  loading Higgs for a test while Qwen was still resident.
- **The render fingerprint change.** If it is wrong, re-voices either silently reuse clips that don't
  match the current settings, or re-render everything at once (time cost only).

## Why

Hosted Voxtral is going away (free Mistral API access ends, its content filter blocks harmless lines,
and it stalls). Its presenters need a local model. A blind bake-off (2026-12-07 to 12-10) chose **Higgs
Audio v3 4B, 8-bit** for Phil and Prine. Kurt and Hunter stay on Qwen3-TTS 1.7B bf16, and Monroe goes
to Qwen for now.

Two problems came up while preparing this:

1. **Sampling is uncontrolled.** emcee sends no sampling settings. mlx-audio 0.6.10, in production
   since 2026-12-11, fills missing fields from the model's `generation_config.json`. That moved Qwen from
   0.5.8's temperature 0.7 / top_p 0.95 / top_k 40 / repetition_penalty 1.0 to 0.9 / 1.0 / 50 / 1.05.
   The operator hears more voice variation between chunks after the upgrade. Higgs's model folder has no
   `generation_config.json`, so every Higgs bake-off render used the server fallback, 0.7 / 0.95 / 40.
   Higgs's own code default is temperature 1.0 with no top-k/top-p limit. A server upgrade should never
   again change how emcee sounds without anyone noticing, and the operator wants to tune sampling per
   voice (a Monroe-on-Higgs re-test at other temperatures is planned).
2. **Models stack in memory.** The mlx-audio server keeps every model it has loaded, with no eviction.
   `DELETE /v1/models?model_name=…` drops the server's reference. As measured 2026-12-11 on 0.6.10, the
   process footprint does not shrink while idle, but the next model reuses that memory (Qwen + whisper
   6.2 GB → delete → Higgs 5.4 → delete → Qwen 4.7, idle footprints; generation peaks are the larger
   figures above). Only a server restart frees it. `emcee pieces` runs
   on its own launchd schedule, so it can overlap a hand-run command.

## Goals

- G1. emcee sends `temperature`, `top_p`, `top_k` and (where the model honours it) `repetition_penalty`
  explicitly on every mlx_audio speech request, using values emcee resolves.
- G2. Sampling resolves per model, then per presenter, then per render (see "Sampling resolution").
- G3. Higgs 8-bit is a calibrated, selectable mlx_audio model with a stable name.
- G4. emcee never leaves the server holding a model other than the one it is using, and never leaves
  models loaded after it finishes.
- G5. Two emcee commands never use the mlx-audio server at the same time.
- G6. Changing a sampling setting takes effect on the next re-voice (no stale clip reuse), and
  `emcee status` shows the drift.

## Non-goals

- Restarting or otherwise managing the mlx-audio launchd service from emcee. The operator decided
  against it; the runbook documents `launchctl kickstart -k gui/$(id -u)/com.lma-radio.mlx-audio` for
  getting memory back.
- Patching mlx-audio, or running a proxy in front of it.
- Higgs inline control tags (`<|emotion:…|>`). Deferred: they would need `speech_text` protection,
  stripping for other backends and STT, and a prompt whitelist.
- Moving interstitials (`emcee pieces`) to Higgs.
- Switching any presenter's live config. Go-live (Phil and Prine to Higgs, Monroe to Qwen) is an
  operator step after this ships. So are the sampling re-tune listening sessions.
- A seed control. The server supports `seed`, but deterministic takes are not asked for. (Builder:
  adding a `seed` passthrough to `emcee say` only is acceptable if trivial; not required.)

## Anti-goals

- A sampling change that silently reuses old clips, so the operator thinks they are hearing the new
  setting and is not.
- Marking every existing voiced show "drifted" just because older records carry no sampling.
- A lock that makes a scheduled `emcee pieces` run fail noisily or alert because a hand-run command
  holds the server.
- Any path where emcee loads a second TTS model while another TTS model stays resident.

## Approaches considered

- **A. Extend emcee's existing mlx_audio provider and resolution (chosen).** Sampling joins model
  resolution, the server lock and unloading live in the provider/factory layer, and Higgs gets a
  registry entry. Small, testable offline with the existing fake transports, and no new moving parts.
- B. A local proxy in front of mlx-audio that injects sampling and serialises access. Rejected: it is
  another service to run, and the operator doesn't want emcee managing services.
- C. Patch mlx-audio (eviction, defaults). Rejected: it forks code the operator doesn't own, and
  server patches were ruled out in the unload decision.

## Design

### 1. Model registry

Today `tts/calibration.py` holds `CALIBRATED_MODELS: dict[model_id, ModelCalibration]`, and
`resolve.py` rejects any mlx model outside it. Extend this into a per-model registry entry carrying:
- the guard calibration (unchanged shape; frame rate per model);
- the **accepted sampling settings** (Qwen: all four; Higgs: temperature, top_p, top_k. Higgs's
  `generate()` drops `repetition_penalty`, verified in mlx-audio 0.6.10
  `higgs_audio_v3/model.py`);
- the **built-in sampling defaults**:
  - Qwen 1.7B bf16: `temperature 0.7, top_p 0.95, top_k 40, repetition_penalty 1.0` (what every
    existing Qwen clip was rendered with on 0.5.8).
  - Higgs 8-bit: `temperature 0.7, top_p 0.95, top_k 40` (what the bake-off used and the operator
    approved). **Provisional:** these are the server's fallback, not Higgs's reference settings
    (temperature 1.0, no top-k/top-p limit), and they are untested against them. Expect them to change
    after post-ship listening tests. Changing them is a one-line registry edit; Higgs sampling is always
    in its fingerprint, so a change re-renders correctly.
  - **"No limit" must be expressible** so the reference settings can be tried: the registry declares
    per model how each setting turns off (Higgs: `top_p = 1.0`, `top_k = 0`; mlx-audio 0.6.10 treats
    `top_k <= 0` as no limit). The range checks in section 2 allow those values for models that declare
    them.

Structure (one dataclass, or calibration plus a sibling table) is the builder's call.

**Stable name vs. server id.** Higgs is a local converted folder; the server identifies it by path.
The registry key is a short stable name, `higgs-audio-v3-4b-8bit`, used in presenter `tts_model`,
`[tts.mlx_audio] model`, the render fingerprint and `dj_audio.tts.model`. Config maps names to
server ids:

```toml
[tts.mlx_audio.paths]
"higgs-audio-v3-4b-8bit" = "/Users/shawn/.mlx-audio/models/higgs-audio-v3-4b-8bit"
```

A name with no `paths` entry is sent to the server as-is (Qwen's HF id keeps working unchanged). A
registry model that needs a path and has none is a resolution error naming the key to set. Whether the
registry marks "needs a local path" or the error comes from the server's preflight is the builder's
call; a clear message before any LLM spend is required.

### 2. Sampling resolution

For an mlx_audio render, each accepted setting resolves first match wins:
1. `emcee say --temperature/--top-p/--top-k/--repetition-penalty` (per render);
2. presenter `[tts_sampling]` table;
3. config `[tts.mlx_audio.sampling."<model name>"]`;
4. the registry's built-in default.

Presenter TOML:

```toml
tts = "mlx_audio"
tts_model = "higgs-audio-v3-4b-8bit"
[tts_sampling]
temperature = 0.6
```

Rules:
- `[tts_sampling]` is allowed only with `tts = "mlx_audio"` (as `tts_model` is today). Keys are
  strict: an unknown key is a load error.
- Ranges: temperature > 0 and ≤ 2; top_p > 0 and ≤ 1; top_k an integer ≥ 1; repetition_penalty ≥ 1
  and ≤ 2.
- A setting the resolved model does not accept (from any layer) is a `TTSResolutionError` naming the
  model and the setting. It is checked at resolution (the model may come from config), before any LLM
  spend.
- `emcee presenter edit` gains `--temperature/--top-p/--top-k/--repetition-penalty` and matching
  `--clear-*` flags. `presenter show` and `list` show non-default sampling.
- `say` sampling flags need the render to resolve to mlx_audio (usage error otherwise), like
  `--tts-model`.
- `TTSResolution` carries the resolved sampling (a frozen mapping of only the accepted settings).
  `MlxAudioProvider` sends exactly those fields on every speech request, the preflight included.

### 3. Fingerprint, record, drift

- **Render fingerprint** (`audio._render_key`): add the resolved sampling when it differs from the
  model's **legacy baseline**. For Qwen 1.7B bf16, the baseline is the 0.5.8 server defaults
  (0.7 / 0.95 / 40 / 1.0). Existing Qwen clips keep their keys, so no mass re-render. Any change from
  the baseline changes the key. Models with no pre-existing clips (Higgs) have no baseline: their
  sampling is always in the key. Keep the baseline a frozen constant separate from the built-in
  default, so a later default change does invalidate correctly.
  - **Known gap to check at build time:** clips rendered on 0.6.10 between 2026-12-11 01:09 and ship
    used 0.9 / 1.0 / 50 / 1.05 but carry baseline keys. `voiced_on` is a local date (newest clip only)
    and pieces mp3s carry no record, so the listing works by date and file mtime and may include a
    few clips from before 01:09. The builder lists, in the handback: station packages with
    `dj_audio.voiced_on >= 2026-12-11` and a Qwen record, and `piece-*.mp3` files with mtime on or
    after 2026-12-11. The operator decides about re-voicing them; nothing automatic.
- **Record** (`TTSRecord` in `dj_audio.tts`): add `sampling` (a dict of the sent settings). Older
  records lack it. Nothing outside emcee reads `dj_audio.tts`; verified that llama and transmitter don't
  read its subfields.
- **Drift** (`_TtsNow`, `emcee status`, `run --keep-script --drifted`): a show is drifted when its
  recorded sampling differs from what its presenter now resolves to. **A record without `sampling` is
  compared as the model's legacy baseline**, so old Qwen shows are not drifted under default settings.
  For a model with no baseline, a missing record means unknown, and it is not marked drifted. Display:
  `(now: new sampling)`, alongside the existing `(now: new model)`; `--json` adds the sampling to
  `tts_now`.

### 4. Server lock

- A non-blocking `fcntl.flock` on `<emcee root>/mlx-audio.lock` (local disk), written with the
  holder's pid and command line for messages.
- **Who takes it:** any emcee command that will make a request to the mlx-audio server (TTS on
  mlx_audio, STT verification via `[tts.mlx_audio] stt_model`, `presenter --transcribe`, `pieces`). It
  is taken after config/resolution checks and before the first server request (preflight). It is held
  until the command's last server request and its end-of-run unload are done.
  - My call: a whole `emcee run` holds it for the run, LLM scripting time included. This prevents
    another command from reloading a model between packages. Cost: a scheduled `pieces` run skips while
    a long batch runs; it catches up on its next schedule.
- **When held:**
  - `emcee pieces` prints `the mlx-audio server is in use by <holder>` and exits 0. It already exits 0
    (printing `another emcee pieces is running`) when its own `pieces.lock` is held.
  - Every other command refuses with exit 1: `the mlx-audio server is in use by <holder>; try again
    when it finishes`. No waiting.
- **Non-emcee tools take it too.** The lock helper lives in an importable emcee module, so `scripts/`
  (run with the repo venv, where emcee is installed) can take it. `scripts/mlx_audio_calibrate.py` and
  the opt-in live test take the lock and use unload-before-use. While they hold it, the scheduled
  `pieces` (launchd, every 900 s) skips instead of loading Qwen plus whisper mid-calibration. Why:
  DELETE only drops the server's dict entry, and a request already running keeps its own reference.
  So unloading a model under another client's in-flight render still leaves two models resident. The
  lock, not the unload, is what prevents that. Ad-hoc tools that ignore the lock are a documented
  operator risk (runbook).
- Commands that never touch the server (a Voxtral-only run with no mlx verification, `status`, `move`)
  don't take it.
- Does not replace or interact with the station lock or `pieces.lock`. Lock order (server lock vs.
  station lock vs. pieces.lock) must be fixed and documented to rule out deadlock. Builder's call which
  order; the per-package station lock is taken repeatedly inside a run, so the server lock outside it
  is the natural choice.

### 5. Unloading

- **Before use:** after taking the lock, and again before a mid-run switch to a different TTS model
  (`emcee run` builds a provider per package, so a mixed sweep switches at each package whose presenter
  uses a different model; no reordering by model, my call: the operator voices one profile at a time, so
  switches are rare and a cold reload is acceptable),
  emcee calls `GET /v1/models`. That lists loaded models (verified: it returns `models.keys()` in
  0.6.10). emcee then `DELETE`s every listed model except the TTS model about to be used and the
  configured `stt_model` (when this command will use STT).
- **After use:** when the command finishes (success, failure, or Ctrl-C, best effort, in a `finally`),
  emcee `DELETE`s every model it used, STT included. This protects later non-emcee loaders (bake-off
  and calibration scripts, manual tests), which take no lock.
- Compare model ids against the **server id** (the path for Higgs, from `[tts.mlx_audio.paths]`), not
  the stable name.
- `204` and `404` both count as success. A server that is down or errors on unload produces a warning
  on stderr and never fails the command or changes its exit code.
- Config: `[tts.mlx_audio] unload_after = true` (default) turns off only the after-use unload.
  Unload-before-use is always on.

### 6. Higgs model folder and calibration

- **Rebuild script** `scripts/build_higgs_8bit.py` (or `.sh`): converts `bosonai/higgs-audio-v3-tts-4b`
  with `mlx_audio.convert -q --q-bits 8 --q-group-size 64` into `~/.mlx-audio/models/higgs-audio-v3-4b-8bit`.
  Then it applies the codec fix: the conversion drops the 528 codec tensors, so copy them from the bf16
  `model.safetensors` into `codec.safetensors` and add them to the index. Without the fix, loading fails
  with `No safetensors with codec prefix 'tied.embedding.modality_embeddings.0.model.'`. The existing
  working folder `~/tts-bakeoff/round2/models/higgs-v3-4b-8bit` is the reference to compare against
  (tensor list and dtypes, and a render check).
- **Calibration:** generalise `scripts/mlx_audio_calibrate.py` to take the model and sampling, and
  calibrate Higgs 8-bit on the production server at **both** its provisional defaults (0.7 / 0.95 / 40)
  **and** its reference settings (temperature 1.0, no top-k/top-p limit). Ship constants that hold for
  both (the looser of the two), so moving the default within that range after the listening tests needs
  no recalibration. A setting outside that range (e.g. temperature above 1.0) is not blocked, but the
  runbook says to re-run the calibration check first. Measure the
  frame rate (Higgs uses a delay pattern over 8 codebooks; the guard's tokens-to-seconds conversion must
  be right for it). Record evidence in
  `docs/superpowers/2026-12-NN-higgs-calibration.md` as the Qwen calibrations were. **Re-check
  `PREFLIGHT_MAX_TOKENS = 200`** against Higgs's frame rate.
- Calibration renders need the production server with Qwen unloaded. The calibration script itself
  should use the same unload-before-use behaviour (or call the emcee helper).

### 7. Docs and runbook

- README: Higgs folder build, `[tts.mlx_audio.paths]`, sampling config/presenter/flags, the server lock,
  unloading, and `launchctl kickstart -k` to free memory.
- `packages/emcee/CLAUDE.md`: the new rules (lock, unload, sampling resolution, fingerprint baseline).
- Fix the stale `mlx-audio 0.5.8` reference in `tts/mlx_audio.py`'s module docstring.

### 8. Rollout (operator steps, in the runbook; not plan tasks)

There are two emcee installs: the signed binary (`~/.local/bin/emcee`) for hand runs, and the scheduled
pieces venv (`~/.venvs/emcee-pieces`, a non-editable snapshot install). The lock only protects anything
once **both** carry it. The plan ends at merge. Release, and reinstall of both installs, follow the
usual release flow and are the operator's call. The runbook gives the order: release; reinstall the
pieces venv and the binary back to back; until both are updated, avoid hand runs that overlap a pieces
interval. Calibrating Higgs happens before release (the registry entry ships with the constants), from
the repo venv, holding the lock via the script.

## Testing

Offline, deterministic, with the existing fake `httpx` transports:
- sampling resolution order, rejection of unaccepted settings, ranges, presenter strictness;
- request bodies carry exactly the resolved fields (preflight too);
- fingerprint unchanged for Qwen at baseline (pin with an existing key literal), changed off baseline,
  Higgs always includes sampling;
- drift: old record without sampling at baseline → not drifted; changed presenter sampling → drifted;
- lock: second holder refused (exit 1); pieces skips (exit 0); lock released on exceptions;
- unload: before-use deletes everything except the current TTS model and STT; after-use deletes what
  was used; server down → warning, exit code unchanged; 404 tolerated; path vs. name compared correctly.
Live, opt-in: one Higgs `emcee say` render through the production server, confirming the server log
shows the sent sampling and `GET /v1/models` lists only Higgs (+ STT) during and nothing after.

## Left to the builder

Registry structure; lock order and helper placement; how unload hooks into each command (context
manager vs. explicit calls); exact output wording beyond the messages above; rebuild script language;
whether `pieces` and `transcribe` share one lock helper with `run`/`voice`/`say`.
