# Higgs on air (emcee) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** emcee sends explicit, per-model/per-presenter/per-render sampling on every mlx-audio request, selects Higgs Audio v3 4B 8-bit by a stable name, keeps only the model in use resident on the mlx-audio server, and serialises server use across emcee commands with a lock.

**Architecture:** A per-model registry (`tts/registry.py`) replaces `CALIBRATED_MODELS` and carries calibration, default sampling, no-limit values, fixed request fields, the legacy fingerprint baseline and whether a local path is needed. `resolve_tts` layers sampling and maps the stable name to a server id; the provider sends both. A new lock module (`mlx_lock.py`) and a session object (`mlx_session.py`: GET/DELETE `/v1/models`, unload-before-use, after-use) are wired into `voice`, `run`, `say`, `pieces` and `presenter --transcribe`. The render key, `dj_audio.tts` record, kept-clip warning and drift all learn sampling, with Qwen's 0.5.8 defaults as the legacy baseline so no existing clip re-renders.

**Tech Stack:** Python 3.12, pydantic v2, typer, httpx (`MockTransport` in tests), `fcntl.flock`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-11-higgs-live-design.md` (approved, reviewed; do not change it). Executors read both.

## Execution setting

- Worktree: `/Users/shawn/projects/llama/.claude/worktrees/higgs-live`, branch `higgs-live`, its OWN `.venv`.
- Every test command runs from the worktree as `./.venv/bin/python -m pytest ...`. Never a bare `pytest` (the repo-root venv imports the main checkout's source).
- Offline tasks must make **no HTTP request to any real server** (port 8000 is production) and run no `launchctl`. Task 8 adds an autouse fixture that fakes the unloader for every emcee test not marked `live`; until then no code path makes the new GET/DELETE calls.
- After every task: `./.venv/bin/python -m pytest -q` is green (count = baseline + the task's new tests, minus none). Commit per task.
- Tasks marked **PRODUCTION PAUSE (pre-authorized)** use the production mlx-audio server. The operator authorized pausing production at any time during this implementation (2026-12-11), so no approval is needed to start one. The orchestrator itself (not an implementer) does it: first confirm no `emcee` process is running (`pgrep -fl emcee`; if one is, wait for it), then `launchctl bootout gui/$(id -u)/com.lma-radio.emcee-pieces`, run the task, and **always** restore afterwards, on failure too: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.lma-radio.emcee-pieces.plist`, then confirm with `launchctl list | grep emcee-pieces`. Report the pause and restore times (from `date`) to the operator. Implementer subagents never run `launchctl`.
- **Provisional Higgs constants (how the suite stays green before measurement):** Task 1 registers Higgs with clearly-marked provisional calibration constants and `provisional=True`, plus a `strict=True` xfail test asserting no registry entry is provisional. The suite is green (the xfail fails as expected). Task 16 swaps in the measured constants, sets `provisional=False`, and must delete the xfail marker (a strict xfail that passes turns the suite red, so it cannot be forgotten). The branch is not merge-ready until Task 16 is done.

## Global Constraints

- Stable registry name for Higgs: `higgs-audio-v3-4b-8bit`. Qwen's name stays its HF id `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16`.
- Built-in sampling defaults: Qwen `temperature 0.7, top_p 0.95, top_k 40`; Higgs `temperature 0.7, top_p 0.95, top_k 40` (provisional per spec; not to be changed in this plan).
- Qwen legacy baseline (frozen, separate constant from the default): `0.7 / 0.95 / 40`. Higgs has no baseline.
- Fixed request fields: Qwen sends `repetition_penalty = 1.0`; Higgs sends none. `repetition_penalty` is never tunable (a load error in `[tts_sampling]`).
- Higgs declares no-limit values `top_p = 1.0`, `top_k = 0`. Qwen declares none.
- Ranges: temperature > 0 and ≤ 2; top_p > 0 and ≤ 1; top_k an integer ≥ 1, or the model's declared no-limit value.
- Sampling resolution, first match wins: `say --temperature/--top-p/--top-k` → presenter `[tts_sampling]` → config `[tts.mlx_audio.sampling."<model name>"]` → registry default.
- Server id: the `[tts.mlx_audio.paths]` value, expanduser'd (relative paths are a config load error); else the name itself. The stable name (never the server id) goes in the render key, `TTSRecord.model` and drift.
- Lock file: `<emcee root>/mlx-audio.lock`, non-blocking `fcntl.flock`, `fcntl` imported guarded.
- Held-lock messages: `emcee pieces` prints `the mlx-audio server is in use by <holder>` and exits 0; every other command fails with `the mlx-audio server is in use by <holder>; try again when it finishes`, exit 1.
- Unload: `204` and `404` both count as success. Before-use is always on; `[tts.mlx_audio] unload_after` (default `true`) gates only the after-use unload. After-use failure is a stderr warning and never changes the exit code.
- All three locks (server, station, pieces) stay try-once/non-blocking.
- Higgs model folder in production: `~/.mlx-audio/models/higgs-audio-v3-4b-8bit` (copied from `~/tts-bakeoff/round2/models/higgs-v3-4b-8bit`).
- emcee, llama and transmitter never import each other; llama's `DJAudioTTS` is a hand-kept copy.

## Review Focus

1. **`~` path in `[tts.mlx_audio.paths]`** (relative paths are refused at config load) — request bodies and DELETEs carry the absolute expanded path; render key, record and drift carry `higgs-audio-v3-4b-8bit`. Pinned in Task 3 (resolution) and Task 4 (request body).
2. **TOML `temperature = 1` vs `1.0`** (and a recorded JSON `1` vs `1.0`) — same render key, no drift, no kept-clip warning. Pinned in Task 5 and Task 6.
3. **Ctrl-C or an exception mid-command** — the lock file is released, the after-use unload is attempted, a failing unload only warns. Pinned in Task 8 (session) and Task 9 (`voice` raising mid-process).
4. **A mixed `emcee run` sweep (Qwen, Higgs, Qwen packages)** — before-use runs at each switch; a 500 from `GET /v1/models` at a switch stops the run there with `not attempted:` for that package and the rest, exit 1, and earlier packages keep their audio. Pinned in Task 9.
5. **A hosted-only `voice`/`run` with no mlx verification** — never creates or locks `mlx-audio.lock`, never calls GET/DELETE. Pinned in Task 9.

---

### Task 0: Worktree, venv, baseline

**Files:** none in the repo.

- [ ] **Step 1: Create the worktree and branch**

```bash
cd /Users/shawn/projects/llama
git worktree add .claude/worktrees/higgs-live -b higgs-live main
cd .claude/worktrees/higgs-live
python3 -m venv .venv
./.venv/bin/pip install -e packages/herder -e "packages/llama[dev]" -e packages/emcee -e "packages/transmitter[dev]"
```

- [ ] **Step 2: Prove the venv imports the worktree**

Run: `./.venv/bin/python -c "import emcee, llama; print(emcee.__file__, llama.__file__)"`
Expected: both paths under `.claude/worktrees/higgs-live/packages/`.

- [ ] **Step 3: Baseline**

Run: `./.venv/bin/python -m pytest -q 2>&1 | tail -3`
Expected: all pass; record the passed/skipped/deselected counts in the task report. Every later task states its count against this.

---

### Task 1: Model registry (implementer: Sonnet)

**Files:**
- Create: `packages/emcee/src/emcee/tts/registry.py`
- Modify: `packages/emcee/src/emcee/tts/calibration.py` (drop `CALIBRATED_MODELS` and the Qwen table; keep `ModelCalibration`, `QWEN3_TTS_1_7B_BASE`, guard math; fix the docstring's pointer to the registry)
- Modify (callers, mechanical): `packages/emcee/src/emcee/tts/resolve.py`, `packages/emcee/src/emcee/tts/__init__.py` (`MLX_MODELS[name].calibration` instead of `CALIBRATED_MODELS[name]`; no behaviour change yet)
- Modify tests: `packages/emcee/tests/mlx_helpers.py`, `test_resolve.py` (lines using `CALIBRATED_MODELS`), `test_calibration_measured.py`, `test_mlx_live.py` (import only)
- Create test: `packages/emcee/tests/test_registry.py`

**Interfaces — Produces** (in `emcee.tts.registry`):
- `SAMPLING_KEYS = ("temperature", "top_p", "top_k")`
- `@dataclass(frozen=True) class Sampling: temperature: float; top_p: float; top_k: int` with `as_dict() -> dict` returning `{"temperature": float(t), "top_k": int(k), "top_p": float(p)}` (canonical: floats as floats, so `1` and `1.0` are equal).
- `@dataclass(frozen=True) class MlxModel: calibration: ModelCalibration; default_sampling: Sampling; no_limit: Mapping[str, float | int] = {}; fixed_fields: Mapping[str, float | int | str] = {}; legacy_baseline: Sampling | None = None; needs_path: bool = False; provisional: bool = False` (use `field(default_factory=dict)` / `MappingProxyType` for the mappings).
- `QWEN_LEGACY_BASELINE = Sampling(0.7, 0.95, 40)` — a separate constant object from Qwen's `default_sampling`, with a comment: frozen; the 0.5.8 server defaults every pre-existing Qwen clip was rendered with; never edit when the default moves.
- `HIGGS_AUDIO_V3_4B_8BIT = "higgs-audio-v3-4b-8bit"`.
- `MLX_MODELS: dict[str, MlxModel]` with two entries:
  - `QWEN3_TTS_1_7B_BASE`: today's measured `ModelCalibration` moved verbatim, `default_sampling=Sampling(0.7, 0.95, 40)`, `fixed_fields={"repetition_penalty": 1.0}`, `legacy_baseline=QWEN_LEGACY_BASELINE`.
  - `HIGGS_AUDIO_V3_4B_8BIT`: `ModelCalibration(frame_rate_hz=25.0, cap_floor_s=8.0, cap_s_per_char=0.12, max_floor_s=4.0, max_s_per_char=0.12, min_s_per_char=0.03, min_slack_s=1.0, cap_margin_s=1.0)` under a `# PROVISIONAL — replaced by measured constants in plan Task 16; do not air` comment, `default_sampling=Sampling(0.7, 0.95, 40)`, `no_limit={"top_p": 1.0, "top_k": 0}`, `needs_path=True`, `provisional=True`.
- `sampling_problem(name: str, entry: MlxModel, s: Sampling) -> str | None` — the full range rule from Global Constraints; a value equal to `entry.no_limit[key]` is always allowed. Message names the model and the setting, e.g. `mlx_audio model 'mlx-community/...' does not allow top_k = 0 (top_k is an integer >= 1)`.
- `canonical_sampling(raw: object) -> dict | None` — a dict with exactly the three keys, numeric (not bool), → the `as_dict()` form; anything else → `None`.
- `recorded_sampling(tts: Mapping) -> dict | None` — `tts["sampling"]` canonicalised when the key is present (malformed → `None`); when absent, the record model's `legacy_baseline.as_dict()`, else `None`.
- `sampling_drifted(tts: Mapping, now: dict | None) -> bool | None` — truth table: `now is None` → `False`; recorded (per `recorded_sampling`) is `None` → `None` (unknown, never drifted); else `recorded != now`. Callers apply it only when backend and model already match.

`tests/mlx_helpers.py`: `TEST_SAMPLING = Sampling(0.7, 0.95, 40)`; `calibrate_test_model(monkeypatch, *models)` now does `monkeypatch.setitem(registry.MLX_MODELS, model, MlxModel(calibration=TEST_CAL, default_sampling=TEST_SAMPLING))`. Update the module docstring (no `CALIBRATED_MODELS`).

- [ ] **Step 1: Write failing tests in `test_registry.py`**

```python
def test_qwen_entry_carries_defaults_fixed_field_and_separate_baseline():
    q = MLX_MODELS[QWEN3_TTS_1_7B_BASE]
    assert q.default_sampling.as_dict() == {"temperature": 0.7, "top_k": 40, "top_p": 0.95}
    assert dict(q.fixed_fields) == {"repetition_penalty": 1.0}
    assert q.legacy_baseline is QWEN_LEGACY_BASELINE and q.legacy_baseline is not q.default_sampling
    assert not q.needs_path and dict(q.no_limit) == {}

def test_higgs_entry_needs_path_declares_no_limits_and_sends_no_fixed_fields():
    h = MLX_MODELS["higgs-audio-v3-4b-8bit"]
    assert h.needs_path and dict(h.fixed_fields) == {} and h.legacy_baseline is None
    assert dict(h.no_limit) == {"top_p": 1.0, "top_k": 0}

def test_as_dict_is_canonical():
    assert Sampling(1, 1, 40).as_dict() == Sampling(1.0, 1.0, 40).as_dict()
    assert json.dumps(Sampling(1, 1, 40).as_dict(), sort_keys=True) == \
        '{"temperature": 1.0, "top_k": 40, "top_p": 1.0}'

@pytest.mark.parametrize("s,ok", [
    (Sampling(0.7, 0.95, 40), True), (Sampling(2.0, 1.0, 1), True),
    (Sampling(0.0, 0.95, 40), False), (Sampling(2.01, 0.95, 40), False),
    (Sampling(0.7, 0.0, 40), False), (Sampling(0.7, 1.01, 40), False),
    (Sampling(0.7, 0.95, 0), False), (Sampling(0.7, 0.95, -1), False)])
def test_sampling_problem_ranges_on_qwen(s, ok): ...  # None iff ok; message names model + setting

def test_top_k_zero_allowed_only_where_declared():
    assert sampling_problem(HIGGS, MLX_MODELS[HIGGS], Sampling(1.0, 1.0, 0)) is None
    assert "top_k" in sampling_problem(QWEN, MLX_MODELS[QWEN], Sampling(1.0, 1.0, 0))

def test_recorded_sampling_and_drift_truth_table():
    q = {"backend": "mlx_audio", "model": QWEN, "voice": "clone:x"}
    base = QWEN_LEGACY_BASELINE.as_dict()
    assert recorded_sampling(q) == base
    assert sampling_drifted(q, base) is False
    assert sampling_drifted(q, {**base, "temperature": 0.9}) is True
    assert sampling_drifted({**q, "sampling": {"temperature": 1, "top_p": 1, "top_k": 40}},
                            {"temperature": 1.0, "top_p": 1.0, "top_k": 40}) is False
    h = {"backend": "mlx_audio", "model": HIGGS, "voice": "clone:x"}
    assert sampling_drifted(h, base) is None            # no baseline: unknown
    assert sampling_drifted({**q, "sampling": "junk"}, base) is None
    assert sampling_drifted({"backend": "voxtral", "model": "m", "voice": "v"}, None) is False
```

And in `test_calibration_measured.py`, read the Qwen calibration as `MLX_MODELS[QWEN3_TTS_1_7B_BASE].calibration`, and add the tripwire:

```python
@pytest.mark.xfail(strict=True, reason="Higgs constants are provisional until plan Task 16")
def test_no_registry_entry_is_provisional():
    assert not [n for n, m in MLX_MODELS.items() if m.provisional]
```

- [ ] **Step 2: Run** `./.venv/bin/python -m pytest packages/emcee/tests/test_registry.py -q` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement `registry.py`, trim `calibration.py`, update the callers and the test references listed above.**
- [ ] **Step 4: Run** `./.venv/bin/python -m pytest packages/emcee/tests -q` — Expected: PASS, one xfailed.
- [ ] **Step 5: Full suite** `./.venv/bin/python -m pytest -q` green; commit `emcee: per-model mlx registry (sampling defaults, fixed fields, baseline; Higgs provisional)`.

---

### Task 2: Config and presenter schema (implementer: Sonnet)

**Files:**
- Modify: `packages/emcee/src/emcee/config.py` (new `TTSSampling`; `MlxAudioConfig.paths`, `.sampling`, `.unload_after`; the `config init` template's commented `[tts.mlx_audio]` block gains the three keys)
- Modify: `packages/emcee/src/emcee/presenters.py` (`Presenter.tts_sampling`)
- Test: `packages/emcee/tests/test_config.py`, `packages/emcee/tests/test_presenters.py`

**Interfaces — Produces:**
- `class TTSSampling(_StrictModel): temperature: float | None = None; top_p: float | None = None; top_k: StrictInt | None = None` — structural checks at load: temperature `> 0, <= 2`; top_p `> 0, <= 1`; top_k `>= 0`; a bool for temperature/top_p is rejected (validator). Unknown keys (e.g. `repetition_penalty`) are a load error through `extra="forbid"`. Method `values() -> dict` with only the non-None keys.
- `MlxAudioConfig.paths: dict[str, str] = {}`, `.sampling: dict[str, TTSSampling] = {}`, `.unload_after: bool = True`. A `paths` value that is not absolute after `expanduser()` is a load error (`must be an absolute path or start with ~`): the launchd pieces job and hand runs have different working directories, so a relative path would name different folders. A model validator rejects any `paths`/`sampling` key that is not in `emcee.tts.registry.MLX_MODELS`, naming the key and the known names. **Import the registry lazily inside the validator** (`emcee.tts` imports `emcee.config`; a module-level import is circular).
- `Presenter.tts_sampling: TTSSampling | None = None`; the presenter validator rejects it unless `tts == "mlx_audio"` (`tts_sampling is allowed only with tts = "mlx_audio"`). `save_presenter` drops `tts_sampling` when it is None or has no values (so clearing all three removes the table).

- [ ] **Step 1: Failing tests**

```python
def test_tts_sampling_round_trips_and_is_strict(tmp_path):
    # presenter TOML with tts = "mlx_audio", tts_model, [tts_sampling] temperature = 0.6 loads;
    # tts_sampling.values() == {"temperature": 0.6}
def test_repetition_penalty_in_tts_sampling_is_a_load_error(tmp_path): ...  # PresenterError
def test_tts_sampling_needs_mlx_pin(tmp_path): ...   # tts = "voxtral" + [tts_sampling] -> PresenterError
@pytest.mark.parametrize("table", ["temperature = 0", "temperature = 2.5", "top_p = 0",
                                   "top_p = 1.5", "top_k = -1", "top_k = 1.5", "temperature = true"])
def test_tts_sampling_structural_ranges(tmp_path, table): ...  # PresenterError
def test_top_k_zero_loads_structurally(tmp_path): ...  # model-specific check is resolution's (Task 3)
def test_save_drops_empty_tts_sampling(tmp_path): ...  # saved TOML has no "tts_sampling"
def test_config_paths_sampling_unload_after(tmp_path):
    # [tts.mlx_audio.paths] "higgs-audio-v3-4b-8bit" = "~/m/h"; [tts.mlx_audio.sampling."higgs-audio-v3-4b-8bit"] top_k = 0
    # loads; unload_after defaults True; "unload_after = false" loads False
def test_config_rejects_unknown_model_names_in_paths_and_sampling(tmp_path): ...
def test_config_sampling_rejects_repetition_penalty(tmp_path): ...
```

- [ ] **Step 2: Run them; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `./.venv/bin/python -m pytest packages/emcee/tests/test_config.py packages/emcee/tests/test_presenters.py -q` — PASS; also `test_no_posix_only_imports.py` still passes (lazy import).
- [ ] **Step 5: Full suite green; commit** `emcee: [tts_sampling], [tts.mlx_audio] paths/sampling/unload_after`.

---

### Task 3: Sampling and server-id resolution (implementer: Sonnet)

**Files:**
- Modify: `packages/emcee/src/emcee/tts/resolve.py`
- Test: `packages/emcee/tests/test_resolve.py`

**Interfaces:**
- Consumes: `MLX_MODELS`, `Sampling`, `sampling_problem` (Task 1); `TTSSampling`, `MlxAudioConfig.paths/sampling`, `Presenter.tts_sampling` (Task 2).
- Produces: `TTSResolution` gains two trailing fields with defaults (existing positional constructions keep working): `sampling: Sampling | None = None`, `server_id: str | None = None` (both set only for mlx_audio). `resolve_tts(config, presenter, *, backend=None, model=None, sampling: Mapping[str, float | int] | None = None)`.

Rules:
- Per setting, first non-None of: `sampling` arg → `presenter.tts_sampling` → `config.tts.mlx_audio.sampling.get(model)` → `entry.default_sampling`.
- Then `sampling_problem(...)` → `TTSResolutionError(f"{who}: {problem}")`.
- `server_id`: `str(Path(paths[model]).expanduser())` (config already guarantees it is absolute) when `model in config.tts.mlx_audio.paths`, else `model`. If `entry.needs_path` and no `paths` entry: `TTSResolutionError(f'{who}: mlx_audio model {model!r} needs its local folder: set [tts.mlx_audio.paths] "{model}" = "<model folder>"')`.
- A `sampling` arg is ignored when the resolved backend is not mlx_audio (its only caller, `say`, refuses that case first with a usage error, Task 10).
- Replace the "not calibrated" check's table with `MLX_MODELS` (message unchanged apart from the list).
- Update the module docstring's mlx paragraph.

- [ ] **Step 1: Failing tests**

```python
def test_sampling_layers_first_match_wins(...):
    # registry default 0.7/0.95/40; config sampling[model] top_k=20, top_p=0.9;
    # presenter [tts_sampling] top_p=0.8; arg temperature=0.5
    assert res.sampling == Sampling(0.5, 0.8, 20)
def test_default_sampling_when_nothing_set(...): ...         # == entry.default_sampling
def test_disallowed_value_from_config_is_resolution_error(...):  # Qwen + config top_k=0 -> names model and top_k
def test_higgs_accepts_reference_settings(...): ...          # temperature 1.0, top_p 1.0, top_k 0
def test_server_id_is_expanded_absolute_path(monkeypatch, tmp_path):
    # HOME=tmp_path; paths = {HIGGS: "~/models/h"} -> server_id == str(tmp_path / "models/h"); model == HIGGS
def test_config_rejects_relative_path(tmp_path):
    # paths = {HIGGS: "rel/h"} -> config load error naming the key and saying the path must be absolute or start with ~
def test_server_id_defaults_to_name_for_qwen(...): ...
def test_needs_path_without_paths_entry_errors_naming_the_key(...):
    # message contains '[tts.mlx_audio.paths] "higgs-audio-v3-4b-8bit"'
def test_hosted_resolution_has_no_sampling_or_server_id(...): ...
```

- [ ] **Step 2: FAIL. Step 3: Implement. Step 4:** `./.venv/bin/python -m pytest packages/emcee/tests/test_resolve.py -q` PASS.
- [ ] **Step 5: Full suite green; commit** `emcee: resolve mlx sampling layers and server ids`.

---

### Task 4: Provider sends sampling; `.sampling` everywhere (implementer: Sonnet)

**Files:**
- Modify: `packages/emcee/src/emcee/tts/mlx_audio.py` (constructor, `_post` body, `.sampling`, `.server_id`; module docstring: replace `mlx-audio 0.5.8` with the current wording "mlx-audio (0.6.10 in production)" and mention explicit sampling)
- Modify: `packages/emcee/src/emcee/tts/quality.py` (forward `sampling` and `server_id`), `tts/__init__.py` (`_mlx_provider` passes them), `tts/fake.py`, `tts/voxtral.py`, `tts/elevenlabs.py` (`self.sampling = None`)
- Test: `packages/emcee/tests/test_mlx_audio.py`, `test_quality.py`, `test_mlx_wiring.py`

**Interfaces — Produces:**
- `MlxAudioProvider(*, url, model, clone_ref, clone_text, calibration, sampling: Sampling, server_id: str | None = None, fixed_fields: Mapping = {}, timeout_s=600.0, transport=None, retry_delay_s=..., sleep=...)`. `.model` = stable name; `.server_id` = `server_id or model`; `.sampling` = `sampling.as_dict()`.
- Every speech request body (synthesize and preflight) = `{"model": server_id, "input", "response_format": "wav", "max_tokens", "ref_audio", "ref_text", **sampling.as_dict(), **fixed_fields}`.
- `QualitySpeech.sampling = getattr(inner, "sampling", None)`, `QualitySpeech.server_id = getattr(inner, "server_id", None)`.
- Factory: `sampling=resolution.sampling, server_id=resolution.server_id, fixed_fields=MLX_MODELS[resolution.model].fixed_fields`.

- [ ] **Step 1: Failing tests** (update the existing exact-key-set assertion at `test_mlx_audio.py:139` to the new set)

```python
def test_body_carries_resolved_sampling_and_qwen_fixed_field(...):
    # provider for QWEN with Sampling(0.6, 0.9, 30), fixed {"repetition_penalty": 1.0}
    # synthesize + preflight: every body has temperature 0.6, top_p 0.9, top_k 30, repetition_penalty 1.0
def test_higgs_body_has_no_repetition_penalty_and_uses_server_id(...):
    # model=HIGGS, server_id="/abs/h": body["model"] == "/abs/h"; "repetition_penalty" not in body;
    # provider.model == HIGGS
def test_sampling_is_canonical(...): ...  # Sampling(1, 1, 40) -> provider.sampling == {"temperature": 1.0, "top_k": 40, "top_p": 1.0}
def test_hosted_and_fake_sampling_is_none(): ...  # FakeSpeechProvider().sampling is None; Voxtral/ElevenLabs instances too
def test_quality_forwards_sampling_and_server_id(): ...
def test_factory_wires_resolution_into_provider(monkeypatch, ...):  # via install_mlx: body["model"] is the paths value, sampling fields present
```

- [ ] **Step 2: FAIL. Step 3: Implement. Step 4:** `./.venv/bin/python -m pytest packages/emcee/tests/test_mlx_audio.py packages/emcee/tests/test_quality.py packages/emcee/tests/test_mlx_wiring.py packages/emcee/tests/test_tts.py -q` PASS.
- [ ] **Step 5: Full suite green; commit** `emcee: mlx_audio sends explicit sampling and the server id`.

---

### Task 5: Render key and TTS record (implementer: Sonnet)

**Files:**
- Modify: `packages/emcee/src/emcee/audio.py` (`_render_key`)
- Modify: `packages/emcee/src/emcee/models.py` (`TTSRecord.sampling`), `packages/emcee/src/emcee/process.py` (record it)
- Modify: `packages/llama/src/llama/models.py` (`DJAudioTTS.sampling`, same serialisation)
- Test: `packages/emcee/tests/test_audio.py`, `test_recording.py`, `scripts/test_dj_audio_handshake.py`

**Interfaces — Produces:**
- `_render_key`: after building today's string (unchanged), if `getattr(speech, "sampling", None)` is not None and it differs from the model's legacy baseline (`MLX_MODELS.get(speech.model)`'s `legacy_baseline.as_dict()`; a model with no entry or no baseline always differs), append `"\nsampling=" + json.dumps(speech.sampling, sort_keys=True)` **before** hashing, after the chunk/tone parts.
- `TTSRecord.sampling: dict[str, float | int] | None = None`, serialised **only when not None** (a `model_serializer(mode="wrap")` that drops the key when None), so hosted/fake records stay byte-identical to today. `process_package` passes `sampling=getattr(speech, "sampling", None)`. Update `TTSRecord`'s docstring.
- llama `DJAudioTTS` gets the identical optional field and the identical omit-when-None serialiser (the handshake test compares `model_dump()`s).

- [ ] **Step 1: Pin today's Qwen key BEFORE editing `audio.py`.** On the unmodified code run:

```bash
./.venv/bin/python -c "
from types import SimpleNamespace as N; from emcee.audio import _render_key
from emcee.config import Chunking
s = N(voice='clone:0123456789abcdef', model='mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16')
print(_render_key('Hello there, and welcome.', s, chunking=Chunking(250, True), bed_key='', loud_key='\nloud=1'))"
```

Paste the printed hex into the test below as `QWEN_KEY_TODAY`.

- [ ] **Step 2: Failing tests**

```python
def test_qwen_key_unchanged_at_baseline():
    s = N(voice="clone:0123456789abcdef", model=QWEN, sampling=QWEN_LEGACY_BASELINE.as_dict())
    assert _render_key("Hello there, and welcome.", s, chunking=Chunking(250, True),
                       bed_key="", loud_key="\nloud=1") == QWEN_KEY_TODAY
def test_qwen_key_changes_off_baseline(): ...      # temperature 0.9 -> differs from QWEN_KEY_TODAY
def test_higgs_key_always_includes_sampling(): ...  # Higgs at 0.7/0.95/40 != same speech with sampling=None
def test_int_and_float_sampling_give_one_key(): ... # {"temperature": 1, ...} vs 1.0 after as_dict(): equal
def test_hosted_key_unchanged(): ...               # sampling=None: equals the pre-change formula
def test_record_carries_sampling_for_mlx_and_omits_it_for_fake(...):
    # test_recording: fake -> dj["tts"] == {"backend","model","voice"} exactly (unchanged);
    # a stub speech with sampling -> dj["tts"]["sampling"] == that dict
```

In `scripts/test_dj_audio_handshake.py`, parametrize the record over `TTSRecord(backend="voxtral", model="m", voice="v")` and `TTSRecord(backend="mlx_audio", model="higgs-audio-v3-4b-8bit", voice="clone:x", sampling={"temperature": 0.7, "top_k": 40, "top_p": 0.95})`; both must round-trip through llama's `DJAudio` with equal dumps.

- [ ] **Step 3: FAIL. Step 4: Implement. Step 5:** `./.venv/bin/python -m pytest packages/emcee/tests/test_audio.py packages/emcee/tests/test_recording.py scripts/test_dj_audio_handshake.py packages/llama/tests -q` PASS.
- [ ] **Step 6: Full suite green; commit** `emcee: sampling in the render key (Qwen baseline kept) and dj_audio.tts`.

---

### Task 6: Drift, status display, kept-clip warning (implementer: Sonnet)

**Files:**
- Modify: `packages/emcee/src/emcee/cli.py` (`_TtsView`, `_TtsNow`, `_compact_tts_cell`, `_tts_cell`, `_tts_now_json`, `_warn_if_tts_changed`; the `status --drifted` help text says "backend, model or sampling")
- Test: `packages/emcee/tests/test_status_cmd.py`, `test_run_keep_script.py`, `test_keep_script.py`

**Interfaces:**
- Consumes: `TTSResolution.sampling` (Task 3), `recorded_sampling`, `sampling_drifted` (Task 1), `speech.sampling` (Task 4).
- Produces: `_TtsNow` caches `(backend, model, sampling_dict_or_None)` per profile. `_TtsView` gains `recorded_tts: Mapping | None` (the raw usable record) and `now_sampling: dict | None`, plus property `sampling_drifted -> bool | None` = `sampling_drifted(recorded_tts, now_sampling)` when `recorded == now` (backend, model), else `None`. `drifted` = model/backend drift **or** `sampling_drifted is True`. Cell: `(now: new sampling)` when only sampling drifted. `--json` `tts_now` adds `"sampling": <dict or null>`.
- `_warn_if_tts_changed`: unchanged message on backend/model change; otherwise if `sampling_drifted(tts, speech.sampling) is True` print `warning: the TTS sampling changed since this show was voiced; re-rolled clips will sound different from the kept ones` to stderr.

- [ ] **Step 1: Failing tests**

```python
def test_old_qwen_record_without_sampling_at_defaults_is_not_drifted(...):   # status --drifted: no rows
def test_presenter_sampling_change_shows_new_sampling(...):
    # same presenter gains [tts_sampling] temperature = 0.9 -> --list cell "mlx_audio (now: new sampling)"; --drifted lists it
def test_record_sampling_int_vs_float_not_drifted(...): ...   # record {"temperature": 1, "top_p": 1, "top_k": 40}, now 1.0/1.0/40
def test_higgs_record_without_sampling_is_unknown_not_drifted(...): ...
def test_json_tts_now_includes_sampling(...): ...             # {"backend","model","sampling"}; hosted -> "sampling": null
def test_run_keep_script_drifted_picks_sampling_drift(...): ... # --keep-script --presenter X --drifted --dry-run lists it
def test_keep_script_fresh_warns_on_sampling_change(...): ...  # voice --keep-script --fresh: the sampling warning on stderr
def test_keep_script_fresh_no_warning_at_baseline(...): ...    # old record without sampling, defaults: no warning
```

- [ ] **Step 2: FAIL. Step 3: Implement. Step 4:** `./.venv/bin/python -m pytest packages/emcee/tests/test_status_cmd.py packages/emcee/tests/test_status_profiles.py packages/emcee/tests/test_run_keep_script.py packages/emcee/tests/test_keep_script.py -q` PASS.
- [ ] **Step 5: Full suite green; commit** `emcee: sampling drift in status, run --drifted and the kept-clip warning`.

---

### Task 7: The server lock (implementer: Sonnet)

**Files:**
- Create: `packages/emcee/src/emcee/mlx_lock.py`
- Test: `packages/emcee/tests/test_mlx_lock.py`; add `"emcee.mlx_lock"` to the parametrize in `test_no_posix_only_imports.py`

**Interfaces — Produces** (`emcee.mlx_lock`):
- `LOCK_NAME = "mlx-audio.lock"`
- `class ServerBusy(EmceeError)`: `__init__(self, holder: str)`; `str(exc) == f"the mlx-audio server is in use by {holder}; try again when it finishes"`; `.holder`.
- `class ServerLock(root: Path, *, command: str)`: `acquire() -> None` (mkdir root; `os.open(O_CREAT|O_RDWR, 0o644)`; `flock(LOCK_EX|LOCK_NB)`; on success truncate and write `pid: <pid>\ncommand: <command>\nstarted: <local ISO time>\n` and fsync; on `OSError` read the file and raise `ServerBusy(holder)` (a second acquire of the same file from the same process gets this same refusal) where holder is `"<command> (pid <pid>)"` from the file, or `"another process"` if unreadable/empty); `release() -> None` (idempotent; unlock + close; the file is left in place); `held: bool`. Without `fcntl` (non-POSIX): `acquire` just marks held.
- `@contextmanager mlx_lock(root: Path, *, command: str) -> Iterator[ServerLock]` — acquire, yield, release in `finally`.
- Module docstring: purpose, who takes it (spec section 4), that it never blocks and never interacts with the station lock or `pieces.lock`, and that scripts take it too.

- [ ] **Step 1: Failing tests**

```python
def test_second_holder_refused_with_holder_text(tmp_path):
    # hold from a subprocess (python -c that acquires with command "emcee run" and sleeps, signalling readiness via a file)
    # then ServerLock(tmp_path, command="x").acquire() raises ServerBusy; str contains "emcee run (pid " and "; try again when it finishes"
def test_released_on_exception(tmp_path):
    with pytest.raises(ValueError):
        with mlx_lock(tmp_path, command="a"):
            raise ValueError
    with mlx_lock(tmp_path, command="b"):
        pass
def test_second_acquire_in_one_process_is_busy(tmp_path): ...  # a second ServerLock on the same file (its own open file description) -> ServerBusy, not a special case
def test_release_is_idempotent(tmp_path): ...
def test_unreadable_holder_says_another_process(tmp_path): ...  # subprocess holds flock on an empty file
```

- [ ] **Step 2: FAIL. Step 3: Implement. Step 4:** `./.venv/bin/python -m pytest packages/emcee/tests/test_mlx_lock.py packages/emcee/tests/test_no_posix_only_imports.py -q` PASS.
- [ ] **Step 5: Full suite green; commit** `emcee: mlx-audio server lock`.

---

### Task 8: Unloader and session (implementer: Sonnet)

**Files:**
- Create: `packages/emcee/src/emcee/mlx_session.py`
- Modify: `packages/emcee/tests/conftest.py` (autouse fake unloader), `packages/emcee/tests/mlx_helpers.py` (`MlxServer` models list + GET + knobs; `install_mlx` also routes the unloader; `FakeUnloader`)
- Test: `packages/emcee/tests/test_mlx_session.py`; add `"emcee.mlx_session"` to `test_no_posix_only_imports.py`

**Interfaces — Produces** (`emcee.mlx_session`):
- `class ServerUnreachable(Exception)`; `class UnloadError(Exception)`; `class ServerPrepareError(EmceeError)` — message `could not free the mlx-audio server before use: <detail>`.
- `class ModelUnloader(url: str, *, timeout_s: float = 60.0, transport: httpx.BaseTransport | None = None)`:
  - `loaded() -> list[str]` — `GET {url}/v1/models`; 200 → `[d["id"] for d in body["data"]]`; 404 → `[]`; other status → `UnloadError`; `httpx.ConnectError`/`ConnectTimeout` → `ServerUnreachable`; other `httpx.HTTPError` or a malformed body → `UnloadError`.
  - `unload(server_id: str) -> None` — `DELETE {url}/v1/models?model_name=<id>`; 200/204/404 ok; else `UnloadError`; connect failure → `ServerUnreachable`.
  - `clear_except(keep: Collection[str]) -> list[str]` — `loaded()`, then `unload` each id not in `keep`; returns the removed ids.
  - `close()`.
- `make_unloader(url: str, timeout_s: float) -> ModelUnloader` — the seam tests patch.
- `class MlxSession(config: EmceeConfig, *, command: str, unloader: ModelUnloader | None = None, warn: Callable[[str], None] = <typer.echo to stderr>)`:
  - `acquire()` — takes `ServerLock(config.root, command=command)` if not held (raises `ServerBusy`).
  - `prepare(tts_id: str | None, stt_id: str | None)` — no-op when both None; else `acquire()`; then **before-use** runs on the first prepare and whenever `tts_id` differs from the last prepared `tts_id`: `clear_except({tts_id, stt_id} - {None})`. `ServerUnreachable` → return (preflight reports the down server, as today). `UnloadError` → `ServerPrepareError`. Records every non-None id in `used`.
  - `close()` — never raises: if `config.tts.mlx_audio.unload_after`, `unload` each id in `sorted(used)`; any exception → `warn(f"warning: could not unload {id} from mlx-audio ({reason})")`; then releases the lock and closes the unloader. Idempotent. `__enter__`/`__exit__` call nothing/`close()`.
- `server_ids(config: EmceeConfig, speech) -> tuple[str | None, str | None]` — `(getattr(speech, "server_id", None), config.tts.mlx_audio.stt_model if getattr(speech, "verifier", None) is not None else None)`.
- `needs_server(config: EmceeConfig, resolution: TTSResolution) -> bool` — `resolution.backend == "mlx_audio" or resolution.backend in config.tts.verify.backends`.

Test helpers:
- `FakeUnloader` (in `mlx_helpers.py`): `loaded_ids: list[str]`, records `gets: int`, `deletes: list[str]`, `closed`; same three methods.
- `conftest.py` autouse (takes `request`): `if request.node.get_closest_marker("live"): return`; otherwise `monkeypatch.setattr("emcee.mlx_session.make_unloader", lambda url, timeout_s: FakeUnloader())` — **no offline emcee test may reach a real server through the unloader**; a `live` test gets the real `make_unloader`. The body is a plain function `fake_unloader_unless_live(request, monkeypatch)` the fixture calls, so it can be tested offline.
- `MlxServer`: `models: list[str]` (a speech request appends `body["model"]`, a transcription appends the form's `model`, if absent); `GET /v1/models` → `get_status` (default 200) with `{"object": "list", "data": [{"id": m} ...]}`; `DELETE` removes and returns `delete_status` (default 204); counts `gets`. `install_mlx` also patches `emcee.mlx_session.make_unloader` to `lambda url, timeout_s: ModelUnloader(url, timeout_s=timeout_s, transport=server.transport())`.

- [ ] **Step 1: Failing tests (`test_mlx_session.py`, using `MlxServer` + `ModelUnloader(transport=...)` + a tmp `EMCEE_ROOT` config)**

```python
def test_before_use_keeps_only_tts_and_stt(): ...   # models [qwen, /abs/h, whisper]; prepare("/abs/h", "whisper") -> deletes == [qwen]
def test_before_use_compares_server_ids_not_names(): ...  # loaded "/abs/h" survives prepare("/abs/h", None); "higgs-audio-v3-4b-8bit" is never sent
def test_before_use_reruns_only_on_tts_switch(): ...  # prepare(q,None) x2 -> one GET; prepare(h,None) -> second GET, deletes q
def test_after_use_unloads_everything_used(): ...    # used q, h, whisper -> deletes in sorted order at close
def test_unload_after_false_skips_only_after_use(): ...  # before-use still deletes; close deletes nothing
def test_before_use_error_fails_before_preflight(): ...   # get_status=500 -> ServerPrepareError; delete_status=500 -> ServerPrepareError
def test_404_tolerated(): ...                         # delete_status=404 -> no error either phase; GET 404 -> treated as nothing loaded
def test_down_server_before_use_is_silent_and_after_use_warns(): ...  # MlxServer(down=True): prepare returns; close warns, no raise
def test_after_use_error_only_warns(): ...            # delete_status=500 at close -> one "warning: could not unload" line
def test_close_releases_lock_even_when_unload_raises(tmp_path): ...  # ServerLock(root).acquire() succeeds after close
def test_session_lock_busy_raises_server_busy(tmp_path): ...  # another holder (subprocess) -> prepare raises ServerBusy
def test_server_ids_and_needs_server(): ...
def test_autouse_fake_unloader_skips_live_tests(monkeypatch): ...
    # fake_unloader_unless_live with a stub request whose node.get_closest_marker("live") is truthy:
    # emcee.mlx_session.make_unloader is still the real function; with a falsy marker it is replaced
```

- [ ] **Step 2: FAIL. Step 3: Implement. Step 4:** `./.venv/bin/python -m pytest packages/emcee/tests/test_mlx_session.py packages/emcee/tests/test_no_posix_only_imports.py -q` PASS.
- [ ] **Step 5: Full suite green (the new autouse fixture must not change any existing result); commit** `emcee: mlx-audio unloader and per-command session`.

---

### Task 9: Wire the session into `voice` and `run` (implementer: Opus)

Design judgment: the ordering inside `_process_one` and `run`'s stop semantics are the machine-stability surface.

**Files:**
- Modify: `packages/emcee/src/emcee/cli.py` (`_process_one`, `voice_cmd`, `run`, their docstrings)
- Test: `packages/emcee/tests/test_voice_cmd.py`, `test_run_cmd.py`, `test_run_lock.py` (or a new `test_mlx_commands.py`)

**Interfaces:**
- Consumes: `MlxSession`, `server_ids`, `needs_server`, `ServerBusy`, `ServerPrepareError` (Tasks 7-8).
- Produces: `_process_one(config, moves, pkg, force, fresh=(), keep_script=False, *, mlx: MlxSession)`.

Behaviour:
- `_process_one`: after `speech_for_voicing(...)` and **inside** the existing `try` (so `speech.close()` still runs), before `speech.preflight()`: `tts_id, stt_id = server_ids(config, speech); if tts_id or stt_id: mlx.prepare(tts_id, stt_id)`. Resolution, keep-script refusals and the awaiting-fix refusal stay before it. Nothing is cleared or unlinked before it.
- `voice_cmd`: `mlx = MlxSession(config, command="emcee voice")`; the existing `try/except` gains `finally: mlx.close()`. A busy lock or prepare failure is an ordinary `error: <slug>: ...` exit 1. A hosted voice never acquires (prepare is a no-op).
- `run`: after the `Proceed?` answer (or `--yes`), never on `--dry-run`: build `mlx = MlxSession(config, command="emcee run")`; if any `to_voice` package's resolution (`resolve_assignment(config, s.profile)` → `resolve_tts`; packages that fail to resolve are ignored here — they fail on their own) `needs_server`, call `mlx.acquire()`; on `ServerBusy` print `error: <message>` and exit 1 before any package (not counted as a package failure). Wrap the package loop in `try/finally: mlx.close()`. In the loop, catch `(ServerBusy, ServerPrepareError)` exactly like `StationLocked`: `error: <slug>: <message>`, `not attempted: <this slug and the rest>`, `failed = True`, break. These never count toward the consecutive-failure stop.
- Docstrings: `run` documents the server lock (acquired after `Proceed?`, held to the end, LLM time included; a scheduled `pieces` skips meanwhile) and the per-switch unload; `voice` documents its lock/unload.

- [ ] **Step 1: Failing tests** (mlx presenters via `calibrate_test_model` + `install_mlx`; hosted via the fake backend)

```python
def test_voice_mlx_takes_lock_unloads_before_preflight_and_after(...):
    # MlxServer.models pre-seeded ["other-model"]; emcee voice <pkg> -> "other-model" deleted before the first speech body;
    # after exit, the test model deleted; lock file free (ServerLock(root).acquire() succeeds)
def test_voice_refused_when_server_busy(...):  # subprocess holds the lock -> exit 1, "in use by", manifest untouched
def test_voice_before_use_error_fails_before_preflight(...):  # get_status=500 -> exit 1, no speech body sent, manifest untouched
def test_voice_after_use_failure_keeps_exit_zero(...):        # delete_status=500 only on after-use -> exit 0, "warning: could not unload"
def test_voice_releases_lock_and_unloads_when_processing_raises(...):  # process_package patched to raise -> exit 1, lock free, after-use DELETE seen
def test_hosted_voice_never_touches_server_or_lock(...):  # fake backend: no mlx-audio.lock file created; FakeUnloader.gets == 0
def test_run_acquires_after_proceed_and_refusal_aborts_before_any_package(...):
    # busy lock + --yes -> exit 1, "in use by", no "voiced:"/"error: <slug>" lines, no manifest changed
def test_run_declined_never_takes_lock(...): ...    # answer "n" -> no lock file created
def test_run_dry_run_never_takes_lock(...): ...
def test_run_mixed_sweep_unloads_at_each_switch(...):
    # three pending packages: profiles -> mlx model A, B, A (two test models); DELETE order shows A removed before B's
    # first body and B removed before the second A's; after-use deletes A and B
def test_run_prepare_failure_at_switch_stops_with_not_attempted(...):
    # get_status flips to 500 after the first package -> first "voiced:", then "error: <slug2>: could not free",
    # "not attempted: slug2, slug3", exit 1; slug1 manifest voiced, slug2/3 untouched
def test_run_hosted_only_sweep_takes_no_lock(...): ...
```

- [ ] **Step 2: FAIL. Step 3: Implement. Step 4:** `./.venv/bin/python -m pytest packages/emcee/tests/test_voice_cmd.py packages/emcee/tests/test_run_cmd.py packages/emcee/tests/test_run_lock.py packages/emcee/tests/test_run_keep_script.py packages/emcee/tests/test_mlx_wiring.py -q` PASS.
- [ ] **Step 5: Full suite green; commit** `emcee: voice and run take the mlx-audio lock and unload around use`.

---

### Task 10: `say` sampling flags and session (implementer: Sonnet)

**Files:**
- Modify: `packages/emcee/src/emcee/process.py` (`ad_hoc_speech`, `_ad_hoc_override` take `sampling: Mapping | None = None` and pass it to every `resolve_tts` call they make, including the `speech_for` path via `_speech_from(config, presenter, resolve_tts(config, presenter, sampling=sampling))`)
- Modify: `packages/emcee/src/emcee/cli.py` (`say_cmd`)
- Test: `packages/emcee/tests/test_say_cmd.py`

**Interfaces:**
- Consumes: `resolve_tts(..., sampling=)` (Task 3), `MlxSession`, `server_ids` (Task 8).
- `say` options: `--temperature FLOAT`, `--top-p FLOAT`, `--top-k INT` (help: "this render only; mlx_audio").

Behaviour:
- Usage check after loading `host`: the render's backend is `tts`, else `host.tts` when the presenter pins one, else `config.tts.backend`; any sampling flag with a backend other than `mlx_audio` → `_usage("--temperature/--top-p/--top-k need the render to resolve to mlx_audio")` (exit 2).
- After building `speech`: `mlx = MlxSession(config, command="emcee say")`; `try: tts_id, stt_id = server_ids(config, speech); if tts_id or stt_id: mlx.prepare(tts_id, stt_id)`, render, write; `finally: mlx.close()`. `say` makes no preflight call today, so the lock is taken before its first render request. (No `seed` passthrough.)

- [ ] **Step 1: Failing tests**

```python
def test_say_sampling_flags_reach_the_request_body(...):   # --temperature 0.5 --top-k 0 on a Higgs-like test model declaring no_limit top_k 0
def test_say_sampling_flags_need_mlx(...): ...              # house voxtral + --temperature -> exit 2
def test_say_disallowed_flag_value_errors(...): ...         # Qwen-like model, --top-k 0 -> exit 1 naming top_k
def test_say_takes_lock_and_unloads(...): ...               # seeded other model deleted before the body; after-use deletes; lock free
def test_say_busy_lock_exit_1(...): ...
```

- [ ] **Step 2: FAIL. Step 3: Implement. Step 4:** `./.venv/bin/python -m pytest packages/emcee/tests/test_say_cmd.py -q` PASS.
- [ ] **Step 5: Full suite green; commit** `emcee: say --temperature/--top-p/--top-k and the server lock`.

---

### Task 11: `pieces` and `presenter --transcribe` take the lock (implementer: Sonnet)

**Files:**
- Modify: `packages/emcee/src/emcee/pieces.py` (`run_command`), `packages/emcee/src/emcee/cli.py` (`_draft_transcript`; `pieces_cmd` docstring)
- Test: `packages/emcee/tests/test_pieces_cmd.py`, `test_presenter_cmd.py`, `test_presenter_edit.py`

Behaviour:
- `pieces.run_command`: after the `pieces.lock`, the empty/dry-run returns and the `stt_model` check, build `speech` (via `_speech`), then `mlx = MlxSession(config, command="emcee pieces")` and `mlx.prepare(server_ids(config, speech)[0], config.tts.mlx_audio.stt_model)` before `speech.preflight()`. `ServerBusy` → `echo(f"the mlx-audio server is in use by {exc.holder}")`, return 0. `ServerPrepareError` → `err(f"error: {exc}")`, return 1. `mlx.close()` in the existing `finally` (after the speech/stt closes). Update the module docstring.
- `_draft_transcript`: replace the conditional `stt.unload()` with `mlx = MlxSession(config, command="emcee presenter --transcribe")`; `mlx.prepare(None, mlx_cfg.stt_model)`; transcribe; in `finally`: `stt.close()` then `mlx.close()` — all **before** the `use this transcript?` prompt. (This supersedes the old "keep the STT model when verification is on" rule: the after-use unload now follows `unload_after`.)
- `test_presenter_edit.py`'s `_stt(monkeypatch, server)` helper also routes `emcee.mlx_session.make_unloader` to the `MlxServer` (`lambda url, timeout_s: ModelUnloader(url, timeout_s=timeout_s, transport=server.transport())`), as `install_mlx` does, so these existing tests keep seeing `server.deletes`: `test_transcribe_confirmed_writes_the_draft_and_unloads_when_verification_is_off`, `test_transcribe_declined_leaves_the_file_untouched`, `test_transcribe_keeps_the_stt_model_loaded_when_verification_is_on`, `test_transcribe_failure_with_verification_off_still_unloads_the_stt_model`, `test_transcribe_failure_with_verification_on_does_not_unload`. The two verification-on tests change under the new rule (renamed): `test_transcribe_unloads_the_stt_model_when_verification_is_on` and `test_transcribe_failure_with_verification_on_still_unloads`, each asserting `server.deletes == [{"model_name": "stt/test-model"}]` (`unload_after` defaults true).

- [ ] **Step 1: Failing tests**

```python
def test_pieces_skips_with_exit_0_when_server_busy(...):  # holder subprocess; stdout "the mlx-audio server is in use by"; no sidecar, no mp3
def test_pieces_prepare_error_exit_1(...): ...              # FakeUnloader raising UnloadError on loaded() -> exit 1
def test_pieces_releases_server_lock(...): ...             # after a normal run, ServerLock(root).acquire() succeeds
def test_pieces_dry_run_takes_no_server_lock(...): ...
def test_transcribe_releases_lock_before_prompt(...):
    # typer.confirm patched to assert ServerLock(root, command="t").acquire() succeeds (then release) and that the
    # STT model was already DELETEd, then return True
def test_transcribe_busy_lock_exit_1(...): ...
```

- [ ] **Step 2: FAIL. Step 3: Implement. Step 4:** `./.venv/bin/python -m pytest packages/emcee/tests/test_pieces_cmd.py packages/emcee/tests/test_presenter_cmd.py packages/emcee/tests/test_presenter_edit.py -q` PASS.
- [ ] **Step 5: Full suite green; commit** `emcee: pieces and --transcribe take the mlx-audio lock`.

---

### Task 12: Presenter sampling flags and display (implementer: Sonnet)

**Files:**
- Modify: `packages/emcee/src/emcee/cli.py` (`presenter_edit`, `presenter_show`, `presenter_list`; new `_sampling_label`)
- Test: `packages/emcee/tests/test_presenter_edit.py`, `test_presenter_cmd.py`

Behaviour:
- `presenter edit` gains `--temperature FLOAT`, `--top-p FLOAT`, `--top-k INT` and `--clear-temperature`, `--clear-top-p`, `--clear-top-k`; each set/clear pair is mutually exclusive (the existing loop). Changes merge into `tts_sampling` (existing values kept); clearing the last value removes the table (Task 2's save rule). Validation is `_build_presenter`'s (so a non-mlx presenter is refused, exit 1).
- After a successful save, if the old presenter had non-empty `tts_sampling` and `new.tts_model != old.tts_model`: stderr `warning: <id>'s [tts_sampling] was tuned for <old model or "[tts.mlx_audio] model">; it may need --clear-temperature/--clear-top-p/--clear-top-k`. The edit still applies.
- `_sampling_label(p) -> str`: `"temperature=0.6 top_k=0"` in the order temperature, top_p, top_k, only set keys; `""` when none. `show` and `list` append `  sampling: <label>` when non-empty.

- [ ] **Step 1: Failing tests**

```python
def test_edit_sets_and_clears_sampling(...): ...        # --temperature 0.6 then --clear-temperature -> table gone from the TOML
def test_edit_set_and_clear_same_key_is_usage_error(...): ...
def test_edit_sampling_on_non_mlx_presenter_refused(...): ...
def test_tts_model_change_with_sampling_warns_and_applies(...): ...
def test_tts_model_change_without_sampling_no_warning(...): ...
def test_show_and_list_print_sampling(...): ...          # "sampling: temperature=0.6"
```

- [ ] **Step 2: FAIL. Step 3: Implement. Step 4:** `./.venv/bin/python -m pytest packages/emcee/tests/test_presenter_edit.py packages/emcee/tests/test_presenter_cmd.py -q` PASS.
- [ ] **Step 5: Full suite green; commit** `emcee: presenter edit/show/list sampling`.

---

### Task 13: Generalise the calibration script (implementer: Sonnet)

**Files:**
- Modify: `scripts/mlx_audio_calibrate.py`
- Create test: `scripts/test_mlx_audio_calibrate.py` (offline; MockTransport only)

Changes (the measurement and derivation logic stays as is):
- New args: `--model` (the **server id** to render with; default `QWEN`), `--frame-rate FLOAT` (default 12.5; becomes `MEASURE_CAL.frame_rate_hz` — build the measurement calibration from it instead of the module constant — and is passed to `recommend()`; with `--reuse`, the data file's recorded `frame_rate_hz` is used (12.5 when absent), and a given `--frame-rate` that differs from it is an error), `--temperature`, `--top-p`, `--top-k` (defaults 0.7 / 0.95 / 40), `--repetition-penalty FLOAT` (optional; sent only when given — pass `1.0` for Qwen), `--measure-frame-rate`, `--footprint-poll` (needs `--server-pid`), `--stt-while-loaded` (with `--measure-frame-rate` only).
- Every `MlxAudioProvider` the script builds passes `model=a.model`, `server_id=a.model`, `sampling=Sampling(...)`, `fixed_fields` from `--repetition-penalty`. Record `model`, `sampling`, `fixed_fields`, `frame_rate_hz` in the data file.
- `recommend(units, runaways, models, max_spc_override=None, *, frame_rate_hz: float)` builds its `ModelCalibration` with `frame_rate_hz` (today hardcoded `12.5`); `main` passes the run's frame rate.
- No `QWEN` use remains outside the `--model` default: `render_all` takes the model and its providers use it; `data["model"] = a.model`; the post-render unload is of `a.model`; and the server-using part of `main` unloads `a.model` in a `finally`, after rendering and STT, so a failed run does not leave it resident.
- Server hygiene: the whole server-using part of `main` runs inside `mlx_lock(default_root(), command="mlx_audio_calibrate.py")` (refusal → print the message, exit 1) and starts with `ModelUnloader(a.url).clear_except({a.model})` before rendering; the script's own `unload()` is replaced by `ModelUnloader.unload` (logging the outcome).
- `--stt-while-loaded`: after the `--measure-frame-rate` renders and before unloading `a.model`, transcribe the 200-token clip with the primary `--stt-model` (Higgs and whisper both loaded); with `--footprint-poll` the poll covers the transcription and stores that phase's peak as `data["peak_footprint_bytes_stt"]`; then unload the STT model and `a.model`.
- `--measure-frame-rate`: render one fixed long passage twice with `max_tokens` 100 and 200 (no guard), print and store `frame_rate_hz = 100 / (d200 - d100)` (the difference cancels the delay pattern's fixed offset), plus both durations; then exit. Pure helper `frame_rate_from(n1: int, d1: float, n2: int, d2: float) -> float`.
- `--footprint-poll`: a daemon thread sampling `footprint -p <pid>` every 0.5 s while rendering (every mode, `--measure-frame-rate` included); store the peak (bytes, parsed from the footprint line) as `data["peak_footprint_bytes"]` alongside the existing end-of-render `footprint`. Pure helper `parse_footprint_bytes(text: str) -> int | None` ("5.4 GB", "812 MB" forms).
- Update the module docstring's usage lines (a Higgs example with the path and `--frame-rate`).

- [ ] **Step 1: Failing tests**

```python
def test_frame_rate_from_cancels_offset(): assert frame_rate_from(100, 4.28, 200, 8.28) == 25.0
def test_parse_footprint_bytes(): ...  # "phys_footprint: 5.4 GB" -> 5.4 * 1024**3 (int); "812 MB"; garbage -> None
def test_provider_sends_sampling_and_server_id(): ...  # build the script's provider with a MockTransport: body model == path, sampling fields, no repetition_penalty unless given
def test_recommend_uses_the_given_frame_rate(): ...  # recommend(..., frame_rate_hz=25.0)'s calibration has frame_rate_hz 25.0
def test_reuse_refuses_a_different_frame_rate(): ...  # data file frame_rate_hz 25.0 + --reuse --frame-rate 12.5 -> error
def test_stt_while_loaded_order(): ...  # MockTransport log: two speech bodies, a transcription, then DELETE of the STT model and of --model
def test_model_unloaded_in_finally_on_failure(): ...  # a render raising -> DELETE model_name=<--model> still sent; no QWEN in any request
```

- [ ] **Step 2: FAIL. Step 3: Implement. Step 4:** `./.venv/bin/python -m pytest scripts/test_mlx_audio_calibrate.py -q` PASS; `./.venv/bin/python scripts/mlx_audio_calibrate.py --help` exits 0 and makes no request.
- [ ] **Step 5: Full suite green; commit** `scripts: calibrate any mlx model and sampling; lock and unload-before-use`.

---

### Task 14: Opt-in live test for Higgs (implementer: Sonnet; writing only — running it is Task 17)

**Files:**
- Modify: `packages/emcee/tests/test_mlx_live.py` (fix the import for the registry; the existing Qwen test's `MlxAudioProvider(...)` (~line 38) also passes `sampling=MLX_MODELS[QWEN3_TTS_1_7B_BASE].default_sampling` and `fixed_fields=MLX_MODELS[QWEN3_TTS_1_7B_BASE].fixed_fields`; add the Higgs test)

The test (`pytest.mark.live`, skipped unless `EMCEE_MLX_URL`, `EMCEE_MLX_HIGGS_PATH` and the reference clip/transcript exist; optional `EMCEE_MLX_STT_MODEL`):
- Holds the real server lock for its duration: `mlx_lock(Path.home() / ".emcee", command="test_mlx_live")`. The inner `say` locks the tmp `EMCEE_ROOT`'s lock file, by design, while the test holds the real `~/.emcee` one.
- Uses the REAL unloader (the autouse fake skips `live` tests, Task 8), so the inner `say`'s unload-before-use really clears Qwen and whisper on the production server.
- Writes a tmp `EMCEE_ROOT` config: `[tts] backend = "voxtral"`, `[tts.mlx_audio] url = <EMCEE_MLX_URL>`, `[tts.mlx_audio.paths] "higgs-audio-v3-4b-8bit" = <path>`, `unload_after = true`; when `EMCEE_MLX_STT_MODEL` is set, also `stt_model = <it>` and `[tts.verify] backends = ["mlx_audio"]`, so the run exercises Higgs + STT.
- Monkeypatches `MlxSession.close` with a wrapper that first records `ModelUnloader(url).loaded()` ("during"), then calls the original.
- Runs `emcee say <text> --clone <ref> --clone-text <transcript> --tts mlx_audio --tts-model higgs-audio-v3-4b-8bit -o <tmp>.mp3` through `CliRunner`; asserts exit 0, a non-empty mp3, "during" ⊆ {abs path, STT model}, and `loaded()` after contains neither.
- Docstring tells the operator to check the server log for the sent `temperature`/`top_p`/`top_k` and that the pieces job must be booted out first (spec section 8).

- [ ] **Step 1:** Add the test. **Step 2:** `./.venv/bin/python -m pytest packages/emcee/tests/test_mlx_live.py -q` — Expected: deselected (live) / no errors at collection. **Step 3:** Full suite green; commit `emcee: opt-in live Higgs say test`.

---

### Task 15: Higgs calibration and memory measurements — **PRODUCTION PAUSE (pre-authorized)**

Uses the production server under the pre-authorized pause (Global Constraints): the orchestrator boots out the pieces job, and may restart the server for the fresh-restart memory measurement (`launchctl kickstart -k gui/$(id -u)/com.lma-radio.mlx-audio`, then wait until `GET /v1/models` answers). Implementer subagents run no `launchctl`.

- [ ] **Step 1: Install the model folder** — `cp -R ~/tts-bakeoff/round2/models/higgs-v3-4b-8bit ~/.mlx-audio/models/higgs-audio-v3-4b-8bit` (skip if present and identical: compare `ls -l` sizes).
- [ ] **Step 2: Frame rate, and memory check A** — this is the first Higgs load after a Qwen session. If Qwen is not resident (`curl -s http://127.0.0.1:8000/v1/models` does not list `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16`), warm it first with one Qwen render: `./.venv/bin/emcee say "Tonight we open the vault." --tts mlx_audio --tts-model mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16 --clone ~/tts-bakeoff/refs/phil_ex.wav --clone-text "$(cat ~/tts-bakeoff/refs/phil_ex.txt)" -o <scratch>/qwen-warm.mp3`. Then `./.venv/bin/python scripts/mlx_audio_calibrate.py --url http://127.0.0.1:8000 --model ~/.mlx-audio/models/higgs-audio-v3-4b-8bit --measure-frame-rate --footprint-poll --server-pid <pid> --stt-model <whisper id> --out <scratch>/higgs-fr.json`. Record the frame rate and the peak (memory check A).
- [ ] **Step 3: Calibration at the provisional defaults (0.7 / 0.95 / 40)** with `--frame-rate <measured>`, `--server-pid <pid>`, `--footprint-poll`, `--clips-dir` in the scratchpad, `--out docs/superpowers/2026-12-NN-higgs-calibration-data-defaults.json` (NN = run date).
- [ ] **Step 4: Calibration at the reference settings** — `--temperature 1.0 --top-p 1.0 --top-k 0`, `--frame-rate <measured>`, `--out ...-data-reference.json`.
- [ ] **Step 5: Memory check B** — the orchestrator restarts the server (`launchctl kickstart -k gui/$(id -u)/com.lma-radio.mlx-audio`, then waits until `GET /v1/models` answers); with the new pid, run Step 2's calibration command (no Qwen warm-up) with `--out <scratch>/higgs-fresh.json` (fresh-server peak), then again with `--stt-while-loaded` added and `--out <scratch>/higgs-stt.json` (Higgs + whisper peak: `peak_footprint_bytes_stt`). No other requests.
- [ ] **Step 6: Restore production, then report to the operator** (restore the pieces job as in Global Constraints as soon as the renders and measurements finish; then REPORT, and HOLD only for the operator's listen): flagged units for listening, the recommended constants at both settings, frame rate, peaks. The operator's `--defects/--artefacts` re-derivation (`--reuse`) follows their listen and needs no server.

---

### Task 16: Measured Higgs constants and the calibration doc (implementer: Sonnet; after Task 15, no server)

**Files:**
- Modify: `packages/emcee/src/emcee/tts/registry.py` (Higgs calibration ← the derived-at-defaults constants, with `frame_rate_hz` = Task 15 Step 2's measured frame rate; `provisional=False`; comment pointing to the doc)
- Modify: `packages/emcee/tests/test_calibration_measured.py` (remove the strict xfail marker; add a measured-constants pin for Higgs as the Qwen one does)
- Modify (only if Step 2 requires): `packages/emcee/src/emcee/tts/mlx_audio.py` / `registry.py` for a per-model preflight token cap
- Create: `docs/superpowers/2026-12-NN-higgs-calibration.md`

- [ ] **Step 1:** Check that Task 15 Step 2's frame rate equals the `frame_rate_hz` recorded in the defaults data file (stop and report if not); then put the constants in; delete the `xfail` marker; add `test_higgs_measured_constants` pinning each value.
- [ ] **Step 2: Re-check `PREFLIGHT_MAX_TOKENS = 200`** — 200 / measured frame rate must exceed the preflight sentence's guard maximum (`max_floor_s + max_s_per_char * text_units(PREFLIGHT_TEXT)`) plus `cap_margin_s`. If it does not, add `preflight_max_tokens: int = 200` to `MlxModel`, set Higgs's, and send it from `preflight_wav`; test it.
- [ ] **Step 3: The doc** — like the Qwen ones: date, server version, model folder and the rebuild recipe (convert `bosonai/higgs-audio-v3-tts-4b` with `mlx_audio.convert -q --q-bits 8 --q-group-size 64`; copy the 528 codec tensors from the bf16 `model.safetensors` into `codec.safetensors` and add them to the index; without it loading fails with `No safetensors with codec prefix 'tied.embedding.modality_embeddings.0.model.'`), frame-rate method and value, constants derived at the defaults (shipped) and at the reference settings (recorded, ready to swap together with the sampling default), the preflight-cap check, both memory checks against the spec's premise, and "a setting outside both calibrated points: re-run the calibration check first".
- [ ] **Step 4:** Full suite green (no xfail left); commit `emcee: measured Higgs 8-bit calibration`.

---

### Task 17: Run the opt-in live test — **PRODUCTION PAUSE (pre-authorized)**

- [ ] **Step 1:** The orchestrator pauses production (Global Constraints).
- [ ] **Step 2:** `EMCEE_MLX_URL=http://127.0.0.1:8000 EMCEE_MLX_HIGGS_PATH=$HOME/.mlx-audio/models/higgs-audio-v3-4b-8bit [EMCEE_MLX_STT_MODEL=<id>] ./.venv/bin/python -m pytest -m live packages/emcee/tests/test_mlx_live.py -q` — Expected: PASS.
- [ ] **Step 3:** Quote the server-log lines showing the sent sampling (`tail` of `~/.mlx-audio/server.log`) in the report; the orchestrator restores the pieces job (Global Constraints) and reports the times.

---

### Task 18: README and CLAUDE.md (implementer: Sonnet)

**Files:**
- Modify: `README.md` ("Local TTS on this Mac" runbook), `packages/emcee/CLAUDE.md`

- [ ] **Step 1: README** — installing the Higgs folder (copy recipe; rebuild recipe lives in the calibration doc); `[tts.mlx_audio.paths]`; sampling (registry defaults, `[tts.mlx_audio.sampling."<name>"]`, presenter `[tts_sampling]`, `say` flags, ranges, Higgs's no-limit values, re-run the calibration check before using a setting outside both calibrated points); the server lock (who takes it, messages, `pieces` skipping, ad-hoc tools that ignore it are an operator risk); unloading (before-use always, `unload_after`, SIGTERM/SIGHUP limitation, `launchctl kickstart -k gui/$(id -u)/com.lma-radio.mlx-audio` to get memory back); rollout order from spec section 8 (release; reinstall the pieces venv and the binary back to back; avoid overlapping hand runs until both are updated; **add the new config keys only after both installs are updated**; bootout/bootstrap around calibration and the live test).
- [ ] **Step 2: `packages/emcee/CLAUDE.md`** — the new rules: registry (stable name vs server id), sampling resolution order, fingerprint baseline (Qwen 0.7/0.95/40 frozen; Higgs always keyed), record/drift rule (missing record = baseline; no baseline = unknown), the lock (file, who, when, messages), unload rules, offline tests never reach a server (autouse fake unloader; `live` tests get the real one).
- [ ] **Step 3:** Full suite green; commit `docs: Higgs on air runbook and emcee rules`.

---

### Task 19: Known-gap listing (read-only; result goes in the handback, not a file)

Reads production data only; writes nothing; no server, no `launchctl`.

- [ ] **Step 1: Station packages** — station root from `~/.emcee/config.toml` `[station] root`; list every `*/manifest.json` whose `dj_audio.voiced_on >= "2026-12-11"` and `dj_audio.tts.backend == "mlx_audio"` with a Qwen model: slug, presenter, voiced_on.
- [ ] **Step 2: Pieces** — the pieces folder from `plutil -p ~/Library/LaunchAgents/com.lma-radio.emcee-pieces.plist` (ProgramArguments); list `piece-*.mp3` with mtime on or after 2026-12-11 00:00 local, with mtimes.
- [ ] **Step 3:** Put both lists in the final report, noting that 0.6.10 went live 2026-12-11 01:09 so a few earlier clips may be included; the operator decides about re-voicing.

---

Branch is merge-ready after Task 19 (Task 16 having removed the provisional tripwire). Release, reinstalls and presenter go-live are operator steps (spec section 8), not plan tasks.
