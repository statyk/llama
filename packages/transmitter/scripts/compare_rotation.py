#!/usr/bin/env python3
"""Compare the scheduler's picks before and after a rules or clock change.

`project` continues a COPY of the live plan and history for some weeks, writes the
shows it chose and counts them; run it once per version of the code (PYTHONPATH) and
per clock. `check` counts real airings with the same counter.

    python compare_rotation.py project --root /Volumes/lma-radio/delivered --library delivered \\
        --workspace COPY --clock COPY/clock.toml --profiles emcee-status.json --out a.json
    python compare_rotation.py check --aired aired.jsonl --since 2026-12-01 --clock clock.toml \\
        --profiles emcee-status.json --root ... --scan-cache ...

Figures come from the chosen shows alone, never from recorded bends: a bend is recorded
only when an option that kept the rule was on offer. It runs on code from before and after
the 2026-12-31 rules, so it uses only what both have and imports nothing from
`transmitter.rules`. READ-ONLY toward the library, and it refuses the live workspace.
Interstitials are left out (a few seconds a break, the same in every run)."""

import argparse
import importlib.util
import inspect
import json
import statistics
import sys
import time
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import transmitter
from transmitter import aacenc, grid, history
from transmitter.clock import ClockConfig, load_clock, occurrences
from transmitter.grid import iso_to_us
from transmitter.planner import read_plan
from transmitter.scheduler import SchedulerInput, project
from transmitter.workspace import Workspace, load_epoch

WINDOW_US = 18 * 3_600_000_000
DAY_US = 86_400_000_000
SINGLE_ARTIST = "Grateful Dead"       # its own blocks can't avoid it: left out of the return counts
GAP_SECONDS, PAUSE_SECONDS = 2.0, 0.75                # config defaults, and hugo's
LIVE_ROOT = Path.home() / ".transmitter"


def _neighbors(clock: ClockConfig, lo_us: int, hi_us: int) -> dict[tuple[str, str], set[str]]:
    """Each occurrence's neighbors' profiles, from the sorted schedule."""
    occ = sorted(occurrences(clock, lo_us - 9 * DAY_US, hi_us + 9 * DAY_US), key=lambda o: o.nominal_us)
    return {o.key: set(a.block.profiles) | set(b.block.profiles) for a, o, b in zip(occ, occ[1:], occ[2:])}


def count_shows(shows: list[dict], clock: ClockConfig, prior: list[dict]) -> dict:
    """The comparison's figures over `shows`; `prior` is earlier history, which counts
    against them but is not itself counted."""
    tz = ZoneInfo(clock.timezone)
    variety = {b.name for b in clock.block if not b.profiles}
    times = [iso_to_us(s["nominal_start"]) for s in shows]
    near = _neighbors(clock, min(times), max(times)) if times else {}

    def day(us):
        return datetime.fromtimestamp(us / 1e6, tz).date()

    last_artist: dict[str, int] = {}
    aired: set[str] = set()
    for s in sorted(prior, key=lambda s: s["start_us"]):
        aired.add(s["slug"])
        if s["artist"]:
            last_artist[s["artist"]] = s["start_us"]
    returns = midnight = adjacent = 0
    repeats: Counter = Counter()
    blocks: dict[tuple[str, str], list] = defaultdict(list)
    for s in sorted(shows, key=lambda s: s["start_us"]):
        us, artist = s["start_us"], s["artist"]
        was = last_artist.get(artist) if artist else None
        if was is not None and us - was < WINDOW_US and artist != SINGLE_ARTIST:
            returns += 1
            midnight += day(us) != day(was)
        if artist:
            last_artist[artist] = us
        if s["slug"] in aired:
            repeats[s["profile"] or "?"] += 1
        aired.add(s["slug"])
        if s["block"] in variety:
            key = (s["block"], s["nominal_start"])
            blocks[key].append(s["profile"])
            adjacent += s["profile"] in near.get(key, ())
    known = [[p for p in ps if p] for ps in blocks.values()]
    return {
        "shows": len(shows), "artist_returns_under_18h": returns, "artist_returns_across_midnight": midnight,
        "variety_blocks": len(blocks), "variety_shows": sum(map(len, blocks.values())),
        "adjacent_profile_shows": adjacent,
        "variety_blocks_repeating_profile": sum(len(set(ps)) < len(ps) for ps in known),
        "missed_starts": sum(s["miss"] is True for s in shows),
        "fill_minutes": round(sum(s["frames"] for s in shows if s["fill"]) * grid.FRAME_SAMPLES
                              / grid.SAMPLE_RATE / 60, 1),
        "repeats": sum(repeats.values()), "repeats_by_profile": dict(sorted(repeats.items())),
    }


def with_profiles(pool: list, profiles: dict[str, str]) -> list:
    """`pool` with each show's profile as emcee would voice it now: a package not yet voiced
    still records the profile llama delivered it with."""
    return [replace(p, show=replace(p.show, meta={**p.show.meta, "voiced_profile": profiles[p.slug]}))
            if p.slug in profiles else p for p in pool]


def workspace_copy(path: Path) -> Workspace:
    if path.expanduser().resolve() == LIVE_ROOT.resolve():
        raise SystemExit("error: --workspace must be a copy, not the live workspace")
    return Workspace(path)


def _history_shows(ws: Workspace, epoch, library: dict) -> list[dict]:
    """Aired and planned shows, once each, as count_shows reads them."""
    out: dict[tuple, dict] = {}
    for r in [*history.load_aired(ws), *read_plan(ws.plan_path)]:
        if r.kind != "show":
            continue
        start = iso_to_us(r.start) if hasattr(r, "start") else epoch.epoch_us + grid.frame_to_us(r.start_frame)
        out.setdefault((getattr(r, "epoch_id", epoch.epoch_id), r.start_frame), _show(r, start, library))
    return list(out.values())


def _show(r, start_us: int, library: dict) -> dict:
    slug = r.package or r.slug
    p = library.get(slug)
    return {"slug": slug, "start_us": start_us, "frames": r.end_frame - r.start_frame,
            "artist": p.artist if p else None, "year": p.year if p else None, "profile": p.profile if p else None,
            "block": r.block, "nominal_start": r.nominal_start, "miss": r.miss, "fill": r.fill}


def run_projection(pool: list, library: list, clock: ClockConfig, ws: Workspace, *, weeks: int, seed: int) -> dict:
    """The plan in `ws` continued for `weeks` from `pool`; `library` (every delivered show)
    names the artists of history, eligible today or not."""
    epoch = load_epoch(ws)
    rows = read_plan(ws.plan_path)
    aired = history.load_aired(ws)
    by_slug = {p.slug: p for p in [*library, *pool]}

    def meta_of(package):
        p = by_slug.get(package)
        return (p.artist, p.date) if p else (None, None)

    args = [aired, rows, epoch]
    if "tz" in inspect.signature(history.recency).parameters:          # code from before the 18 h window
        args.append(clock.timezone)
    gap = grid.gap_frames(GAP_SECONDS)
    start = rows[-1].end_frame + gap
    inp = SchedulerInput(rows=tuple(rows), start_frame=start, run_start=False, pool=pool, clock=clock,
                         rec=history.recency(*args, meta_of), epoch_us=epoch.epoch_us, gap_frames=gap, seed=seed)
    until = start + grid.frames_ceil(grid.samples_for_seconds(weeks * 7 * 86_400))
    t0 = time.monotonic()
    pieces = project(inp, until_frame=until)
    whole = time.monotonic() - t0
    steps = []
    for _ in range(5):                                                 # what the live planner does per piece
        t0 = time.monotonic()
        project(inp)
        steps.append(time.monotonic() - t0)
    shows = [{"slug": p.piece.slug, "start_us": epoch.epoch_us + grid.frame_to_us(p.start_frame),
              "frames": p.piece.frames, "artist": p.piece.artist, "year": p.piece.year, "profile": p.piece.profile,
              "block": p.block, "nominal_start": p.nominal_start, "miss": p.miss, "fill": p.fill}
             for p in pieces if p.role == "show" and p.start_frame < until]
    prior = _history_shows(ws, epoch, by_slug)
    heard = {s["slug"] for s in [*prior, *shows]}
    return {"code": transmitter.__file__, "weeks": weeks, "seed": seed, "pool": len(pool),
            "project_seconds": round(whole, 2), "step_seconds": round(statistics.median(steps), 3),
            "counts": count_shows(shows, clock, prior),
            "never_aired_left": dict(sorted(Counter(p.profile or "?" for p in pool
                                                    if p.kind == "show" and p.slug not in heard).items())),
            "shows": shows}


def _load_pool(root: Path, library: str, cache: Path | None) -> list:
    spec = importlib.util.spec_from_file_location("measure_scheduler", Path(__file__).with_name("measure_scheduler.py"))
    ms = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ms)
    return ms.load_pool(root, library, pause_samples=grid.samples_for_seconds(PAUSE_SECONDS),
                        extra=aacenc.extra_frames(), scan_cache=cache)


def _profiles(path: Path) -> dict[str, str]:
    """slug -> profile from `emcee status --json`."""
    data = json.loads(path.read_text())
    rows = data if isinstance(data, list) else next(v for v in data.values() if isinstance(v, list))
    return {r["slug"]: r["profile"] for r in rows if r.get("profile")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    pr, ck = sub.add_parser("project"), sub.add_parser("check")
    for q in (pr, ck):
        q.add_argument("--root", type=Path, required=True, help="the station library")
        q.add_argument("--clock", type=Path, required=True)
        q.add_argument("--profiles", type=Path, required=True, help="`emcee status --json` output")
        q.add_argument("--cache-dir", type=Path, default=None, help="where scan-<library>.pickle are kept")
    pr.add_argument("--library", choices=("eligible", "delivered"), default="eligible")
    pr.add_argument("--workspace", type=Path, required=True, help="a copy of aired.jsonl, plan.jsonl, epoch.json")
    pr.add_argument("--weeks", type=int, default=8)
    pr.add_argument("--seed", type=int, default=0)
    pr.add_argument("--out", type=Path, required=True)
    ck.add_argument("--aired", type=Path, required=True)
    ck.add_argument("--since", required=True, help="count airings whose start sorts after this UTC text")
    a = ap.parse_args(argv)
    clock, profiles = load_clock(a.clock), _profiles(a.profiles)

    def pool_of(library):
        cache = a.cache_dir / f"scan-{library}.pickle" if a.cache_dir else None
        return with_profiles(_load_pool(a.root, library, cache), profiles)

    everything = pool_of("delivered")
    if a.mode == "check":
        library = {p.slug: p for p in everything}
        prior, shows = [], []
        for line in a.aired.read_text().splitlines():
            r = history.AiredRow.from_json(json.loads(line))
            if r.kind == "show":
                (shows if r.start > a.since else prior).append(_show(r, iso_to_us(r.start), library))
        shows = [s for s in shows if s["block"]]
        print(json.dumps(count_shows(shows, clock, prior), indent=1))
        return 0
    ws = workspace_copy(a.workspace)
    res = run_projection(everything if a.library == "delivered" else pool_of("eligible"), everything, clock, ws,
                         weeks=a.weeks, seed=a.seed)
    res.update(library=a.library, clock_file=str(a.clock))
    a.out.write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps({k: v for k, v in res.items() if k != "shows"}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
