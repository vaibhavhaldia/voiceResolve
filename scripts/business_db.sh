#!/usr/bin/env bash
# Start or stop a dedicated local PostgreSQL cluster with a private Unix socket.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
base="$root/output/business"
data="$base/pgdata"
socket="$base/pgsocket"
port=55432
cmd=${1:-}
case "$cmd" in
  start)
    for program in initdb pg_ctl psql createdb; do
      command -v "$program" >/dev/null || { echo "PostgreSQL tool missing: $program" >&2; exit 1; }
    done
    mkdir -p "$base" "$socket"
    chmod 700 "$base" "$socket"
    if [[ ! -f "$data/PG_VERSION" ]]; then
      initdb -D "$data" --username=vr_admin --auth-local=trust --auth-host=reject --no-locale --encoding=UTF8
    fi
    if ! pg_ctl -D "$data" status >/dev/null 2>&1; then
      pg_ctl -D "$data" -l "$base/postgres.log" -o "-h '' -k '$socket' -p $port" -w start
    fi
    if [[ "$(psql -X -h "$socket" -p "$port" -U vr_admin -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname='voiceresolve_business'")" != "1" ]]; then
      createdb -h "$socket" -p "$port" -U vr_admin voiceresolve_business
    fi
    echo "Local business database ready at $socket, port $port"
    ;;
  stop)
    if [[ -f "$data/PG_VERSION" ]] && pg_ctl -D "$data" status >/dev/null 2>&1; then
      pg_ctl -D "$data" -w stop -m fast
    fi
    ;;
  env)
    printf 'export VOICE_BUSINESS_ADMIN_DSN=%q\n' "host=$socket port=$port dbname=voiceresolve_business user=vr_admin"
    printf 'export VOICE_BUSINESS_DSN=%q\n' "host=$socket port=$port dbname=voiceresolve_business user=vr_business_app"
    ;;
  *) echo "Usage: bash scripts/business_db.sh {start|stop|env}" >&2; exit 2 ;;
esac
