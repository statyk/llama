"""The per-model mlx registry: sampling defaults, fixed fields, the frozen
legacy baseline, range rules and drift detection."""
import json

import pytest

from emcee.tts.calibration import QWEN3_TTS_1_7B_BASE as QWEN
from emcee.tts.registry import (HIGGS_AUDIO_V3_4B_8BIT as HIGGS, MLX_MODELS,
                                QWEN_LEGACY_BASELINE, Sampling, canonical_sampling,
                                recorded_sampling, sampling_drifted, sampling_problem)


def test_qwen_entry_carries_defaults_fixed_field_and_separate_baseline():
    q = MLX_MODELS[QWEN]
    assert q.default_sampling.as_dict() == {"temperature": 0.7, "top_k": 40, "top_p": 0.95}
    assert dict(q.fixed_fields) == {"repetition_penalty": 1.0}
    assert q.legacy_baseline is QWEN_LEGACY_BASELINE and q.legacy_baseline is not q.default_sampling
    assert not q.needs_path and dict(q.no_limit) == {}


def test_higgs_entry_needs_path_declares_no_limits_and_sends_no_fixed_fields():
    h = MLX_MODELS["higgs-audio-v3-4b-8bit"]
    assert h.needs_path and dict(h.fixed_fields) == {} and h.legacy_baseline is None
    assert dict(h.no_limit) == {"top_p": 1.0, "top_k": 0}
    assert not h.provisional


def test_as_dict_is_canonical():
    assert Sampling(1, 1, 40).as_dict() == Sampling(1.0, 1.0, 40).as_dict()
    assert json.dumps(Sampling(1, 1, 40).as_dict(), sort_keys=True) == \
        '{"temperature": 1.0, "top_k": 40, "top_p": 1.0}'


@pytest.mark.parametrize("s,ok,setting", [
    (Sampling(0.7, 0.95, 40), True, None), (Sampling(2.0, 1.0, 1), True, None),
    (Sampling(0.0, 0.95, 40), False, "temperature"), (Sampling(2.01, 0.95, 40), False, "temperature"),
    (Sampling(0.7, 0.0, 40), False, "top_p"), (Sampling(0.7, 1.01, 40), False, "top_p"),
    (Sampling(0.7, 0.95, 0), False, "top_k"), (Sampling(0.7, 0.95, -1), False, "top_k")])
def test_sampling_problem_ranges_on_qwen(s, ok, setting):
    msg = sampling_problem(QWEN, MLX_MODELS[QWEN], s)
    if ok:
        assert msg is None
    else:
        assert QWEN in msg and f"does not allow {setting} = " in msg


def test_sampling_problem_message_format():
    assert sampling_problem(QWEN, MLX_MODELS[QWEN], Sampling(0.7, 0.95, 0)) == (
        f"mlx_audio model '{QWEN}' does not allow top_k = 0 (top_k is an integer >= 1)")


def test_top_k_zero_allowed_only_where_declared():
    assert sampling_problem(HIGGS, MLX_MODELS[HIGGS], Sampling(1.0, 1.0, 0)) is None
    assert "top_k" in sampling_problem(QWEN, MLX_MODELS[QWEN], Sampling(1.0, 1.0, 0))


def test_canonical_sampling():
    assert canonical_sampling({"temperature": 1, "top_p": 1, "top_k": 40}) == \
        {"temperature": 1.0, "top_k": 40, "top_p": 1.0}
    for bad in ("junk", None, {"temperature": 1, "top_p": 1},
                {"temperature": 1, "top_p": 1, "top_k": 40, "x": 1},
                {"temperature": True, "top_p": 1, "top_k": 40},
                {"temperature": "1", "top_p": 1, "top_k": 40}):
        assert canonical_sampling(bad) is None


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


def test_non_integral_top_k_is_malformed_not_truncated():
    bad = {"temperature": 0.7, "top_p": 0.95, "top_k": 40.5}
    assert canonical_sampling(bad) is None
    q = {"backend": "mlx_audio", "model": QWEN, "voice": "clone:x", "sampling": bad}
    assert sampling_drifted(q, QWEN_LEGACY_BASELINE.as_dict()) is None
    assert canonical_sampling({**bad, "top_k": 40.0}) == QWEN_LEGACY_BASELINE.as_dict()
