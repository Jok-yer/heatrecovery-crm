"""Django settings. Everything environment-specific is read from env variables."""

from pathlib import Path

import environ
from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured

from apps.core.encryption import EncryptionKeyError, parse_fernet_keys

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(DEBUG=(bool, False))
# Optional local .env file; in Docker the variables come from compose.
environ.Env.read_env(BASE_DIR / ".env")

# --- Required, no defaults in code ---------------------------------------
SECRET_KEY = env("SECRET_KEY")
DATABASES = {"default": env.db("DATABASE_URL")}
REDIS_URL = env("REDIS_URL")
# Fernet key(s) for encrypting API tokens in the DB. Comma-separated list: the first key
# encrypts, all keys decrypt (rotation, see apps/core/encryption.py).
FIELD_ENCRYPTION_KEY = env("FIELD_ENCRYPTION_KEY")

# Refuse to start with the placeholders from .env.example.
_PLACEHOLDERS = {"", "change-me"}
for _name in ("SECRET_KEY", "FIELD_ENCRYPTION_KEY"):
    if globals()[_name].strip() in _PLACEHOLDERS:
        raise ImproperlyConfigured(f"{_name} is not set (placeholder value); see .env.example")
try:
    FIELD_ENCRYPTION_KEYS = parse_fernet_keys(FIELD_ENCRYPTION_KEY)
except EncryptionKeyError as _exc:
    raise ImproperlyConfigured(str(_exc)) from None

DEBUG = env("DEBUG")
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])

DATABASES["default"]["CONN_MAX_AGE"] = 60

INSTALLED_APPS = [
    "apps.core.admin_config.CrmAdminConfig",  # django.contrib.admin, owner-only site
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "apps.core",
    "apps.entities",
    "apps.catalog",
    "apps.orders",
    "apps.reports",
    "apps.integrations.novaposhta",
    "apps.integrations.vchasno_kasa",
    "apps.integrations.prom",
    "apps.integrations.rozetka",
    "apps.integrations.modx",
]

AUTH_USER_MODEL = "core.User"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "uk"
TIME_ZONE = "Europe/Kyiv"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# --- Security ---------------------------------------------------------------
# Sessions: a working day, not Django's default two weeks; cookies not readable from JS.
SESSION_COOKIE_AGE = env.int("SESSION_COOKIE_AGE", default=12 * 60 * 60)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
# HTMX takes the CSRF token from the rendered page (hx-headers in base.html), not the cookie.
CSRF_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

if not DEBUG:
    # Only Caddy reaches gunicorn (web publishes no ports); Caddy sets X-Forwarded-Proto itself
    # and does not pass a client-supplied one through.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = env.bool("SECURE_COOKIES", default=True)
    CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
    # HTTP->HTTPS redirect is done by Caddy; Django adds HSTS on HTTPS responses only.
    # (No SECURE_SSL_REDIRECT: the container healthcheck calls http://localhost:8000/healthz.)
    SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=60 * 60 * 24 * 365)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    SECURE_HSTS_PRELOAD = False

# --- Celery ---------------------------------------------------------------
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_ACKS_LATE = True
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
# Keep Django's LOGGING (with RedactFilter) in worker/beat instead of Celery's own root handlers.
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
# More periodic tasks come with later stages (NP tracking, Prom/Rozetka polling).
CELERY_BEAT_SCHEDULE: dict = {
    # Daily at night (Europe/Kyiv); does nothing unless the owner enabled auto-import.
    "catalog-feed-import": {
        "task": "catalog.import_feed",
        "schedule": crontab(hour=3, minute=20),
        "kwargs": {"auto": True},
    },
}

# --- Logging ----------------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"redact": {"()": "apps.core.logging.RedactFilter"}},
    "formatters": {
        "plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "plain",
            "filters": ["redact"],
        },
    },
    # Route Django's own loggers through the redacting handler too (their default handlers
    # would print request errors without RedactFilter when DEBUG is on).
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "django.server": {"handlers": ["console"], "level": "INFO", "propagate": False},
        # HTTP client internals: never log request headers/bodies (NP puts apiKey in the body,
        # Вчасно.Каса the token in a header). Our clients log method names only.
        "httpx": {"level": "WARNING"},
        "httpcore": {"level": "WARNING"},
    },
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
}
