# Cactus Whistle – Home Assistant add-on

A small, local **Home Assistant add-on** that runs Cactus Compute's Whistle model as a [Wyoming Protocol](https://github.com/rhasspy/wyoming) speech-to-text server. It has **no custom integration**, **no dashboard card**, **no Web UI**, and no separate client API.

Home Assistant connects through its built-in **Wyoming Protocol** integration and can then use Whistle as the STT engine of an Assist pipeline.

## Important: live text in Assist

The add-on streams microphone PCM to Whistle as it arrives and Whistle decodes it continuously. However, the current stock Home Assistant Assist pipeline/UI does **not expose or render partial STT hypotheses from a Wyoming STT provider**. It consumes the final `Transcript` and then continues intent processing.

Accordingly, this add-on deliberately sends **only the final transcript** to Home Assistant. There is no custom card, event, entity state, recorder entry, or workaround pretending to add unsupported live text. If Home Assistant adds an official partial-transcript path for Wyoming/Assist, that can be added later without changing the model worker.

## Installation

1. Put this repository in an add-on repository that Home Assistant can access.
2. In Home Assistant go to **Settings → Add-ons → Add-on Store → menu → Repositories** and add the repository URL.
3. Install **Cactus Whistle**, set optional decoder keywords and the CPU-thread limit, then start it.
4. Go to **Settings → Devices & services → Add integration → Wyoming Protocol**. Enter host `cactus_whistle` and port `10301` (the internal add-on DNS name on Home Assistant OS/Supervised).
5. Go to **Settings → Voice assistants**, edit the desired Assist pipeline, and select the Whistle STT engine.

Whistle accepts 16 kHz, mono, signed 16-bit PCM, which is the format Home Assistant negotiates through Wyoming. Supported transcription languages are English, German, French, Spanish, Italian, Dutch, and Polish. The built-in integration lists these to Assist.

## Add-on options

| Option | Default | Description |
| --- | ---: | --- |
| `threads` | `2` | CPU threads for Cactus inference (`1`–`16`). |
| `keywords` | empty | Optional comma- or newline-separated words/phrases used as Whistle decode biasing. Max. 100 entries. |

A language is selected by the Assist pipeline. Regional tags such as `de-DE` are normalized to Whistle's `de`; an unsupported or omitted language lets Whistle choose automatically. Wyoming's final transcript event itself does not carry a language field.

## Privacy and security

- Inference is local. The model is downloaded only in the image build stage from pinned, checksum-verified upstream revisions.
- The model worker is a separate process. Before it imports Cactus, a Linux seccomp policy rejects socket, connection, socket-pair, send/receive and io_uring network syscalls. The worker gets only stdin/stdout pipes and a scrubbed environment.
- Cactus telemetry and Hugging Face network access are disabled. The runtime uses only immutable, image-local model and engine paths.
- The final container drops permanently to UID `10001`, uses a read-only asset directory and tmpfs `/tmp`, and does not need the Home Assistant API, Supervisor API, host networking, host mounts, or privileged permissions.
- Wyoming has no standard bearer-token mechanism compatible with Home Assistant's built-in Wyoming integration. The port is disabled for host exposure by default and remains usable from Home Assistant's internal add-on network. If you deliberately map TCP/10301 to the host, keep it on a trusted network, do **not** port-forward it to the Internet, and restrict it with a firewall.

See [SECURITY.md](SECURITY.md) for the exact boundary and limitations.

## Development checks

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements-test.txt
pytest -q
docker build -t cactus-whistle ./cactus_whistle
```

The test suite verifies language/keyword handling, streamed model input/final flushing, add-on metadata, immutable asset pinning, and the seccomp network denial for Python, native `libc`, and child processes.

## License and upstream

This add-on code is Apache-2.0. The Docker build obtains the Apache-2.0 Cactus Compute Whistle model/runtime from pinned upstream releases:

- [Whistle model](https://huggingface.co/Cactus-Compute/whistle)
- [Cactus engine](https://github.com/cactus-compute/cactus)
