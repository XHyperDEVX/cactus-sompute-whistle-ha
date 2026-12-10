"""Persistent model worker. stdin: JSON session header, then length/PCM frames.

A zero-length frame ends the utterance. stdout: newline-delimited JSON events.
No sockets, HTTP clients, telemetry or downloads can work in this process.
"""
import array
import json
import os
from pathlib import Path
import struct
import sys

from .protocol import MAX_MESSAGE, Transcript
from .sandbox import deny_network


def read_exact(source, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = source.read(size - len(data))
        if not chunk:
            raise EOFError("Audio pipe closed")
        data.extend(chunk)
    return bytes(data)


def transcribe_session(model, source, options, emit) -> None:
    ended = False

    def chunks():
        nonlocal ended
        while True:
            size = struct.unpack("!I", read_exact(source, 4))[0]
            if size == 0:
                ended = True
                return
            if size > MAX_MESSAGE or size % 2:
                raise ValueError("Invalid PCM frame")
            pcm = array.array("h")
            pcm.frombytes(read_exact(source, size))
            if sys.byteorder != "little":
                pcm.byteswap()
            yield array.array("f", (sample / 32768.0 for sample in pcm))

    transcript = Transcript()
    results = model.stream(
        chunks(), language=options["language"], keywords=options["keywords"]
    )
    try:
        for result in results:
            emit(transcript.update(result, final=ended))
    finally:
        results.close()
    if not ended:
        raise RuntimeError("Whistle stopped before the input ended")


def main() -> None:
    # Reserve an IPC fd and redirect native/Python stdout to stderr so Cactus
    # diagnostics cannot corrupt the protocol. No network fds are inherited.
    output = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)

    def emit(event):
        output.write(json.dumps(event, ensure_ascii=False) + "\n")
        output.flush()

    try:
        deny_network()  # Fail CLOSED, before importing the Python library.
        weights = Path(os.environ["WHISTLE_MODEL"]).resolve(strict=True)
        library = Path(os.environ["CACTUS_LIB_PATH"]).resolve(strict=True)
        if not weights.is_file() or not library.is_file():
            raise ValueError("Missing local model/engine")
        import cactus
        from cactus.agent.runtime import set_threads

        set_threads(int(os.environ.get("WHISTLE_THREADS", "2")))
        model = cactus.Whistle(weights=str(weights))
        if not callable(getattr(model, "stream", None)):
            raise RuntimeError("Cactus version has no streaming API")
        emit({"type": "ready", "network": "seccomp-denied"})
        while True:
            header = sys.stdin.buffer.readline(MAX_MESSAGE + 1)
            if not header:
                return
            if len(header) > MAX_MESSAGE or not header.endswith(b"\n"):
                raise ValueError("Invalid session header")
            options = json.loads(header)
            transcribe_session(model, sys.stdin.buffer, options, emit)
    except Exception as exc:
        # No audio, keywords, transcript, token or upstream exception text in logs.
        emit({"type": "error", "code": "worker_failed", "detail": type(exc).__name__})
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
