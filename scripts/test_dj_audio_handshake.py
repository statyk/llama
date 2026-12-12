"""emcee's `DJAudioBlock` and llama's hand-kept `DJAudio` copy must stay
shape-compatible. The two packages never import each other, so the check
lives here, the one place that may import both."""
import pytest

from emcee.models import DJAudioBlock
from emcee.models import TTSRecord
from llama.models import DJAudio


_TTS = [
    TTSRecord(backend="voxtral", model="m", voice="v"),
    TTSRecord(backend="mlx_audio", model="higgs-audio-v3-4b-8bit", voice="clone:x",
              sampling={"temperature": 0.7, "top_k": 40, "top_p": 0.95}),
]


@pytest.mark.parametrize("tts", _TTS, ids=["hosted", "mlx_sampling"])
@pytest.mark.parametrize("title", ["Gravel & Steel", None])
def test_emcee_dj_audio_block_parses_as_llama_dj_audio(title, tts):
    block = DJAudioBlock(
        set_intros={"1": "dj-audio/set1-intro.mp3"}, outro="dj-audio/99-outro.mp3",
        presenter="casey", profile="bluegrass", profile_source="artist",
        tts=tts,
        voiced_on="2026-11-04", title=title).model_dump()
    parsed = DJAudio.model_validate(block)
    assert parsed.title == title
    assert parsed.model_dump() == block
