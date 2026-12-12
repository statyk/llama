import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import emcee.mlx_session as ms
from emcee.config import EmceeConfig, MlxAudioConfig, TTSConfig, VerifyConfig
from emcee.mlx_lock import ServerBusy, ServerLock
from emcee.mlx_session import (MlxSession, ModelUnloader, ServerPrepareError, UnloadError,
                               needs_server, server_ids)
from emcee.tts.resolve import TTSResolution
from tests.conftest import fake_unloader_unless_live
from tests.mlx_helpers import FakeUnloader, MlxServer

Q, H, W = "qwen/model", "/abs/h", "whisper"


def _config(tmp_path, **mlx):
    return EmceeConfig(root=tmp_path / "root",
                       tts=TTSConfig(mlx_audio=MlxAudioConfig(**mlx)))


def _session(tmp_path, server, warnings=None, **mlx):
    unloader = ModelUnloader("http://x", transport=server.transport())
    warn = (warnings.append) if warnings is not None else (lambda m: None)
    return MlxSession(_config(tmp_path, **mlx), command="test", unloader=unloader, warn=warn)


def test_before_use_keeps_only_tts_and_stt(tmp_path):
    server = MlxServer(models=[Q, H, W])
    session = _session(tmp_path, server)
    session.prepare(H, W)
    assert [d["model_name"] for d in server.deletes] == [Q]
    session.close()


def test_before_use_compares_server_ids_not_names(tmp_path):
    server = MlxServer(models=[H])
    session = _session(tmp_path, server)
    session.prepare(H, None)
    assert server.deletes == [] and server.models == [H]
    session.close()
    assert [d["model_name"] for d in server.deletes] == [H]  # after-use unloads by id too
    assert all(d["model_name"] != "higgs-audio-v3-4b-8bit" for d in server.deletes)


def test_before_use_reruns_only_on_tts_switch(tmp_path):
    server = MlxServer(models=[Q])
    session = _session(tmp_path, server)
    session.prepare(Q, None)
    session.prepare(Q, None)
    assert server.gets == 1
    server.models.append(H)
    session.prepare(H, None)
    assert server.gets == 2
    assert [d["model_name"] for d in server.deletes] == [Q]
    session.close()


def test_prepare_with_nothing_is_a_noop(tmp_path):
    server = MlxServer(models=[Q])
    session = _session(tmp_path, server)
    session.prepare(None, None)
    assert server.gets == 0 and not session._lock.held
    session.close()


def test_after_use_unloads_everything_used(tmp_path):
    server = MlxServer(models=[Q, H, W])
    session = _session(tmp_path, server)
    session.prepare(Q, W)
    session.prepare(H, W)
    server.deletes.clear()
    session.close()
    assert [d["model_name"] for d in server.deletes] == sorted({Q, H, W})


def test_unload_after_false_skips_only_after_use(tmp_path):
    server = MlxServer(models=[Q, H])
    session = _session(tmp_path, server, unload_after=False)
    session.prepare(H, None)
    assert [d["model_name"] for d in server.deletes] == [Q]
    server.deletes.clear()
    session.close()
    assert server.deletes == []


@pytest.mark.parametrize("knob", [{"get_status": 500}, {"delete_status": 500}])
def test_before_use_error_fails_before_preflight(tmp_path, knob):
    server = MlxServer(models=[Q], **knob)
    session = _session(tmp_path, server)
    with pytest.raises(ServerPrepareError, match="could not free the mlx-audio server before use"):
        session.prepare(H, None)
    session.close()


def test_404_tolerated(tmp_path):
    server = MlxServer(models=[Q], delete_status=404)
    session = _session(tmp_path, server)
    session.prepare(H, None)
    session.close()
    server = MlxServer(models=[Q], get_status=404)
    session = _session(tmp_path, server)
    session.prepare(H, None)
    assert server.deletes == []
    session.close()


def test_down_server_before_use_is_silent_and_after_use_warns(tmp_path):
    server = MlxServer(down=True)
    warnings = []
    session = _session(tmp_path, server, warnings)
    session.prepare(H, None)
    session.close()
    assert len(warnings) == 1 and warnings[0].startswith(f"warning: could not unload {H} from mlx-audio")


def test_after_use_error_only_warns(tmp_path):
    server = MlxServer(models=[])
    warnings = []
    session = _session(tmp_path, server, warnings)
    session.prepare(H, None)
    server.delete_status = 500
    session.close()
    assert len(warnings) == 1 and "could not unload" in warnings[0]


def test_close_releases_lock_even_when_unload_raises(tmp_path):
    class Boom(FakeUnloader):
        def unload(self, server_id):
            raise RuntimeError("boom")

    warnings = []
    session = MlxSession(_config(tmp_path), command="t", unloader=Boom(), warn=warnings.append)
    session.prepare(H, None)
    session.close()
    session.close()  # idempotent
    assert len(warnings) == 1
    lock = ServerLock(tmp_path / "root", command="after")
    lock.acquire()
    lock.release()


def test_close_never_raises_when_warn_raises(tmp_path):
    def bad_warn(message):
        raise RuntimeError("stderr closed")

    unloader = FakeUnloader()
    unloader.unload = lambda i: (_ for _ in ()).throw(RuntimeError("x"))
    session = MlxSession(_config(tmp_path), command="t", unloader=unloader, warn=bad_warn)
    session.prepare(H, None)
    session.close()
    assert unloader.closed


def test_prepare_twice_does_not_refuse_itself(tmp_path):
    session = MlxSession(_config(tmp_path), command="t", unloader=FakeUnloader())
    session.prepare(Q, None)
    session.prepare(H, None)  # second acquire must not raise ServerBusy
    session.close()


_HOLDER = """
import sys, time
from pathlib import Path
from emcee.mlx_lock import ServerLock
ServerLock(Path(sys.argv[1]), command="other").acquire()
Path(sys.argv[2]).write_text("ready")
time.sleep(60)
"""


def test_session_lock_busy_raises_server_busy(tmp_path):
    root, ready = tmp_path / "root", tmp_path / "ready"
    proc = subprocess.Popen([sys.executable, "-c", _HOLDER, str(root), str(ready)])
    try:
        deadline = time.monotonic() + 20
        while not ready.exists():
            assert time.monotonic() < deadline
            time.sleep(0.05)
        unloader = FakeUnloader()
        session = MlxSession(_config(tmp_path), command="t", unloader=unloader)
        with pytest.raises(ServerBusy):
            session.prepare(H, None)
        assert unloader.gets == 0
        session.close()
    finally:
        proc.kill()
        proc.wait()


def test_server_ids_and_needs_server(tmp_path):
    cfg = EmceeConfig(root=tmp_path, tts=TTSConfig(
        mlx_audio=MlxAudioConfig(stt_model=W), verify=VerifyConfig(backends=["voxtral"])))
    assert server_ids(cfg, SimpleNamespace(server_id=H, verifier=object())) == (H, W)
    assert server_ids(cfg, SimpleNamespace(server_id=H, verifier=None)) == (H, None)
    assert server_ids(cfg, SimpleNamespace()) == (None, None)

    def res(backend):
        return TTSResolution(backend=backend, model=None, api_key=None, key_sources=(),
                             presenter=None, pinned=False)

    assert needs_server(cfg, res("mlx_audio"))
    assert needs_server(cfg, res("voxtral"))
    assert not needs_server(cfg, res("elevenlabs"))


def test_loaded_error_shapes():
    import httpx

    def make(handler):
        return ModelUnloader("http://x", transport=httpx.MockTransport(handler))

    with pytest.raises(UnloadError):
        make(lambda r: httpx.Response(200, text="not json")).loaded()
    with pytest.raises(UnloadError):
        make(lambda r: httpx.Response(200, json={"data": [{}]})).loaded()

    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(UnloadError):
        make(timeout).loaded()


def test_autouse_fake_unloader_skips_live_tests(monkeypatch):
    real = ms.make_unloader

    class Req:
        def __init__(self, marker):
            self.node = SimpleNamespace(get_closest_marker=lambda name: marker)

    with monkeypatch.context() as m:
        m.setattr(ms, "make_unloader", real)
        fake_unloader_unless_live(Req(object()), m)
        assert ms.make_unloader is real
    with monkeypatch.context() as m:
        m.setattr(ms, "make_unloader", real)
        fake_unloader_unless_live(Req(None), m)
        assert ms.make_unloader is not real
        assert isinstance(ms.make_unloader("http://127.0.0.1:8000", 1.0), FakeUnloader)


def test_default_tests_get_the_fake_unloader():
    assert isinstance(ms.make_unloader("http://127.0.0.1:8000", 1.0), FakeUnloader)
