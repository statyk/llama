"""Per-model registry for the mlx_audio backend: calibration, sampling
defaults and range rules, fixed request fields, and the frozen baseline the
pre-existing clips were rendered with.

Adding a model means a calibration run (scripts/mlx_audio_calibrate.py);
evidence and derivation: docs/superpowers/2026-10-12-mlx-audio-calibration.md.
"""
import math
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

from emcee.tts.calibration import QWEN3_TTS_1_7B_BASE, ModelCalibration

SAMPLING_KEYS = ("temperature", "top_p", "top_k")


@dataclass(frozen=True)
class Sampling:
    temperature: float
    top_p: float
    top_k: int

    def as_dict(self) -> dict:
        """Canonical form: floats as floats, so 1 and 1.0 compare equal."""
        return {"temperature": float(self.temperature), "top_k": int(self.top_k),
                "top_p": float(self.top_p)}


@dataclass(frozen=True)
class MlxModel:
    calibration: ModelCalibration
    default_sampling: Sampling
    # Per-setting value that means "no limit" and is always allowed.
    no_limit: Mapping[str, float | int] = field(default_factory=lambda: MappingProxyType({}))
    # Request fields sent with every request, not tunable.
    fixed_fields: Mapping[str, float | int | str] = field(
        default_factory=lambda: MappingProxyType({}))
    legacy_baseline: Sampling | None = None
    needs_path: bool = False
    provisional: bool = False


# FROZEN: the 0.5.8 server defaults every pre-existing Qwen clip was rendered
# with. A separate object from Qwen's default_sampling; never edit it when the
# default moves.
QWEN_LEGACY_BASELINE = Sampling(0.7, 0.95, 40)

HIGGS_AUDIO_V3_4B_8BIT = "higgs-audio-v3-4b-8bit"

MLX_MODELS: dict[str, MlxModel] = {
    QWEN3_TTS_1_7B_BASE: MlxModel(
        calibration=ModelCalibration(
            frame_rate_hz=12.5,          # qwen3_tts/config.py
            cap_floor_s=5.0,
            cap_s_per_char=0.09,         # = max_s_per_char
            max_floor_s=2.0,
            max_s_per_char=0.09,         # derived 0.08; 0.09 approved by the operator (take spread)
            min_s_per_char=0.04,
            min_slack_s=0.5,
            cap_margin_s=1.0,
        ),
        default_sampling=Sampling(0.7, 0.95, 40),
        fixed_fields={"repetition_penalty": 1.0},
        legacy_baseline=QWEN_LEGACY_BASELINE,
    ),
    HIGGS_AUDIO_V3_4B_8BIT: MlxModel(
        # Measured at the defaults 0.7/0.95/40, mlx-audio 0.6.10, 8-bit model:
        # docs/superpowers/2026-12-12-higgs-calibration.md. The reference
        # setting 1.0/1.0/0 derived 0.08 for both s/char values (recorded in the
        # doc, not shipped); swap them together with the sampling default.
        calibration=ModelCalibration(
            frame_rate_hz=25.0, cap_floor_s=5.0, cap_s_per_char=0.10, max_floor_s=2.0,
            max_s_per_char=0.10, min_s_per_char=0.035, min_slack_s=0.5, cap_margin_s=1.0),
        default_sampling=Sampling(0.7, 0.95, 40),
        no_limit={"top_p": 1.0, "top_k": 0},
        needs_path=True,
        provisional=False,
    ),
}


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def sampling_problem(name: str, entry: MlxModel, s: Sampling) -> str | None:
    """Why `s` is not allowed for model `name`, or None. A value equal to the
    entry's declared no-limit value is always allowed."""
    checks = (
        ("temperature", s.temperature, 0 < s.temperature <= 2, "temperature is > 0 and <= 2"),
        ("top_p", s.top_p, 0 < s.top_p <= 1, "top_p is > 0 and <= 1"),
        ("top_k", s.top_k, isinstance(s.top_k, int) and s.top_k >= 1,
         "top_k is an integer >= 1"),
    )
    for key, value, ok, rule in checks:
        if key in entry.no_limit and value == entry.no_limit[key]:
            continue
        if not ok:
            return f"mlx_audio model {name!r} does not allow {key} = {value} ({rule})"
    return None


def canonical_sampling(raw: object) -> dict | None:
    """A dict of exactly the three keys, all numeric (not bool), in `as_dict`
    form; anything else is None."""
    if not isinstance(raw, dict) or set(raw) != set(SAMPLING_KEYS):
        return None
    if not all(_num(raw[k]) for k in SAMPLING_KEYS):
        return None
    k = raw["top_k"]
    if isinstance(k, float) and not k.is_integer():
        return None
    return Sampling(raw["temperature"], raw["top_p"], raw["top_k"]).as_dict()


def recorded_sampling(tts: Mapping) -> dict | None:
    """The sampling a clip was rendered with: the record's own, canonicalised
    (malformed: None), else the record model's legacy baseline, else None."""
    if "sampling" in tts:
        return canonical_sampling(tts["sampling"])
    entry = MLX_MODELS.get(tts.get("model"))
    if entry is not None and entry.legacy_baseline is not None:
        return entry.legacy_baseline.as_dict()
    return None


def sampling_drifted(tts: Mapping, now: dict | None) -> bool | None:
    """Whether the recorded sampling differs from `now`; None when unknown.
    Callers apply it only when backend and model already match."""
    if now is None:
        return False
    recorded = recorded_sampling(tts)
    if recorded is None:
        return None
    return recorded != now
