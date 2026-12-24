"""Show/run discovery: derived state, iteration, and name resolution.

State is never stored; it is derived from which artifacts exist plus the
ledger, so it cannot go stale. Scan-on-demand — at this scale (~10^2 shows)
a walk is milliseconds.
"""
import errno
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from llama import campaign
from llama.errors import LlamaError
from llama.ledger import Ledger
from llama.locks import file_lock
from llama.models import LedgerEntry, Overrides, Provenance, Show
from llama.taperssection import Allowlist, display_label
from llama.workspace import ShowWorkspace, read_json, read_model, read_overrides


ARCHIVE_URL = "https://archive.org/details/{identifier}"


class CatalogError(LlamaError):
    """Resolution failure; matches lists the candidates (empty = no match).

    The candidate list is exposed to the CLI error boundary as `details`.
    """

    def __init__(self, message: str, matches: list[str] | None = None):
        super().__init__(message, details=matches)
        self.matches = matches or []


@dataclass
class CatalogEntry:
    slug: str
    ws: ShowWorkspace
    state: str
    flags: list[str] = field(default_factory=list)
    provenance: Provenance | None = None
    artist: str = ""
    date: str = ""
    overrides: Overrides = field(default_factory=Overrides)
    awaiting_fix: bool = False            # an unreadable campaign.json counts as awaiting


# (artifact attribute, depth, state name) from shallowest to deepest.
_STAGES = [
    ("selection", 1, "selected"),
    ("show", 2, "gathered"),
    ("research", 3, "researched"),
    ("vetting", 4, "vetted"),
    ("briefing_json", 5, "briefed"),
]


@dataclass
class ConsideredRecording:
    identifier: str
    score: float
    lineage: str
    kept_tracks: int


@dataclass
class RecordingInfo:
    identifier: str                       # the chosen recording
    url: str                              # ARCHIVE_URL filled in
    considered: list[ConsideredRecording]  # scores keys minus chosen, score desc


def recording_info(ws: ShowWorkspace) -> RecordingInfo | None:
    """Archive URL + considered-recordings extraction from selection.json
    (spec §10). None when selection.json is absent; never writes."""
    if not ws.selection.exists():
        return None
    data = read_json(ws.selection)
    chosen = data["identifier"]
    scores = data.get("scores", {})
    considered = [
        ConsideredRecording(
            identifier=ident,
            score=info.get("score", 0.0),
            lineage=info.get("lineage", ""),
            kept_tracks=info.get("kept_tracks", 0),
        )
        for ident, info in scores.items()
        if ident != chosen
    ]
    considered.sort(key=lambda c: c.score, reverse=True)
    return RecordingInfo(identifier=chosen,
                         url=ARCHIVE_URL.format(identifier=chosen),
                         considered=considered)


def _performance_id(ws: ShowWorkspace) -> str | None:
    if ws.provenance.exists():
        return read_model(ws.provenance, Provenance).performance_id
    if ws.show.exists():
        return read_model(ws.show, Show).performance_id
    return None


def library_performance_ids(root: Path) -> set[str]:
    """Performance ids of every show currently on disk, any state. The library
    half of dedup memory: what you have is never re-offered (spec §9)."""
    shows_dir = root / "shows"
    if not shows_dir.is_dir():
        return set()
    out = set()
    for d in sorted(shows_dir.iterdir()):
        if d.is_dir():
            pid = _performance_id(ShowWorkspace(d))
            if pid:
                out.add(pid)
    return out


def derive_state(ws: ShowWorkspace, delivered: set[str]) -> tuple[str, list[str]]:
    """(state, flags). held > delivered > packaged > ... > selected."""
    if ws.show.exists():
        show = read_model(ws.show, Show)
        if show.needs_review:
            return "held", show.review_flags
    pid = _performance_id(ws)
    if pid and pid in delivered:
        return "delivered", []
    if (ws.package_dir / "manifest.json").exists():
        return "packaged", []
    state = "selected"
    for attr, _, name in _STAGES:
        if getattr(ws, attr).exists():
            state = name
    return state, []


def deliver_refusals(ws: ShowWorkspace) -> list[str]:
    """Why deliver must refuse this show (empty = deliverable). Llama's whole
    deliver gate post-cut: packaged, not held for review, and every manifest
    track's audio file present on disk -- voice readiness (DJ script/audio/
    broadcast.m3u) moved to emcee and is no longer llama's concern. None of
    these three legs is overridable. Never raises."""
    manifest_path = ws.package_dir / "manifest.json"
    if not manifest_path.exists():
        return ["not packaged"]
    reasons: list[str] = []
    if ws.show.exists() and read_model(ws.show, Show).needs_review:
        reasons.append("held for review")
    manifest = read_json(manifest_path)
    tracks = manifest.get("tracks", [])
    missing = [t for t in tracks
               if not (ws.package_dir / "audio" / t["filename"]).exists()]
    if missing:
        reasons.append(f"{len(missing)} of {len(tracks)} audio files missing")
    return reasons


def needs_audio_download(ws: ShowWorkspace) -> bool:
    """True when `package` would have to download: no manifest, or any manifest
    track's file is missing from `package/audio/` (a purged delivered show).
    Never raises; an unreadable manifest counts as needing a download."""
    manifest_path = ws.package_dir / "manifest.json"
    if not manifest_path.exists():
        return True
    tracks = _tracks(manifest_path)
    if tracks is None:
        return True
    try:
        return any(not (ws.package_dir / "audio" / t["filename"]).exists() for t in tracks)
    except (KeyError, TypeError):
        return True


@dataclass
class PurgeResult:
    freed: int = 0               # bytes deleted (or that would be, on a dry run)
    skipped: str | None = None   # why nothing was deleted; None = purged
    warning: str | None = None   # a delete that failed partway


def human_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    raise AssertionError("unreachable")


_WINDOWS = os.name == "nt"


def _sync_fd(fd: int) -> None:
    """macOS fsync only reaches the drive cache; F_FULLFSYNC goes through it.
    Windows has no fcntl module at all, so fsync there."""
    try:
        import fcntl  # POSIX only
    except ImportError:
        fcntl = None

    if fcntl is not None and hasattr(fcntl, "F_FULLFSYNC"):
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    else:
        os.fsync(fd)


def _flush_to_disk(path: Path) -> None:
    """Force `path`'s data to stable storage before its only other copy is
    deleted. Raises OSError.

    Over SMB, F_FULLFSYNC becomes an SMB2 FLUSH, which the server refuses on
    a handle without write access: macOS's smbfs reports EACCES for a
    read-only fd (measured against the Synology share). So when the read-only
    open succeeds but its flush is refused, the flush is retried once on a
    write-only fd -- no O_CREAT, no O_TRUNC, nothing written. A refused open,
    or a file that cannot be opened for writing, still raises, and the purge
    deletes nothing.

    Windows refuses the same way: os.fsync there is FlushFileBuffers, which
    needs write access, and the CRT reports the refusal as EBADF (not
    PermissionError). Only on Windows does EBADF earn the retry; elsewhere it
    means a bad fd and raises."""
    fd = os.open(path, os.O_RDONLY)
    try:
        _sync_fd(fd)
        return
    except PermissionError:
        pass
    except OSError as exc:
        if not (_WINDOWS and exc.errno == errno.EBADF):
            raise
    finally:
        os.close(fd)
    fd = os.open(path, os.O_WRONLY)
    try:
        _sync_fd(fd)
    finally:
        os.close(fd)


def _tracks(manifest: Path) -> list | None:
    try:
        tracks = read_json(manifest)["tracks"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return tracks if isinstance(tracks, list) else None


def purge_package_audio(ws: ShowWorkspace, delivered: Path, *,
                        dry_run: bool = False) -> PurgeResult:
    """Delete every file in the show's `package/audio/` once `delivered` (the
    station copy of this package) is verified: its manifest lists the same
    tracks, and it holds each one at the same size, as a different file,
    flushed to disk. Any failed check deletes nothing. The audio is re-fetched
    by any `redo` (run_package downloads what is missing); nothing else in the
    show dir is touched. Never raises."""
    audio = ws.package_dir / "audio"
    manifest_path = ws.package_dir / "manifest.json"
    if not manifest_path.exists():
        return PurgeResult(skipped="not packaged")
    tracks = _tracks(manifest_path)
    try:
        names = [t["filename"] for t in tracks]
    except (KeyError, TypeError):
        return PurgeResult(skipped="manifest unreadable")
    try:
        files = [p for p in audio.iterdir() if p.is_file()] if audio.is_dir() else []
        if not files:
            return PurgeResult(skipped="already purged")
        if not names:
            return PurgeResult(skipped="manifest lists no tracks")
        if not delivered.is_dir():
            return PurgeResult(skipped="no station copy")
        station = _tracks(delivered / "manifest.json")
        if station is None:
            return PurgeResult(skipped="station manifest unreadable")
        if station != tracks:
            return PurgeResult(skipped="station copy is a different package version")
        for name in names:
            src, dst = audio / name, delivered / "audio" / name
            if not dst.is_file():
                return PurgeResult(skipped=f"{name} missing at destination")
            if src.exists():
                if os.path.samefile(src, dst):
                    return PurgeResult(skipped=f"{name} at destination is the library copy itself")
                if src.stat().st_size != dst.stat().st_size:
                    return PurgeResult(skipped=f"{name} differs in size at destination")
        sizes = {p: p.stat().st_size for p in files}
    except OSError as e:
        return PurgeResult(skipped=f"could not verify: {e}")
    if not dry_run:
        try:
            for name in names:
                _flush_to_disk(delivered / "audio" / name)
        except OSError as e:
            return PurgeResult(skipped=f"could not flush station copy: {e}")
    result = PurgeResult()
    for p, size in sizes.items():
        if not dry_run:
            try:
                p.unlink()
            except OSError as e:
                result.warning = f"could not delete {p.name}: {e}"
                return result
        result.freed += size
    return result


def iter_shows(root: Path, ledger: Ledger,
               allowlist: Allowlist | None = None) -> list[CatalogEntry]:
    delivered = {e.performance_id for e in ledger.entries() if e.status == "delivered"}
    entries = []
    shows_dir = root / "shows"
    for d in sorted(shows_dir.iterdir()) if shows_dir.is_dir() else []:
        if not d.is_dir():
            continue
        ws = ShowWorkspace(d)
        state, flags = derive_state(ws, delivered)
        prov = read_model(ws.provenance, Provenance) if ws.provenance.exists() else None
        artist, date = "", ""
        if ws.show.exists():
            show = read_model(ws.show, Show)
            artist, date = show.artist, show.date
        elif prov is not None:
            artist = display_label(allowlist, prov.candidate.collection)
            date = prov.candidate.date
        entries.append(CatalogEntry(slug=d.name, ws=ws, state=state, flags=flags,
                                    provenance=prov, artist=artist, date=date,
                                    overrides=read_overrides(ws),
                                    awaiting_fix=campaign.is_awaiting(ws)))
    return entries


def select_shows(entries: list[CatalogEntry], *, states: set[str] | None = None,
                 artist: str | None = None,
                 run: str | None = None,
                 profiles: set[str] | frozenset[str] | None = None,
                 awaiting_fix: bool = False) -> list[CatalogEntry]:
    out = list(entries)
    if awaiting_fix:
        out = [e for e in out if e.awaiting_fix]
    if states:
        out = [e for e in out if e.state in states]
    if artist:
        out = [e for e in out if artist.lower() in e.artist.lower()]
    if run:
        out = [e for e in out if e.provenance and e.provenance.run == run]
    if profiles:
        # Exact, like `run`: a substring would let `funk` pick up `funky`.
        # Several names OR together, like `states`.
        out = [e for e in out if e.provenance and e.provenance.profile in profiles]
    return out


def _resolve(name: str, candidates: list[str], kind: str) -> str:
    if name in candidates:
        return name
    hits = [c for c in candidates if name in c]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise CatalogError(f"no {kind} matches {name!r}", [])
    raise CatalogError(f"{name!r} is ambiguous", sorted(hits))


def resolve_show(root: Path, ledger: Ledger, name: str) -> CatalogEntry:
    p = Path(name).expanduser()
    if p.is_dir():  # an existing path is an exact match
        name = p.name
    entries = {e.slug: e for e in iter_shows(root, ledger)}
    return entries[_resolve(name, sorted(entries), "show")]


def resolve_run(root: Path, name: str) -> str:
    p = Path(name).expanduser()
    if p.is_dir():  # an existing path is an exact match
        name = p.name
    runs_dir = root / "runs"
    runs = sorted(d.name for d in runs_dir.iterdir() if d.is_dir()) if runs_dir.is_dir() else []
    return _resolve(name, runs, "run")


def remove_show(entry: CatalogEntry, ledger: Ledger, *,
                forget: bool = False, suppress: bool = False,
                allowlist: Allowlist | None = None) -> list[str]:
    """Delete a show dir and apply one of three history dispositions,
    returning the echo lines the CLI prints verbatim (spec §8.1).

    default: ledger untouched. forget: purges every ledger row for this
    performance id (re-eligible). suppress: appends a reversible `rejected`
    row (excluded from future gets until `llama unsuppress`). The ledger
    change (if any) happens before the rmtree so a failed disposition never
    leaves the show deleted with history in the wrong state."""
    if forget and suppress:
        raise LlamaError("cannot pass both --forget and --suppress")

    show_ws = entry.ws
    with file_lock(show_ws.lock):
        pid = _performance_id(show_ws)
        if pid is None and (forget or suppress):
            raise LlamaError(
                f"cannot resolve a performance id for {entry.slug}; history flags need one")

        if forget:
            n = ledger.remove(pid)
            history_line = f"forgot {n} history row(s): re-eligible"
        elif suppress:
            if show_ws.show.exists():
                show = read_model(show_ws.show, Show)
                artist, date, venue = show.artist, show.date, show.venue
            else:
                candidate = read_model(show_ws.provenance, Provenance).candidate
                artist = display_label(allowlist, candidate.collection)
                date, venue = candidate.date, candidate.venue
            ledger.record(LedgerEntry(
                performance_id=pid, artist=artist, date=date, venue=venue,
                status="rejected", run="manual",
                recorded_at=datetime.now(timezone.utc).isoformat(),
            ))
            history_line = f"suppressed: will not be offered again (undo: llama unsuppress {pid})"
        else:
            rows = [e for e in ledger.entries() if pid is not None and e.performance_id == pid]
            if rows:
                statuses = ", ".join(sorted({r.status for r in rows}))
                history_line = f"history kept ({statuses}): stays excluded from future gets"
            else:
                history_line = "no history rows; this show can be re-offered"

        shutil.rmtree(show_ws.dir)
    return [f"removed shows/{entry.slug}", history_line]
