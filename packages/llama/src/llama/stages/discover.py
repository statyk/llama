import logging
from dataclasses import dataclass, field
from pathlib import Path

from llama.artist_index import (filter_artists, find_matching_artists, find_similar_artists,
                                   load_or_build)
from llama.errors import LlamaError
from llama.ia_client import IAError
from llama.models import Criteria
from llama.taperssection import Allowlist, display_label, is_synthetic
from llama.workspace import RunWorkspace, read_json, should_run, write_artifact

log = logging.getLogger("llama")


def _compose_query(criteria: Criteria) -> str:
    # criteria.query is always the verbatim request; appending interpret's
    # soft_preferences paraphrase of the same request added nothing and
    # diluted exclusions ("not blues-rock" doesn't survive paraphrase).
    # Only the era bounds are structured signal worth adding.
    parts = [criteria.query]
    if criteria.date_from or criteria.date_to:
        parts.append(f"Era: {criteria.date_from or 'any'} to {criteria.date_to or 'any'}")
    return "\n".join(parts)


def run_discover(
    ws: RunWorkspace,
    provider,
    ia,
    criteria: Criteria,
    *,
    cache_dir: Path,
    min_recordings: int = 25,
    min_downloads: int = 50000,
    max_artists: int = 20,  # same budget as `llama artists`: test-drives must preview the real slate
    force: bool = False,
    allowlist: Allowlist | None = None,
) -> list[dict]:
    if not should_run(ws.artists, force):
        return read_json(ws.artists)
    pool = filter_artists(load_or_build(ia, cache_dir, allowlist=allowlist), min_recordings, min_downloads)
    matched = find_matching_artists(provider, pool, _compose_query(criteria),
                                    max_results=max_artists)
    result = [{"identifier": a["identifier"], "title": a["title"]} for a in matched]
    where = "" if any(is_synthetic(a["identifier"]) for a in result) else " on the LMA"
    log.info("discover: %d artists matched%s", len(result), where)
    write_artifact(ws.artists, result)
    return result


@dataclass
class RosterResult:
    rows: list[dict]                 # {identifier, title, source}
    discovered: bool                 # discover LLM call ran or its artifact was reused
    excluded: list[str] = field(default_factory=list)          # excludes found in the unfiltered index
    unknown_excludes: list[str] = field(default_factory=list)  # excludes matching no index row
    excluded_titles: list[str] = field(default_factory=list)   # titles of `excluded`, same order


def _exclude_report(index: list[dict], exclude: list[str]) -> tuple[list[str], list[str], list[str]]:
    by_id = {a["identifier"]: a for a in index}
    found = [e for e in exclude if e in by_id]
    unknown = [e for e in exclude if e not in by_id]
    for u in unknown:
        log.warning("exclude: unknown identifier %s", u)
    return found, unknown, [by_id[e].get("title") or e for e in found]


def build_roster(
    ws: RunWorkspace,
    providers: dict,
    ia,
    criteria: Criteria,
    *,
    cache_dir: Path,
    min_recordings: int,
    min_downloads: int,
    max_artists: int,
    force: bool = False,
    allowlist: Allowlist | None = None,
) -> RosterResult | None:
    """The run's artist roster, or None when there is none (single-artist /
    collection path). Branch order: fixed_roster, then discover preconditions,
    then artifact reuse, then discover. The first two are deterministic, never
    reuse ws.artists and always rewrite it."""
    pins = list(criteria.artists)
    exclude = list(criteria.exclude_artists)
    pin_rows = [{"identifier": a, "title": display_label(allowlist, a), "source": "pinned"}
                for a in pins]
    index: list[dict] | None = None

    def get_index() -> list[dict]:
        nonlocal index
        if index is None:
            index = load_or_build(ia, cache_dir, allowlist=allowlist)
        return index

    def report() -> tuple[list[str], list[str], list[str]]:
        return _exclude_report(get_index(), exclude) if exclude else ([], [], [])

    can_discover = (criteria.collection is None and criteria.artist is None
                    and bool(criteria.soft_preferences))
    if criteria.fixed_roster or not can_discover:
        if criteria.similar_to_pinned and not criteria.fixed_roster:
            log.info("similar_to_pinned: skipped, discover did not run")
        if not pins:
            return None
        try:
            found, unknown, titles = report()
        except (IAError, LlamaError) as exc:
            # Pins can never be excluded, so the report is cosmetic on this
            # path; an index outage must not fail a run that needs no index.
            log.warning("exclude report skipped: artist index unavailable (%s)", exc)
            found, unknown, titles = [], [], []
        write_artifact(ws.artists, pin_rows)
        return RosterResult(rows=pin_rows, discovered=False, excluded=found,
                            unknown_excludes=unknown, excluded_titles=titles)

    if not should_run(ws.artists, force):
        rows = [{**r, "source": r.get("source") or "matched"} for r in read_json(ws.artists)]
        found, unknown, titles = report()
        return RosterResult(rows=rows, discovered=True, excluded=found,
                            unknown_excludes=unknown, excluded_titles=titles)

    found, unknown, titles = report()
    excluded_set = set(exclude)
    pin_set = set(pins)
    by_id = {a["identifier"]: a for a in get_index()}
    pin_rows = [{**r, "title": (by_id.get(r["identifier"]) or {}).get("title") or r["title"]}
                for r in pin_rows]
    pool = [a for a in filter_artists(get_index(), min_recordings, min_downloads)
            if a["identifier"] not in excluded_set and a["identifier"] not in pin_set]
    matched = find_matching_artists(providers["find_artists"], pool, _compose_query(criteria),
                                    max_results=max_artists)
    matched_rows = [{"identifier": a["identifier"], "title": a["title"], "source": "matched"}
                    for a in matched]
    similar_rows: list[dict] = []
    if criteria.similar_to_pinned:
        matched_ids = {a["identifier"] for a in matched}
        seeds = [by_id.get(p) or {"identifier": p, "title": display_label(allowlist, p)}
                 for p in pins]
        seed_pool = [a for a in pool if a["identifier"] not in matched_ids]
        similar = find_similar_artists(
            providers["find_similar_artists"], seed_pool, seeds, _compose_query(criteria),
            max_results=min(criteria.similar_limit, 3 * len(pins)))
        similar_rows = [{"identifier": a["identifier"], "title": a["title"], "source": "similar"}
                        for a in similar]
    rows: list[dict] = []
    seen: set[str] = set()
    for r in matched_rows + similar_rows + pin_rows:
        if r["identifier"] in seen or r["identifier"] in excluded_set:
            continue
        seen.add(r["identifier"])
        rows.append(r)
    where = "" if any(is_synthetic(a["identifier"]) for a in matched_rows) else " on the LMA"
    log.info("discover: %d artists matched%s", len(matched_rows), where)
    write_artifact(ws.artists, rows)
    return RosterResult(rows=rows, discovered=True, excluded=found,
                        unknown_excludes=unknown, excluded_titles=titles)
