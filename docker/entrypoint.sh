#!/bin/sh
# Web container only runs migrations (RUN_MIGRATIONS=1); worker and beat skip them.
set -e

if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
  python manage.py migrate --noinput
fi

exec "$@"
