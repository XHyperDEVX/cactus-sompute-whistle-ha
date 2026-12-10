"""Wyoming STT server for the Home Assistant Cactus Whistle add-on.

Home Assistant's built-in Wyoming integration sends audio here while recording.
The stock Assist UI supports a final Wyoming transcript only, so Cactus partial
hypotheses are drained internally and deliberately never published.
"""
import asyncio
from contextlib import suppress
from functools import partial
import logging
import os

from wyoming.asr import Transcript, Transcribe
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.error import Error
from wyoming.event import Event
from wyoming.info import Describe
from wyoming.server import AsyncEventHandler, AsyncServer

from . import __version__
from .engine import Worker
from .protocol import (
    BYTES_PER_SECOND,
    LANGUAGES,
    MAX_AUDIO_BYTES,
    MAX_MESSAGE,
    normalize_language,
    parse_keywords,
)

_LOGGER = logging.getLogger(__name__)
_RATE = 16000
_WIDTH = 2
_CHANNELS = 1
# Cactus recommends roughly one-second samples.  Half a second keeps the
# worker genuinely streaming while avoiding a costly native call for each
# 10–20 ms Home Assistant transport frame.
_MODEL_CHUNK_BYTES = BYTES_PER_SECOND // 2


class WhistleEventHandler(AsyncEventHandler):
    """Handle one Wyoming client with exclusive access to the model worker."""

    def __init__(self, *args, worker: Worker, keywords: list[str], **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._worker = worker
        self._keywords = keywords
        self._language: str | None = None
        self._audio_bytes = 0
        self._audio_buffer = bytearray()
        self._active = False
        self._final: asyncio.Future[dict] | None = None
        self._reader_task: asyncio.Task[None] | None = None

    async def handle_event(self, event: Event) -> bool:
        """Handle discovery, ASR configuration and incoming PCM frames."""
        if Describe.is_type(event.type):
            await self.write_event(self._info_event())
            return True

        if Transcribe.is_type(event.type):
            self._language = normalize_language(Transcribe.from_event(event).language)
            return True

        if AudioStart.is_type(event.type):
            start = AudioStart.from_event(event)
            if (start.rate, start.width, start.channels) != (_RATE, _WIDTH, _CHANNELS):
                await self._error("unsupported_audio", "Expected 16 kHz mono PCM S16LE")
                return False
            return await self._begin()

        if AudioChunk.is_type(event.type):
            if not self._active:
                await self._error("invalid_audio", "Received audio without audio-start")
                return False
            if self._final is not None and self._final.done():
                await self._error("inference_failed", "Whistle ended before audio-stop")
                await self._abort_session()
                return False
            audio_chunk = AudioChunk.from_event(event)
            if (audio_chunk.rate, audio_chunk.width, audio_chunk.channels) != (
                _RATE,
                _WIDTH,
                _CHANNELS,
            ):
                await self._error("unsupported_audio", "Audio format changed during transcription")
                await self._abort_session()
                return False
            chunk = audio_chunk.audio
            self._audio_bytes += len(chunk)
            if (
                len(chunk) > MAX_MESSAGE
                or self._audio_bytes > MAX_AUDIO_BYTES
                or len(chunk) % _WIDTH
            ):
                await self._error("invalid_audio", "Audio exceeds the supported limit")
                await self._abort_session()
                return False
            self._audio_buffer.extend(chunk)
            try:
                while len(self._audio_buffer) >= _MODEL_CHUNK_BYTES:
                    await self._worker.audio(bytes(self._audio_buffer[:_MODEL_CHUNK_BYTES]))
                    del self._audio_buffer[:_MODEL_CHUNK_BYTES]
            except (BrokenPipeError, ConnectionError, RuntimeError):
                await self._error("inference_failed", "Local speech service stopped")
                await self._abort_session()
                return False
            return True

        if AudioStop.is_type(event.type):
            if not self._active:
                await self._error("invalid_audio", "Received audio-stop without audio-start")
                return False
            if self._final is not None and self._final.done():
                await self._error("inference_failed", "Whistle ended before audio-stop")
                await self._abort_session()
                return False
            return await self._finish()

        return True

    async def disconnect(self) -> None:
        """Discard unfinished native decoder state on a client disconnect."""
        if self._active:
            await self._abort_session()

    def _info_event(self) -> Event:
        """Describe one final-only ASR program in the stable Wyoming wire form."""
        attribution = {
            "name": "Cactus Compute",
            "url": "https://cactuscompute.com/blog/whistle",
        }
        return Event(
            type="info",
            data={
                "asr": [
                    {
                        "name": "cactus-whistle",
                        "description": "Local streaming speech-to-text with Whistle",
                        "attribution": attribution,
                        "installed": True,
                        "version": __version__,
                        "models": [
                            {
                                "name": "whistle",
                                "description": "Whistle multilingual streaming model",
                                "attribution": attribution,
                                "installed": True,
                                "languages": list(LANGUAGES),
                                "version": __version__,
                            }
                        ],
                        # The Worker streams internally, but stock Assist does
                        # not consume Wyoming partial transcript events.
                        "supports_transcript_streaming": False,
                        "requires_external_vad": True,
                        "prefers_auto_gain_enabled": True,
                        "prefers_noise_reduction_enabled": True,
                    }
                ]
            },
        )

    async def _begin(self) -> bool:
        """Reserve the only Cactus stream and create its result drainer."""
        if self._worker.lock.locked():
            await self._error("busy", "Whistle is already transcribing another request")
            return False
        await self._worker.lock.acquire()
        self._active = True
        self._audio_bytes = 0
        self._audio_buffer.clear()
        self._final = asyncio.get_running_loop().create_future()
        try:
            await self._worker.begin(
                {"language": self._language, "keywords": self._keywords}
            )
            self._reader_task = asyncio.create_task(self._read_worker_results())
        except Exception:
            await self._abort_session()
            await self._error("inference_failed", "Could not start local Whistle")
            return False
        return True

    async def _read_worker_results(self) -> None:
        """Drain model partials; retain only the final result for Wyoming."""
        assert self._final is not None
        try:
            while True:
                result = await self._worker.receive(timeout=150)
                if result.get("type") == "final":
                    self._final.set_result(result)
                    return
        except Exception as err:
            if not self._final.done():
                self._final.set_exception(err)

    async def _finish(self) -> bool:
        """Flush Cactus, then emit its one supported Wyoming transcript."""
        final = self._final
        if final is None:
            await self._error("inference_failed", "Whistle stream was not initialized")
            return False
        try:
            if self._audio_buffer:
                await self._worker.audio(bytes(self._audio_buffer))
                self._audio_buffer.clear()
            await self._worker.audio(b"")
            result = await asyncio.wait_for(asyncio.shield(final), timeout=35)
            text = result.get("text", "").strip()
            if not text:
                await self._error("no_transcript", "Whistle returned no speech")
                return False
            await self.write_event(Transcript(text=text).event())
            return True
        except (TimeoutError, RuntimeError, ValueError, ConnectionError):
            await self._error("inference_failed", "Whistle could not finish the transcript")
            return False
        finally:
            await self._release_session(
                close_worker=(
                    not final.done() or final.cancelled() or final.exception() is not None
                )
            )

    async def _abort_session(self) -> None:
        """Terminate the worker after an interrupted/bad stream."""
        await self._release_session(close_worker=True)

    async def _release_session(self, *, close_worker: bool) -> None:
        """Release worker ownership exactly once."""
        if not self._active:
            return
        self._active = False
        self._audio_buffer.clear()
        reader_task, self._reader_task = self._reader_task, None
        if reader_task is not None and not reader_task.done():
            reader_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await reader_task
        if close_worker:
            await self._worker.close()
        if self._worker.lock.locked():
            self._worker.lock.release()

    async def _error(self, code: str, text: str) -> None:
        """Return a protocol error without logging speech data."""
        await self.write_event(Error(text=text, code=code).event())


async def async_main(uri: str, threads: int, keywords: list[str]) -> None:
    """Start the local model worker and Wyoming listener."""
    worker = Worker(threads)
    await worker.start()
    server = AsyncServer.from_uri(uri)
    try:
        _LOGGER.info("Whistle Wyoming server ready at %s", uri)
        await server.run(partial(WhistleEventHandler, worker=worker, keywords=keywords))
    finally:
        await server.stop()
        await worker.close()


def main() -> None:
    """Start the add-on process."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    threads = int(os.environ.get("WHISTLE_THREADS", "2"))
    if not 1 <= threads <= 16:
        raise ValueError("threads must be between 1 and 16")
    asyncio.run(
        async_main(
            os.environ.get("WHISTLE_URI", "tcp://0.0.0.0:10301"),
            threads,
            parse_keywords(os.environ.get("WHISTLE_KEYWORDS", "")),
        )
    )


if __name__ == "__main__":
    main()
