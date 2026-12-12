import subprocess
import sys
import time

import pytest

from emcee.errors import EmceeError
from emcee.mlx_lock import LOCK_NAME, ServerBusy, ServerLock, mlx_lock

_HOLDER = """
import sys, time
from pathlib import Path
from emcee.mlx_lock import ServerLock
root, ready, command = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
if command == "EMPTY":
    import fcntl, os
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root / "mlx-audio.lock", os.O_CREAT | os.O_RDWR, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
else:
    ServerLock(root, command=command).acquire()
ready.write_text("ready")
time.sleep(60)
"""


def _hold(tmp_path, command):
    ready = tmp_path / "ready.flag"
    proc = subprocess.Popen([sys.executable, "-c", _HOLDER, str(tmp_path), str(ready), command])
    deadline = time.monotonic() + 20
    while not ready.exists():
        if proc.poll() is not None or time.monotonic() > deadline:
            proc.kill()
            proc.wait()
            raise AssertionError("holder did not become ready")
        time.sleep(0.05)
    return proc


def test_second_holder_refused_with_holder_text(tmp_path):
    proc = _hold(tmp_path, "emcee run")
    try:
        with pytest.raises(ServerBusy) as exc:
            ServerLock(tmp_path, command="x").acquire()
        assert "emcee run (pid " in str(exc.value)
        assert f"pid {proc.pid})" in str(exc.value)
        assert str(exc.value).endswith("; try again when it finishes")
        assert exc.value.holder == f"emcee run (pid {proc.pid})"
        assert isinstance(exc.value, EmceeError)
    finally:
        proc.kill()
        proc.wait()


def test_unreadable_holder_says_another_process(tmp_path):
    proc = _hold(tmp_path, "EMPTY")
    try:
        with pytest.raises(ServerBusy) as exc:
            ServerLock(tmp_path, command="x").acquire()
        assert exc.value.holder == "another process"
        assert str(exc.value) == ("the mlx-audio server is in use by another process; "
                                  "try again when it finishes")
    finally:
        proc.kill()
        proc.wait()


def test_lock_dies_with_holder(tmp_path):
    proc = _hold(tmp_path, "emcee run")
    proc.kill()
    proc.wait()
    with mlx_lock(tmp_path, command="after"):
        pass


def test_released_on_exception(tmp_path):
    with pytest.raises(ValueError):
        with mlx_lock(tmp_path, command="a"):
            raise ValueError
    with mlx_lock(tmp_path, command="b"):
        pass


def test_second_acquire_in_one_process_is_busy(tmp_path):
    first = ServerLock(tmp_path, command="first")
    first.acquire()
    try:
        with pytest.raises(ServerBusy) as exc:
            ServerLock(tmp_path, command="second").acquire()
        assert exc.value.holder.startswith("first (pid ")
    finally:
        first.release()


def test_holder_file_contents_and_held(tmp_path):
    lock = ServerLock(tmp_path / "sub", command="emcee say")
    assert not lock.held
    lock.acquire()
    assert lock.held
    text = (tmp_path / "sub" / LOCK_NAME).read_text()
    lines = text.splitlines()
    assert lines[0].startswith("pid: ")
    assert lines[1] == "command: emcee say"
    assert lines[2].startswith("started: ")
    lock.release()
    assert not lock.held
    assert (tmp_path / "sub" / LOCK_NAME).exists()


def test_release_is_idempotent(tmp_path):
    lock = ServerLock(tmp_path, command="a")
    lock.release()  # never acquired
    lock.acquire()
    lock.release()
    lock.release()
    with mlx_lock(tmp_path, command="b"):
        pass
