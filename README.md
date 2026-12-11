# Cactus Whistle for Home Assistant

Home Assistant App (formerly add-on) exposing Cactus Compute's Whistle speech-to-text model through Wyoming. It can be selected as the STT provider in an Assist pipeline.

Whistle is a 16.9 MB model. It recognizes English, German, French, Spanish, Italian, Dutch and Polish. The runtime and weights are downloaded on first start and cached persistently in the app's `/data` directory. First boot therefore needs internet access; later inference is local.

## Install

1. Publish this repository to GitHub and replace the placeholder URL in `repository.yaml`.
2. In Home Assistant, open **Settings → Apps → App store → ⋮ → Repositories**, add the repository URL, and install **Cactus Whistle**.
3. Start the app. Wait for `Whistle is ready` in its logs; the first startup downloads runtime files and model weights.
4. Open **Settings → Devices & services → Add integration → Wyoming Protocol**. Enter the Home Assistant host address and port `10300` (or use the discovered service if available).
5. In **Settings → Voice assistants**, select the Cactus Whistle STT service for an Assist pipeline.

Supported app architectures are amd64 and aarch64. The app binds to port 10300. The selected language can be `auto`, `en`, `de`, `fr`, `es`, `it`, `nl` or `pl`. Auto detection is recommended unless the pipeline language is known.

## Configuration

- **Language**: auto-detect by default, or force one Whistle language.
- **Keywords**: newline-separated names and phrases to bias during decoding, such as room and device names.
- **Maximum audio seconds**: bounded in-memory audio queue per transcription. Requests over the limit receive an error instead of exhausting memory.
- **Log level**: `info` by default; `debug` adds request timing and protocol diagnostics. Audio and transcripts are never logged.

Whistle is an STT service. Wake-word detection and TTS remain separate Assist pipeline components. Home Assistant's wake-word/VAD components should endpoint audio before sending it to the app.

Audio is fed to Whistle in one-second chunks while Wyoming is receiving it. The app emits `transcript-start` / `transcript-chunk` updates and then the standard final `transcript`, so Wyoming clients with partial-result support can show live text. The final event remains available for clients that only support ordinary transcription.

## Runtime notes

The container uses a glibc-based Python image because Cactus distributes native Linux engine binaries. `/data/.cache` persists the engine and model across restarts. Telemetry is disabled. The Home Assistant app watchdog checks the TCP listener; process restarts are handled by the Supervisor. The service serializes model inference and limits concurrent buffered audio.

## License and upstream

- App wrapper: MIT
- Whistle and Cactus runtime: Apache-2.0
- Model information: <https://cactuscompute.com/blog/whistle>
- Cactus runtime: <https://github.com/cactus-compute/cactus>
