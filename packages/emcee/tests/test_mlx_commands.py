"""`emcee voice` and `emcee run` take the mlx-audio server lock and unload
around use (spec sections 4 and 5 of
docs/superpowers/specs/2026-12-11-higgs-live-design.md).

The mock server records one ordered event log (GET, DELETE, speech) so the
tests can check what was unloaded before which render, and probes, at every
speech request and every scriptwrite call, whether the server lock is held
(a second open file description's flock is refused while it is, even from
this same process).
"""
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from herder import FakeProvider
from typer.testing import CliRunner

import emcee.cli as cli_mod
import emcee.process as process_mod
from emcee.cli import app
from emcee.mlx_lock import LOCK_NAME, ServerBusy, ServerLock
from emcee.presenters import Presenter, save_presenter

from tests.helpers import build_package, notes_json
from tests.mlx_helpers import (TEST_MODEL, TEST_MODEL_B, MlxServer, calibrate_test_model,
                               install_mlx, wav_bytes)

runner = CliRunner()
OTHER = "other-model"

_HOLDER = """
import sys, time
from pathlib import Path
from emcee.mlx_lock import ServerLock
lock = ServerLock(Path(sys.argv[1]), command=sys.argv[3])
lock.acquire()
Path(sys.argv[2]).write_text("ready")
time.sleep(60)
"""


def lock_busy(home: Path) -> bool:
    probe = ServerLock(home, command="probe")
    try:
        probe.acquire()
    except ServerBusy:
        return True
    probe.release()
    return False


class EventServer(MlxServer):
    """MlxServer with an ordered event log, a lock probe at each speech
    request, and an optional per-GET status sequence."""

    def __init__(self, home: Path, *, get_statuses: list[int] | None = None, **kw):
        super().__init__(**kw)
        self.home = home
        self.events: list[tuple[str, str]] = []
        self.lock_at_speech: list[bool] = []
        self.get_statuses = list(get_statuses or [])

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if path == "/v1/audio/speech":
            self.events.append(("speech", json.loads(request.content)["model"]))
            self.lock_at_speech.append(lock_busy(self.home))
        elif path == "/v1/models" and method == "DELETE":
            self.events.append(("delete", request.url.params["model_name"]))
        elif path == "/v1/models" and method == "GET":
            self.events.append(("get", ""))
            if self.get_statuses:
                self.get_status = self.get_statuses.pop(0)
        return super().__call__(request)

    def index(self, event: tuple[str, str], start: int = 0) -> int:
        return self.events.index(event, start)


def _home(tmp_path, monkeypatch, *, assign: str, house: str = '[tts]\nbackend = "fake"\n'
          ) -> tuple[Path, Path]:
    home, station = tmp_path / "home", tmp_path / "station"
    home.mkdir()
    station.mkdir()
    monkeypatch.setenv("EMCEE_ROOT", str(home))
    (home / "config.toml").write_text(
        f'[station]\nroot = "{station}"\n\n{house}\n'
        f'[tts.mlx_audio]\nmodel = "{TEST_MODEL}"\n\n{assign}\n')
    return home, station


def _mlx_presenter(home: Path, pid: str, model: str = TEST_MODEL) -> None:
    clip = home / f"{pid}.wav"
    clip.write_bytes(wav_bytes(1.0))
    save_presenter(home, Presenter(id=pid, name=pid.title(), sex="male", voice_clone=str(clip),
                                   voice_clone_text="It's the chemistry, basically.",
                                   tts="mlx_audio", tts_model=model, character="Plain."))


def _hosted_presenter(home: Path, pid: str) -> None:
    save_presenter(home, Presenter(id=pid, name=pid.title(), sex="male", voice="preset",
                                   character="Smooth."))


_ASSIGN = ('[assign.profiles.dead]\npresenter = "phil"\n\n'
           '[assign.profiles.other]\npresenter = "bob"\n')


def _arm_llm(monkeypatch, home: Path | None = None) -> list[tuple[str, bool | None]]:
    """Record each scriptwrite call: (task, lock held then, or None)."""
    calls: list[tuple[str, bool | None]] = []

    def fake(settings, task):
        calls.append((task, lock_busy(home) if home is not None else None))
        return FakeProvider(completes=[notes_json()])

    monkeypatch.setattr(process_mod, "provider_for", fake)
    return calls


def _count_unloaders(monkeypatch) -> list[str]:
    made: list[str] = []

    def factory(url, timeout_s):
        made.append(url)
        raise AssertionError("an unloader was built for a hosted-only command")

    monkeypatch.setattr("emcee.mlx_session.make_unloader", factory)
    return made


def _hold(tmp_path: Path, home: Path, command: str) -> subprocess.Popen:
    ready = tmp_path / "ready.flag"
    proc = subprocess.Popen([sys.executable, "-c", _HOLDER, str(home), str(ready), command])
    deadline = time.monotonic() + 20
    while not ready.exists():
        if proc.poll() is not None or time.monotonic() > deadline:
            proc.kill()
            proc.wait()
            raise AssertionError("holder did not become ready")
        time.sleep(0.05)
    return proc


@pytest.fixture
def holder(tmp_path):
    procs: list[subprocess.Popen] = []

    def start(home: Path, command: str = "emcee pieces") -> None:
        procs.append(_hold(tmp_path, home, command))

    yield start
    for p in procs:
        p.kill()
        p.wait()


def _bytes(pkg: Path) -> bytes:
    return (pkg / "manifest.json").read_bytes()


# --- voice ---------------------------------------------------------------------------


def test_voice_mlx_takes_lock_unloads_before_preflight_and_after(tmp_path, monkeypatch):
    calibrate_test_model(monkeypatch)
    home, station = _home(tmp_path, monkeypatch, assign=_ASSIGN)
    _mlx_presenter(home, "phil")
    pkg = build_package(station, slug="showA", profile="dead")
    server = EventServer(home, models=[OTHER])
    install_mlx(monkeypatch, server)
    llm = _arm_llm(monkeypatch, home)

    result = runner.invoke(app, ["voice", str(pkg)])

    assert result.exit_code == 0, result.output
    first_speech = next(i for i, e in enumerate(server.events) if e[0] == "speech")
    assert server.index(("delete", OTHER)) < first_speech     # before use: before preflight
    last_speech = max(i for i, e in enumerate(server.events) if e[0] == "speech")
    assert server.index(("delete", TEST_MODEL)) > last_speech  # after use
    assert all(server.lock_at_speech) and server.lock_at_speech
    assert llm and all(held for _task, held in llm)
    assert TEST_MODEL not in server.models
    assert not lock_busy(home)                                  # released on exit


def test_voice_refused_when_server_busy(tmp_path, monkeypatch, holder):
    calibrate_test_model(monkeypatch)
    home, station = _home(tmp_path, monkeypatch, assign=_ASSIGN)
    _mlx_presenter(home, "phil")
    pkg = build_package(station, slug="showA", profile="dead", voiced=True)
    before = _bytes(pkg)
    server = EventServer(home, models=[OTHER])
    install_mlx(monkeypatch, server)
    llm = _arm_llm(monkeypatch)
    holder(home)

    result = runner.invoke(app, ["voice", str(pkg)])

    assert result.exit_code == 1
    assert ("error: showA: the mlx-audio server is in use by emcee pieces (pid "
            in result.stderr)
    assert "try again when it finishes" in result.stderr
    assert server.events == []      # no GET, no DELETE, no speech
    assert llm == []
    assert _bytes(pkg) == before


def test_voice_before_use_error_fails_before_preflight(tmp_path, monkeypatch):
    calibrate_test_model(monkeypatch)
    home, station = _home(tmp_path, monkeypatch, assign=_ASSIGN)
    _mlx_presenter(home, "phil")
    pkg = build_package(station, slug="showA", profile="dead", voiced=True)
    before = _bytes(pkg)
    clip = pkg / "dj-audio" / "set1-intro.mp3"
    clip_before = clip.read_bytes()
    server = EventServer(home, models=[OTHER], get_status=500)
    install_mlx(monkeypatch, server)
    llm = _arm_llm(monkeypatch)

    result = runner.invoke(app, ["voice", str(pkg), "--fresh", "set1-intro"])

    assert result.exit_code == 1
    assert ("error: showA: could not free the mlx-audio server before use: "
            "GET /v1/models returned HTTP 500") in result.stderr
    assert not [e for e in server.events if e[0] == "speech"]
    assert llm == []
    assert _bytes(pkg) == before
    assert clip.exists() and clip.read_bytes() == clip_before
    assert not lock_busy(home)


def test_voice_after_use_failure_keeps_exit_zero(tmp_path, monkeypatch):
    calibrate_test_model(monkeypatch)
    home, station = _home(tmp_path, monkeypatch, assign=_ASSIGN)
    _mlx_presenter(home, "phil")
    pkg = build_package(station, slug="showA", profile="dead")
    # Nothing else loaded: before use DELETEs nothing, so the 500 is after use only.
    server = EventServer(home, delete_status=500)
    install_mlx(monkeypatch, server)
    _arm_llm(monkeypatch)

    result = runner.invoke(app, ["voice", str(pkg)])

    assert result.exit_code == 0, result.output
    assert f"warning: could not unload {TEST_MODEL} from mlx-audio" in result.stderr
    assert f"voiced: {pkg}" in result.stdout
    assert not lock_busy(home)


def test_voice_releases_lock_and_unloads_when_processing_raises(tmp_path, monkeypatch):
    calibrate_test_model(monkeypatch)
    home, station = _home(tmp_path, monkeypatch, assign=_ASSIGN)
    _mlx_presenter(home, "phil")
    pkg = build_package(station, slug="showA", profile="dead")
    server = EventServer(home)
    install_mlx(monkeypatch, server)

    def boom(*a, **k):
        raise RuntimeError("scriptwriter exploded")

    monkeypatch.setattr("emcee.cli.process_package", boom)

    result = runner.invoke(app, ["voice", str(pkg)])

    assert result.exit_code == 1
    assert "error: showA:" in result.stderr and "scriptwriter exploded" in result.stderr
    assert ("delete", TEST_MODEL) in server.events
    assert not lock_busy(home)


def test_hosted_voice_never_touches_server_or_lock(tmp_path, monkeypatch):
    home, station = _home(tmp_path, monkeypatch, assign=_ASSIGN)
    _hosted_presenter(home, "phil")
    pkg = build_package(station, slug="showA", profile="dead")
    made = _count_unloaders(monkeypatch)
    _arm_llm(monkeypatch)

    result = runner.invoke(app, ["voice", str(pkg)])

    assert result.exit_code == 0, result.output
    assert made == []
    assert not (home / LOCK_NAME).exists()


# --- run -----------------------------------------------------------------------------


def test_run_acquires_after_proceed_and_refusal_aborts_before_any_package(
        tmp_path, monkeypatch, holder):
    calibrate_test_model(monkeypatch)
    home, station = _home(tmp_path, monkeypatch, assign=_ASSIGN)
    _mlx_presenter(home, "phil")
    _hosted_presenter(home, "bob")
    a = build_package(station, slug="a", profile="other")   # hosted: would voice fine
    b = build_package(station, slug="b", profile="dead")    # mlx: needs the server
    before = {p: _bytes(p) for p in (a, b)}
    server = EventServer(home)
    install_mlx(monkeypatch, server)
    llm = _arm_llm(monkeypatch)
    holder(home)

    result = runner.invoke(app, ["run", "--yes"])

    assert result.exit_code == 1
    assert "error: the mlx-audio server is in use by emcee pieces (pid " in result.stderr
    assert "voiced:" not in result.output
    assert "error: a" not in result.stderr and "error: b" not in result.stderr
    assert llm == []
    assert server.events == []
    assert {p: _bytes(p) for p in (a, b)} == before


@pytest.mark.parametrize("args, tty, answer", [
    (["run"], True, "n\n"),
    (["run", "--dry-run"], False, None),
])
def test_run_declined_or_dry_run_never_takes_lock(tmp_path, monkeypatch, args, tty, answer):
    calibrate_test_model(monkeypatch)
    home, station = _home(tmp_path, monkeypatch, assign=_ASSIGN)
    _mlx_presenter(home, "phil")
    build_package(station, slug="a", profile="dead")
    made = _count_unloaders(monkeypatch)
    monkeypatch.setattr(cli_mod, "_stdin_is_tty", lambda: tty)
    llm = _arm_llm(monkeypatch)

    result = runner.invoke(app, args, input=answer)

    assert result.exit_code == 0, result.output
    assert "voiced:" not in result.output
    assert llm == []
    assert made == []
    assert not (home / LOCK_NAME).exists()


def test_run_mixed_sweep_unloads_at_each_switch(tmp_path, monkeypatch):
    calibrate_test_model(monkeypatch, TEST_MODEL, TEST_MODEL_B)
    home, station = _home(tmp_path, monkeypatch, assign=_ASSIGN)
    _mlx_presenter(home, "phil", TEST_MODEL)
    _mlx_presenter(home, "bob", TEST_MODEL_B)
    for slug, profile in (("a", "dead"), ("b", "other"), ("c", "dead")):
        build_package(station, slug=slug, profile=profile)
    server = EventServer(home)
    install_mlx(monkeypatch, server)
    llm = _arm_llm(monkeypatch, home)

    result = runner.invoke(app, ["run", "--yes"])

    assert result.exit_code == 0, result.output
    for slug in ("a", "b", "c"):
        assert f"voiced: {slug}" in result.output
    ev = server.events
    first_b = ev.index(("speech", TEST_MODEL_B))
    a_gone = ev.index(("delete", TEST_MODEL))
    assert a_gone < first_b                                  # A unloaded before B's first body
    second_a = ev.index(("speech", TEST_MODEL), first_b)
    assert ev.index(("delete", TEST_MODEL_B), first_b) < second_a  # B unloaded before A again
    last_speech = max(i for i, e in enumerate(ev) if e[0] == "speech")
    after = [e for e in ev[last_speech + 1:]]
    assert sorted(after) == [("delete", TEST_MODEL), ("delete", TEST_MODEL_B)]  # after use
    assert server.models == []
    assert all(server.lock_at_speech)
    assert len(llm) == 3 and all(held for _task, held in llm)  # held through LLM time
    assert not lock_busy(home)


def test_run_prepare_failure_at_switch_stops_with_not_attempted(tmp_path, monkeypatch):
    calibrate_test_model(monkeypatch, TEST_MODEL, TEST_MODEL_B)
    home, station = _home(tmp_path, monkeypatch, assign=_ASSIGN)
    _mlx_presenter(home, "phil", TEST_MODEL)
    _mlx_presenter(home, "bob", TEST_MODEL_B)
    pkgs = {slug: build_package(station, slug=slug, profile=profile)
            for slug, profile in (("a", "dead"), ("b", "other"), ("c", "dead"))}
    before = {slug: _bytes(p) for slug, p in pkgs.items()}
    server = EventServer(home, get_statuses=[200, 500])   # the switch to b fails
    install_mlx(monkeypatch, server)
    llm = _arm_llm(monkeypatch)

    result = runner.invoke(app, ["run", "--yes"])

    assert result.exit_code == 1
    assert "voiced: a" in result.output
    assert ("error: b: could not free the mlx-audio server before use: "
            "GET /v1/models returned HTTP 500") in result.stderr
    assert "not attempted: b, c" in result.stderr
    assert "voiced: b" not in result.output and "voiced: c" not in result.output
    assert "error: c" not in result.stderr
    assert len(llm) == 1                                    # only a's scriptwrite
    assert json.loads(_bytes(pkgs["a"]))["dj_audio"] is not None
    assert _bytes(pkgs["b"]) == before["b"] and _bytes(pkgs["c"]) == before["c"]
    assert not [e for e in server.events if e == ("speech", TEST_MODEL_B)]
    assert not lock_busy(home)


def test_run_hosted_only_sweep_takes_no_lock(tmp_path, monkeypatch):
    home, station = _home(tmp_path, monkeypatch, assign=_ASSIGN)
    _hosted_presenter(home, "phil")
    _hosted_presenter(home, "bob")
    build_package(station, slug="a", profile="dead")
    build_package(station, slug="b", profile="other")
    made = _count_unloaders(monkeypatch)
    _arm_llm(monkeypatch)

    result = runner.invoke(app, ["run", "--yes"])

    assert result.exit_code == 0, result.output
    assert "voiced: a" in result.output and "voiced: b" in result.output
    assert made == []
    assert not (home / LOCK_NAME).exists()
