import io
import struct

import pytest

from whistle_server.protocol import LANGUAGES, Transcript, normalize_language, parse_keywords
from whistle_server.worker import read_exact, transcribe_session


def test_languages_language_tags_and_keywords():
    assert set(LANGUAGES) == {"de", "en", "fr", "es", "it", "nl", "pl"}
    assert normalize_language("de-DE") == "de"
    assert normalize_language("pt-BR") is None
    assert normalize_language(None) is None
    assert parse_keywords("Fynn, Hue\nWohnzimmer\n Fynn ") == [
        "Fynn",
        "Hue",
        "Wohnzimmer",
    ]


@pytest.mark.parametrize(
    "value",
    [None, [42], ["x" * 101], [str(index) for index in range(101)]],
)
def test_invalid_keywords_are_rejected(value):
    with pytest.raises(ValueError):
        parse_keywords(value)


def test_pending_text_is_replaced_until_a_final_worker_result():
    text = Transcript()
    assert text.update({"text": "Mach", "pending": "das Li", "language": "de"})["text"] == "Mach das Li"
    assert text.update({"text": "", "pending": "das Licht"})["text"] == "Mach das Licht"
    assert text.update({"text": "das Licht", "pending": "an"})["text"] == "Mach das Licht an"
    assert text.update({"text": "an", "pending": ""}, final=True) == {
        "type": "final",
        "text": "Mach das Licht an",
        "language": "de",
    }


def test_worker_consumes_frames_while_they_arrive_and_flushes_final_tail():
    events = []
    pcm = struct.pack("<hhh", -32768, 0, 32767)
    wire = io.BytesIO(struct.pack("!I", len(pcm)) + pcm + struct.pack("!I", 0))

    class Model:
        def stream(self, chunks, language, keywords):
            assert language == "de" and keywords == ["Hue"]
            for chunk in chunks:
                assert list(chunk) == [-1.0, 0.0, 32767 / 32768]
                yield {"text": "Schalte", "pending": "Hue", "language": "de"}
                assert events[0]["type"] == "partial"
                assert wire.tell() < len(wire.getvalue())
            yield {"text": "Hue ein", "pending": "", "language": "de"}

    transcribe_session(Model(), wire, {"language": "de", "keywords": ["Hue"]}, events.append)
    assert [event["type"] for event in events] == ["partial", "final"]
    assert events[-1]["text"] == "Schalte Hue ein"


def test_broken_pipe_is_not_a_successful_final():
    with pytest.raises(EOFError):
        read_exact(io.BytesIO(b"x"), 2)
