"""Which TTS backend, model and key voice a presenter or the house voice.

Pure (no I/O): called before any LLM/TTS spend and before a package's
manifest blocks are cleared, so a configuration error never takes a
broadcast-ready package off air. See spec section 1 "Resolution".

- House voice: [tts] backend.
- Presenter: `presenter.tts` (a pin), else [tts] backend -- except that an
  unpinned presenter never inherits mlx_audio, so changing the house voice
  never moves a presenter.
- mlx_audio model: presenter.tts_model, else [tts.mlx_audio] model, else an
  error; a model outside the registry (emcee.tts.registry.MLX_MODELS, which
  carries the runaway guard's calibration) is an error.
- mlx_audio sampling, per setting, first set of: the per-render override,
  the presenter's [tts_sampling], [tts.mlx_audio.sampling."<model>"], the
  registry default; a value the model does not allow is an error.
- mlx_audio server id: the [tts.mlx_audio.paths] entry for the model (an
  absolute folder) when present, else the model name; a model that needs a
  local folder and has no entry is an error.
- Hosted model/key: the backend's [tts.<backend>] table, else (only when it
  is the house backend) legacy [tts] model/api_key, else the provider's
  default model / no key (the provider's env var may still supply one).
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from emcee.config import HOSTED_BACKENDS, EmceeConfig
from emcee.errors import EmceeError
from emcee.presenters import Presenter
from emcee.tts.registry import MLX_MODELS, Sampling, sampling_problem
from emcee.tts.elevenlabs import DEFAULT_MODEL as ELEVENLABS_DEFAULT_MODEL
from emcee.tts.voxtral import DEFAULT_MODEL as VOXTRAL_DEFAULT_MODEL

DEFAULT_MODELS = {"voxtral": VOXTRAL_DEFAULT_MODEL, "elevenlabs": ELEVENLABS_DEFAULT_MODEL}


class TTSResolutionError(EmceeError):
    """A presenter or the house voice cannot be resolved to a usable backend."""


@dataclass(frozen=True)
class TTSResolution:
    backend: str                  # "voxtral" | "elevenlabs" | "mlx_audio" | "fake" | (unknown)
    model: str | None             # concrete model id; None only for fake/unknown backends
    api_key: str | None           # config-supplied key (hosted only); env still wins
    key_sources: tuple[str, ...]  # config locations a missing-key error should name
    presenter: str | None         # presenter id; None = the house voice
    pinned: bool                  # True when the presenter's own `tts` or a `say --tts` override chose the backend
    sampling: Sampling | None = None   # mlx_audio only
    server_id: str | None = None       # mlx_audio only: what the server loads


def resolve_tts(config: EmceeConfig, presenter: Presenter | None, *,
                backend: str | None = None, model: str | None = None,
                sampling: Mapping[str, float | int] | None = None) -> TTSResolution:
    """`backend`/`model` are `emcee say --tts/--tts-model`'s per-render override:
    the named backend replaces the presenter's pin and the house backend (so the
    unpinned-presenter-under-mlx error does not apply), and `model` replaces the
    mlx_audio model; `sampling` (mlx_audio only, ignored otherwise) overrides
    individual sampling settings. With none of them, resolution is exactly as before."""
    house = config.tts.backend
    pid = presenter.id if presenter is not None else None
    who = f"presenter {pid!r}" if presenter is not None else "the house voice"
    if backend is not None:
        pinned = True
    elif presenter is not None and presenter.tts is not None:
        backend, pinned = presenter.tts, True
    else:
        backend, pinned = house, False
        if presenter is not None and house == "mlx_audio":
            raise TTSResolutionError(
                f"presenter {pid!r}: pin tts explicitly: the house backend is mlx_audio "
                f"(e.g. `emcee presenter edit {pid} --tts voxtral`)")
    if backend == "mlx_audio":
        model = model or (presenter.tts_model if presenter is not None else None) \
            or config.tts.mlx_audio.model
        if not model:
            where = "the presenter's tts_model or " if presenter is not None else ""
            raise TTSResolutionError(f"{who}: no mlx_audio model: set {where}[tts.mlx_audio] model")
        if model not in MLX_MODELS:
            known = ", ".join(sorted(MLX_MODELS)) or "none yet"
            raise TTSResolutionError(
                f"{who}: mlx_audio model not calibrated for the runaway guard: {model!r} "
                f"(calibrated: {known})")
        entry = MLX_MODELS[model]
        mlx = config.tts.mlx_audio
        layers = [dict(sampling or {}),
                  presenter.tts_sampling.values() if presenter is not None
                  and presenter.tts_sampling is not None else {},
                  mlx.sampling[model].values() if model in mlx.sampling else {}]
        base = entry.default_sampling
        chosen = {k: next((layer[k] for layer in layers if layer.get(k) is not None),
                          getattr(base, k)) for k in ("temperature", "top_p", "top_k")}
        resolved = Sampling(**chosen)
        problem = sampling_problem(model, entry, resolved)
        if problem:
            raise TTSResolutionError(f"{who}: {problem}")
        if model in mlx.paths:
            server_id = str(Path(mlx.paths[model]).expanduser())
        elif entry.needs_path:
            raise TTSResolutionError(
                f'{who}: mlx_audio model {model!r} needs its local folder: set '
                f'[tts.mlx_audio.paths] "{model}" = "<model folder>"')
        else:
            server_id = model
        return TTSResolution("mlx_audio", model, None, (), pid, pinned, resolved, server_id)
    if backend in HOSTED_BACKENDS:
        sub = getattr(config.tts, backend)
        is_house = backend == house
        model = sub.model or (config.tts.model if is_house else None) or DEFAULT_MODELS[backend]
        api_key = sub.api_key or (config.tts.api_key if is_house else None)
        sources = (f"[tts.{backend}] api_key",) + (("[tts] api_key",) if is_house else ())
        return TTSResolution(backend, model, api_key, sources, pid, pinned)
    return TTSResolution(backend, None, None, (), pid, pinned)
