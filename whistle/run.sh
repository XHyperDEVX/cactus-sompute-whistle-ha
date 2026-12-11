#!/bin/sh
set -eu

OPTIONS=/data/options.json
if [ ! -r "$OPTIONS" ]; then
    echo "Missing Home Assistant app options at $OPTIONS" >&2
    exit 1
fi

exec python /app/server.py \
    --language "$(python -c 'import json; print(json.load(open("/data/options.json"))["language"])')" \
    --keywords-file "$OPTIONS" \
    --max-audio-seconds "$(python -c 'import json; print(json.load(open("/data/options.json"))["max_audio_seconds"])')" \
    --log-level "$(python -c 'import json; print(json.load(open("/data/options.json"))["log_level"])')"
