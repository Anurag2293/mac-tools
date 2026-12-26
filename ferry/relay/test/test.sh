#!/usr/bin/env bash
# Tests the relay with both ends, locally. Never touches the deployed relay, the hub or the phone.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
JDK="${FERRY_JDK:-/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home}"
PORT="${PORT:-8799}" TOKEN="test-token"
OUT="$(mktemp -d)"
AUTH="$(printf 'ferry relay auth v1' | openssl dgst -sha256 -hmac "$TOKEN" -r | cut -d' ' -f1)"
cd "$HERE/.."
[[ -d node_modules ]] || npm ci --no-fund --no-audit
node_modules/.bin/wrangler dev --local --ip 127.0.0.1 --port "$PORT" --inspector-port 0 --persist-to "$OUT/state" \
  --var "RELAY_TOKEN:$AUTH" > "$OUT/wrangler.log" 2>&1 &
WRANGLER=$!
trap 'kill $WRANGLER 2>/dev/null; wait $WRANGLER 2>/dev/null || true; rm -rf "$OUT"' EXIT
"$JDK/bin/javac" -d "$OUT/classes" "$HERE/EchoPhone.java" ../android/src/com/anurag/ferry/{WsClient,RelaySession}.java
for _ in $(seq 60); do curl -s -o /dev/null "http://127.0.0.1:$PORT/mac" && break; sleep 0.25; done
"${FERRY_PYTHON:-$HOME/.config/ferry/venv/bin/python}" "$HERE/test_relay.py" "ws://127.0.0.1:$PORT" "$TOKEN" "$OUT/classes" "$JDK/bin/java" \
  || { tail -n 20 "$OUT/wrangler.log"; exit 1; }
