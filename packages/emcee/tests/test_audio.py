"""Tests for `emcee.audio`.

Two halves, both ported from llama:

- The pure sentence-splitter/bitrate/chunked-encode functions, ported
  verbatim (import-renamed) from `packages/llama/tests/test_chunk.py`
  against `emcee.audio` directly.
- The voice-specific `process_package` behaviors (dj-audio synthesis +
  manifest block, segment cache skip/re-key, orphan pruning, segue-symbol +
  pronunciation-lexicon normalization, the 5 bed tests, the chunk flag),
  ported from `packages/llama/tests/test_stage_package.py` /
  `test_chunk.py`'s end-to-end section, re-addressed to `process_package`
  with `FakeSpeechProvider` + `build_package` fixtures. `write_script` is
  stubbed to return a fixed `ScriptNotes` -- these tests exercise the audio
  pipeline, not scriptwriting (that's `test_scriptwrite.py`'s job).
"""

import inspect
import io
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from emcee.audio import (
    _bitrate_for_rate,
    _split_sentences,
    _synthesize_chunked,
    plan_chunks,
    render_speech_mp3,
)
from emcee.config import EmceeConfig, TTSConfig
from emcee.models import ScriptNotes
from emcee.package_io import Package
from emcee.process import process_package
from emcee.tts.bed import load_bed_pcm
from emcee.tts.fake import SILENT_MP3, FakeSpeechProvider
from emcee.tts.provider import SpeechError

from emcee.config import Chunking
from tests.helpers import CHUNKED, SENTENCES, build_package, voicing_for

# ---------------------------------------------------------------------------
# _split_sentences
# ---------------------------------------------------------------------------


def test_split_multi_sentence():
    assert _split_sentences("Good evening, night owls. It's June 10th, 1973.") == [
        "Good evening, night owls.", "It's June 10th, 1973.",
    ]


def test_split_no_split_on_abbreviation():
    # Prefix before "Dr." is >= 20 chars, so the generic short-fragment
    # merge rule can't be what's suppressing the split - only is_abbrev can.
    text = "We are thrilled to welcome the one and only Dr. Fillmore to the stage."
    assert _split_sentences(text) == [text]


def test_split_no_split_on_vs():
    # Prefix before "vs." is >= 20 chars, isolating is_abbrev as the only
    # possible reason for the no-split.
    text = "Everyone always argued about the Dead vs. the Allmans, a classic old rivalry."
    assert _split_sentences(text) == [text]


def test_split_no_split_on_decimal():
    # Prefix before the decimal point is >= 20 chars, and the next fragment
    # starts with a digit ("6"), so only is_decimal can suppress the split.
    text = "The reading that evening was 98. 6 degrees, unusually warm for a June night."
    assert _split_sentences(text) == [text]


def test_split_no_split_on_single_letter_initial():
    # Prefix before "W." is >= 20 chars, isolating is_initial as the only
    # possible reason for the no-split.
    text = "It featured guitarist Bob W. Weir on rhythm guitar tonight."
    assert _split_sentences(text) == [text]


def test_split_merges_short_fragment():
    text = "Wow! It's 1973."
    assert _split_sentences(text) == [text]


def test_split_merges_short_trailing_fragment_backward():
    # A short final sentence after a long one must fold into the previous
    # chunk rather than be synthesized as its own tiny, context-free clip -
    # short isolated inputs make the TTS backend hallucinate phoneme salad
    # (observed live: GD 1977-05-08 set-2 lead-in ending "Here's set two.").
    text = ("The second set is where the legend really lives and breathes. "
            "Here's set two.")
    assert _split_sentences(text) == [text]


@pytest.mark.parametrize("close, open_", [('"', '"'), ("\u201d", "\u201c")])
def test_split_after_a_quoted_title_that_ends_the_sentence(close, open_):
    # Scripts quote titles, with the period inside the closing mark.
    first = f"They closed the first set with {open_}Rebubula.{close}"
    second = f"{open_}Wind It Up{close} opened the second one that night."
    third = "Then the band came back for an encore."
    assert _split_sentences(f"{first} {second} {third}") == [first, second, third]


@pytest.mark.parametrize("title", [
    '"St. Stephen"', "\u201cSt. Stephen\u201d", '"Mr. Charlie"', '"B. Goode Boogie"',
])
def test_split_keeps_a_quoted_title_that_opens_with_an_abbreviation(title):
    text = f"They leaned hard into {title} before anyone had caught a breath that night."
    assert _split_sentences(text) == [text]


def test_split_after_a_quoted_title_before_a_sentence_opening_with_a_year():
    first, second = 'They closed the first set with "Rebubula."', "1998 was the year they wrote it."
    assert _split_sentences(f"{first} {second}") == [first, second]


def test_split_leaves_a_title_ending_in_punctuation_mid_sentence():
    text = 'They ran "Slipknot!" into "Franklin\'s Tower" without a single pause.'
    assert _split_sentences(text) == [text]


def test_split_single_sentence():
    assert _split_sentences("Just one sentence here, folks.") == [
        "Just one sentence here, folks."]


def test_split_empty_input():
    assert _split_sentences("") == [""]


def test_split_whitespace_only_input():
    assert _split_sentences("   ") == [""]


OUTRO_1974_05_19 = (  # gratefuldead-1974-05-19 outro, verbatim (spec section 4)
    "And that brings us to the end of the Grateful Dead at the Portland Memorial Coliseum in "
    "Portland, Oregon, on May nineteenth, 1974. Think back over that second set: Truckin' "
    "sprinting ahead at full force, then the jam stretching out and turning quieter and slinkier "
    "under Keith's electric piano before it settled into Not Fade Away, then Goin Down The Road "
    "Feelin Bad, and finally Bob Weir shouting his way through One More Saturday Night. The "
    "encore was U.S. Blues, still a new song that spring, where I'd say the real star was Phil "
    "Lesh's bass, while Garcia and Keith Godchaux took the solo on together like a beast with "
    "two heads. Earlier in the night we also had the Weather Report Suite and a Wharf Rat full "
    "of pregnant pauses that, to my ear, belongs among the best. Tonight's recording came from "
    "the master soundboard reels, and the same concert was officially released in 2018 as part "
    "of the Pacific Northwest box set. As I see it, the universe hands out only so many nights "
    "like this one, and the tapes are how we hold on to them. I'm Professor Chapman, and this "
    "has been One More from the Archive. Join me next time, when we'll pull another reel off "
    "the shelf and see what it remembers.")


@pytest.mark.parametrize("token", ["U.S.", "D.C.", "L.A.", "B.B.", "K.C.", "U.K.", "U.S. B.B."])
def test_split_keeps_dotted_abbreviation_with_what_follows(token):
    # Prefix >= 20 chars so the short-fragment merge cannot be the reason.
    text = f"Tonight the band played a long version of {token} Blues for the crowd."
    assert _split_sentences(text) == [text]


def test_split_trailing_dotted_abbreviation_keeps_its_sentence():
    t = "The first sentence is long enough here. We played in Washington D.C."
    assert _split_sentences(t) == [
        "The first sentence is long enough here.", "We played in Washington D.C."]


def test_split_real_sentence_end_after_dotted_abbreviation_is_harmless():
    text = "They finally made it to Washington, D.C. The band came out swinging after that."
    assert _split_sentences(text) == [text]


def test_split_outro_keeps_us_blues_without_gluing_three_sentences():
    pieces = _split_sentences(OUTRO_1974_05_19)
    assert any("U.S. Blues, still a new song" in p for p in pieces)
    assert not any(p.endswith("U.S.") for p in pieces)
    # The pre-pass runs before the short-fragment merge: the "Saturday Night." sentence and
    # the "U.S. Blues" sentence stay separate pieces (no ~500-character piece).
    assert max(len(p) for p in pieces) < 320


# ---------------------------------------------------------------------------
# plan_chunks
# ---------------------------------------------------------------------------

P1 = "Tonight we go back to Portland in the spring of 1974. The band was on fire."      # 75
P2 = "Listen for the long jam after Truckin'. It stretches out and turns quiet."        # 73
LONG = " ".join([f"Sentence number {i} keeps the long paragraph rolling along." for i in range(8)])


def test_plan_chunks_paragraphs_that_fit_share_a_chunk():
    assert plan_chunks(f"{P1}\n\n{P2}", 250) == [f"{P1} {P2}"]


def test_plan_chunks_paragraph_combined_only_when_it_fits():
    assert plan_chunks(f"{P1}\n\n{P2}", 100) == [P1, P2]


def test_plan_chunks_single_newline_is_a_space_two_or_more_are_a_break():
    assert plan_chunks("Line one of a wrapped file\ncontinues here on line two.", 250) == [
        "Line one of a wrapped file continues here on line two."]
    assert plan_chunks(f"{P1}\n \n\n{P2}", 100) == [P1, P2]


def test_plan_chunks_a_wrap_inside_a_long_sentence_is_not_a_boundary():
    # Ceiling 30 < the 54-char sentence: a single newline must not become a paragraph break.
    assert plan_chunks("Line one of a wrapped file\ncontinues here on line two.", 30) == [
        "Line one of a wrapped file continues here on line two."]
    wrapped = ("The jam after Truckin' stretches out for a long while and\nturns quiet "
               "before it settles into Not Fade Away. Then the band\nheads down the road "
               "and into One More Saturday Night to close.")
    assert all(c.endswith(".") for c in plan_chunks(wrapped, 60))


def test_plan_chunks_crlf_breaks_and_no_carriage_returns():      # Review Focus 1
    chunks = plan_chunks(f"{P1}\r\n\r\n{P2}", 100)
    assert chunks == [P1, P2]


# At ceiling 110 plain sentence-packing would give [X + Y's first sentence, rest],
# so [X, Y] can only come from the paragraph break being honoured.
PX = "Tonight we head back to Portland for a spring night."                                  # 52
PY = "Listen for the long jam after Truckin' tonight. It stretches out and turns quiet."     # 81


def test_plan_chunks_paragraph_break_forms_split_where_packing_would_not():
    assert plan_chunks(f"{PX} {PY}", 110) != [PX, PY]       # the fixture discriminates
    for sep in ("\n\n", "\r\n\r\n", "\n \n", "\n\n\n", "\r\n \r\n"):
        chunks = plan_chunks(f"{PX}{sep}{PY}", 110)
        assert chunks == [PX, PY], repr(sep)
        assert not any("\r" in c for c in chunks)


def test_plan_chunks_blank_trailing_paragraphs_make_no_empty_chunk():  # Review Focus 2
    assert plan_chunks(f"{P1}\n\n   \n\n", 250) == [P1]


def test_plan_chunks_long_paragraph_packs_sentences_never_splits_one():
    chunks = plan_chunks(LONG, 130)
    assert all(len(c) <= 130 for c in chunks)
    assert " ".join(chunks) == LONG
    assert all(c.endswith(".") for c in chunks)


def test_plan_chunks_sentence_longer_than_ceiling_is_sent_whole():
    big = "This one sentence " + "goes on and on " * 20 + "until it finally ends."
    assert plan_chunks(big, 100) == [big]


def test_plan_chunks_no_paragraphs_packs_plain_sentences():
    assert plan_chunks(LONG, 250) == plan_chunks(LONG.replace(". ", ".\n"), 250)


def test_plan_chunks_tiny_chunk_joins_its_neighbour_past_the_ceiling():
    text = f"{P1}\n\nHere's set two.\n\n{P2}"           # 15-char middle paragraph
    chunks = plan_chunks(text, 80)
    assert chunks == [f"{P1} Here's set two.", P2]


def test_plan_chunks_tiny_first_chunk_joins_the_next():
    assert plan_chunks(f"Good evening.\n\n{P1}", 80) == [f"Good evening. {P1}"]


def test_plan_chunks_whole_short_segment_is_one_chunk():          # Review Focus 3
    assert plan_chunks("Here's set two.", 250) == ["Here's set two."]


def test_plan_chunks_never_contains_a_newline():
    text = f"{P1}\n{P2}\n\n{LONG}\n"
    assert all("\n" not in c and "\r" not in c for c in plan_chunks(text, 120))


def test_plan_chunks_outro_respects_ceiling_except_single_pieces():
    pieces = set(_split_sentences(OUTRO_1974_05_19))
    for c in plan_chunks(OUTRO_1974_05_19, 250):
        assert len(c) <= 250 or c in pieces


def test_plan_chunks_short_paragraph_stays_apart_from_a_packed_long_one():
    sents = [f"Sentence number {i} keeps the long paragraph rolling on." for i in range(6)]
    short = "Short opening paragraph here."
    # Each pair is 109 chars (<= 120); short + one sentence + another would be 139.
    assert plan_chunks(short + "\n\n" + " ".join(sents), 120) == [
        short, " ".join(sents[0:2]), " ".join(sents[2:4]), " ".join(sents[4:6])]


def test_plan_chunks_consecutive_tiny_paragraphs_all_join_the_chunk_before():
    a = "Alpha paragraph is long enough."
    b = "Bravo paragraph is long enough too."
    # Ceiling 15: nothing combines, so both tiny middle chunks must fold back in turn.
    assert plan_chunks(f"{a}\n\nHi there.\n\nOkay then.\n\n{b}", 15) == [
        f"{a} Hi there. Okay then.", b]


def test_plan_chunks_whitespace_only():
    assert plan_chunks("  \n\n ", 250) == [""]


# ---------------------------------------------------------------------------
# _bitrate_for_rate
# ---------------------------------------------------------------------------


def test_bitrate_low_for_24khz():
    assert _bitrate_for_rate(24000) == 64


def test_bitrate_mid_for_32khz():
    assert _bitrate_for_rate(32000) == 96


def test_bitrate_full_above_32khz():
    assert _bitrate_for_rate(44100) == 128


# ---------------------------------------------------------------------------
# _synthesize_chunked
# ---------------------------------------------------------------------------


def test_synthesize_chunked_multi_sentence_produces_one_valid_mp3():
    speech = FakeSpeechProvider()
    text = ("Good evening, night owls. It's June 10th, 1973 at RFK Stadium. "
            "Let's dig in!")
    data = _synthesize_chunked(text, speech, chunking=SENTENCES)
    assert len(data) > 0
    assert data[:3] == b"ID3" or data[0] == 0xFF  # valid MP3 framing
    # Splits into 3 raw sentences, but the short trailing "Let's dig in!"
    # (< 20 chars) folds back into the prior sentence rather than becoming its
    # own tiny clip -> 2 fmt="wav" synthesize calls.
    assert len(speech.calls) == 2
    assert speech.calls == [
        "Good evening, night owls.",
        "It's June 10th, 1973 at RFK Stadium. Let's dig in!",
    ]


def test_synthesize_chunked_threads_neighbor_text_as_context():
    speech = FakeSpeechProvider()
    text = ("First sentence here, plenty long. Second sentence here, also long. "
            "Third one here, quite long too.")
    _synthesize_chunked(text, speech, chunking=SENTENCES)
    c1, c2, c3 = speech.calls
    # Each chunk is synthesized with its actual neighbors as context so a
    # context-aware backend keeps prosody continuous across the boundaries;
    # the first/last chunk has None on its open side.
    assert speech.context == [(None, c2), (c1, c3), (c2, None)]


def test_synthesize_chunked_single_sentence_has_no_context():
    speech = FakeSpeechProvider()
    _synthesize_chunked("Just one line tonight, spoken alone.", speech, chunking=CHUNKED)
    assert speech.context == [(None, None)]


def test_synthesize_chunked_single_sentence_still_calls_wav_once():
    speech = FakeSpeechProvider()
    data = _synthesize_chunked("Just one line tonight.", speech, chunking=CHUNKED)
    assert len(data) > 0
    assert len(speech.calls) == 1


def _wav_bytes(sampwidth: int, framerate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(sampwidth)
        w.setframerate(framerate)
        w.writeframes(bytes(1000 * sampwidth))
    return buf.getvalue()


class _NonSixteenBitSpeech:
    """Stands in for a backend that (incorrectly) returns 8-bit PCM."""
    voice = "x"
    model = "y"

    def synthesize(self, text: str, fmt: str = "mp3", *,
                   previous_text: str | None = None,
                   next_text: str | None = None) -> bytes:
        return _wav_bytes(sampwidth=1)


def test_synthesize_chunked_raises_on_non_16bit_pcm():
    with pytest.raises(SpeechError, match="16-bit"):
        _synthesize_chunked("One sentence.", _NonSixteenBitSpeech(), chunking=CHUNKED)


class _StubEncoder:
    """Records the bit rate lameenc.Encoder was configured with."""
    last_bit_rate = None

    def set_bit_rate(self, br):
        _StubEncoder.last_bit_rate = br

    def set_in_sample_rate(self, sr):
        pass

    def set_channels(self, c):
        pass

    def set_quality(self, q):
        pass

    def encode(self, pcm):
        return b""

    def flush(self):
        return b""


def test_synthesize_chunked_picks_low_bitrate_for_24khz(monkeypatch):
    import lameenc

    monkeypatch.setattr(lameenc, "Encoder", _StubEncoder)
    _synthesize_chunked("One sentence only, spoken at 24kHz.", FakeSpeechProvider(),
                        chunking=CHUNKED)
    assert _StubEncoder.last_bit_rate == 64


# ---------------------------------------------------------------------------
# process_package: voice-specific behavior (dj-audio synthesis, segment
# cache, orphan pruning, normalization, bed, chunk flag)
# ---------------------------------------------------------------------------


def _pkg(tmp_path: Path, **kwargs) -> Package:
    return Package(build_package(tmp_path / "station", voiced=False, **kwargs))


def _config(tmp_path: Path, **tts_kwargs) -> EmceeConfig:
    return EmceeConfig(root=tmp_path / "home", tts=TTSConfig(**tts_kwargs))


def make_notes(**overrides) -> ScriptNotes:
    d = dict(context="from the notes", outro="o", set_intros={"1": "a", "2": "b"},
             mentioned_songs=[])
    d.update(overrides)
    return ScriptNotes(**d)


def _process(config: EmceeConfig, pkg: Package, speech, notes: ScriptNotes,
            force: bool = False) -> None:
    """process_package with write_script stubbed to return `notes` --
    these tests exercise the audio pipeline, not scriptwriting."""
    with patch("emcee.process.write_script", return_value=notes):
        process_package(config, pkg, speech, force=force, voicing=voicing_for(config, pkg))


def test_process_package_synthesizes_dj_audio_and_manifest_block(tmp_path, monkeypatch):
    monkeypatch.setattr("emcee.process._today", lambda: "2026-10-01")
    pkg = _pkg(tmp_path)
    config = _config(tmp_path, chunk=False)  # asserts the provider's own MP3 ships
    speech = FakeSpeechProvider()
    notes = make_notes()

    _process(config, pkg, speech, notes)

    dj = pkg.dir / "dj-audio"
    for name in ["set1-intro.mp3", "set2-intro.mp3", "99-outro.mp3"]:
        assert (dj / name).read_bytes() == SILENT_MP3
    assert not (dj / "00-intro.mp3").exists() and not (dj / "break1.mp3").exists()
    assert speech.calls == [notes.set_intros["1"], notes.set_intros["2"], notes.outro]
    m = pkg.manifest()
    assert m["dj_audio"] == {
        "set_intros": {"1": "dj-audio/set1-intro.mp3", "2": "dj-audio/set2-intro.mp3"},
        "outro": "dj-audio/99-outro.mp3",
        "presenter": None,
        "profile": None,
        "profile_source": "llama",
        "tts": {"backend": "voxtral", "model": "fake-model", "voice": "fake-voice"},
        "voiced_on": "2026-10-01",
        "voiced_before": None,
        "title": None,
    }


def test_process_package_segment_cache_skips_unchanged(tmp_path):
    pkg = _pkg(tmp_path)
    config = _config(tmp_path)
    _process(config, pkg, FakeSpeechProvider(), make_notes())

    second = FakeSpeechProvider()
    _process(config, pkg, second, make_notes())

    assert second.calls == []  # no re-spend on unchanged text


def test_process_package_changed_text_resynthesizes_only_that_segment(tmp_path):
    pkg = _pkg(tmp_path)
    config = _config(tmp_path)
    _process(config, pkg, FakeSpeechProvider(), make_notes())

    second = FakeSpeechProvider()
    _process(config, pkg, second, make_notes(outro="a different outro"))

    assert second.calls == ["a different outro"]


def test_process_package_different_voice_resynthesizes(tmp_path):
    pkg = _pkg(tmp_path)
    config = _config(tmp_path)
    _process(config, pkg, FakeSpeechProvider(), make_notes())

    second = FakeSpeechProvider()
    second.voice = "other-voice"  # cache key includes the voice
    _process(config, pkg, second, make_notes())

    assert len(second.calls) == 3  # set1-intro, set2-intro, outro


def test_process_package_force_rerenders_all_segments(tmp_path):
    pkg = _pkg(tmp_path)
    config = _config(tmp_path)
    _process(config, pkg, FakeSpeechProvider(), make_notes())

    second = FakeSpeechProvider()
    _process(config, pkg, second, make_notes(), force=True)

    assert len(second.calls) == 3  # set1-intro, set2-intro, outro


def test_process_package_shrinking_set_intros_prunes_orphan_clips(tmp_path):
    pkg = _pkg(tmp_path, sets=("1", "2"), encore=True)
    config = _config(tmp_path)
    notes = make_notes(set_intros={"1": "a", "2": "b", "encore": "c"})
    _process(config, pkg, FakeSpeechProvider(), notes)
    dj = pkg.dir / "dj-audio"
    assert (dj / "set2-intro.mp3").exists()
    assert (dj / "setencore-intro.mp3").exists()

    fewer_notes = notes.model_copy(update={"set_intros": {"1": "a", "2": "b"}})
    _process(config, pkg, FakeSpeechProvider(), fewer_notes)

    assert (dj / "set2-intro.mp3").exists()
    assert not (dj / "setencore-intro.mp3").exists()  # orphan from the shrunk re-synth is gone
    assert (dj / "segments.json").exists()             # sidecar untouched
    m = pkg.manifest()
    assert m["dj_audio"]["set_intros"] == {"1": "dj-audio/set1-intro.mp3",
                                           "2": "dj-audio/set2-intro.mp3"}


def test_process_package_expands_segue_symbol_before_synthesis(tmp_path):
    pkg = _pkg(tmp_path)
    config = _config(tmp_path)
    speech = FakeSpeechProvider()
    notes = make_notes(set_intros={"1": "We go Help on the Way > Slipknot now."})

    _process(config, pkg, speech, notes)

    spoken = " ".join(speech.calls)
    assert ">" not in spoken
    assert "Help on the Way into Slipknot" in spoken


def test_process_package_applies_baked_in_pronunciation_lexicon(tmp_path):
    # process_package always loads the baked-in seed lexicon
    # (emcee.data/pronunciations.csv, Sugaree -> Shugaree) via load_lexicon;
    # unlike llama's run_package it has no lexicon= injection parameter.
    pkg = _pkg(tmp_path)
    config = _config(tmp_path)
    speech = FakeSpeechProvider()
    notes = make_notes(set_intros={"1": "They opened with Sugaree."})

    _process(config, pkg, speech, notes)

    assert any("Shugaree" in c for c in speech.calls)
    assert not any("Sugaree" in c and "Shugaree" not in c for c in speech.calls)


def test_process_package_leaves_human_notes_unnormalized(tmp_path):
    pkg = _pkg(tmp_path)
    config = _config(tmp_path)
    notes = make_notes(set_intros={"1": "Help on the Way > Slipknot"})

    _process(config, pkg, FakeSpeechProvider(), notes)

    # The rendered human script keeps the readable ">" form -- only audio changed.
    assert ">" in (pkg.dir / "dj-notes.md").read_text()


def test_process_package_normalization_changes_only_affected_cache_key(tmp_path):
    # A clean segment keeps its cache across runs (normalize is identity on it).
    pkg = _pkg(tmp_path)
    config = _config(tmp_path)
    notes = make_notes(set_intros={"1": "A perfectly clean lead-in here."})
    _process(config, pkg, FakeSpeechProvider(), notes)

    second = FakeSpeechProvider()
    _process(config, pkg, second, notes)

    assert second.calls == []  # nothing re-synthesized


# --- bed tests -------------------------------------------------------------


def _bed_file(tmp_path: Path, seconds: float = 1.0) -> Path:
    p = tmp_path / "bed.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
        w.writeframes(np.full(int(seconds * 24000), 500, dtype="<i2").tobytes())
    return p


def test_process_package_bed_active_produces_valid_mp3(tmp_path):
    pkg = _pkg(tmp_path)
    bed_path = _bed_file(tmp_path)
    # Unchunked; test_process_package_bed_works_with_chunk is the chunked pair.
    config = _config(tmp_path, bed=str(bed_path), bed_gain_db=-20.0, chunk=False)

    _process(config, pkg, FakeSpeechProvider(), make_notes())

    audio = list((pkg.dir / "dj-audio").glob("*.mp3"))
    assert audio and all(f.stat().st_size > 0 for f in audio)


def test_process_package_bed_works_with_chunk(tmp_path):
    pkg = _pkg(tmp_path)
    bed_path = _bed_file(tmp_path)
    config = _config(tmp_path, bed=str(bed_path), bed_gain_db=-20.0, chunk=True)

    _process(config, pkg, FakeSpeechProvider(), make_notes())

    assert list((pkg.dir / "dj-audio").glob("*.mp3"))


def test_process_package_bed_gain_change_resynthesizes(tmp_path):
    pkg = _pkg(tmp_path)
    bed_path = _bed_file(tmp_path)
    config = _config(tmp_path, bed=str(bed_path), bed_gain_db=-20.0)
    _process(config, pkg, FakeSpeechProvider(), make_notes())

    same_config = _config(tmp_path, bed=str(bed_path), bed_gain_db=-20.0)
    same = FakeSpeechProvider()
    _process(same_config, pkg, same, make_notes())
    assert same.calls == []  # unchanged gain -> cache hit

    changed_config = _config(tmp_path, bed=str(bed_path), bed_gain_db=-10.0)
    changed = FakeSpeechProvider()
    _process(changed_config, pkg, changed, make_notes())
    assert changed.calls  # changed gain -> re-rendered


def test_process_package_no_bed_cache_key_unchanged(tmp_path):
    # A no-bed run's segment key must be byte-identical to pre-feature
    # behavior, so a no-bed repackage still skips unchanged clips.
    pkg = _pkg(tmp_path)
    config = _config(tmp_path, chunk=False)
    _process(config, pkg, FakeSpeechProvider(), make_notes())

    second = FakeSpeechProvider()
    _process(config, pkg, second, make_notes())
    assert second.calls == []


def test_process_package_bad_bed_hard_fails(tmp_path):
    pkg = _pkg(tmp_path)
    bad = tmp_path / "bad.wav"
    with wave.open(str(bad), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(44100)
        w.writeframes(b"\x00\x00\x00\x00")
    config = _config(tmp_path, bed=str(bad), bed_gain_db=-20.0)

    with pytest.raises(SpeechError, match="24kHz mono 16-bit"):
        _process(config, pkg, FakeSpeechProvider(), make_notes())


# --- chunk flag --------------------------------------------------------


def test_chunk_flag_is_part_of_the_cache_key(tmp_path):
    pkg = _pkg(tmp_path)
    _process(_config(tmp_path, chunk=False), pkg, FakeSpeechProvider(), make_notes())

    second = FakeSpeechProvider()
    _process(_config(tmp_path, chunk=True), pkg, second, make_notes())
    # Toggling chunk changed the cache key -> re-rendered, not skipped.
    assert len(second.calls) > 0


def test_chunk_true_synthesizes_via_chunked_path(tmp_path):
    pkg = _pkg(tmp_path)
    speech = FakeSpeechProvider()
    notes = make_notes(set_intros={
        "1": "Good evening, night owls. It's June 10th, 1973 at RFK Stadium. "
             "Let's dig in!",
        "2": "b",
    })

    _process(_config(tmp_path, chunk=True), pkg, speech, notes)

    mp3_path = pkg.dir / "dj-audio" / "set1-intro.mp3"
    data = mp3_path.read_bytes()
    assert len(data) > 0
    assert data[:3] == b"ID3" or data[0] == 0xFF  # valid MP3 framing

    # The set 1 lead-in is three sentences that pack into ONE chunk at the
    # default ceiling; set 2 and the outro are one chunk each: one fmt="wav"
    # call per chunk.
    assert len(speech.calls) == 3


def test_chunk_false_uses_single_call_per_segment(tmp_path):
    pkg = _pkg(tmp_path)
    speech = FakeSpeechProvider()
    notes = make_notes()

    _process(_config(tmp_path, chunk=False), pkg, speech, notes)

    # One call per segment (set1-intro, set2-intro, outro), not per sentence.
    assert speech.calls == [notes.set_intros["1"], notes.set_intros["2"], notes.outro]


# --- render_speech_mp3: the shared single-text renderer ---------------------
# The three-way render fork (bed -> chunk -> plain) extracted out of
# _synthesize_dj_audio so `emcee say` renders ad-hoc text through the exact
# same path a DJ clip does, rather than a parallel copy that can drift.


def test_render_speech_mp3_plain_returns_the_providers_own_mp3():
    speech = FakeSpeechProvider()

    data = render_speech_mp3("Just a line.", speech, chunking=None)

    assert data == SILENT_MP3
    assert speech.calls == ["Just a line."]


def test_render_speech_mp3_chunked_synthesizes_each_sentence():
    speech = FakeSpeechProvider()

    data = render_speech_mp3("First sentence here. Second sentence here.",
                             speech, chunking=SENTENCES)

    assert speech.calls == ["First sentence here.", "Second sentence here."]
    assert data.startswith(b"\xff")  # a real lameenc-encoded MP3, not SILENT_MP3
    assert data != SILENT_MP3


def test_render_speech_mp3_with_bed_is_longer_than_without(tmp_path):
    bed_pcm, bed_rate, _, _ = load_bed_pcm(_bed_file(tmp_path))

    plain = render_speech_mp3("A short read.", FakeSpeechProvider(), chunking=None)
    bedded = render_speech_mp3("A short read.", FakeSpeechProvider(), chunking=None,
                               bed_pcm=bed_pcm, bed_rate=bed_rate, bed_gain_db=-20.0)

    # mix_bed adds 1.5s of pre-roll and 2s of tail around a ~0.3s clip.
    assert len(bedded) > len(plain) * 4


def test_render_speech_mp3_rejects_a_bed_whose_rate_differs_from_the_voice(tmp_path):
    bed_pcm, _, _, _ = load_bed_pcm(_bed_file(tmp_path))

    with pytest.raises(SpeechError, match="does not match the voice audio"):
        render_speech_mp3("A short read.", FakeSpeechProvider(), chunking=None,
                          bed_pcm=bed_pcm, bed_rate=48000, bed_gain_db=-20.0)


import json as _json

from emcee.audio import _synthesize_dj_audio, render_speech_mp3
from emcee.tts.provider import SpeechBlocked

PASSAGE = ("First sentence is fine here. The climax comes too early here. "
           "Last sentence is fine too.")


def test_render_unchunked_block_locates_the_sentence():
    speech = FakeSpeechProvider(block="climax")
    with pytest.raises(SpeechBlocked) as ei:
        render_speech_mp3(PASSAGE, speech, chunking=None)
    assert ei.value.text == "The climax comes too early here."
    assert ei.value.whole_passage is False
    assert speech.calls == [PASSAGE, "First sentence is fine here.",
                            "The climax comes too early here."]


def test_render_block_only_in_context_is_whole_passage():
    # The armed phrase spans a sentence boundary: only the full passage has it.
    speech = FakeSpeechProvider(block="here. The climax")
    with pytest.raises(SpeechBlocked) as ei:
        render_speech_mp3(PASSAGE, speech, chunking=None)
    assert ei.value.whole_passage is True
    assert ei.value.text == PASSAGE
    assert "[tts] chunk = true" in str(ei.value)
    assert len(speech.calls) == 4  # whole passage + three sentences


def test_chunked_block_narrows_to_the_refused_sentence():
    speech = FakeSpeechProvider(block="climax")
    with pytest.raises(SpeechBlocked) as ei:
        render_speech_mp3(PASSAGE, speech, chunking=CHUNKED)
    assert ei.value.text == "The climax comes too early here."
    assert ei.value.whole_passage is False
    assert speech.calls == [PASSAGE, "First sentence is fine here.",
                            "The climax comes too early here."]


def test_render_single_sentence_block_is_not_resent():
    speech = FakeSpeechProvider(block="climax")
    with pytest.raises(SpeechBlocked) as ei:
        render_speech_mp3("The climax comes too early here.", speech, chunking=None)
    assert ei.value.text == "The climax comes too early here."
    assert speech.calls == ["The climax comes too early here."]


def test_render_non_block_error_is_not_located():
    speech = FakeSpeechProvider(fail=True)
    with pytest.raises(SpeechError) as ei:
        render_speech_mp3(PASSAGE, speech, chunking=None)
    assert not isinstance(ei.value, SpeechBlocked)
    assert speech.calls == [PASSAGE]


def test_synthesize_tags_segment_and_persists_cache_per_segment(tmp_path):
    pkg = _pkg(tmp_path)
    blocked = make_notes(set_intros={"1": "a", "2": "the climax"})
    with pytest.raises(SpeechBlocked) as ei:
        _synthesize_dj_audio(pkg.dir, blocked, FakeSpeechProvider(block="climax"), False,
                             chunking=None)
    assert ei.value.segment == "set2-intro"
    assert "in set2-intro" in str(ei.value)
    sidecar = _json.loads((pkg.dir / "dj-audio" / "segments.json").read_text())
    assert "set1-intro.mp3" in sidecar

    second = FakeSpeechProvider()
    _synthesize_dj_audio(pkg.dir, make_notes(set_intros={"1": "a", "2": "b"}), second, False, chunking=None)
    assert second.calls == ["b", "o"]  # set 1 came from the cache


def test_synthesize_rendered_set_exempts_from_force(tmp_path):
    pkg = _pkg(tmp_path)
    rendered: set[str] = set()
    first = FakeSpeechProvider()
    _synthesize_dj_audio(pkg.dir, make_notes(), first, True, chunking=None, rendered=rendered)
    assert len(first.calls) == 3
    assert rendered == {"set1-intro.mp3", "set2-intro.mp3", "99-outro.mp3"}

    second = FakeSpeechProvider()
    _synthesize_dj_audio(pkg.dir, make_notes(outro="new outro"), second, True, chunking=None, rendered=rendered)
    assert second.calls == ["new outro"]  # changed text still re-renders


def test_synthesize_force_without_rendered_still_rerenders_everything(tmp_path):
    pkg = _pkg(tmp_path)
    _synthesize_dj_audio(pkg.dir, make_notes(), FakeSpeechProvider(), False, chunking=None)
    again = FakeSpeechProvider()
    _synthesize_dj_audio(pkg.dir, make_notes(), again, True, chunking=None)
    assert len(again.calls) == 3


# --- loudness normalization (chunked + bed paths only) ----------------------

import hashlib as _hashlib
import math as _math

from emcee.audio import _SILENCE_MS, _chunked_pcm, _segment_pcm
from emcee.speech_text import Lexicon, normalize_for_speech
from emcee.tts.loudness import TARGET_DB, active_level_db

_TONE_RATE = 24000
_TONE_S = 0.5


def _tone_wav(rms_db: float) -> bytes:
    amp = 10 ** (rms_db / 20) * _math.sqrt(2) * 32768
    t = np.arange(int(_TONE_S * _TONE_RATE)) / _TONE_RATE
    samples = np.rint(amp * np.sin(2 * _math.pi * 220 * t)).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(_TONE_RATE)
        w.writeframes(samples.tobytes())
    return buf.getvalue()


class _ToneSpeech:
    """Returns, per fmt="wav" call, a 0.5 s sine at the next level in
    `levels_db` (cycling) -- a stand-in for Voxtral's per-call level swings."""
    voice = "tone-voice"
    model = "tone-model"

    def __init__(self, levels_db: list[float]):
        self.levels_db = levels_db
        self.calls: list[str] = []

    def synthesize(self, text: str, fmt: str = "mp3", *,
                   previous_text: str | None = None,
                   next_text: str | None = None) -> bytes:
        self.calls.append(text)
        if fmt != "wav":
            return SILENT_MP3
        return _tone_wav(self.levels_db[(len(self.calls) - 1) % len(self.levels_db)])


_THREE = ("The first sentence is right here. The second sentence follows it now. "
          "The third sentence closes out the set.")


def _regions(pcm: bytes, n_sentences: int) -> list[bytes]:
    """The sentence regions of chunked PCM (the silence gaps skipped)."""
    tone = int(_TONE_S * _TONE_RATE) * 2
    gap = int(_TONE_RATE * (_SILENCE_MS / 1000)) * 2
    voiced, pos = [], 0
    for i in range(n_sentences):
        voiced.append(pcm[pos:pos + tone]); pos += tone
        if i < n_sentences - 1:
            pos += gap
    assert pos == len(pcm)
    return voiced


def test_chunked_pcm_normalizes_each_sentence_to_target():
    speech = _ToneSpeech([-26.0, -20.0, -14.0])
    pcm, rate, _ = _chunked_pcm(_THREE, speech, chunking=SENTENCES)
    assert len(speech.calls) == 3
    voiced = _regions(pcm, 3)
    for region in voiced:
        assert abs(active_level_db(region, rate) - TARGET_DB) < 0.1


# The spec's bed-path check ("normalized before the mix") is tested at
# _segment_pcm, which returns the voice _render hands to mix_bed: normalizing
# after the mix instead would leave this voice at its input level and fail.
def test_segment_pcm_unchunked_normalizes_the_whole_segment():
    pcm, rate, _ = _segment_pcm("One whole segment of speech.", _ToneSpeech([-27.0]),
                                chunking=None)
    assert abs(active_level_db(pcm, rate) - TARGET_DB) < 0.1


def _odd_8bit_wav() -> bytes:
    # Non-silent 8-bit PCM with an odd byte count: reading it as int16 would
    # raise a numpy ValueError, so this only passes if the width check runs first.
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(1); w.setframerate(24000)
        w.writeframes(bytes([200, 50] * 500 + [200]))
    return buf.getvalue()


class _Odd8BitSpeech:
    voice = "x"
    model = "y"

    def synthesize(self, text: str, fmt: str = "mp3", *,
                   previous_text: str | None = None,
                   next_text: str | None = None) -> bytes:
        return _odd_8bit_wav()


def test_segment_pcm_non_16bit_still_raises_speech_error():
    with pytest.raises(SpeechError, match="16-bit"):
        _segment_pcm("One sentence.", _Odd8BitSpeech(), chunking=None)


def _expected_key(text: str, chunk: bool, bed_key: str = "", loud: bool = False,
                  chunks: str = "", tone: bool = False) -> str:
    spoken = normalize_for_speech(text, Lexicon.empty())
    loud_key = "\nloud=v1" if loud else ""
    chunks_key = f"\nchunks={chunks}" if chunks else ""
    tone_key = "\ntone=v1" if tone else ""
    return _hashlib.sha256(
        f"{spoken}\nfake-voice\nfake-model\nchunk={chunk}{bed_key}{loud_key}"
        f"{chunks_key}{tone_key}".encode()
    ).hexdigest()


def _chunk_digest(spoken: str, ceiling: int) -> str:
    from emcee.audio import plan_chunks
    return _hashlib.sha256("\x1f".join(plan_chunks(spoken, ceiling)).encode()).hexdigest()[:16]


def _sidecar(tmp_path) -> dict:
    return _json.loads((tmp_path / "dj-audio" / "segments.json").read_text())


def test_cache_key_unchunked_no_bed_is_the_pre_feature_formula(tmp_path):
    _synthesize_dj_audio(tmp_path, make_notes(), FakeSpeechProvider(), False, chunking=None)
    assert _sidecar(tmp_path)["99-outro.mp3"] == _expected_key("o", chunk=False)


def test_script_paragraph_breaks_reach_the_packer(tmp_path):
    # normalize_for_speech must keep the newlines: collapsing them first would
    # sentence-pack across the paragraph break (see PX/PY above).
    speech = FakeSpeechProvider()
    _synthesize_dj_audio(tmp_path, make_notes(outro=f"{PX}\n\n{PY}", set_intros={}), speech, False,
                         chunking=Chunking(ceiling=110, room_tone=False))
    assert speech.calls == [PX, PY]


def test_cache_key_chunked_carries_the_loudness_version(tmp_path):
    _synthesize_dj_audio(tmp_path, make_notes(), FakeSpeechProvider(), False, chunking=CHUNKED)
    assert _sidecar(tmp_path)["99-outro.mp3"] == _expected_key(
        "o", chunk=True, loud=True, chunks=_chunk_digest("o", 250), tone=True)


def test_cache_key_bed_carries_the_loudness_version(tmp_path):
    from emcee.tts.bed import Bed
    bed_path = _bed_file(tmp_path)
    bed_pcm, _, _, _ = load_bed_pcm(bed_path)
    bed_key = f"\nbed={_hashlib.sha256(bed_pcm).hexdigest()[:16]}:-20.0"
    _synthesize_dj_audio(tmp_path, make_notes(), FakeSpeechProvider(), False,
                         chunking=None, bed=Bed(path=bed_path, gain_db=-20.0))
    assert _sidecar(tmp_path)["99-outro.mp3"] == _expected_key(
        "o", chunk=False, bed_key=bed_key, loud=True)


def test_chunking_has_no_default():
    from emcee.audio import _render
    for fn in (render_speech_mp3, _synthesize_dj_audio, _render, _segment_pcm):
        params = inspect.signature(fn).parameters
        assert "chunk" not in params, fn.__name__
        p = params["chunking"]
        assert p.kind is inspect.Parameter.KEYWORD_ONLY, fn.__name__
        assert p.default is inspect.Parameter.empty, fn.__name__


# ---------------------------------------------------------------------------
# Packed chunks, room tone, the chunk-digest cache key (Task 5)
# ---------------------------------------------------------------------------

from emcee.config import Chunking as _Chunking


def test_chunked_sends_packed_chunks_not_sentences():
    speech = FakeSpeechProvider()
    render_speech_mp3(PASSAGE, speech, chunking=CHUNKED)
    assert speech.calls == [PASSAGE]


def test_chunked_paragraphs_become_chunks_with_no_newline():
    speech = FakeSpeechProvider()
    render_speech_mp3(f"{P1}\n\n{P2}", speech, chunking=Chunking(100, False))
    assert speech.calls == [P1, P2]
    assert all("\n" not in c for c in speech.calls)
    assert speech.context == [(None, P2), (P1, None)]


def test_chunked_trailing_blank_paragraph_makes_no_empty_call():
    speech = FakeSpeechProvider()
    render_speech_mp3(f"{P1}\n\n{P2}\n\n  \n", speech, chunking=Chunking(100, False))
    assert speech.calls == [P1, P2]


def test_chunked_empty_text_is_one_call_as_before():
    # Pre-feature, _split_sentences("") was [""], i.e. one (empty) call; the
    # planner keeps exactly that, so this path is unchanged.
    speech = FakeSpeechProvider()
    render_speech_mp3("  \n ", speech, chunking=CHUNKED)
    assert speech.calls == [""]


def test_room_tone_applied_only_when_enabled(monkeypatch):
    seen = []

    def recorder(pcm, framerate, channels, *, seed_text):
        seen.append(seed_text)
        return pcm

    monkeypatch.setattr("emcee.audio.fill_room_tone", recorder)
    text = f"{P1}\n\n{P2}"
    render_speech_mp3(text, FakeSpeechProvider(), chunking=Chunking(100, False))
    assert seen == []
    render_speech_mp3(text, FakeSpeechProvider(), chunking=Chunking(100, True))
    assert seen == [text]


def _key(text, chunking):
    from emcee.audio import _render_key
    return _render_key(text, FakeSpeechProvider(), chunking=chunking, bed_key="", loud_key="")


def test_cache_key_chunked_changes_with_planned_chunks():
    text = f"{P1} {P2}"  # 149 chars: one chunk at 250, two at 100
    assert _key(text, _Chunking(250, True)) != _key(text, _Chunking(100, True))
    assert _key(text, _Chunking(250, True)) == _key(text, _Chunking(260, True))


def test_cache_key_tone_part():
    off, on = _key("Hello there.", _Chunking(250, False)), _key("Hello there.", _Chunking(250, True))
    assert off != on
    digest = _chunk_digest("Hello there.", 250)
    assert off == _hashlib.sha256(
        f"Hello there.\nfake-voice\nfake-model\nchunk=True\nchunks={digest}".encode()
    ).hexdigest()  # no "tone=" when room tone is off


def test_cache_key_changes_with_room_tone_version(monkeypatch):
    v1 = _key("Hello there.", CHUNKED)
    monkeypatch.setattr("emcee.audio.ROOM_TONE_VERSION", "v2")
    assert _key("Hello there.", CHUNKED) != v1


def test_cache_key_unchunked_still_the_pre_feature_formula():
    assert _key("Hello there.", None) == _hashlib.sha256(
        "Hello there.\nfake-voice\nfake-model\nchunk=False".encode()).hexdigest()


def test_unchunked_collapses_whitespace_before_send_and_locate():
    speech = FakeSpeechProvider()
    render_speech_mp3(f"{P1}\n\n{P2}", speech, chunking=None)
    assert speech.calls == [f"{P1} {P2}"]
    # A wrap inside a sentence: only collapsing BEFORE _locate_block keeps the
    # probe calls newline-free (a break after a period is split away anyway).
    wrapped = "Tonight we go back to Portland in the\nspring of 1974. The band was on fire.\n\n" \
              "Listen for the long\njam after Truckin'. It stretches out and turns quiet."
    blocked = FakeSpeechProvider(block="long jam")
    with pytest.raises(SpeechBlocked) as ei:
        render_speech_mp3(wrapped, blocked, chunking=None)
    assert len(blocked.calls) > 1  # the whole passage, then the locating probes
    assert all("\n" not in c for c in blocked.calls)
    assert "\n" not in ei.value.text


def test_process_package_forwards_configured_chunk_chars_and_room_tone(tmp_path, monkeypatch):
    two = ("First sentence here, long enough to stand. "
           "Second sentence here, also long enough.")
    seen = []
    monkeypatch.setattr("emcee.audio.fill_room_tone",
                        lambda pcm, fr, ch, *, seed_text: (seen.append(seed_text), pcm)[1])

    def calls(**tts):
        speech = FakeSpeechProvider()
        _process(_config(tmp_path / str(len(seen)) / str(tts), chunk=True, **tts),
                 _pkg(tmp_path / str(len(seen)) / str(tts)), speech,
                 make_notes(set_intros={"1": two, "2": "b"}, outro="o"))
        return [c for c in speech.calls if c not in ("b", "o")]

    assert calls() == [two]                                        # default ceiling 250
    assert seen  # default room_tone = true reaches the renderer
    seen.clear()
    assert len(calls(chunk_chars=50, room_tone=False)) == 2        # ceiling 50 splits it
    assert seen == []


# ---------------------------------------------------------------------------
# Content-filter narrowing inside the chunk loop (Task 6, strict surface)
# ---------------------------------------------------------------------------

from emcee.audio import _split_sentences

_C = _Chunking(250, False)
_S1, _S2, _S3 = _split_sentences(PASSAGE)
_TAKE = int(0.3 * 24000)        # one fake take, in samples
_GAP = int(24000 * (_SILENCE_MS / 1000))
_M = ("The first half of the middle thought is here. "
      "The climax lands in the second half.")


def test_chunked_cross_sentence_block_falls_back_to_the_takes():
    speech = FakeSpeechProvider(block="here. The climax")
    data = render_speech_mp3(PASSAGE, speech, chunking=_C)
    assert data.startswith(b"\xff")
    assert speech.calls == [PASSAGE, _S1, _S2, _S3]


def test_chunked_fallback_is_reported(capsys):
    speech = FakeSpeechProvider(block="here. The climax")
    _chunked_pcm(PASSAGE, speech, chunking=_C)
    out = capsys.readouterr().out
    assert "content filter blocked chunk 1; rendered from its 3 sentences (3 extra calls)" in out


def test_chunked_located_block_prints_no_fallback_line(capsys):
    speech = FakeSpeechProvider(block="climax")
    with pytest.raises(SpeechBlocked):
        _chunked_pcm(PASSAGE, speech, chunking=_C)
    assert "content filter blocked chunk" not in capsys.readouterr().out


def test_chunked_fallback_audio_is_the_takes_joined():
    speech = FakeSpeechProvider(block="here. The climax")
    pcm, rate, channels = _chunked_pcm(PASSAGE, speech, chunking=_C)
    assert (rate, channels) == (24000, 1)
    assert len(pcm) == (3 * _TAKE + 2 * _GAP) * 2
    assert len(speech.calls) == 4


def test_chunked_fallback_chunk_keeps_its_neighbours_on_both_sides():
    speech = FakeSpeechProvider(block="here. The climax")
    m1, m2 = _split_sentences(_M)
    pcm, _, _ = _chunked_pcm(f"{P1}\n\n{_M}\n\n{P2}", speech, chunking=Chunking(100, False))
    assert speech.calls == [P1, _M, m1, m2, P2]
    assert len(pcm) == (4 * _TAKE + 3 * _GAP) * 2


def test_chunked_one_piece_block_is_reraised_not_resent():
    speech = FakeSpeechProvider(block="climax")
    chunk = "The climax comes too early here."
    with pytest.raises(SpeechBlocked) as ei:
        render_speech_mp3(chunk, speech, chunking=_C)
    assert ei.value.text == chunk
    assert speech.calls == [chunk]


def _bed(tmp_path):
    bed_pcm, bed_rate, _, _ = load_bed_pcm(_bed_file(tmp_path))
    return bed_pcm, bed_rate


def test_chunked_block_with_bed_narrows_and_falls_back(tmp_path):
    bed_pcm, bed_rate = _bed(tmp_path)
    speech = FakeSpeechProvider(block="climax")
    with pytest.raises(SpeechBlocked) as ei:
        render_speech_mp3(PASSAGE, speech, chunking=_C, bed_pcm=bed_pcm, bed_rate=bed_rate)
    assert ei.value.text == _S2 and ei.value.whole_passage is False
    assert speech.calls == [PASSAGE, _S1, _S2]

    speech = FakeSpeechProvider(block="here. The climax")
    data = render_speech_mp3(PASSAGE, speech, chunking=_C, bed_pcm=bed_pcm, bed_rate=bed_rate)
    assert data.startswith(b"\xff")
    assert speech.calls == [PASSAGE, _S1, _S2, _S3]


# --- sampling in the render key (Qwen's legacy baseline keeps today's key) ---
from types import SimpleNamespace as _N

from emcee.audio import _render_key
from emcee.tts.registry import HIGGS_AUDIO_V3_4B_8BIT, QWEN_LEGACY_BASELINE, Sampling

_QWEN_MODEL = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16"
# Computed on the code at 04e1bb9c, before `_render_key` knew about sampling.
QWEN_KEY_TODAY = "1e6a65bb378a9de5eb08be48840cbdb66f2c2b1e21c42484d93c11c032253b67"


def _skey(speech) -> str:
    return _render_key("Hello there, and welcome.", speech, chunking=Chunking(250, True),
                       bed_key="", loud_key="\nloud=1")


def test_qwen_key_unchanged_at_baseline():
    s = _N(voice="clone:0123456789abcdef", model=_QWEN_MODEL,
           sampling=QWEN_LEGACY_BASELINE.as_dict())
    assert _skey(s) == QWEN_KEY_TODAY


def test_qwen_key_changes_off_baseline():
    s = _N(voice="clone:0123456789abcdef", model=_QWEN_MODEL,
           sampling=Sampling(0.9, 0.95, 40).as_dict())
    assert _skey(s) != QWEN_KEY_TODAY


def test_higgs_key_always_includes_sampling():
    base = dict(voice="clone:0123456789abcdef", model=HIGGS_AUDIO_V3_4B_8BIT)
    with_s = _N(**base, sampling=Sampling(0.7, 0.95, 40).as_dict())
    assert _skey(with_s) != _skey(_N(**base, sampling=None))


def test_int_and_float_sampling_give_one_key():
    base = dict(voice="v", model=HIGGS_AUDIO_V3_4B_8BIT)
    a = _N(**base, sampling=Sampling(1, 1, 40).as_dict())
    b = _N(**base, sampling=Sampling(1.0, 1.0, 40).as_dict())
    assert _skey(a) == _skey(b)


def test_hosted_key_unchanged():
    s = _N(voice="clone:0123456789abcdef", model=_QWEN_MODEL, sampling=None)
    assert _skey(s) == QWEN_KEY_TODAY
    assert _skey(_N(voice="clone:0123456789abcdef", model=_QWEN_MODEL)) == QWEN_KEY_TODAY
