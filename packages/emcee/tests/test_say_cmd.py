"""Tests for `emcee say`: ad-hoc narration of a text file, apart from the
llama-package pipeline.

`say` shares the station's voice/bed configuration and the `render_speech_mp3`
renderer with `emcee voice`, but touches no package, no manifest and no LLM.
Voice/bed RESOLUTION is unit-tested in `test_process.py`
(`ad_hoc_speech`/`ad_hoc_bed`); what follows is the command's own wiring:
which options reach the resolvers, text normalization, chunking, and where
the MP3 lands.
"""

import wave
from pathlib import Path

import numpy as np
import pytest
from typer.testing import CliRunner

import emcee.cli as cli_mod
from emcee.cli import app
from emcee.presenters import Presenter, save_presenter
from emcee.tts.fake import FakeSpeechProvider
from emcee.tts.provider import SpeechError

runner = CliRunner()


def _write_config(root: Path, **tts) -> None:
    root.mkdir(parents=True, exist_ok=True)
    lines = ["[tts]", 'backend = "fake"', 'voice = "test-voice"']
    for key, value in tts.items():
        if isinstance(value, bool):
            value = str(value).lower()  # TOML spells booleans lowercase
            lines.append(f"{key} = {value}")
        else:
            lines.append(f'{key} = {value!r}' if isinstance(value, str) else f"{key} = {value}")
    (root / "config.toml").write_text("\n".join(lines) + "\n")


def _arm_speech(monkeypatch):
    """Hand the command a FakeSpeechProvider we keep a handle on, and record
    the voice-source kwargs it resolved with. `ad_hoc_speech` itself is
    tested for real in test_process.py; this seam is about what `say` passes
    to it."""
    speech = FakeSpeechProvider()
    seen: dict = {}

    def fake_ad_hoc_speech(config, **kwargs):
        seen.update(kwargs)
        return speech

    monkeypatch.setattr(cli_mod, "ad_hoc_speech", fake_ad_hoc_speech)
    return speech, seen


def _text_file(tmp_path: Path, text: str = "A short read.") -> Path:
    p = tmp_path / "notes.txt"
    p.write_text(text)
    return p


def _bed_file(tmp_path: Path, seconds: float = 1.0, rate: int = 24000,
              channels: int = 1) -> Path:
    p = tmp_path / f"bed{rate}x{channels}.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(channels); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(np.full(int(seconds * rate) * channels, 500, dtype="<i2").tobytes())
    return p


def _run(args, tmp_path, monkeypatch, **config_tts):
    home = tmp_path / "home"
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    _write_config(home, **config_tts)
    return runner.invoke(app, args)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def test_say_writes_an_mp3_beside_the_text_file_by_default(tmp_path, monkeypatch):
    _arm_speech(monkeypatch)
    src = _text_file(tmp_path)

    result = _run(["say", str(src)], tmp_path, monkeypatch)

    assert result.exit_code == 0, result.output
    assert (tmp_path / "notes.mp3").exists()


def test_say_honors_an_explicit_output_path(tmp_path, monkeypatch):
    _arm_speech(monkeypatch)
    src = _text_file(tmp_path)
    dest = tmp_path / "out" / "spoken.mp3"

    result = _run(["say", str(src), "-o", str(dest)], tmp_path, monkeypatch)

    assert result.exit_code == 0, result.output
    assert dest.exists()
    assert not (tmp_path / "notes.mp3").exists()


def test_say_rejects_an_empty_text_file(tmp_path, monkeypatch):
    _arm_speech(monkeypatch)
    src = _text_file(tmp_path, "   \n\n")

    result = _run(["say", str(src)], tmp_path, monkeypatch)

    assert result.exit_code != 0
    assert "empty" in str(result.exception)


# ---------------------------------------------------------------------------
# Text handling
# ---------------------------------------------------------------------------


def test_say_normalizes_speech_symbols_by_default(tmp_path, monkeypatch):
    speech, _ = _arm_speech(monkeypatch)
    src = _text_file(tmp_path, "Scarlet > Fire, the whole way.")

    _run(["say", str(src), "--no-chunk"], tmp_path, monkeypatch)

    assert speech.calls == ["Scarlet into Fire, the whole way."]


def test_say_raw_skips_normalization(tmp_path, monkeypatch):
    speech, _ = _arm_speech(monkeypatch)
    src = _text_file(tmp_path, "Scarlet > Fire, the whole way.")

    _run(["say", str(src), "--no-chunk", "--raw"], tmp_path, monkeypatch)

    assert speech.calls == ["Scarlet > Fire, the whole way."]


def test_say_chunks_by_packed_chunks_by_default(tmp_path, monkeypatch):
    speech, _ = _arm_speech(monkeypatch)
    src = _text_file(tmp_path, "First sentence here. Second sentence here.")

    _run(["say", str(src)], tmp_path, monkeypatch)

    # Chunking defaults ON for `say`: an arbitrary text file routinely
    # exceeds Voxtral's per-request cap, which a whole-passage call cannot.
    # ... and a short passage packs into one chunk at the default ceiling of 250.
    assert speech.calls == ["First sentence here. Second sentence here."]


def test_say_no_chunk_sends_the_whole_passage_in_one_call(tmp_path, monkeypatch):
    speech, _ = _arm_speech(monkeypatch)
    passage = " ".join(f"Sentence number {i} keeps the passage rolling along." for i in range(8))
    assert len(passage) > 250       # the default ceiling would pack this into several chunks
    src = _text_file(tmp_path, passage)

    _run(["say", str(src), "--no-chunk"], tmp_path, monkeypatch)

    assert speech.calls == [passage]


def test_say_keeps_script_paragraph_breaks(tmp_path, monkeypatch):
    speech, _ = _arm_speech(monkeypatch)
    x = "Tonight we head back to Portland for a spring night."
    y = "Listen for the long jam after Truckin' tonight. It stretches out and turns quiet."
    src = _text_file(tmp_path, f"{x}\n\n{y}")

    _run(["say", str(src)], tmp_path, monkeypatch, chunk_chars=110)

    assert speech.calls == [x, y]


# ---------------------------------------------------------------------------
# Voice sources reach the resolver
# ---------------------------------------------------------------------------


def test_say_forwards_a_clone_reference(tmp_path, monkeypatch):
    _, seen = _arm_speech(monkeypatch)
    src = _text_file(tmp_path)
    ref = tmp_path / "ref.wav"
    ref.write_bytes(b"REF")

    _run(["say", str(src), "--clone", str(ref)], tmp_path, monkeypatch)

    assert seen == {"clone_ref": str(ref), "clone_text": None, "voice": None, "presenter": None}


def test_say_forwards_a_preset_voice(tmp_path, monkeypatch):
    _, seen = _arm_speech(monkeypatch)
    src = _text_file(tmp_path)

    _run(["say", str(src), "--voice", "other-preset"], tmp_path, monkeypatch)

    assert seen["voice"] == "other-preset"


def test_say_forwards_a_loaded_presenter(tmp_path, monkeypatch):
    _, seen = _arm_speech(monkeypatch)
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    save_presenter(home, Presenter(id="waldo", name="Waldo", sex="male",
                                   voice="waldo-preset", character="Laid-back."))
    src = _text_file(tmp_path)

    _run(["say", str(src), "--presenter", "waldo"], tmp_path, monkeypatch)

    assert seen["presenter"].id == "waldo"


# ---------------------------------------------------------------------------
# Bed
# ---------------------------------------------------------------------------


def test_say_mixes_the_configured_station_bed(tmp_path, monkeypatch):
    _arm_speech(monkeypatch)
    src = _text_file(tmp_path)
    bed = _bed_file(tmp_path)
    dry = tmp_path / "dry.mp3"
    wet = tmp_path / "wet.mp3"

    _run(["say", str(src), "-o", str(dry), "--no-bed"], tmp_path, monkeypatch,
         bed=str(bed))
    _run(["say", str(src), "-o", str(wet)], tmp_path, monkeypatch, bed=str(bed))

    # mix_bed wraps the ~0.3s clip in 1.5s of pre-roll and 2s of tail.
    assert wet.stat().st_size > dry.stat().st_size * 4


def test_say_bed_option_overrides_the_configured_bed(tmp_path, monkeypatch):
    _arm_speech(monkeypatch)
    src = _text_file(tmp_path)
    out = tmp_path / "out.mp3"

    result = _run(["say", str(src), "-o", str(out),
                   "--bed", str(_bed_file(tmp_path, seconds=2.0))],
                  tmp_path, monkeypatch, bed="/nonexistent/station-bed.wav")

    assert result.exit_code == 0, result.output
    assert out.exists()


def test_say_rejects_a_bed_in_the_wrong_format(tmp_path, monkeypatch):
    _arm_speech(monkeypatch)
    src = _text_file(tmp_path)

    result = _run(["say", str(src), "--bed",
                   str(_bed_file(tmp_path, rate=44100, channels=2))],
                  tmp_path, monkeypatch)

    assert result.exit_code != 0
    assert isinstance(result.exception, SpeechError)
    assert "24kHz mono 16-bit" in str(result.exception)


from emcee.tts.provider import SpeechBlocked


def test_say_names_the_blocked_sentence(tmp_path, monkeypatch):
    speech, _ = _arm_speech(monkeypatch)
    speech.block = "climax"
    src = _text_file(tmp_path, "First sentence here, fine. The climax comes too early here.")

    result = _run(["say", str(src), "--no-chunk"], tmp_path, monkeypatch)

    assert result.exit_code != 0
    assert isinstance(result.exception, SpeechBlocked)
    assert result.exception.details == ['blocked: "The climax comes too early here."']


# ---------------------------------------------------------------------------
# --clone-text and the mlx_audio house (spec section 4)
# ---------------------------------------------------------------------------

from tests.mlx_helpers import TEST_MODEL, MlxServer, calibrate_test_model, install_mlx, wav_bytes

HOUSE_TEXT = "House words, spoken for the record."


def _mlx_house(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    clip = home / "house.wav"
    clip.write_bytes(wav_bytes(1.0))
    (home / "config.toml").write_text(
        f'[tts]\nbackend = "mlx_audio"\nvoice_clone = "{clip}"\n'
        f'voice_clone_text = "{HOUSE_TEXT}"\n\n[tts.mlx_audio]\nmodel = "{TEST_MODEL}"\n')
    return clip


def test_say_clone_text_without_clone_is_a_usage_error(tmp_path, monkeypatch):
    _arm_speech(monkeypatch)
    result = _run(["say", str(_text_file(tmp_path)), "--clone-text", "words"], tmp_path, monkeypatch)
    assert result.exit_code == 2 and "--clone-text needs --clone" in result.output


def test_say_ignores_clone_text_under_a_hosted_house(tmp_path, monkeypatch):
    _, seen = _arm_speech(monkeypatch)
    ref = tmp_path / "ref.wav"
    ref.write_bytes(b"REF")
    result = _run(["say", str(_text_file(tmp_path)), "--clone", str(ref), "--clone-text", "words"],
                  tmp_path, monkeypatch)
    assert result.exit_code == 0, result.output
    assert seen["clone_text"] is None


def test_say_forwards_clone_text_under_an_mlx_house(tmp_path, monkeypatch):
    _, seen = _arm_speech(monkeypatch)
    _mlx_house(tmp_path, monkeypatch)
    ref = tmp_path / "ref.wav"
    ref.write_bytes(b"REF")
    result = runner.invoke(app, ["say", str(_text_file(tmp_path)), "--clone", str(ref),
                                 "--clone-text", "Their words."])
    assert result.exit_code == 0, result.output
    assert (seen["clone_ref"], seen["clone_text"]) == (str(ref), "Their words.")


@pytest.mark.parametrize("args, message", [
    (["--clone", "REF"], "--clone needs --clone-text (the clip's transcript) when the house backend is mlx_audio"),
    (["--clone", "REF", "--clone-text", "   "], "--clone needs --clone-text"),
    (["--voice", "preset"], "--voice is a preset, but the house backend is mlx_audio, which is clone-only"),
])
def test_say_usage_errors_under_an_mlx_house(tmp_path, monkeypatch, args, message):
    _arm_speech(monkeypatch)
    _mlx_house(tmp_path, monkeypatch)
    ref = tmp_path / "ref.wav"
    ref.write_bytes(b"REF")
    args = [str(ref) if a == "REF" else a for a in args]
    result = runner.invoke(app, ["say", str(_text_file(tmp_path)), *args])
    assert result.exit_code == 2 and message in result.output


def test_say_with_no_voice_flags_sends_the_house_transcript(tmp_path, monkeypatch):
    calibrate_test_model(monkeypatch)
    _mlx_house(tmp_path, monkeypatch)
    server = MlxServer()
    install_mlx(monkeypatch, server)
    result = runner.invoke(app, ["say", str(_text_file(tmp_path, "Good evening to all of you out there."))])
    assert result.exit_code == 0, result.output
    assert server.speech_bodies and all(b["ref_text"] == HOUSE_TEXT for b in server.speech_bodies)


def test_say_hard_wrapped_file_is_one_paragraph(tmp_path, monkeypatch):
    from emcee.audio import plan_chunks
    speech, _ = _arm_speech(monkeypatch)
    wrapped = ("Tonight we go back to Portland in the\nspring of 1974. The band was on\n"
               "fire and the room knew it. Listen for the\nlong jam after Truckin'.")
    src = _text_file(tmp_path, wrapped)

    _run(["say", str(src)], tmp_path, monkeypatch)

    assert speech.calls == plan_chunks(" ".join(wrapped.split()), 250)
    assert all("\n" not in c for c in speech.calls)


def test_say_forwards_chunk_chars_and_room_tone(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr("emcee.audio.fill_room_tone",
                        lambda pcm, fr, ch, *, seed_text: (seen.append(seed_text), pcm)[1])
    speech, _ = _arm_speech(monkeypatch)
    src = _text_file(tmp_path, "First sentence here, long enough. Second sentence here, also long.")

    _run(["say", str(src)], tmp_path, monkeypatch, chunk_chars=50, room_tone=False)

    assert len(speech.calls) == 2  # ceiling 50 splits what 250 packs into one
    assert seen == []  # room_tone = false reached the renderer


# ---------------------------------------------------------------------------
# --tts / --tts-model
# ---------------------------------------------------------------------------

def test_say_forwards_tts_and_model_to_ad_hoc_speech(tmp_path, monkeypatch):
    _, seen = _arm_speech(monkeypatch)
    ref = tmp_path / "ref.wav"
    ref.write_bytes(b"REF")
    result = _run(["say", str(_text_file(tmp_path)), "--clone", str(ref), "--clone-text", "Their words.",
                   "--tts", "mlx_audio", "--tts-model", TEST_MODEL], tmp_path, monkeypatch)
    assert result.exit_code == 0, result.output
    assert (seen["tts"], seen["tts_model"], seen["clone_text"]) == ("mlx_audio", TEST_MODEL, "Their words.")


def test_say_without_tts_passes_no_override(tmp_path, monkeypatch):
    _, seen = _arm_speech(monkeypatch)
    result = _run(["say", str(_text_file(tmp_path))], tmp_path, monkeypatch)
    assert result.exit_code == 0, result.output
    assert "tts" not in seen and "tts_model" not in seen


def test_say_tts_model_without_tts_mlx_is_a_usage_error(tmp_path, monkeypatch):
    _arm_speech(monkeypatch)
    for extra in ([], ["--tts", "voxtral"]):
        result = _run(["say", str(_text_file(tmp_path)), "--tts-model", "m", *extra],
                      tmp_path, monkeypatch)
        assert result.exit_code == 2 and "--tts-model needs --tts mlx_audio" in result.output


def test_say_tts_mlx_gates_use_the_effective_backend(tmp_path, monkeypatch):
    _arm_speech(monkeypatch)
    result = _run(["say", str(_text_file(tmp_path)), "--voice", "p", "--tts", "mlx_audio"],
                  tmp_path, monkeypatch)
    assert result.exit_code == 2 and "the backend is mlx_audio, which is clone-only" in result.output


def test_say_tts_hosted_override_under_an_mlx_house_accepts_voice(tmp_path, monkeypatch):
    _, seen = _arm_speech(monkeypatch)
    _mlx_house(tmp_path, monkeypatch)
    result = runner.invoke(app, ["say", str(_text_file(tmp_path)), "--voice", "p", "--tts", "voxtral"])
    assert result.exit_code == 0, result.output
    assert seen["voice"] == "p" and seen["clone_text"] is None


def test_say_tts_refusal_is_plain_and_exits_nonzero(tmp_path, monkeypatch):
    result = _run(["say", str(_text_file(tmp_path)), "--tts", "elevenlabs"], tmp_path, monkeypatch)
    assert result.exit_code != 0
    assert "use --voice to name one for elevenlabs" in str(result.exception)


# ---------------------------------------------------------------------------
# --temperature / --top-p / --top-k and the mlx-audio server session
# ---------------------------------------------------------------------------

from emcee.tts import registry
from emcee.tts.registry import MlxModel
from tests.mlx_helpers import TEST_CAL, TEST_SAMPLING
from tests.test_mlx_commands import EventServer, holder, lock_busy  # noqa: F401

OTHER_MODEL = "other-model"


def _mlx_say(tmp_path, monkeypatch, *, models=None, no_limit=None, **server_kw):
    """An mlx_audio house, the test model calibrated (optionally declaring a
    no-limit value), and a recording server."""
    clip = _mlx_house(tmp_path, monkeypatch)
    calibrate_test_model(monkeypatch)
    if no_limit:
        monkeypatch.setitem(registry.MLX_MODELS, TEST_MODEL, MlxModel(
            calibration=TEST_CAL, default_sampling=TEST_SAMPLING, no_limit=no_limit))
    home = tmp_path / "home"
    server = EventServer(home, models=models, **server_kw)
    install_mlx(monkeypatch, server)
    return home, server, clip


def test_say_sampling_flags_reach_the_request_body(tmp_path, monkeypatch):
    home, server, _ = _mlx_say(tmp_path, monkeypatch, no_limit={"top_k": 0})
    result = runner.invoke(app, ["say", str(_text_file(tmp_path)),
                                 "--temperature", "0.5", "--top-k", "0"])
    assert result.exit_code == 0, result.output
    body = server.speech_bodies[0]
    assert (body["temperature"], body["top_k"], body["top_p"]) == (0.5, 0, 0.95)


def test_say_sampling_flags_need_mlx(tmp_path, monkeypatch):
    _arm_speech(monkeypatch)
    result = _run(["say", str(_text_file(tmp_path)), "--temperature", "0.5"],
                  tmp_path, monkeypatch)
    assert result.exit_code == 2
    assert "--temperature/--top-p/--top-k need the render to resolve to mlx_audio" in result.output


def test_say_sampling_flags_with_tts_override_to_non_mlx_is_usage(tmp_path, monkeypatch):
    _mlx_say(tmp_path, monkeypatch)
    result = runner.invoke(app, ["say", str(_text_file(tmp_path)), "--tts", "voxtral",
                                 "--voice", "v", "--top-p", "0.9"])
    assert result.exit_code == 2
    assert "need the render to resolve to mlx_audio" in result.output


def test_say_disallowed_flag_value_errors(tmp_path, monkeypatch):
    home, server, _ = _mlx_say(tmp_path, monkeypatch)   # no no_limit declared
    result = runner.invoke(app, ["say", str(_text_file(tmp_path)), "--top-k", "0"])
    assert result.exit_code == 1
    assert "top_k" in str(result.exception) and TEST_MODEL in str(result.exception)
    assert server.speech_bodies == []


def test_say_takes_lock_and_unloads(tmp_path, monkeypatch):
    home, server, _ = _mlx_say(tmp_path, monkeypatch, models=[OTHER_MODEL])
    result = runner.invoke(app, ["say", str(_text_file(tmp_path))])
    assert result.exit_code == 0, result.output
    first_speech = next(i for i, e in enumerate(server.events) if e[0] == "speech")
    assert server.index(("delete", OTHER_MODEL)) < first_speech
    last_speech = max(i for i, e in enumerate(server.events) if e[0] == "speech")
    assert server.index(("delete", TEST_MODEL)) > last_speech
    assert server.lock_at_speech and all(server.lock_at_speech)
    assert not lock_busy(home)


def test_say_busy_lock_exit_1(tmp_path, monkeypatch, holder):  # noqa: F811
    home, server, _ = _mlx_say(tmp_path, monkeypatch, models=[OTHER_MODEL])
    holder(home)
    src = _text_file(tmp_path)
    result = runner.invoke(app, ["say", str(src)])
    assert result.exit_code == 1
    assert "the mlx-audio server is in use by emcee pieces" in str(result.exception)
    assert server.events == []
    assert not src.with_suffix(".mp3").exists()
