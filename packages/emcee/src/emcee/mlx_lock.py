"""The mlx-audio server lock: one client of the local mlx-audio server at a time.

Two TTS/STT models resident at once can crash the 16 GB station Mac, and the
server's DELETE only drops its dict entry (a render already in flight keeps its
own reference), so unloading is not enough: this lock is what keeps a second
client from loading a model under another's render. Spec section 4 of
docs/superpowers/specs/2026-12-11-higgs-live-design.md says who takes it: every
emcee command that will make a request to the server (`voice`, `say`, `run`,
`pieces`, `presenter --transcribe`), and `scripts/` tools too (they import this
module from the repo venv).

A non-blocking `fcntl.flock` on `<emcee root>/mlx-audio.lock` (local disk), with
the holder's pid and command written in for refusal messages. It never blocks
and never interacts with the station lock or `pieces.lock`; all three are
try-once, so no ordering can deadlock. The kernel drops the flock when its
holder dies, so a crash leaves no stale lock (the file itself stays).
"""
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

try:
    import fcntl  # POSIX only
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

from emcee.errors import EmceeError

LOCK_NAME = "mlx-audio.lock"


class ServerBusy(EmceeError):
    """Another process holds the mlx-audio server lock."""

    def __init__(self, holder: str):
        super().__init__(f"the mlx-audio server is in use by {holder}; "
                         "try again when it finishes")
        self.holder = holder


def _holder_text(raw: str) -> str:
    fields = {}
    for line in raw.splitlines():
        key, sep, value = line.partition(": ")
        if sep:
            fields[key] = value.strip()
    command, pid = fields.get("command"), fields.get("pid")
    if command and pid:
        return f"{command} (pid {pid})"
    return "another process"


class ServerLock:
    def __init__(self, root: Path, *, command: str):
        self._path = Path(root) / LOCK_NAME
        self._command = command
        self._fd: int | None = None
        self._marked = False

    @property
    def held(self) -> bool:
        return self._fd is not None or self._marked

    def acquire(self) -> None:
        if fcntl is None:  # pragma: no cover - non-POSIX fallback
            self._marked = True
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                raw = os.pread(fd, 4096, 0).decode(errors="replace")
            except OSError:
                raw = ""
            os.close(fd)
            raise ServerBusy(_holder_text(raw)) from None
        except BaseException:
            os.close(fd)
            raise
        try:
            started = datetime.now().astimezone().isoformat(timespec="seconds")
            os.ftruncate(fd, 0)
            os.pwrite(fd, (f"pid: {os.getpid()}\ncommand: {self._command}\n"
                           f"started: {started}\n").encode(), 0)
            os.fsync(fd)
        except BaseException:
            os.close(fd)  # closing drops the flock
            raise
        self._fd = fd

    def release(self) -> None:
        self._marked = False
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


@contextmanager
def mlx_lock(root: Path, *, command: str) -> Iterator[ServerLock]:
    lock = ServerLock(root, command=command)
    lock.acquire()
    try:
        yield lock
    finally:
        lock.release()
