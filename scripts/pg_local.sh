#!/usr/bin/env bash
# Project-local PostgreSQL 16 cluster (no Docker). Data lives in data/pg (git-ignored).
set -euo pipefail
export LC_ALL=C LANG=C
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PGDATA="$ROOT/data/pg"; PORT="${PGPORT:-54329}"; LOG="$ROOT/data/pg.log"
case "${1:-start}" in
  init)  if [ ! -d "$PGDATA" ]; then initdb -D "$PGDATA" -U postgres --auth=trust -E UTF8 --locale=C >/dev/null; echo "initialised $PGDATA"; fi ;;
  start) "$0" init; pg_ctl -D "$PGDATA" -l "$LOG" -o "-p $PORT -c max_connections=100 -c timezone=UTC" status >/dev/null 2>&1 \
           || pg_ctl -D "$PGDATA" -l "$LOG" -o "-p $PORT -c max_connections=100 -c timezone=UTC -c unix_socket_directories=/tmp" -w start >/dev/null || { cat "$LOG"; exit 1; }; echo "postgres on :$PORT" ;;
  stop)  pg_ctl -D "$PGDATA" -m fast stop ;;
  *) echo "usage: $0 init|start|stop"; exit 2 ;;
esac
