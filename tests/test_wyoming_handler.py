import asyncio

from wyoming.asr import Transcript, Transcribe
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.event import Event
from wyoming.info import Describe, Info

from whistle_server.server import WhistleEventHandler


class FakeWorker:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.events = asyncio.Queue()
        self.options = None
        self.frames = []
        self.closed = False

    async def begin(self, options):
        self.options = options

    async def audio(self, frame):
        self.frames.append(frame)
        if frame:
            await self.events.put({"type": "partial", "text": "Hallo", "language": "de"})
        else:
            await self.events.put({"type": "final", "text": "Hallo Fynn", "language": "de"})

    async def receive(self, timeout=30):
        return await asyncio.wait_for(self.events.get(), timeout)

    async def close(self):
        self.closed = True


class CapturingHandler(WhistleEventHandler):
    def __init__(self, worker):
        super().__init__(None, None, worker=worker, keywords=["Fynn"])
        self.written = []

    async def write_event(self, event):
        self.written.append(event)


async def test_wyoming_handler_advertises_asr_and_emits_only_final_transcript():
    worker = FakeWorker()
    handler = CapturingHandler(worker)

    assert await handler.handle_event(Describe().event())
    info = Info.from_event(handler.written.pop()).asr[0]
    assert info.name == "cactus-whistle"
    assert info.models[0].languages == ["en", "de", "fr", "es", "it", "nl", "pl"]
    assert info.supports_transcript_streaming is False
    assert info.requires_external_vad is True

    assert await handler.handle_event(Transcribe(language="de-DE").event())
    assert await handler.handle_event(AudioStart(rate=16000, width=2, channels=1).event())
    assert await handler.handle_event(
        AudioChunk(rate=16000, width=2, channels=1, audio=b"\0\0" * 800).event()
    )
    assert await handler.handle_event(AudioStop().event())

    assert worker.options == {"language": "de", "keywords": ["Fynn"]}
    assert worker.frames[-1] == b""
    assert len(handler.written) == 1
    transcript = Transcript.from_event(handler.written[0])
    assert transcript.text == "Hallo Fynn"
    assert not worker.lock.locked()


async def test_wyoming_handler_rejects_audio_format_changes():
    worker = FakeWorker()
    handler = CapturingHandler(worker)
    assert await handler.handle_event(AudioStart(rate=16000, width=2, channels=1).event())
    assert not await handler.handle_event(
        AudioChunk(rate=48000, width=2, channels=1, audio=b"\0\0").event()
    )
    assert handler.written[0].type == "error"
    assert worker.closed


async def test_wyoming_handler_rejects_parallel_model_sessions():
    worker = FakeWorker()
    first = CapturingHandler(worker)
    second = CapturingHandler(worker)
    assert await first.handle_event(AudioStart(rate=16000, width=2, channels=1).event())
    assert not await second.handle_event(AudioStart(rate=16000, width=2, channels=1).event())
    assert second.written[0].type == "error"
    await first.disconnect()
    assert worker.closed
