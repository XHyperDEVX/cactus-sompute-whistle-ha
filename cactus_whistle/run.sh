#!/bin/sh
# Read supervised add-on options once, then permanently drop privileges before
# starting the Wyoming listener and before the model worker can be created.
set -eu

if [ "$(id -u)" = "0" ]; then
  if [ -f /data/options.json ]; then
    export WHISTLE_THREADS="$(python -c 'import json; print(json.load(open("/data/options.json")).get("threads", 2))')"
    export WHISTLE_KEYWORDS="$(python -c 'import json; print(json.load(open("/data/options.json")).get("keywords", ""))')"
  fi
  exec setpriv --reuid=10001 --regid=10001 --clear-groups --no-new-privs \
    python -m whistle_server.server
fi

exec python -m whistle_server.server
