"""scripts/mlx_audio_calibrate.py, generalised to any mlx model and sampling
(higgs-live plan Task 13). Offline: every request goes through an
httpx.MockTransport (the script's TRANSPORT seam); the mlx-audio server lock
is pointed at a tmp dir via EMCEE_ROOT."""
import io
import json
import sys
import wave
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mlx_audio_calibrate as cal
from emcee.tts.calibration import ModelCalibration
from emcee.tts.registry import Sampling

HIGGS = "/models/higgs-audio-v3-4b-8bit"
STT = "mlx-community/whisper-test"


def wav_bytes(seconds: float) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\0\0" * int(24000 * seconds))
    return buf.getvalue()


class Server:
    """A recording fake mlx-audio server. Speech durations follow
    max_tokens at `fps` frames per second (so the measurement is exact)."""

    def __init__(self, fps: float = 25.0, loaded=(), speech_status: int = 200):
        self.fps = fps
        self.loaded = list(loaded)
        self.speech_status = speech_status
        self.log: list[tuple] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/models" and request.method == "GET":
            self.log.append(("GET", path))
            return httpx.Response(200, json={"data": [{"id": i} for i in self.loaded]})
        if path == "/v1/models" and request.method == "DELETE":
            name = request.url.params["model_name"]
            self.log.append(("DELETE", name))
            return httpx.Response(204)
        if path == "/v1/audio/speech":
            body = json.loads(request.content)
            self.log.append(("SPEECH", body))
            if self.speech_status != 200:
                return httpx.Response(self.speech_status, text="boom")
            return httpx.Response(200, content=wav_bytes(body["max_tokens"] / self.fps))
        if path == "/v1/audio/transcriptions":
            self.log.append(("TRANSCRIBE", None))
            return httpx.Response(200, json={"text": "heard it"})
        raise AssertionError(f"unexpected request {request.method} {path}")

    def kinds(self):
        return [(k, v if k == "DELETE" else None) for k, v in self.log]


@pytest.fixture
def server(monkeypatch, tmp_path):
    srv = Server()
    monkeypatch.setattr(cal, "TRANSPORT", httpx.MockTransport(srv))
    monkeypatch.setenv("EMCEE_ROOT", str(tmp_path / "emcee-root"))
    bake = tmp_path / "bakeoff"
    (bake / "refs").mkdir(parents=True)
    (bake / "refs" / "phil_ex.wav").write_bytes(wav_bytes(1.0))
    (bake / "refs" / "phil_ex.txt").write_text("a reference transcript")
    monkeypatch.setattr(cal, "BAKEOFF", bake)
    return srv


def test_frame_rate_from_cancels_offset():
    assert cal.frame_rate_from(100, 4.28, 200, 8.28) == 25.0


def test_parse_footprint_bytes():
    assert cal.parse_footprint_bytes("phys_footprint: 5.4 GB") == int(5.4 * 1024 ** 3)
    assert cal.parse_footprint_bytes("Footprint: 812 MB (16384 bytes per page)") == 812 * 1024 ** 2
    assert cal.parse_footprint_bytes("nothing here") is None
    assert cal.parse_footprint_bytes("") is None


def test_footprint_poller_keeps_the_peak():
    readings = iter([100, 900, 300])
    poller = cal.FootprintPoller(1, interval_s=0.0, reader=lambda pid: next(readings, 300))
    poller.start()
    for _ in range(200):
        if poller.samples >= 3:
            break
        import time
        time.sleep(0.005)
    assert poller.stop() == 900


def _provider(server, tmp_path, **kw):
    clip = tmp_path / "ref.wav"
    clip.write_bytes(wav_bytes(1.0))
    args = dict(url="http://x", model=HIGGS, clone_ref=str(clip), clone_text="ref text",
                calibration=cal.measure_cal(25.0), sampling=Sampling(0.7, 0.95, 40),
                fixed_fields={})
    args.update(kw)
    return cal.make_provider(**args)


def test_provider_sends_sampling_and_server_id(server, tmp_path):
    p = _provider(server, tmp_path)
    p._post("hello", 50)
    body = server.log[-1][1]
    assert body["model"] == HIGGS
    assert (body["temperature"], body["top_p"], body["top_k"]) == (0.7, 0.95, 40)
    assert "repetition_penalty" not in body
    p2 = _provider(server, tmp_path, fixed_fields={"repetition_penalty": 1.0},
                   sampling=Sampling(0.5, 0.9, 20))
    p2._post("hello", 50)
    body = server.log[-1][1]
    assert body["repetition_penalty"] == 1.0
    assert (body["temperature"], body["top_p"], body["top_k"]) == (0.5, 0.9, 20)


def _unit(i, secs=2.0):
    return {"kind": "sentence", "voice": "phil_ex", "text": f"Sentence number {i} is here.",
            "chars": 24, "status": "ok", "seconds": secs + i * 0.01, "stt": {}, "loop": False,
            "defect": False}


def test_recommend_uses_the_given_frame_rate():
    units = [_unit(i) for i in range(5)]
    rec = cal.recommend(units, [], ["m"], frame_rate_hz=25.0)
    assert rec["calibration"]["frame_rate_hz"] == 25.0
    ModelCalibration(**rec["calibration"])


def _data_file(tmp_path, **extra):
    clip = tmp_path / "v.wav"
    clip.write_bytes(wav_bytes(1.0))
    data = {"date": "2026-12-12", "model": cal.QWEN, "stt_model": STT, "stt_models": [STT],
            "url": "http://x", "clips_dir": str(tmp_path / "clips"), "text_source": {},
            "voices": [{"name": "phil_ex", "clip": str(clip), "text": "t", "transcript": "e"}],
            "skipped_voices": [], "plan": [], "units": [], "render_complete": True,
            "runaways": [], **extra}
    out = tmp_path / "data.json"
    out.write_text(json.dumps(data))
    return out


def test_reuse_refuses_a_different_frame_rate(server, tmp_path, capsys):
    out = _data_file(tmp_path, frame_rate_hz=25.0)
    with pytest.raises(SystemExit) as e:
        cal.main(["--url", "http://x", "--stt-model", STT, "--out", str(out), "--reuse",
                  "--frame-rate", "12.5"])
    assert e.value.code == 2
    assert "frame-rate" in capsys.readouterr().err
    assert server.log == []


def test_reuse_without_frame_rate_uses_the_recorded_one(server, tmp_path):
    # No units and no server work: the derivation fails later on empty data, but
    # the frame-rate resolution itself must not.
    assert cal.resolve_frame_rate({"frame_rate_hz": 25.0}, None, reuse=True) == 25.0
    assert cal.resolve_frame_rate({}, None, reuse=True) == 12.5
    assert cal.resolve_frame_rate({}, 25.0, reuse=False) == 25.0
    assert cal.resolve_frame_rate({}, None, reuse=False) == 12.5


def test_flag_validation(server, tmp_path, capsys):
    base = ["--url", "http://x", "--stt-model", STT, "--out", str(tmp_path / "o.json")]
    for extra in (["--footprint-poll"], ["--stt-while-loaded"],
                  ["--measure-frame-rate", "--footprint-poll"]):
        with pytest.raises(SystemExit) as e:
            cal.main(base + ["--clips-dir", str(tmp_path / "c")] + extra)
        assert e.value.code == 2
    assert server.log == []


def test_measure_frame_rate_stt_while_loaded_order(server, tmp_path):
    out = tmp_path / "m.json"
    cal.main(["--url", "http://x", "--stt-model", STT, "--out", str(out), "--model", HIGGS,
              "--measure-frame-rate", "--stt-while-loaded"])
    kinds = server.kinds()
    assert kinds[0] == ("GET", None)  # clear_except first
    body = [k for k, _ in kinds]
    assert body.count("SPEECH") == 2
    tail = kinds[kinds.index(("TRANSCRIBE", None)):]
    assert tail[:3] == [("TRANSCRIBE", None), ("DELETE", STT), ("DELETE", HIGGS)]
    assert body.index("TRANSCRIBE") > max(i for i, k in enumerate(body) if k == "SPEECH")
    speech = [v for k, v in server.log if k == "SPEECH"]
    assert [b["max_tokens"] for b in speech] == [100, 200]
    assert {b["model"] for b in speech} == {HIGGS}
    data = json.loads(out.read_text())
    assert data["frame_rate_hz"] == 25.0
    assert data["model"] == HIGGS


def test_model_unloaded_in_finally_on_failure(server, tmp_path, monkeypatch):
    out = _data_file(tmp_path, render_complete=False, model=HIGGS, plan=[
        {"kind": "sentence", "voice": "phil_ex", "text": "One sentence."}])

    def boom(*a, **k):
        raise RuntimeError("render blew up")

    monkeypatch.setattr(cal, "render_all", boom)
    with pytest.raises(RuntimeError):
        cal.main(["--url", "http://x", "--stt-model", STT, "--out", str(out), "--reuse",
                  "--model", HIGGS])
    deletes = [v for k, v in server.log if k == "DELETE"]
    assert HIGGS in deletes
    assert cal.QWEN not in deletes


def test_a_busy_server_lock_refuses_before_any_request(server, tmp_path, capsys):
    from emcee.mlx_lock import mlx_lock
    out = _data_file(tmp_path, render_complete=False, plan=[])
    with mlx_lock(tmp_path / "emcee-root", command="someone else"):
        with pytest.raises(SystemExit) as e:
            cal.main(["--url", "http://x", "--stt-model", STT, "--out", str(out), "--reuse"])
    assert e.value.code == 1
    assert "someone else" in capsys.readouterr().out
    assert server.log == []


def test_help_exits_zero_and_requests_nothing(server, capsys):
    with pytest.raises(SystemExit) as e:
        cal.main(["--help"])
    assert e.value.code == 0
    assert server.log == []


REAL_FOOTPRINT = """\
Footprint: 37 MB (16384 bytes per page)

phys_footprint: 37 MB
phys_footprint_peak: 838 MB
"""


def test_current_footprint_ignores_the_lifetime_peak():
    assert cal.current_footprint_bytes(REAL_FOOTPRINT) == 37 * 1024 ** 2
    # no phys_footprint line: fall back to the header
    assert cal.current_footprint_bytes("Footprint: 5.4 GB (16384 bytes per page)\n"
                                       "phys_footprint_peak: 9 GB\n") == int(5.4 * 1024 ** 3)
    assert cal.current_footprint_bytes("phys_footprint_peak: 9 GB") is None


def test_stt_model_unloaded_when_its_transcription_fails(server, tmp_path, monkeypatch):
    def failing(self, wav):
        raise cal.SpeechError("transcription blew up")

    monkeypatch.setattr(cal.SttClient, "transcribe", failing)
    with pytest.raises(cal.SpeechError):
        cal.main(["--url", "http://x", "--stt-model", STT, "--out", str(tmp_path / "m.json"),
                  "--model", HIGGS, "--measure-frame-rate", "--stt-while-loaded"])
    deletes = [v for k, v in server.log if k == "DELETE"]
    assert STT in deletes and HIGGS in deletes
