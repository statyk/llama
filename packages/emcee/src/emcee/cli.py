"""CLI boundary: typer app + `main_cli` error boundary.

`_COMMAND_ORDER` fixes the `--help` panel ordering via `OrderedPanelGroup`,
mirroring llama's `cli.py:57-65` pattern.
"""

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import traceback
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, NoReturn

import typer
from typer.core import TyperGroup

from herder import HerderError
from herder.failures import set_capture_dir

from emcee import pieces as pieces_mod
from emcee.config import DEFAULT_CONFIG_TOML, EmceeConfig, default_root, load_config
from emcee.errors import EmceeError
from emcee.mlx_lock import ServerBusy
from emcee.mlx_session import MlxSession, ServerPrepareError, needs_server, server_ids
from emcee.models import ScriptNotes
from emcee.moves import Moves, clear_move, load_moves, record_move
from emcee.package_io import Package, UnsupportedPackage, rewrite_manifest
from emcee.presenters import (
    Presenter, PresenterError, delete_presenter, list_presenters, load_presenter, save_presenter,
)
from emcee.audio import render_speech_mp3
from emcee.process import (Voicing, ad_hoc_bed, ad_hoc_speech, adopt_kept_clips, assignment_for,
                           clips_to_render, keep_script_retry, kept_notes, presenter_bed_key,
                           presenter_label, resolve_assignment, process_package,
                           resolve_voicing, script_writer_mismatch, speech_for,
                           speech_for_voicing)
from emcee.procs import other_tool_processes
from emcee.retitle import MANIFEST as _MANIFEST, RetitlePlan, TitleWriteFailed, plan_retitle, write_title
from emcee.station_lock import LOCK_NAME, StationLocked, holder_text, read_lock, station_lock
from emcee.speech_text import load_lexicon, normalize_for_speech
from emcee.tts.bed import load_bed_pcm
from emcee.tts.verify import SttClient
from emcee.tts.registry import sampling_drifted
from emcee.tts.resolve import TTSResolutionError, resolve_tts
from emcee.workspace import atomic_write_bytes
from emcee.station import (AWAITING, PackageStatus, assess, awaiting_fix_reason, effective_profile, identity,
                           manifest_performance_id, manifest_profile, manifest_tts, manifest_voiced_before, manifest_voiced_on,
                           manifest_voiced_profile,
                           manifest_voiced_source, package_status, profile_label, raw_manifest,
                           scan, target_problem, unsupported_status)

_COMMAND_ORDER = ["run", "voice", "status", "move", "say", "pieces", "retitle", "lock", "presenter",
                  "config"]


class OrderedPanelGroup(TyperGroup):
    def list_commands(self, ctx):
        cmds = super().list_commands(ctx)
        order = {name: i for i, name in enumerate(_COMMAND_ORDER)}
        return sorted(cmds, key=lambda c: order.get(c, len(order)))


app = typer.Typer(help="Voice llama show packages: DJ script + TTS audio + broadcast.m3u",
                  pretty_exceptions_enable=False, cls=OrderedPanelGroup)

presenter_app = typer.Typer(help="On-air hosts (presenters/<id>.toml)",
                            pretty_exceptions_enable=False)
app.add_typer(presenter_app, name="presenter")

config_app = typer.Typer(help="Config file utilities", pretty_exceptions_enable=False)
app.add_typer(config_app, name="config")

lock_app = typer.Typer(help="Show or clear the station lock (.lma-station.lock)",
                       pretty_exceptions_enable=False)
app.add_typer(lock_app, name="lock")


def _version_callback(value: bool) -> None:
    if value:
        import emcee

        typer.echo(emcee.__version__)
        raise typer.Exit()


@app.callback()
def _main(
    version: bool = typer.Option(
        None,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Print the emcee version and exit.",
    ),
) -> None:
    """`--version`, mirroring llama's `cli.py:78-102` pattern.

    Also a shape-independent hedge: a callback guarantees the
    `COMMAND [ARGS]...` `--help` group form no matter how top-level
    registrations change later, including the one shape that does collapse
    `--help` to `Usage: emcee [OPTIONS]` — a single plain command with no
    sub-typer and no callback. Typer allows only one `@app.callback()`; a
    second one wouldn't error, it would just silently supersede this one.
    """


def _resolve_station_root(config: EmceeConfig, override: Path | None) -> Path:
    """Resolve `[station] root`, hard-failing if it is unset, missing, or
    not a directory.

    `station.scan()` deliberately returns `[]` for that case -- it can't
    tell "not configured yet" from "legitimately empty" -- so that judgment
    call is left to callers (see `scan`'s docstring). `run`/`status` are
    exactly those callers: they need "not configured"/"missing" to be a
    hard, actionable error rather than a silently empty report.
    """
    root = override if override is not None else config.station.root
    if root is None:
        raise EmceeError(
            "[station] root is not set: pass --station-root or set "
            "[station] root in config.toml"
        )
    root = Path(root)
    if not root.is_dir():
        raise EmceeError(f"[station] root does not exist or is not a directory: {root}")
    return root


def _resolve_package(config: EmceeConfig, name: str, station_root: Path | None) -> Path:
    """The package directory `name` addresses: an existing directory path
    as-is, else a package under `[station] root` (or `--station-root`) by
    exact name or unique substring -- the same addressing llama gives shows.

    Candidates are what `station.scan` would visit: non-dot subdirectories
    holding a `manifest.json` (a dot dir is llama's replace-voiced swap
    sibling, never a target). An exact name wins over substring hits, so
    `showA` still reaches `showA` beside `showA-late`.
    """
    path = Path(name).expanduser()
    if path.is_dir():
        return path
    root = _resolve_station_root(config, station_root)
    names = sorted(d.name for d in root.iterdir()
                   if d.is_dir() and not d.name.startswith(".")
                   and (d / "manifest.json").exists())
    if name in names:
        return root / name
    hits = [n for n in names if name in n]
    if len(hits) == 1:
        return root / hits[0]
    if not hits:
        raise EmceeError(f"no package matches {name!r} in {root}")
    raise EmceeError(f"{name!r} is ambiguous in {root}", hits)


def _typed_error(exc: Exception) -> str:
    """An exception's message, type-prefixed unless it's already a complete
    sentence.

    A bare stdlib exception's `str()` is often useless on its own -- a
    `KeyError`'s `str()` is just the missing key, e.g. `'filename'`, which
    reads as a stray, un-quoted-looking fragment in an `error: <slug>: ...`
    line or a status table row. `KeyError: 'filename'` is legible; `'filename'`
    alone is not. `EmceeError`/`HerderError` (and their subclasses) are the
    opposite case: `str(self)` is documented (`errors.py`) to already read as
    a complete, actionable sentence, so type-prefixing it would just glue a
    redundant `EmceeError: `/`HerderError: ` fragment onto an already-finished
    sentence -- so those render their message alone, same as `main_cli`'s own
    top-level boundary. Applied at every point an *arbitrary* (broadly-caught)
    exception's message reaches the user -- `_scan_broad`'s per-entry failures
    and `run`/`voice`'s per-package processing failures.
    """
    if isinstance(exc, (EmceeError, HerderError)):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


def _error_reasons(exc: Exception) -> list[str]:
    """`_typed_error(exc)` followed by any `exc.details` lines -- the full
    set of lines a broadly-caught exception should surface, whether that's a
    `PackageStatus.reasons` list or the indented lines `run`/`voice` echo to
    stderr under their `error: <slug>: ...` line. Plain exceptions (no
    `details` attribute) yield just the one line."""
    return [_typed_error(exc), *getattr(exc, "details", [])]


def _scan_broad(root: Path, config: EmceeConfig, moves: Moves) -> list[PackageStatus]:
    """Re-walk `root` package-by-package, never letting one malformed
    package's readiness check abort the walk.

    `package_io`/`station` deliberately validate no manifest model, so a
    valid-JSON-but-structurally-wrong v3 manifest (a track missing
    `filename`, `dj_audio` not a dict) raises a bare KeyError/AttributeError/
    TypeError out of `assess`. This mirrors `scan`'s walk with every entry
    wrapped, reporting a failure as `state="error"`. It threads the same
    config and moves as `scan`, so a moved package stays moved here too.
    """
    statuses: list[PackageStatus] = []
    for entry in sorted(Path(root).iterdir()):
        if (not entry.is_dir() or entry.name.startswith(".")  # llama's swap dirs
                or not (entry / "manifest.json").exists()):
            continue
        pkg = Package(entry)
        try:
            manifest = pkg.manifest()
        except UnsupportedPackage:
            statuses.append(unsupported_status(pkg))
            continue
        except Exception as exc:
            raw = raw_manifest(pkg.manifest_path)
            if isinstance(raw, dict):
                # Valid JSON, wrong structure (e.g. `"schema_version": "3"`):
                # `identity` is total over any dict, so this row still carries
                # the effective profile, performance_id and `voiced_source`,
                # and a move-voiced package counts toward `_load_station`'s
                # missing-moves.json guard (strict surface 2).
                ident = identity(raw, config, moves)
            else:
                # Documented limit: unreadable JSON (or a non-object top
                # level) carries nothing to resolve, so the row records no
                # profile and no `voiced_source` -- never `identity(None)`,
                # which would stamp `profile_source: "llama"` on it. A
                # move-voiced package whose manifest is unreadable does not
                # count toward the missing-moves.json guard.
                profile = manifest_profile(raw)
                ident = {"profile": profile, "delivered_profile": profile}
            statuses.append(PackageStatus(path=entry, state="error", reasons=_error_reasons(exc),
                                          **ident))
            continue
        try:
            statuses.append(package_status(pkg, config, moves, manifest))
        except Exception as exc:
            statuses.append(PackageStatus(path=entry, state="error", reasons=_error_reasons(exc),
                                          **identity(manifest, config, moves)))
    return statuses


def _station_statuses(root: Path, config: EmceeConfig, moves: Moves) -> list[PackageStatus]:
    """Every package's status under `root`: `station.scan` first; if a
    structurally mangled manifest makes it raise mid-walk, the per-entry
    isolated `_scan_broad`. Both are read-only, so the re-walk is safe."""
    try:
        return scan(root, config, moves)
    except Exception:
        return _scan_broad(root, config, moves)


def _load_station(config: EmceeConfig, root: Path) -> tuple[Moves, list[PackageStatus]]:
    """moves.json first (a bad file is an EmceeError naming it), then the
    scan, then the missing-file guard: all before the caller does any work
    (strict surface 2). Loaded once per command and passed everywhere."""
    moves = load_moves(config.root)
    statuses = _station_statuses(root, config, moves)
    moves.require_present([(s.path.name, s.performance_id, s.voiced_profile)
                           for s in statuses if s.voiced_source == "move"])
    return moves, statuses


def _warn_if_tts_changed(manifest: dict, speech, voicing: Voicing) -> None:
    """One warning when the recorded TTS backend or model is not today's. No
    record, no comparison. Compares `speech.model`, the value a new record
    would hold."""
    tts = manifest_tts(manifest)
    if tts is None:
        return
    if (tts.get("backend"), tts.get("model")) != (voicing.resolution.backend, speech.model):
        typer.echo("warning: the TTS backend or model changed since this show was voiced; "
                   "re-rolled clips will sound different from the kept ones", err=True)
    elif sampling_drifted(tts, getattr(speech, "sampling", None)) is True:
        typer.echo("warning: the TTS sampling changed since this show was voiced; "
                   "re-rolled clips will sound different from the kept ones", err=True)


def _process_one(config: EmceeConfig, moves: Moves, pkg: Package, force: bool,
                 fresh: Sequence[str] = (), keep_script: bool = False, *,
                 mlx: MlxSession) -> None:
    """Script + voice + broadcast-assemble one package. Shared by `run`'s
    per-package loop and `voice`.

    The package is resolved exactly once (`resolve_voicing`: effective
    profile, presenter, title, TTS) and that `Voicing` is passed through to
    `process_package`; it is never hoisted above a per-package loop.

    Order (strict surface): resolution (including use-time move validation),
    the `keep_script` refusals (no script to keep, written for another
    presenter), provider construction, then the mlx-audio server's
    before-use unload (`mlx.prepare`: takes the server lock if this command
    does not hold it yet, then DELETEs every loaded model but this package's
    TTS and STT ones, on the first use and at each TTS model switch; a no-op
    for a package that uses no server), then `speech.preflight()`, THEN with
    `keep_script` and `fresh` the clip adoption, THEN the `--fresh` unlink
    (`fresh` holds already-validated, de-duplicated clip stems), THEN the
    manifest clear, THEN `process_package` (the first LLM spend). So no
    configuration-only failure -- an invalid move target, an unpinned
    presenter under an mlx_audio house, a down mlx-audio server, a missing
    model -- can discard a clip or take a broadcast-ready package off air. A bad
    bed is caught early only with `keep_script` and `fresh` (adoption loads the
    bed); otherwise it fails after the clear, so it can take a package off air.

    With `keep_script` the clear nulls only `dj_audio`, so the script survives
    any failure from there on: the package is pending with its script (the
    failed-attempt state) and `--keep-script` retries it. Such a failure
    carries that retry as a detail line. A failure before the clear changed
    nothing but adopted keys, so it carries none: the same command is the
    retry, and `--keep-script` alone would drop `--fresh`.
    """
    manifest = pkg.manifest()
    held = awaiting_fix_reason(manifest)
    if held is not None:
        detail = held.removeprefix("awaiting fix from llama: ")
        raise EmceeError(
            "awaiting fix from llama"
            + (f" ({detail})" if detail != held else "")
            + "; re-deliver from llama first")
    voicing = resolve_voicing(config, moves, manifest)
    voiced = (manifest_voiced_on(manifest), manifest_voiced_before(manifest))
    notes = None
    if keep_script:
        notes = kept_notes(manifest)
        written_for = script_writer_mismatch(manifest, voicing.presenter)
        if written_for is not None:
            raise EmceeError(f"script was written for {written_for}; "
                             "re-voice without --keep-script")
    speech, _bed = speech_for_voicing(config, voicing)
    try:
        # Before the preflight (the first server request) and before anything is
        # cleared or unlinked: a busy server or a failed unload changes nothing.
        tts_id, stt_id = server_ids(config, speech)
        if tts_id or stt_id:
            mlx.prepare(tts_id, stt_id)
        speech.preflight()
        if keep_script and fresh:
            _warn_if_tts_changed(manifest, speech, voicing)
            adopt_kept_clips(config, pkg, notes, speech, voicing, skip=fresh)
        try:
            _clear_and_process(config, pkg, speech, force, voicing, fresh, notes, voiced)
        except Exception as exc:
            if keep_script:
                retry = keep_script_retry(pkg.dir)
                details = getattr(exc, "details", [])
                if retry not in details:
                    exc.details = [*details, retry]
            raise
    finally:
        # A raising close() must never mask a successful process_package --
        # or turn a completed package into a reported failure. Best-effort.
        try:
            speech.close()
        except Exception:
            pass


def _clear_and_process(config: EmceeConfig, pkg: Package, speech, force: bool, voicing: Voicing,
                       fresh: Sequence[str], notes: ScriptNotes | None,
                       voiced: tuple[str | None, str | None]) -> None:
    """The destructive half of `_process_one`: the `--fresh` unlink, the
    manifest clear, `process_package`. `notes` is a kept script, or None."""
    if fresh:
        audio_dir = pkg.dir / "dj-audio"
        for stem in fresh:
            (audio_dir / f"{stem}.mp3").unlink()
        typer.echo(f"re-rolling {', '.join(fresh)} "
                   "(previous take(s) discarded — TTS is non-deterministic)")
    # JUDGMENT CALL: clears the manifest's dj_notes/dj_audio blocks before
    # reprocessing -- but only now, after resolution, provider
    # construction and preflight have all succeeded. `process_package`
    # overwrites `dj-notes.md` well before the manifest write that marks
    # its success, so a mid-pipeline failure on an already-*ready* package
    # would otherwise leave `dj-notes.md` holding the new (unrecorded)
    # script while the manifest -- and therefore `station.readiness` --
    # still reports the *old* blocks as present. Clearing first means a
    # failure here instead degrades the package to "pending". It never
    # touches `dj-audio/segments.json` (the per-clip cache `--fresh`
    # relies on). A kept script (`notes`) is written back, never cleared:
    # the manifest is the only copy of it a retry can read.
    rewrite_manifest(pkg, dj_notes=notes, dj_audio=None)
    process_package(config, pkg, speech, force, voicing=voicing, notes=notes,
                    voiced_on=voiced[0], voiced_before=voiced[1])


def _presenter_file(root: Path, presenter_id: str) -> Path | None:
    """`presenters/<id>.toml`, comparing the id case-insensitively (the
    config may say `BillyG` for `billyg.toml`); None when there is none."""
    pdir = root / "presenters"
    exact = pdir / f"{presenter_id}.toml"
    if exact.exists():
        return exact
    want = f"{presenter_id}.toml".lower()
    if pdir.is_dir():
        for p in pdir.iterdir():
            if p.name.lower() == want:
                return p
    return None


def _presenter_or_marker(config: EmceeConfig, presenter_id: str) -> Presenter | str:
    """The presenter, or the bracketed marker `--dry-run` and the plan print
    for one that cannot be loaded. Never raises. An unreadable or non-UTF-8
    file (OSError / UnicodeDecodeError, which load_presenter does not wrap)
    is invalid too."""
    path = _presenter_file(config.root, presenter_id)
    if path is None:
        return f"[missing presenters/{presenter_id}.toml]"
    try:
        return load_presenter(config.root, path.stem)
    except (PresenterError, OSError, ValueError):
        return f"[invalid presenters/{presenter_id}.toml]"


def _dry_run_marker(config: EmceeConfig, presenter_id: str) -> str:
    """The row suffix `run --dry-run` prints for a presenter-assigned package:
    a missing or invalid file, a failed TTS resolution, or -- for a PINNED
    presenter only -- the backend and model it resolves to. Never raises;
    never preflights."""
    presenter = _presenter_or_marker(config, presenter_id)
    if isinstance(presenter, str):
        return f"  {presenter}"
    try:
        resolution = resolve_tts(config, presenter)
    except TTSResolutionError as exc:
        return f"  [unresolved: {exc}]"
    if resolution.pinned:
        return f"  [{resolution.backend} {resolution.model}]"
    return ""


def _stdin_is_tty() -> bool:
    """Whether someone can answer `run`'s question. Tests patch this."""
    return sys.stdin.isatty()


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _stale_moves(moves: Moves, statuses: list[PackageStatus]) -> int:
    """Recorded moves whose performance_id no scanned package carries."""
    live = {s.performance_id for s in statuses if s.performance_id is not None}
    return sum(1 for pid in moves.entries if pid not in live)


def _stale_note(n: int) -> str:
    return f"note: {n} recorded move(s) match no package (emcee move --list)"


def _plan_tts_cell(config: EmceeConfig, presenter_id: str | None) -> tuple[str, str]:
    """(who, how) for one TTS line of the plan: `<id> (<name>)` or `house`,
    and `<backend>  <model>` -- or the `--dry-run` marker when the presenter
    cannot be loaded or resolved. Never raises."""
    presenter: Presenter | None = None
    who = "house"
    if presenter_id is not None:
        loaded = _presenter_or_marker(config, presenter_id)
        if isinstance(loaded, str):
            return presenter_id, loaded
        presenter, who = loaded, f"{presenter_id} ({loaded.name})"
    try:
        resolution = resolve_tts(config, presenter)
    except TTSResolutionError as exc:
        return who, f"[unresolved: {exc}]"
    return who, f"{resolution.backend}  {resolution.model or '-'}"


def _echo_plan(config: EmceeConfig, to_voice: list[PackageStatus], stale: int) -> None:
    """The plan `run` prints before any spend (stderr): what will be voiced,
    why, with which TTS. `new` = unvoiced; `re-voice` = the profile check
    fails (grouped by reason, every package named: it is destructive);
    `repair` = voiced, profile check passing, something else missing (named:
    it also overwrites the script and clips)."""
    def out(line: str) -> None:
        typer.echo(line, err=True)

    clips = sum(s.clips for s in to_voice)
    out(f"to voice: {_plural(len(to_voice), 'package')}, {_plural(clips, 'clip')}")
    new = [s for s in to_voice if not s.voiced]
    revoice: dict[str, list[str]] = {}
    for s in to_voice:
        if s.voiced and s.profile_reason is not None:
            revoice.setdefault(s.profile_reason, []).append(s.path.name)
    repair = [s.path.name for s in to_voice if s.voiced and s.profile_reason is None]
    if new:
        out(f"  {'new':<9}{len(new):>3}")
    if revoice:
        out(f"  {'re-voice':<9}{sum(len(v) for v in revoice.values()):>3}")
        for reason, slugs in revoice.items():
            out(f"    {reason}: {len(slugs)}")
            for slug in slugs:
                out(f"      {slug}")
    if repair:
        out(f"  {'repair':<9}{len(repair):>3}")
        for slug in repair:
            out(f"      {slug}")
    out("TTS:")
    counts: dict[str | None, int] = {}
    for s in to_voice:
        pid = assignment_for(config, s.profile).presenter
        counts[pid] = counts.get(pid, 0) + 1
    order = sorted(counts, key=lambda pid: (pid is None, pid or ""))
    cells = [(_plan_tts_cell(config, pid), counts[pid]) for pid in order]
    width = max(len(who) for (who, _), _ in cells)
    for (who, how), n in cells:
        out(f"  {who:<{width}}  {how}  {_plural(n, 'package')}")
    if stale:
        out(_stale_note(stale))


MAX_CONSECUTIVE_FAILURES = 3


def _keep_plan_counts(config: EmceeConfig, presenter: Presenter, to_voice: list[PackageStatus],
                      kept: dict[str, ScriptNotes], force: bool) -> dict[str, tuple[int, int]]:
    """(clips that render, clips) per package, by key comparison. One speech
    provider and one bed hash serve the whole batch: every selected package
    resolves to the same presenter."""
    speech, _bed = speech_for(config, presenter)
    try:
        bed_key = presenter_bed_key(config, presenter)
        return {s.path.name: clips_to_render(config, Package(s.path), kept[s.path.name], speech,
                                             presenter, bed_key, force)
                for s in to_voice}
    finally:
        try:
            speech.close()
        except Exception:
            pass


def _echo_would_voice(config: EmceeConfig, status: PackageStatus) -> None:
    view = assignment_for(config, status.profile)
    line = (f"would voice: {status.path.name}  {status.profile or '(none)'}  "
            f"{presenter_label(view)}")
    if view.presenter is not None:
        line += _dry_run_marker(config, view.presenter)
    typer.echo(line)


def _echo_keep_plan(config: EmceeConfig, presenter: Presenter, to_voice: list[PackageStatus],
                    counts: dict[str, tuple[int, int]], stale: int) -> None:
    """The plan `run --keep-script` prints before any spend (stderr): one
    `kept script` group, the TTS, and the exact count of clips that render."""
    def out(line: str) -> None:
        typer.echo(line, err=True)

    stale_clips = sum(n for n, _ in counts.values())
    total = sum(t for _, t in counts.values())
    out(f"to voice: {_plural(len(to_voice), 'package')} from their kept scripts")
    out(f"  {'kept script':<12}{len(to_voice):>3}")
    for s in to_voice:
        out(f"      {s.path.name}")
    out("The scripts are kept: no scriptwriting LLM cost (a content-filter repair can still "
        "make a rephrase call).")
    out("TTS:")
    who, how = _plan_tts_cell(config, presenter.id)
    out(f"  {who}  {how}  {_plural(len(to_voice), 'package')}")
    out(f"{stale_clips} of {_plural(total, 'clip')} will re-render")
    if stale:
        out(_stale_note(stale))


def _sampled(to_voice: list[PackageStatus], n: int | None,
             seed: int | None) -> list[PackageStatus]:
    """`run --sample`: the n packages with the lowest sha256(seed:slug), in
    station order, after printing `sampled n of m to voice (seed s)` (stderr).
    Ranking by a per-slug hash, not a shuffle, keeps the sample stable when
    the station gains or loses other packages."""
    if n is None or not to_voice:
        return to_voice
    rank = sorted(to_voice, key=lambda s: hashlib.sha256(
        f"{seed}:{s.path.name}".encode()).digest())
    keep = {id(s) for s in rank[:n]}
    picked = [s for s in to_voice if id(s) in keep]
    typer.echo(f"sampled {len(picked)} of {len(to_voice)} to voice (seed {seed})", err=True)
    return picked


@app.command()
def run(
    force: bool = typer.Option(False, "--force",
                               help="Re-synthesize every DJ clip even if cached"),
    station_root: Path = typer.Option(
        None, "--station-root",
        help="Override \\[station] root for this invocation"),
    profile: list[str] = typer.Option(
        [], "--profile",
        help="Only packages whose effective profile is this (exact match; a move or "
             "artist rule counts); repeatable"),
    assigned: bool = typer.Option(
        False, "--assigned",
        help="Only packages whose effective profile has its own \\[assign.profiles] "
             "entry (skip those that would fall to the default or house voice)"),
    dry_run: bool = typer.Option(
        False, "--dry-run",
        help="List what would be voiced, and with which presenter, then the plan; no LLM, "
             "TTS, or writes (--force is ignored, except for the --keep-script clip count); never asks"),
    yes: bool = typer.Option(
        False, "--yes", "-y",
        help="Voice without asking (the plan is still printed)"),
    keep_script: bool = typer.Option(
        False, "--keep-script",
        help="Re-voice one presenter's packages from their existing scripts (needs "
             "--presenter): no scriptwriting LLM call. Stops after 3 consecutive failures"),
    presenter: str = typer.Option(
        None, "--presenter",
        help="With --keep-script: the presenter id whose packages to re-voice "
             "(case-insensitive)"),
    drifted: bool = typer.Option(
        False, "--drifted",
        help="With --keep-script: only packages whose recorded TTS differs from today's "
             "(no record counts as drifted; backend, model or sampling)"),
    sample: int = typer.Option(
        None, "--sample", min=1,
        help="Voice a random N of what would be voiced (drawn after every filter and "
             "skip); the plan prints the seed"),
    seed: int = typer.Option(
        None, "--seed",
        help="With --sample: reproduce a sample (same seed, same station = same packages)"),
):
    """Voice every pending package in the station, after a plan and a yes.

    Scans `\\[station] root` (or `--station-root`) once, with config and
    `moves.json` loaded once. Before any LLM or TTS call it prints a plan on
    stderr -- packages to voice (new / re-voice by reason / repair), the
    exact clip count, and which presenter and TTS backend voice them -- and
    asks `Proceed? [y/N]`. `--yes` skips the question. With no terminal and
    no `--yes` it prints the plan and refuses (exit 1). After a yes it
    voices exactly the planned packages, from the same scan.

    A pending package with missing track audio is skipped, whatever else is
    wrong with it (`skip <slug>: N audio file(s) missing; re-deliver from
    llama`): voicing cannot fix it. So is a failed `emcee voice --keep-script`
    attempt (`skip <slug>: kept script awaiting retry (...)`): a sweep would
    replace the script it kept. "unsupported" (pre-v3) packages are
    reported and never modified. A package whose recorded move targets a
    profile with no `\\[assign.profiles]` entry is an error row and is never
    voiced, even when it is otherwise ready. Per-package failures are
    printed as `error: <slug>: <message>` and do not stop the batch.

    Each package is voiced under the station lock (`emcee.station_lock`,
    `<delivered>/.lma-station.lock`), taken just before its manifest re-read
    and released after its last write, never across the `Proceed?` question.
    A lock held by another writer stops the run at that package: `error:
    <slug>: the station is locked ...` with the holder, then `not attempted:
    <that and the remaining slugs>`, exit 1. `--dry-run` takes no lock.

    When any planned package is voiced on the local mlx-audio server (mlx TTS,
    or STT verification), `run` also takes the server lock
    (`<emcee root>/mlx-audio.lock`), once: after the `Proceed?` answer (or
    `--yes`), before the first package, and held to the end of the run, LLM
    scripting time included, so no other client loads a model between
    packages (a scheduled `emcee pieces` skips meanwhile and catches up on its
    next schedule). Another holder aborts the run before any package: `error:
    the mlx-audio server is in use by <holder>; try again when it finishes`,
    exit 1. Before the first mlx package, and again at each switch to a
    different TTS model, every other loaded model is unloaded; a server error
    there stops the run like a station lock (`error: <slug>: could not free the
    mlx-audio server before use: ...`, `not attempted: ...`, exit 1; packages
    already voiced keep their audio), and never counts toward the
    consecutive-failure stop. At the end, success or failure, the models the
    run used are unloaded (best effort; a failure only warns) and the lock is
    released. `--dry-run` and a declined run never take it.

    `--profile NAME` (repeatable) and `--assigned` select by the EFFECTIVE
    profile (a recorded move, else an `\\[assign.artists]` rule, else the
    llama profile). `--dry-run` prints `would voice: <slug>  <profile>
    <presenter>` rows, then the plan, and never asks or writes.

    Exits 1 whenever an error row was printed (proceeded, declined, or
    nothing to voice); otherwise a decline or nothing to voice exits 0.

    `--keep-script --presenter ID [--drifted]` replaces the sweep with a batch
    form of `emcee voice --keep-script`: every package with a script whose
    presenter resolves to ID, ready or pending (a failed keep-script attempt
    included), is re-voiced from that script. The plan shows one `kept script`
    group and `N of M clips will re-render` (all of them under `--force`). A
    READY package with 0 clips to render is skipped untouched (`skip <slug>:
    every clip is already current`; no clear, no rewrite) unless `--force`;
    pending packages and the failed-attempt state are never skipped on that
    count: they have no usable `dj_audio`, so the run finishes them.
    `--drifted` keeps those whose recorded TTS differs from today's, as
    `emcee status --drifted` compares (a voiced block with no record counts, as
    does a null `dj_audio`). A recorded presenter other than ID is skipped
    (`script was written for <id>`). The clear nulls `dj_audio` on shows that
    may be airing, so the batch stops after 3 consecutive failures.

    `--sample N [--seed S]` voices a random N of the packages that would be
    voiced, drawn last (after every filter and skip, and after `--keep-script`'s
    all-current skip); the plan opens with `sampled N of M to voice (seed S)`.
    Without `--seed` one is drawn and printed. Each package ranks by
    sha256(seed:slug), so a station change moves only the packages it touches
    and a `--dry-run` and a `--yes` with the same seed pick the same ones.
    """
    if keep_script and presenter is None:
        _usage("--keep-script needs --presenter")
    if not keep_script and (presenter is not None or drifted):
        _usage("--presenter and --drifted need --keep-script")
    if seed is not None and sample is None:
        _usage("--seed needs --sample")
    if sample is not None and seed is None:
        seed = secrets.randbelow(100_000)
    config = load_config()
    set_capture_dir(config.root / "llm-failures", replies=True)
    root = _resolve_station_root(config, station_root)
    moves, statuses = _load_station(config, root)
    stale = _stale_moves(moves, statuses)

    _note_unmatched_profiles(statuses, profile)
    filtering = bool(profile) or assigned or keep_script
    unreadable = 0
    failed = False
    to_voice: list[PackageStatus] = []
    want = presenter.lower() if presenter is not None else ""
    resolved_to_presenter = 0
    kept: dict[str, ScriptNotes] = {}
    loaded: Presenter | None = None
    tts_now = _TtsNow(config)
    for status in statuses:
        slug = status.path.name
        if filtering:
            if status.profile is None and status.state in ("error", "unsupported"):
                unreadable += 1
                continue
            if profile and status.profile not in profile:
                continue
            if assigned and assignment_for(config, status.profile).source != "profile":
                continue
            if keep_script:
                if (assignment_for(config, status.profile).presenter or "").lower() != want:
                    continue
                if status.state in ("pending", "ready", AWAITING) and status.move_problem is None:
                    raw = raw_manifest(status.path / "manifest.json")
                    if not isinstance(raw, dict) or raw.get("dj_notes") is None:
                        continue
                resolved_to_presenter += 1
        if status.state == "unsupported":
            typer.echo(f"skip {slug}: {status.reasons[0]}")
            continue
        if status.state == "error":
            typer.echo(f"error: {slug}: {status.reasons[0]}", err=True)
            for line in status.reasons[1:]:
                typer.echo(f"  {line}", err=True)
            failed = True
            continue
        if status.move_problem is not None:   # before the ready check: a ready package reports it too
            typer.echo(f"error: {slug}: {status.move_problem}", err=True)
            failed = True
            continue
        if status.state == AWAITING:
            typer.echo(f"skip {slug}: awaiting fix from llama")
            continue
        if status.state == "ready" and not keep_script:
            continue
        if status.missing_tracks:   # tracks first: voicing cannot fix them
            typer.echo(f"skip {slug}: {status.missing_tracks} audio file(s) missing; "
                       "re-deliver from llama")
            continue
        if keep_script:
            if loaded is None:
                found = _presenter_or_marker(config, presenter)
                if isinstance(found, str):
                    raise EmceeError(f"presenter {presenter}: {found}")
                loaded = found
            try:
                notes = kept_notes(raw)
            except EmceeError as exc:
                typer.echo(f"error: {slug}: {exc}", err=True)
                failed = True
                continue
            written_for = script_writer_mismatch(raw, loaded)
            if written_for is not None:
                typer.echo(f"skip {slug}: script was written for {written_for}")
                continue
            if drifted:
                view = tts_now.view(status)
                if not (view.drifted or view.recorded is None):
                    continue
            kept[slug] = notes
        elif status.kept_script:
            typer.echo(f"skip {slug}: kept script awaiting retry "
                       f"(emcee voice {slug} --keep-script)")
            continue
        to_voice.append(status)

    if unreadable:
        typer.echo(f"note: {unreadable} package(s) skipped: manifest unreadable "
                   "(see emcee status --list)")
    if keep_script:
        if resolved_to_presenter == 0:
            typer.echo(f"note: no package resolves to presenter {presenter}")
        counts: dict[str, tuple[int, int]] = {}
        if to_voice:
            counts = _keep_plan_counts(config, loaded, to_voice, kept, force)
            if not force:
                # A ready package with nothing to render needs neither the clear nor
                # the rewrite; pending ones (incl. a failed attempt, dj_audio null)
                # have no usable dj_audio and need the run to finish them.
                current = [s for s in to_voice
                           if s.state == "ready" and counts[s.path.name][0] == 0]
                for s in current:
                    typer.echo(f"skip {s.path.name}: every clip is already current")
                to_voice = [s for s in to_voice if s not in current]
            to_voice = _sampled(to_voice, sample, seed)
            counts = {s.path.name: counts[s.path.name] for s in to_voice}
            if dry_run:
                for s in to_voice:
                    _echo_would_voice(config, s)
        if to_voice:
            _echo_keep_plan(config, loaded, to_voice, counts, stale)
        elif stale:
            typer.echo(_stale_note(stale), err=True)
    else:
        to_voice = _sampled(to_voice, sample, seed)
        if dry_run:
            for s in to_voice:
                _echo_would_voice(config, s)
        if to_voice:
            _echo_plan(config, to_voice, stale)
        elif stale:
            typer.echo(_stale_note(stale), err=True)

    if dry_run:
        typer.echo(f"{len(to_voice)} package(s) would be voiced"
                   + (" (with errors)" if failed else ""))
        if failed:
            raise typer.Exit(1)
        return

    if to_voice and not yes:
        if not _stdin_is_tty():
            typer.echo("error: refusing to voice without confirmation; pass --yes", err=True)
            raise typer.Exit(1)
        if not typer.confirm("Proceed?", default=False, err=True):
            typer.echo("nothing voiced")
            raise typer.Exit(1 if failed else 0)

    # The mlx-audio server lock: after the answer (never across the question,
    # never on --dry-run), once for the whole run, so no other client reloads a
    # model between packages. Refused: abort before any package.
    mlx = MlxSession(config, command="emcee run")
    if _run_needs_server(config, to_voice):
        try:
            mlx.acquire()
        except ServerBusy as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1)

    processed = 0
    consecutive = 0
    try:
        for i, status in enumerate(to_voice):
            slug = status.path.name
            try:
                # Per package, never across the loop or the Proceed? question: llama
                # is shut out for one package's voicing at most.
                with station_lock(status.path.absolute().parent, command="emcee run"):
                    _process_one(config, moves, Package(status.path), force,
                                 keep_script=keep_script, mlx=mlx)
            except (StationLocked, ServerBusy, ServerPrepareError) as exc:
                # Every later package would hit the same lock or server: stop here,
                # and never count it toward the consecutive-failure stop.
                typer.echo(f"error: {slug}: {exc}", err=True)
                for line in getattr(exc, "details", []):
                    typer.echo(f"  {line}", err=True)
                typer.echo(f"not attempted: {', '.join(s.path.name for s in to_voice[i:])}",
                           err=True)
                failed = True
                break
            except Exception as exc:
                typer.echo(f"error: {slug}: {_typed_error(exc)}", err=True)
                for line in getattr(exc, "details", []):
                    typer.echo(f"  {line}", err=True)
                failed = True
                consecutive += 1
                if keep_script and consecutive >= MAX_CONSECUTIVE_FAILURES:
                    rest = [s.path.name for s in to_voice[i + 1:]]
                    typer.echo(f"stopping after {MAX_CONSECUTIVE_FAILURES} consecutive failures "
                               "(each clears dj_audio on a show that may be airing)", err=True)
                    if rest:
                        typer.echo(f"not attempted: {', '.join(rest)}", err=True)
                    break
                continue
            consecutive = 0
            processed += 1
            typer.echo(f"voiced: {slug}")
    finally:
        mlx.close()  # after-use unload (best effort, warns) and the server lock's release

    typer.echo(f"{processed} package(s) voiced" + (" (with errors)" if failed else ""))
    if failed:
        raise typer.Exit(1)


def _run_needs_server(config: EmceeConfig, to_voice: Sequence[PackageStatus]) -> bool:
    """Whether any package `run` is about to voice resolves to the mlx-audio
    server (mlx TTS, or STT verification of its backend). A package that does
    not resolve is ignored here: it fails on its own, as an error row."""
    seen: set[str | None] = set()
    for s in to_voice:
        if s.profile in seen:
            continue
        seen.add(s.profile)
        try:
            presenter, _title = resolve_assignment(config, s.profile)
            resolution = resolve_tts(config, presenter)
        except (EmceeError, OSError, ValueError):
            continue
        if needs_server(config, resolution):
            return True
    return False


@app.command("voice")
def voice_cmd(
    package: str = typer.Argument(
        ..., help="A package directory, or a package's name (or unique substring) "
                  "under \\[station] root"),
    fresh: list[str] = typer.Option(
        [], "--fresh",
        help="Re-roll (re-synthesize) just these DJ-clip stems, e.g. set1-intro "
             "or 99-outro; repeatable. Deletes the cached clip (after the TTS preflight passes) so "
             "reprocessing re-renders it. To re-roll ONLY the named clips, add "
             "--keep-script; without it emcee re-scripts first, and a new "
             "script changes the other clips' cache keys too. "
             "CAVEAT (unlike llama, which stamps and replays a provenance "
             "voice): without --keep-script a re-voice always resolves the "
             "voice fresh from config + presenter assignment (no stamp), so if "
             "the configured voice changed since the last render, that alone "
             "also invalidates every clip's cache key."),
    keep_script: bool = typer.Option(
        False, "--keep-script",
        help="Re-voice from the package's existing script: no scriptwriting LLM call (a "
             "content-filter repair can still make one). Refuses a script written for another "
             "presenter. Alone, cache keys compare as usual, so every clip may re-render; with "
             "--fresh only the named clips render and every other clip on disk is kept. A failed "
             "attempt keeps the script; re-run with --keep-script to retry."),
    force: bool = typer.Option(False, "--force",
                               help="Re-synthesize every DJ clip even if cached"),
    station_root: Path = typer.Option(
        None, "--station-root",
        help="Override \\[station] root for resolving a package name"),
):
    """Script + voice + broadcast-assemble ONE delivered package.

    `package` is a package directory, or a package's name or unique
    substring under `\\[station] root` (`--station-root` overrides it); an
    existing directory path always wins -- use `emcee run` to process a
    whole station. Re-processing an already-"ready" package
    clears its `dj_notes`/`dj_audio` manifest blocks (once presenter/voice
    resolution AND the TTS preflight have succeeded) before reprocessing, so a
    mid-pipeline failure degrades it to "pending" -- self-consistent with
    `station.readiness` -- instead of leaving it stale-"ready" while
    `dj-notes.md` already holds an unrecorded new script; a clean run
    overwrites both blocks again as its own success marker. One
    consequence: a package that was previously broadcast-ready and fails a
    re-voice partway through goes back to NOT broadcast-ready until a
    later `voice`/`run` call on it succeeds -- there is no automatic
    rollback to the prior (working) script/audio.

    `--keep-script` voices the manifest's existing `dj_notes` instead of
    writing a new script. Its clear nulls only `dj_audio`, so a failed
    attempt leaves the package pending WITH its script (`emcee status` says
    `kept script`, `emcee run` skips it) and `--keep-script` retries it, with
    no `--fresh` needed: the kept takes were recorded before the first render.
    `--force` with `--fresh` and `--keep-script` together is a usage error.

    Per-package failures -- including a structurally invalid manifest (e.g.
    a track missing its filename, or a briefing block missing entirely),
    since emcee validates no manifest model -- are caught broadly and
    printed as `error: <slug>: <message>` plus any indented detail lines,
    matching `emcee run`, instead of a raw traceback. Exits 1 on failure.

    The processing runs under the station lock in the package directory's
    absolute parent (the delivered folder); a lock held by another writer is
    such a failure (`error: <slug>: the station is locked ...`, the holder),
    and nothing is touched.

    A package voiced on the local mlx-audio server (mlx TTS, or STT
    verification) also takes the server lock (`<emcee root>/mlx-audio.lock`)
    after resolution and the keep-script and awaiting-fix refusals, and before
    the preflight; another holder refuses it (`error: <slug>: the mlx-audio
    server is in use by <holder>; try again when it finishes`, exit 1,
    nothing touched). Under the lock, every loaded model but the ones this
    package uses is unloaded before the preflight (a server error there fails
    the same way: `could not free the mlx-audio server before use`); on exit,
    success or failure, the models it used are unloaded (`[tts.mlx_audio]
    unload_after`; a failure only warns) and the lock is released. A hosted
    voice never touches the server or the lock.
    """
    if force and fresh and keep_script:
        _usage("--force with --fresh and --keep-script: --fresh here means only the named "
               "clips, --force means every clip")
    config = load_config()
    set_capture_dir(config.root / "llm-failures", replies=True)
    moves = load_moves(config.root)   # a bad file fails here, before any work
    pkg = Package(_resolve_package(config, package, station_root))
    manifest = pkg.manifest()  # validates schema_version >= 3; UnsupportedPackage/EmceeError -> boundary
    if manifest_voiced_source(manifest) == "move":
        moves.require_present([(pkg.dir.name, manifest_performance_id(manifest),
                                manifest_voiced_profile(manifest))])

    stems: list[str] = []
    if fresh:
        audio_dir = pkg.dir / "dj-audio"
        available = sorted(p.stem for p in audio_dir.glob("*.mp3")) if audio_dir.is_dir() else []
        if not available:
            raise EmceeError(f"{pkg.dir.name} has no DJ audio to re-roll (not voiced yet)")
        unknown = [s for s in fresh if s not in available]
        if unknown:
            raise EmceeError(
                f"no clip {unknown[0]!r} in {pkg.dir.name}; clips: {', '.join(available)}"
            )
        stems = list(dict.fromkeys(fresh))  # dedupe: a repeated stem must not double-unlink

    mlx = MlxSession(config, command="emcee voice")
    try:
        # `.absolute()`: `Path(".").parent` is `.`, so `emcee voice .` from inside
        # a package would otherwise lock the package itself.
        with station_lock(pkg.dir.absolute().parent, command="emcee voice"):
            _process_one(config, moves, pkg, force, fresh=stems, keep_script=keep_script,
                         mlx=mlx)
    except Exception as exc:
        typer.echo(f"error: {pkg.dir.name}: {_typed_error(exc)}", err=True)
        for line in getattr(exc, "details", []):
            typer.echo(f"  {line}", err=True)
        raise typer.Exit(1)
    finally:
        mlx.close()  # after-use unload (best effort, warns) and the server lock's release
    typer.echo(f"voiced: {pkg.dir}")


@app.command("say")
def say_cmd(
    text_file: Path = typer.Argument(..., help="UTF-8 text file to read aloud"),
    out: Path = typer.Option(
        None, "-o", "--out",
        help="Where to write the MP3; default <text file>.mp3 beside the input"),
    clone: Path = typer.Option(
        None, "--clone",
        help="Reference clip to clone (3-25s; voxtral or mlx_audio), instead of a "
             "preset voice"),
    clone_text: str = typer.Option(
        None, "--clone-text",
        help="Transcript of the --clone clip; required when the backend (the house "
             "one, or --tts) is mlx_audio, ignored otherwise"),
    voice: str = typer.Option(
        None, "--voice", help="Preset voice name, instead of the house [tts] voice"),
    presenter: str = typer.Option(
        None, "--presenter",
        help="Read in this presenter's voice (and its bed), as a voiced package would"),
    bed: Path = typer.Option(
        None, "--bed",
        help="Instrumental bed WAV (24kHz mono 16-bit) mixed under the voice; "
             "overrides the presenter's bed and [tts] bed"),
    no_bed: bool = typer.Option(
        False, "--no-bed", help="Read dry: suppress the presenter's bed and [tts] bed"),
    bed_gain: float = typer.Option(
        None, "--bed-gain",
        help="Bed loudness under the voice in dB (negative = quieter); "
             "default [tts] bed_gain_db"),
    chunk: bool = typer.Option(
        True, "--chunk/--no-chunk",
        help="Synthesize in paragraph-packed chunks (up to \\[tts] chunk_chars) and "
             "concatenate (default), rather than one call for the whole passage"),
    raw: bool = typer.Option(
        False, "--raw",
        help="Speak the text verbatim: skip symbol expansion and the "
             "pronunciation lexicon"),
    tts: str = typer.Option(
        None, "--tts",
        help="Voice this render on voxtral, elevenlabs or mlx_audio instead of the "
             "presenter's/house backend (this render only)"),
    tts_model: str = typer.Option(
        None, "--tts-model",
        help="mlx_audio model for this render (needs --tts mlx_audio); default the "
             "presenter's tts_model, else [tts.mlx_audio] model"),
    temperature: float = typer.Option(
        None, "--temperature", help="Sampling temperature; this render only; mlx_audio"),
    top_p: float = typer.Option(
        None, "--top-p", help="Sampling top-p; this render only; mlx_audio"),
    top_k: int = typer.Option(
        None, "--top-k", help="Sampling top-k; this render only; mlx_audio"),
):
    """Voice an arbitrary text file to an MP3 -- no package, no script, no LLM.

    The ad-hoc counterpart to `emcee voice`: `say` never touches a delivered
    package, writes no manifest, and calls no language model -- it is purely
    text in, speech out, so it works on a station whose `[llm]` backend is
    absent or unconfigured.

    VOICE: at most one of `--clone`, `--voice` and `--presenter`; with none of
    them the house `[tts] voice`/`voice_clone` reads it, including its
    `[tts] voice_clone_text`. `--clone-text` is the `--clone` clip's
    transcript, required when the backend (the house one, or `--tts`) is
    mlx_audio (which is clone-only, so `--voice` is refused there); `--presenter` resolves exactly
    as in `emcee run`, pin included.

    BED: resolved exactly as a voiced package's is (the presenter's own bed,
    else `[tts] bed`), with `--bed` overriding the file, `--bed-gain` the
    loudness, and `--no-bed` suppressing it outright. As elsewhere, a bed must
    be a 24kHz mono 16-bit WAV matching the voice audio, and a bedded clip is
    re-encoded via lameenc rather than shipping the provider's own MP3.

    CHUNKING defaults ON, as `[tts] chunk` does for DJ clips: an arbitrary text
    file routinely exceeds the backend's per-request character cap, which a
    single whole-passage call cannot survive. `--no-chunk` restores the single
    call for short passages. Chunks follow the text's paragraphs up to
    `\\[tts] chunk_chars` and never end inside a sentence; exact-silence gaps
    are filled with the clip's own room tone (`\\[tts] room_tone`). Chunked and
    bedded renders are loudness-normalized; `--no-chunk` without a bed ships
    the provider's own MP3 un-normalized.

    BACKEND: `--tts voxtral|elevenlabs|mlx_audio` voices this render on that
    backend, whatever the presenter pins or the house uses, with the voice
    source (presenter clip and transcript, `--clone`, `--voice`) unchanged.
    `--tts-model` picks the mlx_audio model (needs `--tts mlx_audio`). A
    preset voice (a presenter's, or the house `[tts] voice`) is refused on a
    different backend (use `--voice`), as is a clone on elevenlabs.

    SAMPLING: `--temperature`, `--top-p` and `--top-k` override the model's
    sampling for this render only, and need the render to resolve to
    mlx_audio. A value the model does not allow is refused.

    SERVER: an mlx_audio render takes the mlx-audio server lock, unloads the
    other models first and its own afterwards; a busy server is an error.
    """
    config = load_config()
    if clone_text is not None and clone is None:
        _usage("--clone-text needs --clone")
    if tts is not None and tts not in ("voxtral", "elevenlabs", "mlx_audio"):
        _usage("--tts must be voxtral, elevenlabs or mlx_audio")
    if tts_model is not None and tts != "mlx_audio":
        _usage("--tts-model needs --tts mlx_audio")
    effective = tts or config.tts.backend
    house_mlx = effective == "mlx_audio"
    which = "backend" if tts else "house backend"
    if house_mlx and voice:
        _usage(f"--voice is a preset, but the {which} is mlx_audio, which is clone-only "
               "(use --clone with --clone-text, or --presenter)")
    if house_mlx and clone is not None and not (clone_text or "").strip():
        _usage(f"--clone needs --clone-text (the clip's transcript) when the {which} "
               "is mlx_audio")

    text = text_file.read_text().strip()
    if not text:
        raise EmceeError(f"nothing to say: {text_file} is empty")

    host = load_presenter(config.root, presenter) if presenter else None
    sampling = {k: v for k, v in (("temperature", temperature), ("top_p", top_p),
                                  ("top_k", top_k)) if v is not None}
    if sampling:
        render_backend = tts or (host.tts if host is not None and host.tts else None) \
            or config.tts.backend
        if render_backend != "mlx_audio":
            _usage("--temperature/--top-p/--top-k need the render to resolve to mlx_audio")
    speech = ad_hoc_speech(config, clone_ref=str(clone) if clone else None,
                           clone_text=clone_text if house_mlx else None,
                           voice=voice, presenter=host,
                           **({"tts": tts, "tts_model": tts_model} if tts else {}),
                           **({"sampling": sampling} if sampling else {}))
    resolved_bed = ad_hoc_bed(config, host, bed_path=bed, no_bed=no_bed,
                              gain_db=bed_gain)

    spoken = text if raw else normalize_for_speech(text, load_lexicon(config.root))
    bed_pcm = bed_rate = None
    if resolved_bed is not None:
        bed_pcm, bed_rate, _, _ = load_bed_pcm(resolved_bed.path)

    mlx = MlxSession(config, command="emcee say")
    try:
        # Before the first render request: a busy server or a failed unload
        # writes nothing.
        tts_id, stt_id = server_ids(config, speech)
        if tts_id or stt_id:
            mlx.prepare(tts_id, stt_id)
        data = render_speech_mp3(
            spoken, speech, chunking=config.tts.chunking(enabled=chunk), bed_pcm=bed_pcm,
            bed_rate=bed_rate,
            bed_gain_db=resolved_bed.gain_db if resolved_bed is not None else 0.0)

        dest = out or text_file.with_suffix(".mp3")
        atomic_write_bytes(dest, data)
    finally:
        mlx.close()  # after-use unload (best effort, warns) and the lock's release
    typer.echo(f"wrote {dest}")


@app.command("pieces")
def pieces_cmd(
    folder: Path = typer.Argument(..., help="The shared folder holding piece-<id>.txt files"),
    presenter: str = typer.Option(..., "--presenter", help="Presenter whose voice reads them"),
    max_takes: int = typer.Option(pieces_mod.MAX_TAKES, "--max-takes", min=1,
                                  help="Takes per piece before a .failed sidecar"),
    limit: int = typer.Option(None, "--limit", min=1, help="Voice at most N pieces this run"),
    dry_run: bool = typer.Option(False, "--dry-run",
                                 help="List the pending pieces and write nothing"),
):
    """Voice transmitter's announcement pieces: piece-<id>.txt -> piece-<id>.mp3.

    Each take is checked (runaway guard, onset, speech present, and a strict
    transcript comparison via [tts.mlx_audio] stt_model) and re-taken up to
    --max-takes times; a piece that never passes gets piece-<id>.failed. A
    piece-<id>.expect file replaces the text the transcript is compared with.
    Touches no package and takes no station lock; one run at a time (a lock at
    <emcee root>/pieces.lock; a second run says so and exits 0). It takes the
    mlx-audio server lock too: if another command holds it, this run says so and
    exits 0 (the next run retries); otherwise every other loaded model is
    unloaded first and the models it used afterwards."""
    code = pieces_mod.run_command(
        load_config(), folder, presenter, max_takes=max_takes, limit=limit, dry_run=dry_run,
        echo=typer.echo, err=lambda m: typer.echo(m, err=True))
    if code:
        raise typer.Exit(code)


_STATUS_STATES = ("ready", "pending", "unsupported", "error", "awaiting-fix")


def _profile_cell(s: PackageStatus) -> str:
    """The `--list` profile cell: the effective profile; ` (from <llama's>)`
    when a move or rule changed it; ` [no assign entry]` when its recorded
    move cannot be voiced."""
    cell = profile_label(s.profile)
    if s.profile_source is not None and s.profile != s.delivered_profile:
        cell += f" (from {profile_label(s.delivered_profile)})"
    if s.move_problem is not None:
        cell += " [no assign entry]"
    return cell


def _recorded_tts(s: PackageStatus) -> tuple[str, str | None] | None:
    """(backend, model) of the recorded `dj_audio.tts`; None when the package
    is not voiced or the record is unusable (no `tts`, or `backend` not a
    non-empty string)."""
    if not s.voiced or s.tts is None:
        return None
    backend = s.tts.get("backend")
    if not isinstance(backend, str) or not backend:
        return None
    model = s.tts.get("model")
    return backend, (model if isinstance(model, str) and model else None)


@dataclass(frozen=True)
class _TtsView:
    recorded: tuple[str, str | None] | None   # usable recorded (backend, model)
    now: tuple[str, str | None] | None        # resolved (backend, model)
    unresolved: str | None                # why "now" did not resolve
    has_now: bool                         # False: error/unsupported row, no "now" at all
    recorded_tts: Mapping | None = None   # the raw usable record
    now_sampling: dict | None = None      # resolved sampling (mlx_audio only)

    @property
    def sampling_drifted(self) -> bool | None:
        """Only meaningful when backend and model match; else None."""
        if self.recorded_tts is None or self.recorded is None or self.recorded != self.now:
            return None
        return sampling_drifted(self.recorded_tts, self.now_sampling)

    @property
    def drifted(self) -> bool | None:
        if self.recorded is None or self.now is None:
            return None
        if self.recorded != self.now:
            return True
        return False if self.sampling_drifted is None else self.sampling_drifted


class _TtsNow:
    """What would voice a package today (its effective profile -> presenter ->
    `resolve_tts`), computed once per distinct profile per command: resolving
    reads the presenter TOML from disk."""

    def __init__(self, config: EmceeConfig) -> None:
        self._config = config
        self._by_profile: dict[str | None, tuple[tuple[str, str | None, dict | None] | None,
                                                 str | None]] = {}

    def _resolve(self, profile: str | None
                 ) -> tuple[tuple[str, str | None, dict | None] | None, str | None]:
        if profile not in self._by_profile:
            try:
                presenter, _title = resolve_assignment(self._config, profile)
                resolution = resolve_tts(self._config, presenter)
                sampling = resolution.sampling.as_dict() if resolution.sampling else None
                self._by_profile[profile] = (
                    (resolution.backend, resolution.model, sampling), None)
            except (EmceeError, OSError, ValueError) as exc:
                # EmceeError covers TTSResolutionError and PresenterError;
                # load_presenter's read_text can also raise OSError/UnicodeDecodeError
                # (a ValueError), which it does not wrap.
                self._by_profile[profile] = (None, str(exc))
        return self._by_profile[profile]

    def view(self, s: PackageStatus) -> _TtsView:
        recorded = _recorded_tts(s)
        raw = s.tts if recorded is not None else None
        if s.state in ("error", "unsupported"):
            return _TtsView(recorded, None, None, False, raw)
        if s.move_problem is not None:
            return _TtsView(recorded, None, s.move_problem, True, raw)
        resolved, err = self._resolve(s.profile)
        if resolved is None:
            return _TtsView(recorded, None, err, True, raw)
        return _TtsView(recorded, resolved[:2], err, True, raw, resolved[2])


def _status_json_row(config: EmceeConfig, s: PackageStatus, tts_now: _TtsNow) -> dict:
    view = assignment_for(config, s.profile)
    presenter, source = view.presenter, view.source
    if s.profile is None and s.state in ("error", "unsupported"):
        presenter = source = None  # unreadable manifest: no profile, so no assignment
    tts_view = tts_now.view(s)
    return {"slug": s.path.name, "state": s.state, "reasons": s.reasons,
            "profile": s.profile, "delivered_profile": s.delivered_profile,
            "profile_source": s.profile_source, "voiced_by": s.voiced_by,
            "assigned_presenter": presenter, "assignment_source": source,
            "tts": s.tts, "move_problem": s.move_problem,
            "tts_now": _tts_now_json(tts_view), "tts_drifted": tts_view.drifted,
            "awaiting_fix": s.awaiting_fix,
            "voiced_on": s.voiced_on, "voiced_before": s.voiced_before}


def _tts_now_json(v: _TtsView) -> dict | None:
    if not v.has_now:
        return None
    if v.now is None:
        return {"unresolved": v.unresolved}
    return {"backend": v.now[0], "model": v.now[1], "sampling": v.now_sampling}


def _note_unmatched_profiles(statuses: list[PackageStatus], names) -> None:
    """One stderr note per requested `--profile` that no package (any state)
    carries -- a typo'd or wrong-case name must not look like an empty queue."""
    known = {s.profile for s in statuses}
    for name in names or []:
        if name not in known:
            typer.echo(f"note: no package has profile {name!r}", err=True)


def _voiced_by_cell(config: EmceeConfig, s: PackageStatus) -> str:
    """`-` when unvoiced; else who voiced it, annotated `(now: X)` when the
    current assignment would pick a different presenter (ids compare
    case-insensitively; `?` -- a legacy, unrecorded voicing -- never drifts)."""
    if s.voiced_by is None:
        return "-"
    if s.voiced_by == "?":
        return "?"
    current = assignment_for(config, s.profile).presenter
    if s.voiced_by.lower() != (current or "house").lower():
        return f"{s.voiced_by} (now: {current or 'house'})"
    return s.voiced_by


def _compact_tts_cell(recorded: tuple[str, str | None], now: tuple[str, str | None] | None,
                      *, drifted: bool, has_now: bool, sampling_only: bool = False) -> str:
    """The recorded backend, plus `(now: <backend>)` on a backend drift, `(now: new
    model)` when only the model moved, or `(now: unresolved)`. Models are in --json."""
    cell = recorded[0]
    if drifted and now is not None:
        if sampling_only:
            cell += " (now: new sampling)"
        else:
            cell += " (now: new model)" if now[0] == recorded[0] else f" (now: {now[0]})"
    elif has_now and now is None:
        cell += " (now: unresolved)"
    return cell


def _tts_cell(s: PackageStatus, v: _TtsView) -> str:
    """`-` unvoiced, `?` voiced with no usable record, else `_compact_tts_cell`."""
    if not s.voiced:
        return "-"
    if v.recorded is None:
        return "?"
    return _compact_tts_cell(v.recorded, v.now, drifted=bool(v.drifted), has_now=v.has_now,
                             sampling_only=v.sampling_drifted is True)


_REASON_SHORT = {"no DJ script (dj_notes block + dj-notes.md required)": "no script",
                 "no DJ audio (unvoiced)": "unvoiced", "no broadcast.m3u": "no m3u"}
_CLIPS_MISSING = re.compile(r"(\d+) DJ audio clip\(s\) missing")
_AUDIO_MISSING = re.compile(r"(\d+ of \d+) audio file\(s\) missing")
_DELIVERED_TAIL = " (delivered profile; no rule or move applies)"


def _reasons_cell(s: PackageStatus) -> str:
    """The table's short form of `s.reasons` (--json keeps the full text): blank for
    awaiting-fix, whose state column says it; a never-voiced package is `unvoiced`."""
    if s.state == AWAITING:
        return ""
    short = []
    for r in s.reasons:
        if r in _REASON_SHORT:
            short.append(_REASON_SHORT[r])
        elif m := _CLIPS_MISSING.match(r):
            short.append(f"{m[1]} clips missing")
        elif m := _AUDIO_MISSING.match(r):
            short.append(f"{m[1]} audio missing")
        else:
            short.append(r.removesuffix(_DELIVERED_TAIL))
    if {"no script", "unvoiced", "no m3u"} <= set(short):
        short = [r for r in short if r not in ("no script", "no m3u")]
    return "; ".join(short)


def _voiced_on_cell(members: list[PackageStatus]) -> str:
    """`voxtral 112, mlx_audio 3, ? 2`: voiced packages by recorded backend,
    count descending then name; empty when none is voiced."""
    counts: dict[str, int] = {}
    for m in members:
        if m.voiced:
            rec = _recorded_tts(m)
            key = rec[0] if rec is not None else "?"
            counts[key] = counts.get(key, 0) + 1
    return ", ".join(f"{k} {n}" for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def _note_unmatched_tts(statuses: list[PackageStatus], names) -> None:
    """One stderr note per requested `--tts` backend no package records
    (`none` is a keyword, never noted)."""
    known = {rec[0] for s in statuses if (rec := _recorded_tts(s)) is not None}
    for name in names or []:
        if name != "none" and name not in known:
            typer.echo(f"note: no package is voiced with tts {name!r}", err=True)


def _tts_match(s: PackageStatus, names: Sequence[str]) -> bool:
    """`--tts` filter: recorded backend in `names`; a voiced package with no
    usable record matches `none`."""
    rec = _recorded_tts(s)
    if rec is None:
        return s.voiced and "none" in names
    return rec[0] in names


def _echo_status_summary(config: EmceeConfig, statuses: list[PackageStatus]) -> None:
    """One row per profile (sorted; `(none)` then `(unknown)` last, each only
    when non-empty) with ready/pending/other counts, then a total line."""
    groups: dict[str, list[PackageStatus]] = {}
    for s in statuses:
        if s.profile is not None:
            key = s.profile
        elif s.state in ("error", "unsupported"):
            key = "(unknown)"  # no profile recoverable from an unreadable manifest
        else:
            key = "(none)"
        groups.setdefault(key, []).append(s)
    keys = sorted(k for k in groups if k not in ("(none)", "(unknown)"))
    keys += [k for k in ("(none)", "(unknown)") if k in groups]

    rows = [("profile", "presenter", "ready", "pending", "other", "awaiting fix", "voiced on")]
    for key in keys:
        members = groups[key]
        presenter = ("" if key == "(unknown)"
                     else presenter_label(assignment_for(config, members[0].profile)))
        count = lambda *states: sum(1 for m in members if m.state in states)  # noqa: E731
        rows.append((key, presenter, str(count("ready")), str(count("pending")),
                     str(count("unsupported", "error")), str(count(AWAITING)),
                     _voiced_on_cell(members)))
    total = lambda *states: sum(1 for s in statuses if s.state in states)  # noqa: E731
    rows.append(("total", "", str(total("ready")), str(total("pending")),
                 str(total("unsupported", "error")), str(total(AWAITING)),
                 _voiced_on_cell(statuses)))
    widths = [max(len(r[c]) for r in rows) for c in range(7)]
    for r in rows:
        typer.echo("  ".join(f"{cell:<{w}}" for cell, w in zip(r, widths)).rstrip())


@app.command("status")
def status_cmd(
    json_output: bool = typer.Option(
        False, "--json", help="Emit JSON (always per-show; filters apply)"),
    list_view: bool = typer.Option(
        False, "--list", "-l", help="Per-show table instead of the per-profile summary"),
    profile: list[str] = typer.Option(
        None, "--profile", help="Only this profile (exact match; repeatable); implies --list"),
    state: list[str] = typer.Option(
        None, "--state",
        help="Only this state: ready|pending|unsupported|error|awaiting-fix (repeatable); implies --list"),
    tts: list[str] = typer.Option(
        None, "--tts",
        help="Only shows voiced on this TTS backend (none = unrecorded; repeatable); implies --list"),
    drifted: bool = typer.Option(
        False, "--drifted",
        help="Only shows whose voice now resolves to a different TTS backend, model or sampling; implies --list"),
    no_header: bool = typer.Option(
        False, "--no-header", help="With --list (or a filter that implies it): per-show table without its header row, for piping; ignored by the summary and --json views"),
    station_root: Path = typer.Option(
        None, "--station-root",
        help="Override \\[station] root for this invocation"),
):
    """Station status: one row per profile, or `--list` for every show.

    Profiles are effective (a move or artist rule can override llama's).
    A show pending only for a profile change keeps airing its old voicing
    until it is re-voiced. TTS drift `(now: ...)` is display-only and never
    makes a show pending.
    """
    config = load_config()
    root = _resolve_station_root(config, station_root)
    moves, statuses = _load_station(config, root)
    stale = _stale_moves(moves, statuses)

    bad = [st for st in (state or []) if st not in _STATUS_STATES]
    if bad:
        raise typer.BadParameter(
            f"unknown state {bad[0]!r}; expected one of {', '.join(_STATUS_STATES)}",
            param_hint="--state")
    filtered = bool(profile or state or tts or drifted)
    station_empty = not statuses
    _note_unmatched_profiles(statuses, profile)
    _note_unmatched_tts(statuses, tts)
    tts_now = _TtsNow(config)
    if profile:
        statuses = [s for s in statuses if s.profile in profile]
    if state:
        statuses = [s for s in statuses if s.state in state]
    if tts:
        statuses = [s for s in statuses if _tts_match(s, tts)]
    if drifted:
        statuses = [s for s in statuses if tts_now.view(s).drifted]

    if json_output:
        typer.echo(json.dumps([_status_json_row(config, s, tts_now) for s in statuses],
                              indent=2))
    elif not statuses:
        typer.echo("no packages found" if station_empty or not filtered
                   else "no packages match")
    elif not (list_view or filtered):
        _echo_status_summary(config, statuses)
    else:
        rows = [(s.path.name, _profile_cell(s), s.state, _voiced_by_cell(config, s),
                 _tts_cell(s, tts_now.view(s)), _reasons_cell(s)) for s in statuses]
        if not no_header:
            rows.insert(0, ("show", "profile", "state", "voiced-by", "tts", "reasons"))
        widths = [max(len(r[c]) for r in rows) for c in range(5)] + [0]
        widths[2] = max(widths[2], 12)
        for r in rows:
            typer.echo("  ".join(f"{cell:<{w}}" for cell, w in zip(r, widths)).rstrip())
    if stale:
        typer.echo(_stale_note(stale), err=True)


def _assignments_using_presenter(config: EmceeConfig, presenter_id: str) -> list[str]:
    """Names of emcee `[assign]` config entries that still name this
    presenter -- used by `presenter remove`'s in-use refusal. Profile entries
    are named by their `[assign.profiles.<name>]` key; the station-wide
    `[assign] default` has no profile name of its own, so it is reported as
    the literal string `"[assign] default"`."""
    users = [name for name, a in config.assign.profiles.items() if a.presenter == presenter_id]
    if config.assign.default == presenter_id:
        users.append("[assign] default")
    return users


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _echo_moves(config: EmceeConfig, moves: Moves, statuses: list[PackageStatus]) -> None:
    """`move --list`: one row per recorded move, sorted by performance_id:
    package, id, target (from delivered), `missing` when no scanned package
    carries the id, `[no assign entry]` when the move fails use-time
    validation."""
    if not moves.entries:
        typer.echo("no moves recorded")
        return
    by_pid: dict[str, PackageStatus] = {}
    for s in statuses:
        if s.performance_id is not None:
            by_pid.setdefault(s.performance_id, s)
    for pid, entry in sorted(moves.entries.items()):
        target = entry["profile"]
        package = entry.get("package")
        name = package if isinstance(package, str) and package else pid
        status = by_pid.get(pid)
        if status is None:
            line = f"{name}  {pid}  {profile_label(target)} (from ?)  missing"
            bad = target is not None and target not in config.assign.profiles
        else:
            line = f"{name}  {pid}  {profile_label(target)} (from {profile_label(status.delivered_profile)})"
            bad = target_problem(config, target, status.delivered_profile) is not None
        if bad:
            line += "  [no assign entry]"
        typer.echo(line)


@app.command("move")
def move_cmd(
    show: str = typer.Argument(
        None, help="A package directory, or a package's name (or unique substring) under "
                   "\\[station] root; for --clear also a recorded performance_id or package name"),
    profile: str = typer.Argument(None, help="The profile to voice this show as"),
    delivered: bool = typer.Option(
        False, "--delivered",
        help="Move back to the profile llama delivered it under (exempts it from an artist rule)"),
    clear: bool = typer.Option(False, "--clear", help="Remove this show's recorded move"),
    list_moves: bool = typer.Option(False, "--list", help="List every recorded move"),
    station_root: Path = typer.Option(
        None, "--station-root", help="Override \\[station] root for this invocation"),
):
    """Record, clear or list a one-off profile move (`moves.json`).

    `emcee move <show> <profile>` voices that show as `<profile>` from the
    next `emcee run` on, whatever llama delivered it under; `--delivered`
    moves it back to llama's profile, which is how one show is exempted from
    an `\\[assign.artists]` rule. The target needs its own
    `\\[assign.profiles.<name>]` entry unless it is the delivered profile.
    Moves are keyed by the manifest's `source.performance_id`, so they
    survive llama's `--replace-voiced` re-delivery. No LLM or TTS call is
    made: the show is re-voiced by the next `emcee run`.
    """
    if list_moves:
        if show is not None or profile is not None or delivered or clear:
            _usage("--list takes no package, profile, --delivered or --clear")
    else:
        if show is None:
            _usage("give a package and one of <profile>, --delivered, --clear; or --list")
        if sum([profile is not None, delivered, clear]) != 1:
            _usage("give exactly one of <profile>, --delivered, --clear")

    config = load_config()
    root = _resolve_station_root(config, station_root)
    moves, statuses = _load_station(config, root)   # bad or missing moves.json: refuse first

    if list_moves:
        _echo_moves(config, moves, statuses)
        return

    if clear:
        def live_performance_id() -> str:
            pkg = Package(_resolve_package(config, show, station_root))
            pid = manifest_performance_id(pkg.manifest())
            if pid is None:
                raise EmceeError(f"{pkg.dir.name} has no source.performance_id; "
                                 "no move can be recorded for it")
            return pid

        typer.echo(f"cleared: {clear_move(config.root, show, live_performance_id)}")
        return

    pkg = Package(_resolve_package(config, show, station_root))
    manifest = pkg.manifest()  # unsupported or unreadable: EmceeError -> exit 1
    pid = manifest_performance_id(manifest)
    if pid is None:
        raise EmceeError(f"{pkg.dir.name} has no source.performance_id; "
                         "a move cannot be recorded for it")
    delivered_profile = manifest_profile(manifest)
    target = delivered_profile if delivered else profile
    if target_problem(config, target, delivered_profile) is not None:
        raise EmceeError(
            f"no [assign.profiles.{target}] entry: a move must target an assigned profile "
            f"or the delivered one ({profile_label(delivered_profile)})")
    before = effective_profile(config, moves, manifest).profile
    if not record_move(config.root, pid, target, pkg.dir.name, moved_at=_utc_now()):
        typer.echo(f"unchanged: {pkg.dir.name}  move to {profile_label(target)} already recorded")
        return
    try:
        a = assess(pkg, config, load_moves(config.root))
    except Exception as exc:
        typer.echo(f"moved: {pkg.dir.name}  {profile_label(before)} -> {profile_label(target)} "
                   f"(state unknown: {_typed_error(exc)})")
        return
    after = profile_label(a.effective.profile)
    # The state is the profile check's, not full readiness (a missing clip or
    # broadcast.m3u still reads "ready"). Missing track audio replaces any
    # "voiced on the next run" claim: `run` skips such a package.
    missing = (f"{a.missing_tracks} audio file(s) missing — re-deliver from llama"
               if a.missing_tracks else None)
    if a.kept_script:
        state = "unvoiced; " + (missing or "kept script awaiting retry")
    elif not a.voiced:
        state = "unvoiced; " + (missing or f"voiced as {after} on the next emcee run")
    elif a.profile_reason is None:
        state = f"ready; already voiced as {after}" + (f"; {missing}" if missing else "")
    else:
        state = "pending; " + (missing or "voiced on the next emcee run")
    typer.echo(f"moved: {pkg.dir.name}  {profile_label(before)} -> {after} ({state})")


def _title_text(title: str | None) -> str:
    return "(none)" if title is None else title


def _stray_temps(root: Path) -> list[str]:
    """`<slug>/<name>` of every `.manifest.json.emcee-*.tmp` a title write left."""
    return [f"{p.parent.name}/{p.name}"
            for p in sorted(Path(root).glob(f"*/.{_MANIFEST}.emcee-*.tmp"))
            if not p.parent.name.startswith(".")]


def _echo_retitle_plan(root: Path, plan: RetitlePlan) -> None:
    for w in plan.writes:
        typer.echo(f"would write {w.slug}: {_title_text(w.old)} -> {_title_text(w.new)}")
    for slug in plan.awaiting:
        typer.echo(f"skip {slug}: awaiting fix from llama")
    for slug, reason in plan.refused:
        typer.echo(f"refused {slug}: {reason}")
    for stray in _stray_temps(root):
        typer.echo(f"stray temp: {stray}")
    typer.echo(f"{len(plan.writes)} to write, {plan.unchanged} unchanged, "
               f"{len(plan.awaiting)} awaiting fix, {len(plan.refused)} refused, "
               f"{plan.unvoiced} unvoiced")


def _durable_write(path: Path, data: bytes, mode: str) -> None:
    """Write (mode "xb" or "ab"), flush and fsync, then close."""
    with open(path, mode) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _append_record(run_dir: Path, entry: dict) -> None:
    _durable_write(run_dir / "record.jsonl", (json.dumps(entry) + "\n").encode(), "ab")


def _fsync_dir(path: Path) -> None:
    """fsync a directory, so the entries just made in it survive power loss
    (plain fsync: the backups live on the local emcee root)."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _save_backup(run_dir: Path, slug: str, raw: bytes, mtime_ns: int,
                 title: str | None) -> None:
    """`<slug>.json` (the original bytes) and its record line, both durable before
    the caller writes the show: under the lock a SIGTERM ends the process at once.
    The line carries the target `title`, so a hand restore can tell this run's
    unrecorded write (backup plus only that title) from a foreign one.
    The run dir is fsynced after them, so their entries survive power loss too."""
    _durable_write(run_dir / f"{slug}.json", raw, "xb")
    _append_record(run_dir, {"slug": slug, "before_sha256": hashlib.sha256(raw).hexdigest(),
                             "mtime_ns": mtime_ns, "title": title})
    _fsync_dir(run_dir)


def _backup_run_dir(emcee_root: Path) -> Path:
    """A new `<emcee root>/title-backups/<UTC stamp>/`; a second run in the same
    second gets `<stamp>-2`, and so on, never a shared directory. Each new
    directory's entry is fsynced in its parent, and the new run dir itself once."""
    parent = Path(emcee_root) / "title-backups"
    if not parent.is_dir():
        parent.mkdir(parents=True, exist_ok=True)
        _fsync_dir(parent.parent)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    n = 1
    while True:
        run_dir = parent / (stamp if n == 1 else f"{stamp}-{n}")
        try:
            run_dir.mkdir()
            break
        except FileExistsError:
            n += 1
    _fsync_dir(parent)
    _fsync_dir(run_dir)
    return run_dir


def _not_attempted(slugs: list[str]) -> None:
    typer.echo(f"not attempted: {', '.join(slugs) if slugs else '(none)'}", err=True)


def _retitle_under_lock(config: EmceeConfig, plan: RetitlePlan) -> bool:
    """The write phase, run under the station lock. True when it ran to the end
    with no show skipped; it raises `typer.Exit(1)` when it stops early."""
    changed = []
    for w in plan.writes:          # R2: every planned package, before anything is written
        try:
            if (w.dir / _MANIFEST).read_bytes() != w.raw:
                changed.append(w.slug)
        except OSError as exc:
            changed.append(f"{w.slug} (cannot read: {exc})")
    if changed:
        typer.echo(f"refusing: {len(changed)} manifest(s) changed since the plan; "
                   "nothing written; run again", err=True)
        for slug in changed:
            typer.echo(f"  {slug}", err=True)
        raise typer.Exit(1)

    slugs = [w.slug for w in plan.writes]
    try:
        run_dir = _backup_run_dir(config.root)
    except OSError as exc:
        typer.echo(f"error: cannot create the backup directory under "
                   f"{Path(config.root) / 'title-backups'} ({exc}); nothing written", err=True)
        _not_attempted(slugs)
        raise typer.Exit(1)
    typer.echo(f"backups: {run_dir}")

    written = 0
    skipped: list[str] = []
    for i, w in enumerate(plan.writes):
        try:
            mtime_ns = os.stat(w.dir / _MANIFEST).st_mtime_ns
            _save_backup(run_dir, w.slug, w.raw, mtime_ns, w.new)
        except OSError as exc:
            typer.echo(f"error: {w.slug}: backup failed ({exc}); stopping before writing it",
                       err=True)
            _not_attempted(slugs[i:])
            raise typer.Exit(1)
        try:
            out = write_title(w.dir, expect=w.raw, title=w.new)
        except Exception as exc:       # any escape stops the run
            if isinstance(exc, TitleWriteFailed):
                typer.echo(f"error: {exc}", err=True)
            else:
                typer.echo(f"error: {w.slug}: {_typed_error(exc)}", err=True)
            _not_attempted(slugs[i + 1:])
            raise typer.Exit(1)
        if out is None:
            typer.echo(f"skip {w.slug}: changed since the plan")
            skipped.append(w.slug)
            continue
        typer.echo(f"{w.slug}: {_title_text(w.old)} -> {_title_text(w.new)}")
        written += 1
        try:
            _append_record(run_dir, {"slug": w.slug,
                                     "after_sha256": hashlib.sha256(out).hexdigest()})
        except OSError as exc:
            typer.echo(f"error: {w.slug}: written, but recording its after_sha256 failed "
                       f"({exc}); stopping", err=True)
            _not_attempted(slugs[i + 1:])
            raise typer.Exit(1)

    typer.echo(f"{written} written")
    if skipped:
        typer.echo(f"changed since the plan: {', '.join(skipped)}", err=True)
    return not skipped


@app.command("retitle")
def retitle_cmd(
    station_root: Path = typer.Option(
        None, "--station-root", help="Override \\[station] root for this invocation"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print the plan and stop: no ps check, no lock, no writes"),
    yes: bool = typer.Option(False, "--yes", "-y",
                             help="Write without asking (the plan is still printed)"),
):
    """Stamp each voiced package's program title (`dj_audio.title`), no re-voicing.

    The title is the voicing profile's current `\\[assign.profiles.<p>] title`
    (null when none), so this also resyncs titles after a config rename. It sets
    only that key, keeps the manifest's mtime, refuses a manifest not in emcee's
    exact encoding, and never writes a show awaiting a fix from llama.

    Order: plan; `Proceed?` (no TTY and no `--yes`: refuse); refuse while any
    other emcee or llama process runs; take the station lock for the whole
    write phase; refuse the whole run if any planned manifest changed since
    the plan; then, per show, a durable backup under
    `<emcee root>/title-backups/<UTC stamp>/` and the write. Exits 1 when a
    package was refused, a write was skipped as changed, or the run stopped;
    awaiting-fix, unchanged and unvoiced packages never affect it.
    """
    config = load_config()
    root = _resolve_station_root(config, station_root)
    plan = plan_retitle(root, config)
    _echo_retitle_plan(root, plan)
    failed = bool(plan.refused)
    if not plan.writes:
        typer.echo("nothing to write")
    if dry_run or not plan.writes:
        raise typer.Exit(1 if failed else 0)

    if not yes:
        if not _stdin_is_tty():
            typer.echo("error: refusing to write without confirmation; pass --yes", err=True)
            raise typer.Exit(1)
        if not typer.confirm("Proceed?", default=False, err=True):
            typer.echo("nothing written")
            raise typer.Exit(1 if failed else 0)

    # Before the lock: a refusal here leaves nothing to release. The ps check is
    # the only guard against tools that ignore the lock (scripts/backfill_*.py,
    # the campaign worktree's older llama).
    try:
        others = other_tool_processes()
    except (OSError, subprocess.SubprocessError) as exc:
        typer.echo(f"refusing: cannot check for other emcee or llama processes ({exc})",
                   err=True)
        raise typer.Exit(1)
    if others:
        typer.echo("refusing: other emcee or llama processes are running", err=True)
        for line in others:
            typer.echo(f"  {line}", err=True)
        raise typer.Exit(1)

    try:
        with station_lock(root, command="emcee retitle"):
            if not _retitle_under_lock(config, plan):
                failed = True
    except StationLocked as exc:
        typer.echo(f"error: {exc}", err=True)
        for line in exc.details:
            typer.echo(f"  {line}", err=True)
        typer.echo("nothing written", err=True)
        raise typer.Exit(1)
    if failed:
        raise typer.Exit(1)


@lock_app.command("show")
def lock_show_cmd(
    station_root: Path = typer.Option(
        None, "--station-root", help="Override \\[station] root for this invocation"),
):
    """Print the station lock's holder, if any. Read-only."""
    config = load_config()
    root = _resolve_station_root(config, station_root)
    path = root / LOCK_NAME
    raw = read_lock(root)
    if raw is None:
        typer.echo(f"no station lock at {path}")
        return
    typer.echo(f"station lock at {path}:")
    typer.echo(holder_text(raw))


@lock_app.command("clear")
def lock_clear_cmd(
    station_root: Path = typer.Option(
        None, "--station-root", help="Override \\[station] root for this invocation"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Remove it without asking"),
):
    """Remove the station lock, after showing its holder and asking.

    Only for a lock whose writer is gone (killed, crashed, power loss):
    nothing else ever breaks a lock. It is removed only if its contents are
    still the ones shown; this command never takes the lock itself.
    """
    config = load_config()
    root = _resolve_station_root(config, station_root)
    path = root / LOCK_NAME
    shown = read_lock(root)
    if shown is None:
        typer.echo(f"no station lock at {path}")
        return
    typer.echo(f"station lock at {path}:")
    typer.echo(holder_text(shown))
    if not yes:
        if not _stdin_is_tty():
            typer.echo("error: refusing to remove the station lock without confirmation; "
                       "pass --yes", err=True)
            raise typer.Exit(1)
        if not typer.confirm("Remove this lock?", default=False, err=True):
            typer.echo("station lock kept")
            return
    if read_lock(root) != shown:
        typer.echo("error: the lock changed since it was shown; run again", err=True)
        raise typer.Exit(1)
    try:
        path.unlink()
    except FileNotFoundError:
        typer.echo("error: the lock changed since it was shown; run again", err=True)
        raise typer.Exit(1)
    except OSError as exc:
        raise EmceeError(f"cannot remove the station lock at {path}: "
                         f"[Errno {exc.errno}] {exc.strerror}") from None
    typer.echo("station lock removed")


def _usage(message: str) -> NoReturn:
    typer.echo(f"error: {message}", err=True)
    raise typer.Exit(2)


def _abs_clip(path: str) -> str:
    """voice_clone is stored absolute and resolved: the mlx-audio server
    reads the clip from its own working directory."""
    return str(Path(path).expanduser().resolve())


def _draft_transcript(config: EmceeConfig, clip: str) -> str:
    """`--transcribe`: draft voice_clone_text by transcribing `clip` with
    verification's STT client and [tts.mlx_audio] stt_model, print it, and
    return it only on confirmation. Takes the mlx-audio server lock (a busy
    server is an error) and, per `[tts.mlx_audio] unload_after`, unloads the STT
    model afterwards; both are done before the prompt."""
    mlx = config.tts.mlx_audio
    if not mlx.stt_model:
        _usage("--transcribe needs [tts.mlx_audio] stt_model (a speech-to-text model on "
               "the mlx-audio server)")
    try:
        audio = Path(clip).expanduser().read_bytes()
    except OSError as exc:
        raise EmceeError(f"cannot read the voice clone {clip}: {exc}") from exc
    stt = SttClient(url=mlx.url, model=mlx.stt_model, timeout_s=mlx.timeout_s)
    session = MlxSession(config, command="emcee presenter --transcribe")
    try:
        session.prepare(None, mlx.stt_model)
        text = stt.transcribe(audio)
    finally:
        # Before the prompt: the server lock is never held across a question.
        stt.close()
        session.close()
    if not text:
        raise EmceeError("the transcription came back empty; give --voice-clone-text by hand")
    typer.echo("transcript draft:")
    typer.echo(text)
    if not typer.confirm("use this transcript?", default=False):
        typer.echo("transcript not written; presenter unchanged", err=True)
        raise typer.Exit(1)
    return text


def _pin_label(p: Presenter) -> str:
    return f"tts={p.tts}" + (f" tts_model={p.tts_model}" if p.tts_model else "")


def _sampling_label(p: Presenter) -> str:
    """`temperature=0.6 top_k=0`: the presenter's set sampling keys, in that
    order; empty when it has none."""
    if p.tts_sampling is None:
        return ""
    return " ".join(f"{k}={v}" for k, v in p.tts_sampling.values().items())


def _read_character_file(path: Path) -> str:
    """The --character-file read shared by `presenter add` and `edit`."""
    try:
        return path.read_text().strip()
    except OSError as exc:
        typer.echo(f"cannot read --character-file {path}: {exc}", err=True)
        raise typer.Exit(1)


def _build_presenter(fields: dict) -> Presenter:
    """Validate `fields` whole into a Presenter (never model_copy, which skips
    validators); any rejection prints `invalid presenter: ...` and exits 1."""
    try:
        return Presenter.model_validate(fields)
    except Exception as exc:
        typer.echo(f"invalid presenter: {exc}", err=True)
        raise typer.Exit(1)


@presenter_app.command("add")
def presenter_add(
    id: str = typer.Argument(...),
    name: str = typer.Option(..., "--name"),
    sex: str = typer.Option(..., "--sex"),
    voice: str = typer.Option(None, "--voice"),
    voice_clone: str = typer.Option(None, "--voice-clone",
                                    help="Reference clip, stored as an absolute path"),
    voice_clone_text: str = typer.Option(None, "--voice-clone-text",
                                         help="Transcript of the voice clone"),
    character: str = typer.Option(None, "--character"),
    character_file: Path = typer.Option(None, "--character-file"),
    bed: str = typer.Option(None, "--bed"),
    tts: str = typer.Option(None, "--tts",
                            help="Pin a TTS backend: voxtral, elevenlabs or mlx_audio"),
    tts_model: str = typer.Option(None, "--tts-model", help="mlx_audio model for this presenter"),
    transcribe: bool = typer.Option(
        False, "--transcribe",
        help="Draft voice_clone_text by transcribing the clip on the mlx-audio server; "
             "written only on confirmation"),
    force: bool = typer.Option(False, "--force"),
):
    """Create a presenter (on-air host)."""
    config = load_config()
    root = config.root
    if bool(character) == bool(character_file):
        typer.echo("give exactly one of --character / --character-file", err=True)
        raise typer.Exit(1)
    if transcribe and voice_clone_text is not None:
        _usage("--transcribe and --voice-clone-text are mutually exclusive")
    if transcribe and not voice_clone:
        _usage("--transcribe needs --voice-clone")
    text = character if character else _read_character_file(character_file)
    dest = root / "presenters" / f"{id}.toml"
    if dest.exists() and not force:
        typer.echo(f"presenter {id!r} exists: {dest} (use --force to overwrite)", err=True)
        raise typer.Exit(1)
    fields = dict(id=id, name=name, sex=sex, voice=voice,
                  voice_clone=_abs_clip(voice_clone) if voice_clone else None,
                  character=text, bed=bed, tts=tts, tts_model=tts_model,
                  voice_clone_text=voice_clone_text)
    if transcribe:
        _build_presenter({**fields, "voice_clone_text": "draft"})  # every other rule first
        fields["voice_clone_text"] = _draft_transcript(config, fields["voice_clone"])
    p = _build_presenter(fields)
    typer.echo(f"saved: {save_presenter(root, p)}")


@presenter_app.command("edit")
def presenter_edit(
    id: str = typer.Argument(...),
    name: str = typer.Option(None, "--name"),
    sex: str = typer.Option(None, "--sex"),
    character: str = typer.Option(None, "--character"),
    character_file: Path = typer.Option(None, "--character-file"),
    voice: str = typer.Option(None, "--voice",
                              help="Preset voice; clears voice_clone and voice_clone_text"),
    voice_clone: str = typer.Option(
        None, "--voice-clone",
        help="Reference clip, stored as an absolute path; clears voice, and clears "
             "voice_clone_text unless --voice-clone-text or --transcribe gives a new one"),
    voice_clone_text: str = typer.Option(None, "--voice-clone-text",
                                         help="Transcript of the voice clone"),
    bed: str = typer.Option(None, "--bed"),
    tts: str = typer.Option(None, "--tts",
                            help="Pin a TTS backend: voxtral, elevenlabs or mlx_audio"),
    tts_model: str = typer.Option(None, "--tts-model", help="mlx_audio model for this presenter"),
    clear_tts: bool = typer.Option(False, "--clear-tts"),
    clear_tts_model: bool = typer.Option(False, "--clear-tts-model"),
    clear_bed: bool = typer.Option(False, "--clear-bed"),
    clear_voice_clone_text: bool = typer.Option(False, "--clear-voice-clone-text"),
    temperature: float = typer.Option(None, "--temperature", help="mlx_audio sampling temperature"),
    top_p: float = typer.Option(None, "--top-p", help="mlx_audio sampling top_p"),
    top_k: int = typer.Option(None, "--top-k", help="mlx_audio sampling top_k"),
    clear_temperature: bool = typer.Option(False, "--clear-temperature"),
    clear_top_p: bool = typer.Option(False, "--clear-top-p"),
    clear_top_k: bool = typer.Option(False, "--clear-top-k"),
    transcribe: bool = typer.Option(
        False, "--transcribe",
        help="Draft voice_clone_text by transcribing the (resulting) clip on the mlx-audio "
             "server; written only on confirmation"),
):
    """Edit a presenter; unspecified fields keep their values.

    The edit is validated whole (exactly the rules `presenters/<id>.toml` is
    loaded with) before an atomic save; any rejection -- validation, a
    declined transcript, an unreachable server -- leaves the file untouched.
    """
    config = load_config()
    old = load_presenter(config.root, id)  # PresenterError -> main_cli boundary
    for value, clear, set_flag, clear_flag in (
            (tts, clear_tts, "--tts", "--clear-tts"),
            (tts_model, clear_tts_model, "--tts-model", "--clear-tts-model"),
            (bed, clear_bed, "--bed", "--clear-bed"),
            (voice_clone_text, clear_voice_clone_text, "--voice-clone-text",
             "--clear-voice-clone-text"),
            (temperature, clear_temperature, "--temperature", "--clear-temperature"),
            (top_p, clear_top_p, "--top-p", "--clear-top-p"),
            (top_k, clear_top_k, "--top-k", "--clear-top-k")):
        if value is not None and clear:
            _usage(f"{set_flag} and {clear_flag} are mutually exclusive")
    if voice is not None and voice_clone is not None:
        _usage("--voice and --voice-clone are mutually exclusive")
    if character is not None and character_file is not None:
        _usage("give at most one of --character / --character-file")
    if transcribe and voice_clone_text is not None:
        _usage("--transcribe and --voice-clone-text are mutually exclusive")
    if transcribe and clear_voice_clone_text:
        _usage("--transcribe and --clear-voice-clone-text are mutually exclusive")

    changes: dict = {}
    if name is not None:
        changes["name"] = name
    if sex is not None:
        changes["sex"] = sex
    if character is not None:
        changes["character"] = character
    if character_file is not None:
        changes["character"] = _read_character_file(character_file)
    if voice is not None:
        changes.update(voice=voice, voice_clone=None, voice_clone_text=None)
    if voice_clone is not None:
        changes.update(voice_clone=_abs_clip(voice_clone), voice=None)
        if voice_clone_text is None and not transcribe:
            changes["voice_clone_text"] = None  # forces a fresh transcript for an mlx pin
    if voice_clone_text is not None:
        changes["voice_clone_text"] = voice_clone_text
    if clear_voice_clone_text:
        changes["voice_clone_text"] = None
    if bed is not None:
        changes["bed"] = bed
    if clear_bed:
        changes["bed"] = None
    if tts is not None:
        changes["tts"] = tts
    if clear_tts:
        changes["tts"] = None
    if tts_model is not None:
        changes["tts_model"] = tts_model
    if clear_tts_model:
        changes["tts_model"] = None
    sampling = dict(old.tts_sampling.values()) if old.tts_sampling is not None else {}
    sampling_edited = False
    for key, value, clear in (("temperature", temperature, clear_temperature),
                              ("top_p", top_p, clear_top_p),
                              ("top_k", top_k, clear_top_k)):
        if value is not None:
            sampling[key] = value
            sampling_edited = True
        if clear:
            sampling.pop(key, None)
            sampling_edited = True
    if sampling_edited:
        changes["tts_sampling"] = sampling or None
    if not changes and not transcribe:
        _usage("nothing to edit: give at least one field option")

    def merged(extra: dict | None = None) -> Presenter:
        # model_validate on the whole merge, never model_copy(update=...),
        # which skips validators.
        return _build_presenter({**old.model_dump(), **changes, **(extra or {})})

    if transcribe:
        clip = changes.get("voice_clone", old.voice_clone)
        if not clip:
            _usage("--transcribe needs a voice clone (this presenter has a preset voice)")
        merged({"voice_clone_text": "draft"})  # every other rule, before transcribing
        changes["voice_clone_text"] = _draft_transcript(config, clip)
    new = merged()
    typer.echo(f"saved: {save_presenter(config.root, new)}")
    if old.tts_sampling is not None and old.tts_sampling.values() \
            and new.tts_model != old.tts_model:
        typer.echo(f"warning: {id}'s [tts_sampling] was tuned for "
                   f"{old.tts_model or '[tts.mlx_audio] model'}; it may need "
                   "--clear-temperature/--clear-top-p/--clear-top-k", err=True)


@presenter_app.command("list")
def presenter_list():
    """List presenters."""
    root = load_config().root
    rows = list_presenters(root)
    if not rows:
        typer.echo("no presenters")
        return
    for pid, p in rows:
        if isinstance(p, str):
            typer.echo(f"{pid:16.16s} (invalid: {p})")
        else:
            v = p.voice or f"clone:{p.voice_clone}"
            pin = f"  {_pin_label(p)}" if p.tts else ""
            samp = f"  sampling: {_sampling_label(p)}" if _sampling_label(p) else ""
            typer.echo(f"{pid:16.16s} {p.name:20.20s} {p.sex:8.8s} {v}{pin}{samp}")


@presenter_app.command("show")
def presenter_show(id: str = typer.Argument(...)):
    """Show one presenter's fields."""
    root = load_config().root
    p = load_presenter(root, id)     # PresenterError -> main_cli boundary
    v = p.voice or f"clone:{p.voice_clone}"
    typer.echo(f"{p.name}  ({p.sex})  voice={v}" + (f"  bed={p.bed}" if p.bed else "")
               + (f"  {_pin_label(p)}" if p.tts else "")
               + (f"  sampling: {_sampling_label(p)}" if _sampling_label(p) else ""))
    typer.echo("character:")
    typer.echo(p.character)
    if p.tts and p.voice_clone_text:
        typer.echo("transcript:")
        typer.echo(p.voice_clone_text)


@presenter_app.command("remove")
def presenter_remove(
    id: str = typer.Argument(...),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation prompt"),
    force: bool = typer.Option(False, "--force",
                               help="Remove even if an assignment still names this presenter"),
):
    """Delete a presenter's TOML file. Refuses if an assignment still names
    it as its presenter -- pass --force to remove it anyway."""
    config = load_config()
    root = config.root
    path = root / "presenters" / f"{id}.toml"
    if not path.exists():
        raise PresenterError(f"no presenter {id!r}: {path} does not exist")
    if not force:
        users = _assignments_using_presenter(config, id)
        if users:
            typer.echo(f"presenter {id} is used by: {', '.join(users)} "
                       "— --force to remove anyway", err=True)
            raise typer.Exit(1)
    if not yes and not typer.confirm(f"remove presenter {id!r}?", default=False):
        return
    delete_presenter(root, id)
    typer.echo(f"removed: {path}")


@config_app.command("init")
def config_init(
    stdout: bool = typer.Option(False, "--stdout",
                                help="Print the default config instead of writing a file"),
    config_path: Path = typer.Option(None, "--config",
                                     help="Target file (default: EMCEE_ROOT or ~/.emcee, "
                                          "then /config.toml)"),
):
    """Seed a config file with the baked-in defaults, fully commented."""
    if stdout:
        typer.echo(DEFAULT_CONFIG_TOML, nl=False)
        return
    target = config_path or default_root() / "config.toml"
    if target.exists():
        typer.echo(f"{target} already exists - not overwriting "
                   "(delete it first if you mean to reseed)", err=True)
        raise typer.Exit(1)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(DEFAULT_CONFIG_TOML)
    typer.echo(f"wrote {target}")
    typer.echo("note: config values replace built-in defaults (no merging); "
               "the defaults are written out so additive edits keep them")


def main_cli() -> None:
    """CLI entry point with a single error boundary.

    Expected, user-actionable failures (`emcee.errors.EmceeError` or
    `herder.HerderError`) print a clean `error: <message>` plus any indented
    details and exit 1. `KeyboardInterrupt` exits 130 quietly. Any other
    exception is a bug: we print a plain traceback ourselves and exit 1 —
    printing it here (rather than letting it propagate) suppresses the frozen
    bootloader's `Failed to execute script` line. `SystemExit`/`typer.Exit`
    from commands pass through untouched.
    """
    try:
        app()
    except (EmceeError, HerderError) as e:
        print(f"error: {e}", file=sys.stderr)
        for line in getattr(e, "details", []):
            print(f"  {line}", file=sys.stderr)
        raise SystemExit(1)
    except KeyboardInterrupt:
        raise SystemExit(130)
    except BrokenPipeError:
        raise SystemExit(0)
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
