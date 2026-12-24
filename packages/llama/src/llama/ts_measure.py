"""Pure helpers for taperssection shows: age-adjusted download measure and
the title-derived venue fallback. No I/O."""
from __future__ import annotations

import re
from datetime import date
from typing import NamedTuple

NO_EVIDENCE_AGE_DAYS = 75
FRESH_UPLOAD_DAYS = 60   # an upload within this many days after the gig is "fresh"
FRESH_EARLY_DAYS = 7     # ...or up to this many days before it (date typos)
MIN_FRESH_COHORT = 30    # below this the fresh cohort is too small to rank within

_DATE_PART = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _parse_date(s: str | None) -> date | None:
    if not isinstance(s, str):
        return None
    m = _DATE_PART.match(s.strip())
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def rate(downloads: int | None, addeddate: str | None, today: date) -> float | None:
    """Downloads per day since addeddate; None when there is no evidence:
    addeddate missing/unparseable/future, or the item is under 75 days old
    (archive.org's counter lags). A missing download count on an
    evidence-bearing item is zero."""
    added = _parse_date(addeddate)
    if added is None:
        return None
    age = (today - added).days
    if age < NO_EVIDENCE_AGE_DAYS:
        return None
    return (downloads or 0) / age


def show_rate(items: list[dict], today: date) -> float | None:
    rates = [r for it in items
             if (r := rate(it.get("downloads"), it.get("addeddate"), today)) is not None]
    return max(rates) if rates else None


def percentile(value: float, population: list[float]) -> float | None:
    """Share (0-100) of the population at or below value."""
    if not population:
        return None
    return 100.0 * sum(1 for p in population if p <= value) / len(population)


def catalogue_rates(items_by_date: dict[str, list[dict]], today: date) -> list[float]:
    out = []
    for items in items_by_date.values():
        r = show_rate(items, today)
        if r is not None:
            out.append(r)
    return out


def is_fresh_show(show_date: str, items: list[dict]) -> bool:
    """True when any recording was added from FRESH_EARLY_DAYS before to
    FRESH_UPLOAD_DAYS after the show date. Independent of rate age."""
    played = _parse_date(show_date)
    if played is None:
        return False
    for it in items:
        added = _parse_date(it.get("addeddate"))
        if added is not None and -FRESH_EARLY_DAYS <= (added - played).days <= FRESH_UPLOAD_DAYS:
            return True
    return False


class Populations(NamedTuple):
    all: list[float]
    fresh: list[float]
    other: list[float]
    split: bool


def cohort_populations(items_by_date: dict[str, list[dict]], today: date) -> Populations:
    """Show rates for the whole catalogue and split by fresh-upload cohort.
    `split` is true only when the fresh cohort is big enough to rank within."""
    all_, fresh, other = [], [], []
    for show_date, items in items_by_date.items():
        r = show_rate(items, today)
        if r is None:
            continue
        all_.append(r)
        (fresh if is_fresh_show(show_date, items) else other).append(r)
    return Populations(all_, fresh, other, len(fresh) >= MIN_FRESH_COHORT)


def show_percentile(show_date: str, items: list[dict], pops: Populations,
                    today: date) -> float | None:
    """Percentile of the show's rate within its own cohort (whole catalogue
    when the fresh cohort is too small to split)."""
    r = show_rate(items, today)
    if r is None:
        return None
    if not pops.split:
        return percentile(r, pops.all)
    return percentile(r, pops.fresh if is_fresh_show(show_date, items) else pops.other)


# --- title venue ---

_DATEISH = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|^\d+$")
_NOT_VENUE = re.compile(r"^(?:(?:set|disc|cd|d)\s*\d+|e\d*|encore|partial|early|late|soundcheck)\b", re.I)
_LIVE_AT = re.compile(r"\blive\s+at\s+(?P<v>.+?)\s+on\s+\S", re.I)
_AT_SIGN = re.compile(r"@\s*(?P<rest>\S.*)$")


_PLACEHOLDER = re.compile(r"^(?:unknown|demo)", re.I)
_BITRATE = re.compile(r"^\d|\d+/\d+|\d{4,}")
_TRAILING_TAG = re.compile(r"\s*\[[^\]]*\]\s*$")


def _clean(s: str | None, *, city: bool = False) -> str | None:
    s = (s or "").strip(" \t-,")
    if city:
        s = _TRAILING_TAG.sub("", s).strip(" \t-,")
    elif _PLACEHOLDER.match(s):
        return None
    if not s or _DATEISH.search(s) or _NOT_VENUE.match(s):
        return None
    return s


def parse_title_venue(title: str) -> tuple[str | None, str | None]:
    """(venue, city) from an item title, or (None, None)."""
    if not title:
        return None, None
    parts = [p.strip() for p in title.split(" - ")]
    if len(parts) >= 3 and _DATEISH.fullmatch(parts[1]):
        venue = _clean(parts[2])
        if venue:
            return venue, _clean(", ".join(parts[3:]), city=True) if len(parts) > 3 else None
        return None, None
    m = _LIVE_AT.search(title)
    if m:
        v, _, c = m["v"].partition(",")
        venue = _clean(v)
        return (venue, _clean(c, city=True)) if venue else (None, None)
    m = _AT_SIGN.search(title)
    if m:
        segs = [x.strip() for x in m["rest"].split(" - ")]
        if len(segs) >= 2:  # "@ venue - city, ST - mic chain": stop at the second segment
            venue, city = _clean(segs[0]), _clean(segs[1], city=True)
        else:
            v, _, c = segs[0].partition(",")
            venue, city = _clean(v), _clean(c, city=True)
        if venue and not _BITRATE.search(venue):
            return venue, city
    return None, None
