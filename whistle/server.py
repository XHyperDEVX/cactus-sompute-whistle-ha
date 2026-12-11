#!/usr/bin/env python3
"""Wyoming ASR server backed by Cactus Whistle."""

from __future__ import annotations

import argparse
import array
import asyncio
import json
import logging
import os
import queue
import sys
import threading
import time
from functools import partial
from pathlib import Path
from typing import Optional

from wyoming.asr import TranscriptChunk, TranscriptStart, TranscriptStop, Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioChunkConverter, AudioStart, AudioStop
from wyoming.event import Event
from wyoming.info import AsrModel, AsrProgram, Attribution, Describe, Info
from wyoming.server import AsyncEventHandler, AsyncServer

LOGGER = logging.getLogger("cactus_whistle")
MODEL_LANGUAGES = ["en", "de", "fr", "es", "it", "nl", "pl"]
TARGET_RATE = 16_000
TARGET_WIDTH = 2
TARGET_CHANNELS = 1
STREAM_CHUNK_SECONDS = 1.0


def get_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=10300)
    parser.add_argument("--language", default="auto", choices=["auto", *MODEL_LANGUAGES])
    parser.add_argument("--keywords-file", type=Path, required=True)
    parser.add_argument("--max-audio-seconds", type=int, default=120)
    parser.add_argument("--log-level", default="info", choices=["debug", "info", "warning", "error"])
    args = parser.parse_args()
    if not 1 <= args.max_audio_seconds <= 600:
        parser.error("--max-audio-seconds must be between 1 and 600")
    return args


def load_keywords(path: Path) -> list[str]:
    try:
        options = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise RuntimeError(f"Cannot read app options ({err})") from err
    return [line.strip() for line in options.get("keywords", "").splitlines() if line.strip()]


class WhistleHandler(AsyncEventHandler):
    def __init__(self, reader, writer, model, info: Info, args, keywords: list[str], model_lock: threading.Lock, stream_slots: dict[str, int]):
        super().__init__(reader, writer)
        self.model = model
        self.info = info
        self.args = args
        self.keywords = keywords
        self.model_lock = model_lock
        self.stream_slots = stream_slots
        self.has_stream_slot = False
        self.request: Optional[Transcribe] = None
        self.converter: Optional[AudioChunkConverter] = None
        self.audio_seconds = 0.0
        self.input_chunks: Optional[queue.Queue[Optional[bytes]]] = None
        self.stream_updates: Optional[asyncio.Queue[tuple[str, object]]] = None
        self.stream_worker: Optional[asyncio.Task] = None
        self.stream_sender: Optional[asyncio.Task] = None
        self.pending_pcm = bytearray()
        self.stream_started_at = 0.0
        self.stream_final_text = ""
        self.stream_language: Optional[str] = None
        self.stream_error: Optional[str] = None

    async def handle_event(self, event: Event) -> bool:
        if Describe.is_type(event.type):
            await self.write_event(self.info.event())
        elif Transcribe.is_type(event.type):
            self._reset_audio()
            self.request = Transcribe.from_event(event)
            LOGGER.debug("Transcription request received")
        elif AudioStart.is_type(event.type):
            if self.request is None:
                LOGGER.warning("Ignoring audio stream without a transcribe request")
                return True
            if self.stream_slots["active"] >= self.stream_slots["limit"]:
                LOGGER.warning("Rejecting audio stream: all bounded audio buffers are occupied")
                self.request = None
                await self._send_error("Whistle is busy; please retry")
                return True
            self.stream_slots["active"] += 1
            self.has_stream_slot = True
            source = AudioStart.from_event(event)
            self.converter = AudioChunkConverter(rate=TARGET_RATE, width=TARGET_WIDTH, channels=TARGET_CHANNELS)
            self.audio_seconds = 0.0
            self.stream_started_at = time.perf_counter()
            self.stream_final_text = ""
            self.stream_language = self.request.language
            self.stream_error = None
            LOGGER.debug("Audio started: rate=%d width=%d channels=%d", source.rate, source.width, source.channels)
            self.input_chunks = queue.Queue()
            self.stream_updates = asyncio.Queue()
            await self.write_event(TranscriptStart(language=self.request.language).event())
            self.stream_sender = asyncio.create_task(self._send_stream_updates())
            loop = asyncio.get_running_loop()
            language = self.request.language or self.args.language
            if language == "auto":
                language = None
            keywords = list(dict.fromkeys([
                *self.keywords,
                *(self.request.transcript_names or []),
                *(self.request.transcript_terms or []),
            ]))
            self.stream_worker = asyncio.create_task(asyncio.to_thread(
                self._stream_worker, loop, self.input_chunks, language, keywords
            ))
        elif AudioChunk.is_type(event.type):
            if self.converter is None:
                LOGGER.warning("Ignoring audio chunk outside an audio stream")
                return True
            chunk = self.converter.convert(AudioChunk.from_event(event))
            self.audio_seconds += chunk.seconds
            if self.audio_seconds > self.args.max_audio_seconds:
                if self.input_chunks is not None:
                    self._discard_queued_audio()
                    self.input_chunks.put_nowait(None)
                if self.stream_worker is not None:
                    await self.stream_worker
                if self.stream_sender is not None:
                    await self.stream_sender
                self.request = None
                self._reset_audio()
                await self._send_error("Audio exceeds configured maximum duration")
                return True
            self.pending_pcm.extend(chunk.audio)
            chunk_bytes = int(TARGET_RATE * TARGET_WIDTH * STREAM_CHUNK_SECONDS)
            chunk_bytes -= chunk_bytes % TARGET_WIDTH
            while len(self.pending_pcm) >= chunk_bytes:
                self.input_chunks.put_nowait(bytes(self.pending_pcm[:chunk_bytes]))
                del self.pending_pcm[:chunk_bytes]
        elif AudioStop.is_type(event.type):
            if self.request is None or self.converter is None:
                LOGGER.warning("Ignoring audio-stop without a complete transcription request")
                return True
            await self._finish_stream()
        else:
            LOGGER.debug("Ignoring unsupported Wyoming event: %s", event.type)
        return True

    async def _finish_stream(self) -> None:
        if self.input_chunks is None:
            return
        if self.pending_pcm:
            self.input_chunks.put_nowait(bytes(self.pending_pcm))
            self.pending_pcm.clear()
        self.input_chunks.put_nowait(None)
        try:
            if self.stream_worker is not None:
                await self.stream_worker
            if self.stream_sender is not None:
                await self.stream_sender
            if self.stream_error:
                await self._send_error("Whistle transcription failed; see app logs")
                return
            elapsed = time.perf_counter() - self.stream_started_at
            LOGGER.info(
                "Streaming transcription completed: duration=%.2fs elapsed=%.3fs chars=%d language=%s",
                self.audio_seconds,
                elapsed,
                len(self.stream_final_text),
                self.stream_language or "unknown",
            )
            # Keep sending the standard final event for clients that do not
            # consume Wyoming's optional partial-transcript events.
            await self.write_event(Transcript(text=self.stream_final_text, language=self.stream_language).event())
            await self.write_event(TranscriptStop().event())
        finally:
            self.request = None
            self._reset_audio()

    def _discard_queued_audio(self) -> None:
        if self.input_chunks is None:
            return
        while True:
            try:
                self.input_chunks.get_nowait()
            except queue.Empty:
                return

    def _stream_worker(
        self,
        loop: asyncio.AbstractEventLoop,
        input_chunks: queue.Queue[Optional[bytes]],
        language: Optional[str],
        keywords: list[str],
    ) -> None:
        committed: list[str] = []
        last_pending = ""
        last_language = language

        def publish(kind: str, payload: object) -> None:
            if self.stream_updates is not None:
                loop.call_soon_threadsafe(self.stream_updates.put_nowait, (kind, payload))

        def float_chunks():
            while True:
                pcm = input_chunks.get()
                if pcm is None:
                    return
                samples = array.array("h")
                samples.frombytes(pcm)
                if sys.byteorder != "little":
                    samples.byteswap()
                yield [sample / 32768.0 for sample in samples]

        try:
            with self.model_lock:
                for step in self.model.stream(float_chunks(), language=language, keywords=keywords or None):
                    text = str(step.get("text", "")).strip()
                    if text:
                        committed.append(text)
                    last_pending = str(step.get("pending", "")).strip()
                    last_language = step.get("language") or last_language
                    LOGGER.debug(
                        "Whistle stream pass: received=%.2fs pass_ms=%s",
                        step.get("received", 0.0),
                        step.get("pass_ms", "n/a"),
                    )
                    live_text = " ".join(part for part in [" ".join(committed), last_pending] if part)
                    publish("chunk", {"text": live_text, "language": last_language})
            final_text = " ".join(part for part in [" ".join(committed), last_pending] if part).strip()
            publish("done", {"text": final_text, "language": last_language})
        except Exception as err:
            LOGGER.exception("Whistle streaming transcription failed")
            publish("error", str(err))

    async def _send_stream_updates(self) -> None:
        assert self.stream_updates is not None
        while True:
            kind, payload = await self.stream_updates.get()
            if kind == "chunk":
                update = payload
                assert isinstance(update, dict)
                self.stream_language = update["language"]
                await self.write_event(TranscriptChunk(text=update["text"]).event())
            elif kind == "done":
                result = payload
                assert isinstance(result, dict)
                self.stream_final_text = result["text"]
                self.stream_language = result["language"]
                return
            elif kind == "error":
                self.stream_error = str(payload)
                return

    async def _send_error(self, message: str) -> None:
        await self.write_event(Event(type="error", data={"code": 1, "text": message}))

    def _reset_audio(self) -> None:
        if self.has_stream_slot:
            self.stream_slots["active"] -= 1
            self.has_stream_slot = False
        self.converter = None
        self.audio_seconds = 0.0
        self.input_chunks = None
        self.stream_updates = None
        self.stream_worker = None
        self.stream_sender = None
        self.pending_pcm.clear()

    async def disconnect(self) -> None:
        self.request = None
        if self.stream_sender is not None and not self.stream_sender.done():
            self.stream_sender.cancel()
            await asyncio.gather(self.stream_sender, return_exceptions=True)
        if self.input_chunks is not None:
            self._discard_queued_audio()
            self.input_chunks.put_nowait(None)
        if self.stream_worker is not None:
            await self.stream_worker
        self._reset_audio()


async def main() -> None:
    args = get_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper()),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    os.makedirs(os.environ.get("XDG_CACHE_HOME", "/data/.cache"), exist_ok=True)
    keywords = load_keywords(args.keywords_file)
    LOGGER.info("Loading Cactus Whistle (language=%s, keyword_count=%d)", args.language, len(keywords))
    try:
        import cactus

        model = await asyncio.to_thread(cactus.Whistle)
        # A short silence request forces the native library to load the model now,
        # so the listener is not advertised ready until first-run setup succeeds.
        await asyncio.to_thread(model.transcribe, [0.0] * 1600, language="en")
    except Exception:
        LOGGER.exception("Unable to initialize Cactus Whistle")
        raise

    model_info = Info(
        asr=[
            AsrProgram(
                name="cactus-whistle",
                description="Cactus Whistle local speech recognition",
                attribution=Attribution(name="Cactus Compute", url="https://cactuscompute.com/blog/whistle"),
                installed=True,
                version=cactus.__version__,
                requires_external_vad=True,
                supports_transcript_streaming=True,
                models=[
                    AsrModel(
                        name="whistle",
                        description="Whistle 16.9 MB multilingual speech model",
                        attribution=Attribution(name="Cactus Compute", url="https://huggingface.co/Cactus-Compute/whistle"),
                        installed=True,
                        languages=MODEL_LANGUAGES,
                        version=cactus.__version__,
                    )
                ],
            )
        ]
    )
    model_lock = threading.Lock()
    # Cap simultaneously buffered sessions so several clients cannot multiply
    # the configured per-utterance memory ceiling without bound.
    stream_slots = {"active": 0, "limit": 4}
    server = AsyncServer.from_uri(f"tcp://{args.host}:{args.port}")
    LOGGER.info("Whistle is ready; Wyoming listening on %s:%d", args.host, args.port)
    await server.run(partial(WhistleHandler, model=model, info=model_info, args=args, keywords=keywords, model_lock=model_lock, stream_slots=stream_slots))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        LOGGER.info("Shutdown requested")
