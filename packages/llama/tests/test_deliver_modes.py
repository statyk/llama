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


def test_overlay_never_changes_the_mode_of_a_file_it_does_not_own(
        tmp_path: Path, monkeypatch):
    """Packages delivered over SMB belong to another NAS user: over NFS their
    contents can be written, but chmod (so copystat too) is EPERM."""
    build_ready(tmp_path, SLUG)
    dest = tmp_path / "inbox"
    _deliver(tmp_path, dest)
    out = dest / SLUG
    (out / "extra.txt").write_text("keep me")
    foreign = {p.stat().st_ino for p in [out, *out.rglob("*")]}
    ws = build_ready(tmp_path, SLUG)
    (ws.package_dir / "briefing.md").write_text("re-delivered")
    _make_private(ws.package_dir)
    real = os.chmod

    def chmod(path, mode, **kw):
        if os.stat(path).st_ino in foreign:
            raise PermissionError(1, "Operation not permitted", str(path))
        real(path, mode, **kw)

    monkeypatch.setattr(os, "chmod", chmod)
    _deliver(tmp_path, dest)
    monkeypatch.undo()

    assert (out / "briefing.md").read_text() == "re-delivered"
    assert (out / "extra.txt").read_text() == "keep me"
    assert not [p for p in out.rglob("*") if p.name.startswith(".")]
    _assert_all_readable(out)


def test_overlay_failure_keeps_the_old_file_and_leaves_no_temp(
        tmp_path: Path, monkeypatch):
    build_ready(tmp_path, SLUG)
    dest = tmp_path / "inbox"
    _deliver(tmp_path, dest)
    before = (dest / SLUG / "manifest.json").read_bytes()
    build_ready(tmp_path, SLUG)
    real = cli._copy_readable

    def torn(src, dst):
        if Path(src).name == "manifest.json":
            Path(dst).write_text("{ torn")
            raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(cli, "_copy_readable", torn)
    with pytest.raises(AssertionError):
        _deliver(tmp_path, dest)

    assert (dest / SLUG / "manifest.json").read_bytes() == before
    assert not [p for p in (dest / SLUG).rglob("*") if p.name.startswith(".")]


def test_overlay_writes_the_manifest_last(tmp_path: Path, monkeypatch):
    ws = build_ready(tmp_path, SLUG)
    (ws.package_dir / "zz-notes.md").write_text("sorts after the manifest")
    order = []
    real = os.replace

    def replace(src, dst):
        order.append(Path(dst).name)
        real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    out = tmp_path / "out"
    cli._overlay_package(ws.package_dir, out)

    assert "zz-notes.md" in order
    assert order[-1] == "manifest.json"


def test_overlay_raises_on_a_package_folder_it_cannot_read(tmp_path: Path):
    ws = build_ready(tmp_path, SLUG)
    audio = ws.package_dir / "audio"
    audio.chmod(0)
    try:
        if os.access(audio, os.R_OK):
            pytest.skip("running as root")
        with pytest.raises(PermissionError):
            cli._overlay_package(ws.package_dir, tmp_path / "out")
    finally:
        audio.chmod(0o755)
    assert not (tmp_path / "out" / "manifest.json").exists()
