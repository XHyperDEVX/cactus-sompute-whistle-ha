# Security design

## Deliberate scope

This is a single **Home Assistant add-on** implementing the standard Wyoming Protocol. There is no custom Home Assistant integration, dashboard card, HTTP API, API token, or browser UI.

A Wyoming client normally transmits audio without an application-level bearer token. TCP/10301 is therefore disabled for host exposure by default and is used only on Home Assistant's internal add-on network. If a user maps the port deliberately, it must stay on a trusted LAN, must never be port-forwarded to the Internet, and should be firewall-restricted to Home Assistant.

## Process boundary

The add-on has two processes:

1. The unprivileged Wyoming transport accepts Home Assistant PCM frames and emits only a final Wyoming `transcript` event.
2. The inference worker is the only process that imports `cactus`, maps `libcactus.so`, opens `whistle.cact`, and runs model decoding.

The transport forwards audio to the worker during recording. It drains Cactus partial hypotheses so the pipe cannot fill, but intentionally does not publish them: stock Home Assistant Wyoming/Assist has no supported partial-transcript UI channel.

## Worker network denial

Before Cactus is imported, the worker:

- runs with a minimal environment that excludes proxy variables, Home Assistant/Supervisor credentials and add-on options;
- inherits only stdin/stdout/stderr pipes (`close_fds=True`), never the listening socket;
- sets `PR_SET_NO_NEW_PRIVS`;
- loads a libseccomp policy returning `EPERM` for socket, connection, socket-pair, bind/listen/accept, send/receive-message, and io_uring network syscalls;
- disables Cactus telemetry and Hugging Face/Transformers network access.

The filter is inherited by worker threads and child processes. Tests install it in a disposable child and verify `socket.socket`, direct `libc.socket`, and a child Python process receive `EPERM`.

This is a **network boundary**, not a claim to sandbox arbitrary hostile native code from all local filesystem/process capabilities. Treat the image, Cactus dependency and model asset as trusted supply-chain inputs.

## Runtime assets and integrity

`download_assets.py` runs only in Docker's build stage. It pins the Cactus package, engine release/revision, Whistle model revision and their SHA-256 values. Hashes are checked before the files enter the final image.

At runtime:

- `cactus.Whistle` receives the explicit immutable local model path;
- `CACTUS_LIB_PATH` points to the explicit immutable local engine;
- Hugging Face/Transformers offline flags are set;
- asset files are read-only;
- the final image does not contain the build downloader.

No automatic model download path is used by the worker.

## Container permissions

The add-on requests no host network, host mounts, Home Assistant API, Supervisor API, privileged permissions or full access. Its bootstrap reads `/data/options.json` once, then starts the service as UID/GID `10001` with `no_new_privs`. The model worker is spawned only after that privilege drop.

## Privacy

The server never logs PCM audio, keyword phrases or transcript text. The add-on produces no custom entity state, event-bus event, recorder record, browser storage, Web UI, or live transcript cache. Home Assistant's own pipeline debug/audio-recording settings are outside this add-on's control.

## Reporting a vulnerability

Do not include audio, transcripts, LAN topology, or public port configuration in public issue reports. Use the repository's private security reporting channel if enabled, otherwise contact the maintainer privately.
