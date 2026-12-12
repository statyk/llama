from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_serializer, model_validator


class SetlistConstraint(BaseModel):
    sequence: list[str]  # song names that must appear consecutively, in order


class Criteria(BaseModel):
    query: str
    collection: str | None = None
    artist: str | None = None
    date_from: str | None = None  # YYYY-MM-DD
    date_to: str | None = None
    setlist_constraints: list[SetlistConstraint] = Field(default_factory=list)
    soft_preferences: str | None = None
    min_avg_rating: float = 3.5
    min_reviews: int = 3
    count: int = 1
    # Max share of a multi-artist shortlist/auto-pick one artist may hold
    # (ceil(n * cap) slots) while other artists still have candidates.
    # 1.0 = pure best-first; at or below 1/n = one-per-artist round-robin.
    artist_cap: float = Field(default=1 / 3, gt=0, le=1)
    # Max share of the shortlist/auto-pick one YEAR may hold, same semantics
    # as artist_cap. 1.0 (default) = off: scores alone decide the year mix.
    # Set it (e.g. 0.25, or <=1/count for strict rotation) for an era tour.
    # On multi-artist runs the year cap applies within each artist's own slots.
    year_cap: float = Field(default=1.0, gt=0, le=1)
    # Quality floor on the LLM review score (0-10): scored shows below it
    # never reach the shortlist, so a drying-up profile comes back short and
    # says so instead of quietly shipping mediocre shows.
    min_quality_score: float = Field(default=6.0, ge=0, le=10)
    # Pinned artist roster (LMA collection identifiers). Additive: the pins are
    # unioned with whatever the LLM matcher finds, unless fixed_roster, which
    # skips the matcher and searches exactly these.
    artists: list[str] = Field(default_factory=list)
    # Artists never to include (LMA collection identifiers); must not overlap
    # the pinned `artists`.
    exclude_artists: list[str] = Field(default_factory=list)
    # True = the pinned `artists` are the whole roster (requires pins).
    fixed_roster: bool = False
    # True = add artists similar to the pinned ones (requires pins; not
    # compatible with fixed_roster).
    similar_to_pinned: bool = False
    similar_limit: int = Field(default=6, ge=1, le=20)
    # Profile that produced this session's criteria. None for one-off runs
    # (`llama get "query"`). Stamped by `llama get --profile` and read back
    # by `_execute` into `Provenance.profile` and `manifest.source.profile` -
    # the field the whole llama->emcee handoff rides on: emcee's `[assign]`
    # maps it to a presenter/title.
    profile: str | None = None

    @model_validator(mode="after")
    def _check_roster(self) -> "Criteria":
        for field in ("artists", "exclude_artists"):
            seen: set[str] = set()
            for a in getattr(self, field):
                if a in seen:
                    raise ValueError(f"{field} lists {a!r} more than once")
                seen.add(a)
        both = [a for a in self.artists if a in set(self.exclude_artists)]
        if both:
            raise ValueError(
                f"artists {both!r} are also in exclude_artists; "
                "a pinned artist cannot be excluded")
        if self.fixed_roster and not self.artists:
            raise ValueError("fixed_roster requires pinned artists (artists is empty)")
        if self.similar_to_pinned and self.fixed_roster:
            raise ValueError("similar_to_pinned cannot be combined with fixed_roster")
        if self.similar_to_pinned and not self.artists:
            raise ValueError("similar_to_pinned requires pinned artists (artists is empty)")
        return self


class RecordingSummary(BaseModel):
    identifier: str
    title: str = ""
    date: str | None = None
    venue: str | None = None
    coverage: str | None = None
    avg_rating: float | None = None
    num_reviews: int = 0
    downloads: int = 0
    description: str | None = None
    creator: str | None = None
    addeddate: str | None = None
    source: str | None = None
    lineage: str | None = None


class Candidate(BaseModel):
    performance_id: str
    collection: str
    date: str
    venue: str | None = None
    city: str | None = None
    recordings: list[RecordingSummary]
    # Taper's Section only (taperssection Task 6b): the most common (venue, city)
    # parsed from the recordings' titles (`ts_measure.parse_title_venue`), set by
    # search for a `ts-` candidate. Gather's last-resort venue, used only after the
    # vote/jerrybase/city chain left the venue empty. Always None on LMA candidates.
    ts_title_venue: tuple[str | None, str | None] | None = None


class QualityAssessment(BaseModel):
    performance_id: str
    quality_score: float  # 0..10
    non_attendee_evidence: str = ""
    recording_complaints: list[str] = Field(default_factory=list)
    rationale: str
    reviewed_identifier: str = ""  # set by winnow, not the LLM
    # Taper's Section shows only: the scorer's misattribution verdict (is this
    # the named artist, or a tribute/cover/mislabel?). None when the scorer
    # omitted it, and always None on LMA shows; gather treats None on a ts show
    # as suspect (Task 10).
    attribution: Literal["ok", "suspect"] | None = None
    attribution_reason: str | None = None

    @field_validator("attribution", mode="before")
    @classmethod
    def _lenient_attribution(cls, v):
        # An LLM's "OK"/" Suspect " must not fail the whole batch; anything
        # unrecognised is None, which a ts show's gather treats as suspect.
        if isinstance(v, str):
            v = v.strip().lower()
            return v if v in ("ok", "suspect") else None
        return None


class QualityBatch(BaseModel):
    assessments: list[QualityAssessment]


class ShortlistEntry(BaseModel):
    candidate: Candidate
    assessment: QualityAssessment
    external_reputation: str | None = None
    rank: int
    approved: bool | None = None  # None = not yet human-reviewed


class SetlistItem(BaseModel):
    title: str
    normalized: str
    set: str  # "1" | "2" | "3" | "encore"
    segue: bool = False  # runs directly into the following song


class JerrybaseSet(BaseModel):
    name: str  # "1" | "2" | "3" | "encore"
    closer: str  # raw closing-song title (matched via structure.norm_title)
    break_length: str  # "long" | "short"
    song_count: int | None = None  # isong delta from the prior set; None for the first


class JerrybaseEvent(BaseModel):
    event_id: str
    venue: str
    city: str
    state: str
    sets: list["JerrybaseSet"] = Field(default_factory=list)


class ParsedSetlist(BaseModel):
    items: list[SetlistItem] = Field(default_factory=list)
    confidence: str = "low"  # "high" | "medium" | "low"


class SourcedParse(BaseModel):
    source: str  # "setlist.fm" | "chosen" | "lma:<identifier>" | "llm"
    parsed: ParsedSetlist


class AlignResult(BaseModel):
    sets: list[str]
    segues: list[bool]
    matched: list[bool]
    coverage: float
    conflicts: list[str] = Field(default_factory=list)
    # 1-based numbers of merged tracks whose components matched items in
    # different sets. Physically impossible, so it is evidence the parse is
    # wrong: gather turns it into a review flag.
    merge_conflicts: list[int] = Field(default_factory=list)


class AlignedTrack(BaseModel):
    index: int
    set: str
    segue: bool = False
    matched_title: str = ""


class AlignedStructure(BaseModel):
    tracks: list[AlignedTrack]


class StructureInfo(BaseModel):
    source: str  # "setlist.fm" | "chosen" | "lma:<identifier>" | "llm" | "none"
    alignment: str  # "deterministic" | "jerrybase" | "llm" | "override" | "taper"
    coverage: float
    conflicts: list[str] = Field(default_factory=list)
    # The taper's own set/encore markers own the shipped structure (held-backlog
    # piece 2, spec 2026-10-22-taper-set-markers section 4). Permissive and
    # defaulted: a show dir written before the field reads False.
    taper_owned: bool = False


class Track(BaseModel):
    index: int  # 1-based play order
    set: str
    title: str
    filename: str  # source filename within the archive.org item
    duration_sec: float | None = None
    segue: bool = False
    title_source: str  # "tags" | "sibling-format" | "setlist" | "setlist-gap" | "desc-position" | "sibling-align" | "unresolved" | "override" | "sibling" (legacy: the old positional rung, removed 2026-09-02 -- still a valid value on a show gathered before this change, no migration)
    # Did this track match a canonical setlist item? None = not measured --
    # the override path skips align() entirely and forces coverage to 1.0, so
    # rendering unknown as "matched" would assert something never checked. A
    # second, more common producer: structure.adopt_gap_titles's
    # "setlist-gap" tracks carry the canonical item's own text, so align()'s
    # match on them is tautological, not independent evidence -- gather.py
    # forces their matched to None for that reason (see
    # structure.TAUTOLOGICAL_TITLE_SOURCES).
    matched: bool | None = None
    # True when the operator named this file in overrides.include -- not
    # necessarily that the junk filter would otherwise have dropped it; the
    # stamp is `filename in overrides.include`, and filter_files' return
    # shape does not expose which re-admitted names were actually junk.
    # Recorded here and NOT in ManifestTrack: the manifest is the broadcast
    # contract with emcee and stays lean; show.json is the operator's record.
    included: bool = False
    # True when the junk filter's short-file rule (piece 4, spec 2.5) kept this
    # file. show.json only, never in ManifestTrack; structure coverage leaves
    # these tracks out (spec 3).
    short_kept: bool = False


class Show(BaseModel):
    performance_id: str
    identifier: str
    artist: str
    date: str
    venue: str | None = None
    city: str | None = None
    venue_source: str = "item"  # "item" | "jerrybase" | "override" (venue from an override) | "title" (a ts candidate's title venue)
    # Presentation date is correctable (vet may adopt a research date over an
    # archive year-only placeholder, or an operator override); identity never changes.
    item_date: str | None = None  # original archive date, set only when corrected
    date_source: str = "item"  # "item" | "research" | "override"
    tracks: list[Track] = Field(default_factory=list)
    set_breaks: list[int] = Field(default_factory=list)  # play-order index after which a break falls
    excluded_files: list[dict] = Field(default_factory=list)  # {"filename":..., "reasons":[...], "duration_sec": float | None}
    order_source: str = "filename"  # "track-tags" | "filename" (canonical play order source)
    reordered: bool = False  # track tags disagreed with filename order
    lineage: str | None = None
    source_url: str = ""
    needs_review: bool = False
    review_flags: list[str] = Field(default_factory=list)
    structure: StructureInfo | None = None


class Overrule(BaseModel):
    """One overruled review flag (bulk-apply spec "Overrules persist"): the flag's
    kind and subject (`llama.overrules.flag_key`), scoped to the recording
    (`identifier`) it was ruled on. Permissive; absent == no overrules."""
    identifier: str
    kind: str
    subject: list[str] | None = None
    flag: str
    source: str  # "fix" | "triage" | "untitled" | "backfill" | "adjudicate"
    at: str      # UTC ISO-8601
    # Why it was recorded (the backfill names its basis); never part of a rule's
    # identity (`llama.overrules._ident`). None from fix/triage/untitled and old files.
    note: str | None = None


class Overrides(BaseModel):
    """Hand-authored per-show operator input, durable across re-derivation.
    Read by select (recording), gather (exclude, include, venue, city, date, titles,
    set_breaks, encore_after) and brief (narration); never auto-written by a stage.
    Absent file == this default."""
    exclude: list[str] = Field(default_factory=list)   # source filenames to drop
    include: list[str] = Field(default_factory=list)   # filenames re-admitted past the junk filter
    narration: str = "full"                            # "full" | "vague"
    venue: str | None = None
    city: str | None = None
    date: str | None = None                            # YYYY-MM-DD
    # The three positional keys name FILES (piece 4 spec 4.1; `llama.override_keys`):
    # an inserted track would re-point a track number silently. Typed to parse both
    # forms, so reading never refuses; the int/numeric-string arms are the legacy
    # (v2.17.0) track-number form, which only the resolver and the writers judge.
    titles: dict[str, str] = Field(default_factory=dict)   # filename -> forced title
    set_breaks: list[int | str] | None = None          # filenames a break falls after
    encore_after: int | str | None = None              # filename the encore follows
    overrules: list[Overrule] = Field(default_factory=list)  # flags an operator overruled
    recording: str | None = None                       # archive.org identifier: the pinned recording
    # Who set `recording`: "operator" (`fix --recording`, or an accepted adjudicator
    # proposal) or "adjudicate" (an auto-applied switch). None on a pin written before
    # the field, which counts as "operator" (every such pin came from `fix`).
    recording_source: str | None = None


class ShowNotes(BaseModel):
    """`notes.json`: operator-facing notes, read only by `llama show` (and so
    triage). Never read by brief, vet's prompt path or package, so a note never
    reaches the briefing LLM (held-backlog spec ruling 6), but it does reach the
    adjudicator's bundle (adjudicator spec, "Evidence bundle"). A gather artifact:
    `run_gather` replaces the whole file (`vet` and `brief` reset to []), vet
    sets `vet` and brief sets `brief` (its `overruled: <flag>` notes, bulk-apply
    spec "Overrules persist") on the file gather wrote."""
    gather: list[str] = Field(default_factory=list)
    vet: list[str] = Field(default_factory=list)
    brief: list[str] = Field(default_factory=list)


class DJNotes(BaseModel):
    context: str = ""  # one-line era/tour context
    set_intros: dict[str, str]  # combined lead-in per non-encore set: "1", "2"
    outro: str
    mentioned_songs: list[str] = Field(default_factory=list)


class Briefing(BaseModel):
    """Neutral, vetted show briefing — the scriptwriter-facing text deliverable
    (spec: 2026-07-29-briefing-manifest-v3-design.md). Always house-neutral;
    persona styling is a downstream concern. `narration` is stamped from
    overrides.json after generation, never trusted from the LLM."""
    context: str                     # era/tour/venue context prose
    significance: str                # why this show is worth airing
    per_set: dict[str, list[str]] = Field(default_factory=dict)  # set label -> talking points
    notable_moments: list[str] = Field(default_factory=list)
    review_sentiment: str = ""
    non_attendee_sentiment: bool = False  # True iff sentiment includes non-attendee voices
    cautions: list[str] = Field(default_factory=list)
    narration: str = "full"          # "full" | "vague" (stamped, see above)
    mentioned_songs: list[str] = Field(default_factory=list)


class ResearchVetting(BaseModel):
    """What research.md asserts about this show, extracted for grounding checks."""
    asserted_songs: list[str] = Field(default_factory=list)
    asserted_dates: list[str] = Field(default_factory=list)
    asserted_set_count: int | None = None  # explicit totals only; encores excluded
    context: str = ""  # one-line era/tour context for the manifest


class VettingResult(BaseModel):
    vetting: ResearchVetting
    flags: list[str] = Field(default_factory=list)  # empty = research passed
    adopted_date: str | None = None  # research date adopted over a placeholder


class ManifestTrack(BaseModel):
    index: int
    set: str
    title: str
    filename: str  # packaged filename, e.g. "01 - Morning Dew.mp3"
    duration_sec: float | None = None
    segue: bool = False


class DJAudioTTS(BaseModel):
    """emcee-written: how a package's DJ clips were synthesized."""
    backend: str
    model: str | None = None
    voice: str
    # Local mlx models only: {temperature, top_k, top_p}. Omitted when None,
    # exactly as emcee's TTSRecord serializes it.
    sampling: dict[str, float | int] | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_sampling(self, handler):
        data = handler(self)
        if data.get("sampling") is None:
            data.pop("sampling", None)
        return data


class DJAudio(BaseModel):
    """Per-segment spoken DJ clips, as package-relative paths (dj-audio/...).

    A documentation copy of emcee's `DJAudioBlock`, kept shape-compatible by
    hand: emcee writes it, llama only checks whether it is null. Everything
    after `outro` is optional here because blocks voiced before emcee
    recorded it lack those keys. llama's `status`/`deliver --profile` keep
    using the delivered profile (`source.profile`), not `profile` below."""
    set_intros: dict[str, str]  # one lead-in per non-encore set: "1", "2"
    outro: str
    presenter: str | None = None       # emcee-written: id of the voicing presenter; None = house
    profile: str | None = None         # emcee-written: the profile it was voiced as
    profile_source: str | None = None  # "move" | "artist" | "llama"
    tts: DJAudioTTS | None = None      # emcee-written: backend, model, voice
    voiced_on: str | None = None       # emcee-written: local YYYY-MM-DD the newest clip was rendered
    voiced_before: str | None = None   # emcee-written: local YYYY-MM-DD the voicing predates
    title: str | None = None           # emcee-written: the program's title when voiced


class SetBreak(BaseModel):
    after_track: int  # physical set boundary; DJ talk rides the next set's lead-in


class ManifestBriefing(BaseModel):
    """Pointer block for the packaged briefing (manifest v3). `json_file`
    serializes as "json" — the attribute name avoids shadowing BaseModel.json."""
    file: str = "briefing.md"
    json_file: str = Field("briefing.json", alias="json")
    narration: str = "full"          # "full" | "vague" — travels with the package
    vetted: bool = False             # research_vetted at package time

    model_config = {"populate_by_name": True}


class DroppedTrack(BaseModel):
    """A kept-out junk-titled file (tuning, crowd, edge intro/outro), recorded in the manifest for
    the notes and the website. `after_track` = kept tracks before it (0 = first)."""
    title: str
    duration_sec: float | None = None
    set: str
    after_track: int
    source_file: str
    reason: str


class Manifest(BaseModel):
    schema_version: int = 3
    show: dict
    source: dict
    tracks: list[ManifestTrack]
    set_breaks: list[SetBreak]
    briefing: ManifestBriefing       # required in v3; always llama-written
    dj_notes: DJNotes | None = None
    dj_audio: DJAudio | None = None  # present only when voice audio was generated
    research: str | None = None  # relative path within the package
    reviews: str | None = None
    research_vetted: bool = False
    total_duration_sec: float
    set_durations_sec: dict[str, float]
    # Optional (schema stays v3): absent/null/[] all mean none. The written
    # manifest omits the key when None; readers of station manifests use raw JSON.
    dropped_tracks: list[DroppedTrack] | None = None


class LedgerEntry(BaseModel):
    performance_id: str
    artist: str
    date: str
    venue: str | None = None
    status: str  # "selected" | "delivered" | "rejected"
    run: str
    recorded_at: str  # ISO-8601 UTC


class Provenance(BaseModel):
    """Why this show exists: the run and shortlist context that processed it.
    Lets redo/deliver work standalone after the originating run is gone."""
    performance_id: str
    run: str
    # Profile that produced this show (None = one-off `llama get` run). Stamped
    # here so it survives run cleanup/redo and reaches the manifest's `source`
    # block, where emcee's assignment maps it to a presenter/title.
    profile: str | None = None
    dossier: str = ""  # shortlist rationale + external reputation, as fed to research
    candidate: Candidate
    # Winnow assessment (quality_score, recording_complaints, reviewed_identifier)
    # so redo --from select avoids complained-about recordings. Optional/None
    # keeps old provenance.json files parseable.
    assessment: QualityAssessment | None = None
    processed_at: str  # ISO-8601 UTC


class ArtistMatch(BaseModel):
    identifier: str
    reason: str = ""


class ArtistMatches(BaseModel):
    matches: list[ArtistMatch] = Field(default_factory=list)


class ProposalRow(BaseModel):
    index: int                                   # 1-based track number
    duration_sec: float | None = None
    item_span: tuple[int, int] | None = None     # half-open canonical range; None = filler
    title: str = ""                              # "" when the row is a decline
    evidence: str = ""                           # "sibling-duration" | "duration-model" | "sibling-align" | "filler"
    # Task 6 (operator surface, sibling arm): the donor-track duration gap
    # for this row's pairing, straight off `siblings.SiblingRow.residual_sec`.
    # None on a row the sibling arm did not produce (every canonical-DP row).
    residual_sec: float | None = None
    # Task 6: a per-row annotation the sibling arm attaches to a decline --
    # `siblings.SiblingRow.reason` verbatim ("sibling track untitled",
    # "sibling song split across target files", "no sibling track", "weak
    # evidence (penalty ...)"), or that reason plus a "- DP proposed ..."
    # suffix (fix round 1, I4) when the row still carried a candidate title
    # (`SiblingRow.proposed`) the operator should see even though it never
    # reaches `title` or `overrides.titles`. "" everywhere else, including
    # every canonical-DP row and every ADOPTED sibling row. Trimmed (fix
    # round 1, m3): the no-anchors caution and donor coverage figure are
    # standalone echoed lines, never a row's own note, and the renderer
    # never calls `cplus_filter` (spec invariant 1), so no row's note is
    # ever a C+ bracketed range reason either.
    note: str = ""
    # Display column only (never gates automatic adoption). (margin_sec, forced)
    # together carry three states: margin_sec is a number = cost gap to the
    # best alternative assignment; margin_sec is None and forced=True = no
    # alternative assignment exists -- the mapping is structurally forced
    # given this track count and this canonical item list. This is a
    # RIGIDITY signal, NOT a correctness signal: on a no-segue setlist with
    # one track per item every row is forced, and that is the same
    # unanchored regime measured 45-52% wrong (module docstring; spec's
    # "What the blind-the-tags experiment showed" section -- cited by
    # section name, not line number, since line numbers rot as the spec
    # is edited). margin_sec is None and forced=False = row is filler
    # (item_span is None), so a margin is not applicable. `forced` exists
    # as a separate bool -- NOT float("inf") in margin_sec -- because
    # pydantic's default `ser_json_inf_nan="null"` serializes inf to JSON
    # null, which round-trips back as None and silently collapses the
    # forced and filler states into the same value. Measured directly:
    # ProposalRow(margin_sec=float("inf")).model_dump_json() -> margin_sec
    # is "null", and model_validate_json of that reads back None. Do not
    # "simplify" this back to an inf sentinel.
    margin_sec: float | None = None
    forced: bool = False


class TitleProposal(BaseModel):
    rows: list[ProposalRow] = Field(default_factory=list)
    feasible: bool = False
    reason: str = ""            # why not, when feasible is False
    evidence_source: str = ""   # "sibling-duration" | "duration-model" | "sibling-align"
