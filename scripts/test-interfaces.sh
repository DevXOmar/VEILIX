#!/usr/bin/env bash
set -euo pipefail
umask 077
if [[ -z ${VEILIX_TEST_PG:-} ]]; then
    work=$(mktemp -d /tmp/veilix-clients.XXXXXX)
    stop() {
        pg_ctl -D "$work/db" -m immediate -w stop >/dev/null 2>&1 || true
    }
    trap stop EXIT
    initdb -D "$work/db" -U veilix_owner -A trust --no-locale -E UTF8 >/dev/null
    pg_ctl -D "$work/db" -l "$work/postgres.log" -o "-k $work -h ''" -w start >/dev/null
    export VEILIX_TEST_PG="postgresql+psycopg://veilix_owner@/postgres?host=$work"
fi
export UV_CACHE_DIR="${UV_CACHE_DIR:-.uv-cache}"
uv run --locked python scripts/smoke-interfaces.py
