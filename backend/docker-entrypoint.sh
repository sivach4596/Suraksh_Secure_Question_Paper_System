#!/bin/sh
set -e

# Keep APP_ENV=development loopback DB validation intact inside Docker
# by forwarding 127.0.0.1:${LOCAL_DB_PROXY_PORT:-54329} to the postgres service.
if [ -n "${LOCAL_DB_PROXY_TARGET:-}" ]; then
  PROXY_PORT="${LOCAL_DB_PROXY_PORT:-54329}"
  socat "TCP-LISTEN:${PROXY_PORT},fork,reuseaddr,bind=127.0.0.1" "TCP:${LOCAL_DB_PROXY_TARGET}" &
fi

exec "$@"
