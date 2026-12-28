"""Atomic file writes, ported from llama's `workspace.py`.

Only `atomic_write_text`/`atomic_write_bytes` are ported here — the rest of
llama's `workspace.py` (`ShowWorkspace`, `RunWorkspace`, etc.) is
llama-library-side and out of scope for emcee. `emcee.presenters` and
`emcee.package_io`'s manifest rewrite both use `atomic_write_text` from
here, rather than each writing a second atomic writer.
"""

import os
import tempfile
from pathlib import Path


def atomic_write_text(path: Path, text: str) -> None:
    """Atomic write via a unique temp file + rename. Concurrent writers to the
    same target never interleave (each gets its own temp); last rename wins."""
    atomic_write_bytes(path, text.encode())


def atomic_write_bytes(path: Path, data: bytes, *, fsync: bool = False) -> None:
    """Unique temp + rename. `fsync=True` flushes the temp to disk before the
    rename, so a crash leaves the old file or the new one, never a torn one.
    The result is 0644 (mkstemp makes the temp 0600): the playout host reads the
    station over NFS as another user."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            if fsync:
                f.flush()
                os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
