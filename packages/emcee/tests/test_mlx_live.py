"""Opt-in: against a running mlx-audio server.

    EMCEE_MLX_URL=http://127.0.0.1:8000 EMCEE_MLX_STT_MODEL=<id> \\
        [EMCEE_MLX_REF=<clip.wav> EMCEE_MLX_REF_TEXT=<transcript.txt>] \\
        ./.venv/bin/pytest -m live packages/emcee/tests/test_mlx_live.py -q

Clones a real speaker's reference clip (default: Phil's evaluated excerpt,
~/tts-bakeoff/refs/phil_ex.wav and its transcript phil_ex.txt); skipped when
the clip or its transcript is absent."""
import io
import os
import wave
from pathlib import Path

import pytest

from typer.testing import CliRunner

from emcee.cli import app
from emcee.mlx_lock import mlx_lock
from emcee.mlx_session import MlxSession, ModelUnloader
from emcee.tts.calibration import QWEN3_TTS_1_7B_BASE
from emcee.tts.registry import HIGGS_AUDIO_V3_4B_8BIT, MLX_MODELS
from emcee.tts.mlx_audio import MlxAudioProvider
from emcee.tts.quality import QualitySpeech
from emcee.tts.verify import SttClient, Verifier

pytestmark = pytest.mark.live
URL = os.environ.get("EMCEE_MLX_URL")
STT_MODEL = os.environ.get("EMCEE_MLX_STT_MODEL")
REF = Path(os.environ.get("EMCEE_MLX_REF", "~/tts-bakeoff/refs/phil_ex.wav")).expanduser()
_HIGGS_RAW = os.environ.get("EMCEE_MLX_HIGGS_PATH")
HIGGS_PATH = str(Path(_HIGGS_RAW).expanduser()) if _HIGGS_RAW else None  # what emcee sends
REF_TEXT = Path(os.environ.get("EMCEE_MLX_REF_TEXT", "~/tts-bakeoff/refs/phil_ex.txt")).expanduser()


@pytest.mark.skipif(not (URL and STT_MODEL),
                    reason="set EMCEE_MLX_URL and EMCEE_MLX_STT_MODEL to a running mlx-audio server")
@pytest.mark.skipif(not (REF.is_file() and REF_TEXT.is_file()),
                    reason="set EMCEE_MLX_REF/EMCEE_MLX_REF_TEXT to a reference clip and its transcript")
def test_live_preflight_synthesis_and_verification():
    inner = MlxAudioProvider(url=URL, model=QWEN3_TTS_1_7B_BASE, clone_ref=str(REF),
                             clone_text=REF_TEXT.read_text(),
                             calibration=MLX_MODELS[QWEN3_TTS_1_7B_BASE].calibration,
                             sampling=MLX_MODELS[QWEN3_TTS_1_7B_BASE].default_sampling,
                             fixed_fields=MLX_MODELS[QWEN3_TTS_1_7B_BASE].fixed_fields)
    speech = QualitySpeech(inner, backend="mlx_audio",
                           verifier=Verifier(SttClient(url=URL, model=STT_MODEL)))
    unloader = ModelUnloader(URL)
    with mlx_lock(Path.home() / ".emcee", command="test_mlx_live"):
        try:
            unloader.clear_except({QWEN3_TTS_1_7B_BASE, STT_MODEL})
            speech.preflight()
            wav = speech.synthesize("Tonight we open the vault to the Grateful Dead in Rotterdam.", "wav")
        finally:
            speech.close()
            for model_id in (QWEN3_TTS_1_7B_BASE, STT_MODEL):
                unloader.unload(model_id)
            unloader.close()
    with wave.open(io.BytesIO(wav), "rb") as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (24000, 1, 2)


@pytest.mark.skipif(not (URL and HIGGS_PATH),
                    reason="set EMCEE_MLX_URL and EMCEE_MLX_HIGGS_PATH (absolute Higgs model dir)")
@pytest.mark.skipif(not (REF.is_file() and REF_TEXT.is_file()),
                    reason="set EMCEE_MLX_REF/EMCEE_MLX_REF_TEXT to a reference clip and its transcript")
def test_live_higgs_say_loads_only_what_it_needs_and_unloads(tmp_path, monkeypatch):
    """`emcee say` with Higgs (and, when EMCEE_MLX_STT_MODEL is set, STT verification)
    against the real server: unload-before-use clears everything else (Qwen, whisper),
    only Higgs and the STT model are resident during the run, and neither after it.

    Operator checklist (spec section 8): the pieces launchd job must be booted out first,
    because this test holds the real ~/.emcee server lock for its duration; and check the
    server log for the `temperature`/`top_p`/`top_k` actually sent with the request.
    Uses the REAL unloader (the autouse fake skips `live` tests), so it really unloads
    models on the server at EMCEE_MLX_URL."""
    root = tmp_path / "emcee-root"
    root.mkdir()
    toml = ('[tts]\nbackend = "voxtral"\n\n[tts.mlx_audio]\n'
            f'url = "{URL}"\nunload_after = true\n')
    if STT_MODEL:
        toml += f'stt_model = "{STT_MODEL}"\n'
    toml += f'\n[tts.mlx_audio.paths]\n"{HIGGS_AUDIO_V3_4B_8BIT}" = "{HIGGS_PATH}"\n'
    if STT_MODEL:
        toml += '\n[tts.verify]\nbackends = ["mlx_audio"]\n'
    (root / "config.toml").write_text(toml)
    monkeypatch.setenv("EMCEE_ROOT", str(root))

    during: list[list[str]] = []
    original_close = MlxSession.close

    def recording_close(self):
        probe = ModelUnloader(URL)
        try:
            during.append(probe.loaded())
        except Exception as exc:
            during.append([f"<probe failed: {exc}>"])
        finally:
            probe.close()
        return original_close(self)  # always: the real unload must run

    monkeypatch.setattr(MlxSession, "close", recording_close)
    text = tmp_path / "say.txt"
    text.write_text("Tonight we open the vault to the Grateful Dead in Rotterdam.")
    out = tmp_path / "out.mp3"

    with mlx_lock(Path.home() / ".emcee", command="test_mlx_live"):
        result = CliRunner().invoke(app, [
            "say", str(text), "--clone", str(REF), "--clone-text", REF_TEXT.read_text(),
            "--tts", "mlx_audio", "--tts-model", HIGGS_AUDIO_V3_4B_8BIT, "-o", str(out)])
        after_probe = ModelUnloader(URL)
        try:
            after = after_probe.loaded()
        finally:
            after_probe.close()

    assert result.exit_code == 0, result.output
    assert out.is_file() and out.stat().st_size > 0
    allowed = {HIGGS_PATH} | ({STT_MODEL} if STT_MODEL else set())
    assert during and set(during[0]) <= allowed, during
    assert HIGGS_PATH in during[0] and (not STT_MODEL or STT_MODEL in during[0]), during
    assert HIGGS_PATH not in after and (not STT_MODEL or STT_MODEL not in after), after
