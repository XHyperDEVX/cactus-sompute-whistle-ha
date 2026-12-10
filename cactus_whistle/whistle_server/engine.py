"""Async pipe transport to one serialized model worker."""
import asyncio
import json
import os
from pathlib import Path
import struct
import sys


class Worker:
    def __init__(self, threads: int = 2):
        self.process = None
        self.threads = threads
        self.lock = asyncio.Lock()

    async def start(self):
        if self.process is not None and self.process.returncode is None:
            return
        # Deliberately do not forward Supervisor tokens, proxy settings or keys.
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "LANG": "C.UTF-8", "HOME": "/tmp", "PYTHONUNBUFFERED": "1",
            "CACTUS_TELEMETRY": "0", "DO_NOT_TRACK": "1",
            "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
            "WHISTLE_MODEL": os.environ.get("WHISTLE_MODEL", "/opt/whistle/assets/whistle.cact"),
            "CACTUS_LIB_PATH": os.environ.get("CACTUS_LIB_PATH", "/opt/whistle/assets/libcactus.so"),
            "WHISTLE_THREADS": str(self.threads),
        }
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "whistle_server.worker",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, close_fds=True,
            cwd=str(Path(__file__).resolve().parent.parent), env=env,
            limit=262144,
        )
        try:
            event = await self.receive(timeout=60)
            if event != {"type": "ready", "network": "seccomp-denied"}:
                raise RuntimeError("Worker failed initialization or sandbox verification")
        except BaseException:
            await self.close()
            raise

    async def begin(self, options):
        await self.start()
        self.process.stdin.write(json.dumps(options).encode() + b"\n")
        await self.process.stdin.drain()

    async def audio(self, pcm: bytes):
        self.process.stdin.write(struct.pack("!I", len(pcm)) + pcm)
        await self.process.stdin.drain()

    async def receive(self, timeout=30):
        async with asyncio.timeout(timeout):
            line = await self.process.stdout.readline()
        if not line:
            raise RuntimeError("Worker exited")
        event = json.loads(line)
        if not isinstance(event, dict) or event.get("type") == "error":
            raise RuntimeError("Inference worker failed; check engine/model and seccomp support")
        return event

    async def close(self):
        process, self.process = self.process, None
        if process is None:
            return
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
        try:
            async with asyncio.timeout(3):
                await process.wait()
        except TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
