"""Deterministic normalization of DJ-script text on the way into the TTS.

Applied ONLY to the string handed to speech.synthesize() — never to the
human-readable dj-notes.md / dj-notes.json. Two stages: expand symbols the
backends mis-voice (a literal '>' segue is otherwise read "greater than"),
then apply a curated pronunciation lexicon that respells names so the backend
says them right (e.g. Sugaree -> Shugaree). See
docs/superpowers/specs/2026-07-25-dj-script-speech-quality-design.md.
"""
import csv
import logging
import re
from importlib import resources
from pathlib import Path

log = logging.getLogger(__name__)

# Symbols that plausibly appear in DJ prose and that the TTS mis-voices.
# Ordered literal substitutions; deliberately small (numerals/years are left
# alone — the backends handle those acceptably).
_SYMBOL_REPLACEMENTS = [
    (">", " into "),
    ("&", " and "),
    ("%", " percent "),
]
# Setlist markup a scriptwriter can copy out of a track title: taper footnote
# marks ("Loose Lucy *", "Earth Day Rap ^,") and the encore prefix
# ("E: Samson and Delilah"). Voiced, they come out as "times", "asterisk" or
# noise. A trailing mark goes with the space before it, so "Rap ^," becomes
# "Rap,"; a mark glued to the front of a word ("*really*") goes alone, so the
# words stay apart. "E:" is dropped only before a capitalized word on the same
# line, so "the key of E: bright" and a paragraph break after "E:" survive.
# The prompt also asks the model to drop "#" and "+" marks; this backstop
# leaves them, since in prose they are "number" and "plus".
_TRAILING_MARKS = re.compile(r"[ \t]*[*^\u2020\u2021]+(?!\w)")
_LEADING_MARKS = re.compile(r"[*^\u2020\u2021]+")
_ENCORE_PREFIX = re.compile(r"(?<!\w)E:[ \t]+(?=[A-Z])")
_MULTISPACE = re.compile(r"[ \t]{2,}")
# What follows a name whose own period also ends the sentence: optional closing
# quotes or brackets, then the end of the text, a paragraph break, or a
# capitalized word (group 1, checked with isupper so accents count).
_AFTER_FULL_STOP = re.compile(
    r"[\"'\u201d\u2019)\]]*(?:\s*\Z|[ \t\r]*\n[ \t\r]*\n|\s+[\"'\u201c\u2018(\[]*(\w))")


class Lexicon:
    """Written-form -> spoken-form respellings, matched case-insensitively on
    whole words/phrases. Respelling is spoken-only, so case of the replacement
    is irrelevant; the value is substituted verbatim.

    One exception: a written form ending in a period ("moe.") may also end the
    sentence, and dropping its period there runs two sentences together. When
    the respelling ends in a letter or digit and the text reads as a sentence
    end (`_AFTER_FULL_STOP`), the period is kept. A capital letter is the only
    mid-paragraph evidence, so "the moe. Halloween show" gets a stray stop, and
    an abbreviation that usually precedes a name mostly guesses wrong ("St.,Saint" gives "Saint. Louis"): write such an entry as the whole
    phrase ("St. Louis,Saint Louis"), which the rule never touches.
    """

    def __init__(self, entries: dict[str, str]):
        self._entries = {w: s for w, s in entries.items() if w.strip()}
        self._lower = {w.lower(): s for w, s in self._entries.items()}
        self._pattern = self._compile(self._entries)

    @staticmethod
    def _compile(entries: dict[str, str]) -> "re.Pattern | None":
        if not entries:
            return None
        # Longest first so "Help on the Way" wins over a bare "Way".
        keys = sorted(entries, key=len, reverse=True)
        alt = "|".join(re.escape(k) for k in keys)
        # (?<!\w)...(?!\w) is a word boundary that also works for multi-word
        # phrases (\b would fail at internal spaces).
        return re.compile(rf"(?<!\w)(?:{alt})(?!\w)", re.IGNORECASE)

    @classmethod
    def empty(cls) -> "Lexicon":
        return cls({})

    def apply(self, text: str) -> str:
        if self._pattern is None:
            return text
        return self._pattern.sub(self._respell, text)

    def _respell(self, m: "re.Match[str]") -> str:
        spoken = self._lower[m.group(0).lower()]
        if m.group(0).endswith(".") and spoken[-1:].isalnum():
            after = _AFTER_FULL_STOP.match(m.string, m.end())
            if after and (after.group(1) is None or after.group(1).isupper()):
                return spoken + "."
        return spoken


def normalize_for_speech(text: str, lexicon: Lexicon) -> str:
    """Expand mis-voiced symbols, apply the pronunciation lexicon, tidy spaces.
    Identity on clean prose with an empty lexicon."""
    text = _TRAILING_MARKS.sub("", text)
    text = _LEADING_MARKS.sub("", text)
    text = _ENCORE_PREFIX.sub("", text)
    for symbol, replacement in _SYMBOL_REPLACEMENTS:
        text = text.replace(symbol, replacement)
    text = lexicon.apply(text)
    return _MULTISPACE.sub(" ", text).strip()


def _merge_rows(entries: dict[str, str], f) -> None:
    """Merge written,spoken rows from an open CSV file into entries in place.
    Later files override earlier ones; blank/short rows are skipped."""
    for row in csv.DictReader(f):
        written = (row.get("written") or "").strip()
        spoken = (row.get("spoken") or "").strip()
        if written and spoken:
            entries[written] = spoken


def load_lexicon(root: Path | None = None) -> Lexicon:
    """The pronunciation lexicon: the baked-in seed
    (emcee.data/pronunciations.csv) plus, if present, a workspace overlay at
    <root>/pronunciations.csv whose entries add to and override the seed.
    Malformed or unreadable sources are warned about and skipped — loading the
    lexicon must never raise (mirrors jerrybase._load)."""
    entries: dict[str, str] = {}
    try:
        with resources.files("emcee.data").joinpath("pronunciations.csv").open(
                "r", encoding="utf-8", newline="") as f:
            _merge_rows(entries, f)
    except Exception as err:  # noqa: BLE001 - a bad seed must not break packaging
        log.warning("pronunciations: could not load baked-in seed: %s", err)
    if root is not None:
        overlay = root / "pronunciations.csv"
        if overlay.exists():
            try:
                with overlay.open("r", encoding="utf-8", newline="") as f:
                    _merge_rows(entries, f)
            except Exception as err:  # noqa: BLE001 - a bad overlay is ignorable
                log.warning("pronunciations: ignoring malformed overlay %s: %s",
                            overlay, err)
    return Lexicon(entries)
