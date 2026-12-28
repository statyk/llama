"""`llama deliver` leaves every station file readable by other users.

The library's artifacts are 0600 (mkstemp), copytree copies modes, and over
NFS the mode is enforced: the playout host reads the station as another user.
"""
import json
import os
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

import llama.cli as cli

from helpers import build_ready

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")

SLUG = "gratefuldead-1973-06-10"


def _make_private(package: Path) -> None:
    for p in package.rglob("*"):
        if p.is_file():
            p.chmod(0o600)


def _deliver(tmp_path: Path, dest: Path, *extra: str) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'root = "{tmp_path}"\n')
    r = CliRunner().invoke(cli.app, ["--config", str(cfg), "deliver", SLUG,
                                     "--dest", str(dest), *extra])
    assert r.exit_code == 0, r.output


def _modes(out: Path) -> dict[str, int]:
    return {str(p.relative_to(out)): stat.S_IMODE(p.stat().st_mode)
            for p in out.rglob("*") if p.is_file()}


def _assert_all_readable(out: Path) -> None:
    modes = _modes(out)
    assert "manifest.json" in modes and any(k.startswith("audio") for k in modes)
    assert {k: oct(m) for k, m in modes.items() if m != 0o644} == {}


def test_new_delivery_is_readable_and_keeps_mtimes(tmp_path: Path):
    ws = build_ready(tmp_path, SLUG)
    _make_private(ws.package_dir)
    os.utime(ws.package_dir / "manifest.json", (1767225600, 1767225600))
    dest = tmp_path / "inbox"

    _deliver(tmp_path, dest)

    _assert_all_readable(dest / SLUG)
    assert (dest / SLUG / "manifest.json").stat().st_mtime == 1767225600
    # The library's own copy is left as it was.
    assert stat.S_IMODE((ws.package_dir / "manifest.json").stat().st_mode) == 0o600


def test_overlay_makes_an_already_private_station_copy_readable(tmp_path: Path):
    ws = build_ready(tmp_path, SLUG)
    dest = tmp_path / "inbox"
    _deliver(tmp_path, dest)
    _make_private(dest / SLUG)
    ws = build_ready(tmp_path, SLUG)
    _make_private(ws.package_dir)

    _deliver(tmp_path, dest)

    _assert_all_readable(dest / SLUG)


def test_replacing_a_voiced_copy_is_readable(tmp_path: Path):
    build_ready(tmp_path, SLUG)
    dest = tmp_path / "inbox"
    _deliver(tmp_path, dest)
    mf = dest / SLUG / "manifest.json"
    m = json.loads(mf.read_text())
    m["dj_audio"] = {"set_intros": {}, "outro": None}
    mf.write_text(json.dumps(m))
    ws = build_ready(tmp_path, SLUG)
    _make_private(ws.package_dir)

    _deliver(tmp_path, dest, "--replace-voiced")

    assert json.loads(mf.read_text()).get("dj_audio") is None
    _assert_all_readable(dest / SLUG)
