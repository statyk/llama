"""No emcee test may see the operator's real API keys: the missing-key tests
and the strict-surface tests set exactly the keys they mean."""
import pytest


@pytest.fixture(autouse=True)
def _no_ambient_tts_keys(monkeypatch):
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)


def fake_unloader_unless_live(request, monkeypatch):
    """No offline emcee test may reach a real mlx-audio server through the
    unloader (port 8000 is production); a `live` test keeps the real one."""
    if request.node.get_closest_marker("live"):
        return
    from tests.mlx_helpers import FakeUnloader
    monkeypatch.setattr("emcee.mlx_session.make_unloader",
                        lambda url, timeout_s: FakeUnloader())


@pytest.fixture(autouse=True)
def _fake_unloader(request, monkeypatch):
    fake_unloader_unless_live(request, monkeypatch)


@pytest.fixture(autouse=True)
def _reset_llm_capture():
    """`run` and `voice` point herder's process-wide capture at their config
    root; never let one test's directory outlive it."""
    yield
    from herder.failures import set_capture_dir
    set_capture_dir(None)
