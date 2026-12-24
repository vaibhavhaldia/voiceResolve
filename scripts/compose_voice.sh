#!/usr/bin/env bash
# Use the Compose runtime role with the existing Mac voice engine and local LiveKit.
set -euo pipefail
cd "$(dirname "$0")/.."
test -s output/compose/secrets/runtime || { echo "Start the Compose services first." >&2; exit 1; }
export VOICE_BUSINESS_DSN="host=127.0.0.1 port=${VR_DATABASE_PORT:-15432} dbname=voiceresolve user=vr_business_app password=$(cat output/compose/secrets/runtime)"
export VOICE_OTLP_ENDPOINT="http://127.0.0.1:${VR_OTLP_PORT:-4318}"
export LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
export PYTHONPATH=src
exec .venv/bin/python -m voiceresolve live-web --mobile --port 8765
