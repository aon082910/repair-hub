#!/bin/sh
set -e

PUID="${PUID:-99}"
PGID="${PGID:-100}"

mkdir -p /config/media

if [ "$(id -u)" = "0" ]; then
  groupmod -o -g "$PGID" appgroup 2>/dev/null || groupadd -o -g "$PGID" appgroup
  usermod -o -u "$PUID" appuser 2>/dev/null || useradd -o -u "$PUID" -g "$PGID" -M -s /usr/sbin/nologin -K UID_MIN=1 -K UID_MAX=65535 appuser
  chown -R "$PUID:$PGID" /config /app/staticfiles

  export AUTH_USERNAME TRUSTED_PROXIES CORS_ORIGINS DJANGO_SUPERUSER_USERNAME DJANGO_SUPERUSER_EMAIL DJANGO_SUPERUSER_PASSWORD \
    DJANGO_SECRET_KEY DJANGO_DEBUG DJANGO_ALLOWED_HOSTS DB_PATH MEDIA_ROOT DJANGO_TIME_ZONE TZ \
    EMAIL_HOST EMAIL_PORT EMAIL_HOST_USER EMAIL_HOST_PASSWORD EMAIL_USE_TLS EMAIL_USE_SSL \
    DEFAULT_FROM_EMAIL DJANGO_SECURE_COOKIES BACKUP_INTERVAL_HOURS BACKUP_RETENTION_COUNT BACKUP_DIR
  exec gosu "$PUID:$PGID" "$0" "$@"
fi

python manage.py migrate --noinput
python manage.py collectstatic --noinput
python manage.py seed_dtc_codes

python manage.py backup_daemon &

# One worker on purpose: the setup code, the sign-in attempt limit and half-done sign-ins are in its memory
# (core/signin.py). Threads serve several people at once. gunicorn must not judge proxy headers itself;
# TRUSTED_PROXIES does.
exec gunicorn repairhub.wsgi:application --bind 0.0.0.0:8000 --workers 1 --threads 8 --forwarded-allow-ips ""
