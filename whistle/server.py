#!/usr/bin/env python3
"""Wyoming ASR server backed by Cactus Whistle."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import os
import tempfile
import time
import wave
from functools import partial
from pathlib import Path
from typing import Optional

from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioChunkConverter, AudioStart, AudioStop
from wyoming.event import Event
from wyoming.info import AsrModel, AsrProgram, Attribution, Describe, Info
from wyoming.server import AsyncEventHandler, AsyncServer

LOGGER = logging.getLogger("cactus_whistle")
MODEL_LANGUAGES = ["en", "de", "fr", "es", "it", "nl", "pl"]
TARGET_RATE = 16_000
TARGET_WIDTH = 2
TARGET_CHANNELS = 1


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
    def __init__(self, reader, writer, model, info: Info, args, keywords: list[str], semaphore: asyncio.Semaphore, stream_slots: dict[str, int]):
        super().__init__(reader, writer)
        self.model = model
        self.info = info
        self.args = args
        self.keywords = keywords
        self.semaphore = semaphore
        self.stream_slots = stream_slots
        self.has_stream_slot = False
        self.request: Optional[Transcribe] = None
        self.converter: Optional[AudioChunkConverter] = None
        self.audio = io.BytesIO()
        self.audio_seconds = 0.0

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
            self.audio = io.BytesIO()
            self.audio_seconds = 0.0
            LOGGER.debug("Audio started: rate=%d width=%d channels=%d", source.rate, source.width, source.channels)
        elif AudioChunk.is_type(event.type):
            if self.converter is None:
                LOGGER.warning("Ignoring audio chunk outside an audio stream")
                return True
            chunk = self.converter.convert(AudioChunk.from_event(event))
            self.audio_seconds += chunk.seconds
            if self.audio_seconds > self.args.max_audio_seconds:
                await self._send_error("Audio exceeds configured maximum duration")
                self.request = None
                self._reset_audio()
                return True
            self.audio.write(chunk.audio)
        elif AudioStop.is_type(event.type):
            if self.request is None or self.converter is None:
                LOGGER.warning("Ignoring audio-stop without a complete transcription request")
                return True
            await self._transcribe()
        else:
            LOGGER.debug("Ignoring unsupported Wyoming event: %s", event.type)
        return True

    async def _transcribe(self) -> None:
        request = self.request
        audio_seconds = self.audio_seconds
        pcm = self.audio.getvalue()
        self.request = None
        self._reset_audio()
        if not pcm:
            await self.write_event(Transcript(text="", language="").event())
            return

        language = request.language or self.args.language
        if language == "auto":
            language = None
        names = request.transcript_names or []
        terms = request.transcript_terms or []
        keywords = list(dict.fromkeys([*self.keywords, *names, *terms]))
        started = time.perf_counter()
        try:
            async with self.semaphore:
                result = await asyncio.to_thread(self._run_model, pcm, language, keywords)
            elapsed = time.perf_counter() - started
            text = str(result.get("text", "")).strip()
            detected_language = result.get("language") or language
            LOGGER.info(
                "Transcription completed: duration=%.2fs elapsed=%.3fs chars=%d language=%s ttft_ms=%s decode_tps=%s",
                audio_seconds,
                elapsed,
                len(text),
                detected_language or "unknown",
                result.get("ttft_ms", "n/a"),
                result.get("decode_tps", "n/a"),
            )
            await self.write_event(Transcript(text=text, language=detected_language).event())
        except Exception:
            LOGGER.exception("Whistle transcription failed")
            await self._send_error("Whistle transcription failed; see app logs")

    def _run_model(self, pcm: bytes, language: Optional[str], keywords: list[str]) -> dict:
        with tempfile.NamedTemporaryFile(prefix="whistle-", suffix=".wav", dir="/tmp") as wav_path:
            with wave.open(wav_path, "wb") as wav_file:
                wav_file.setnchannels(TARGET_CHANNELS)
                wav_file.setsampwidth(TARGET_WIDTH)
                wav_file.setframerate(TARGET_RATE)
                wav_file.writeframes(pcm)
            wav_path.flush()
            return self.model.transcribe(wav_path.name, language=language, keywords=keywords or None)

    async def _send_error(self, message: str) -> None:
        await self.write_event(Event(type="error", data={"code": 1, "text": message}))

    def _reset_audio(self) -> None:
        if self.has_stream_slot:
            self.stream_slots["active"] -= 1
            self.has_stream_slot = False
        self.converter = None
        self.audio.close()
        self.audio = io.BytesIO()
        self.audio_seconds = 0.0

    async def disconnect(self) -> None:
        self.request = None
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
    semaphore = asyncio.Semaphore(1)
    # Cap simultaneously buffered sessions so several clients cannot multiply
    # the configured per-utterance memory ceiling without bound.
    stream_slots = {"active": 0, "limit": 4}
    server = AsyncServer.from_uri(f"tcp://{args.host}:{args.port}")
    LOGGER.info("Whistle is ready; Wyoming listening on %s:%d", args.host, args.port)
    await server.run(partial(WhistleHandler, model=model, info=model_info, args=args, keywords=keywords, semaphore=semaphore, stream_slots=stream_slots))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        LOGGER.info("Shutdown requested")
