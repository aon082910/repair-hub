import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = os.environ.get("DJANGO_DEBUG", "false").lower() == "true"


def _load_secret_key():
    """DJANGO_SECRET_KEY if set; otherwise a random key generated once and kept next to the database,
    so sessions survive restarts. There is no hardcoded fallback key."""
    key = os.environ.get("DJANGO_SECRET_KEY")
    if key:
        return key
    db_path = Path(os.environ.get("DB_PATH", str(BASE_DIR / "config" / "db.sqlite3")))
    key_file = db_path.parent / "secret_key"
    try:
        return key_file.read_text().strip()
    except FileNotFoundError:
        pass
    import secrets

    key = secrets.token_urlsafe(64)
    key_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(key)
    return key


SECRET_KEY = _load_secret_key()

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "*").split(",")
    if h.strip()
]
CSRF_TRUSTED_ORIGINS = [
    f"http://{h}" for h in ALLOWED_HOSTS if h not in ("localhost", "127.0.0.1", "*")
] + [
    f"https://{h}" for h in ALLOWED_HOSTS if h not in ("localhost", "127.0.0.1", "*")
] + [
    # Other sites that may send writes: full origins, for example https://phone.example.com
    o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip().startswith(("http://", "https://"))
]

# Addresses of reverse proxies whose X-Forwarded-* headers count (IPs or CIDRs, comma separated). Empty: none.
TRUSTED_PROXIES = os.environ.get("TRUSTED_PROXIES", "")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "widget_tweaks",
    "core",
    "vehicles",
    "diagnostics",
    "repairguides",
    "shop",
    "integrations",
]

MIDDLEWARE = [
    "core.middleware.SignInMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "repairhub.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "repairhub.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("DB_PATH", str(BASE_DIR / "config" / "db.sqlite3")),
    }
}

AUTH_PASSWORD_VALIDATORS = [{"NAME": "core.passwords.SignInPasswordValidator"}]

# The first one makes new hashes. The second reads the hashes of 1.3.0 and older; Django replaces such a hash
# with a new one at that account's next sign-in.
PASSWORD_HASHERS = [
    "core.passwords.AonArgon2Hasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]

# Encrypts the authenticator secrets in the database. Made at the first start; back it up with the database.
SIGNIN_KEY_FILE = Path(DATABASES["default"]["NAME"]).parent / "signin.key"

LANGUAGE_CODE = "en-us"
TIME_ZONE = os.environ.get("DJANGO_TIME_ZONE", "UTC")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

MEDIA_URL = "/media/"
MEDIA_ROOT = os.environ.get("MEDIA_ROOT", str(BASE_DIR / "config" / "media"))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# With the proxy in TRUSTED_PROXIES, HTTPS is noticed by itself (core/middleware.py).
# DJANGO_SECURE_COOKIES=true is the older switch: always HTTPS, whichever proxy says so.
if os.environ.get("DJANGO_SECURE_COOKIES", "false").lower() == "true":
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_ENGINE = "core.sessions"
SESSION_COOKIE_AGE = 14 * 24 * 3600  # counted from the sign-in, not from the last visit (S-SESS-4: at most 30 days)
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

FILE_UPLOAD_MAX_MEMORY_SIZE = 20 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 20 * 1024 * 1024

# Optional outgoing email (appointment/estimate/invoice notifications). Falls
# back to printing emails to the container log if EMAIL_HOST is unset, so
# nothing crashes on installs that don't configure SMTP.
if os.environ.get("EMAIL_HOST"):
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = os.environ["EMAIL_HOST"]
    EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
    EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
    EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
    EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "true").lower() == "true"
    EMAIL_USE_SSL = os.environ.get("EMAIL_USE_SSL", "false").lower() == "true"
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "repair-hub@localhost")

# Sign-ins, refused tries and the first-login setup code go to the container's log.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"line": {"format": "{asctime} {levelname} {name}: {message}", "style": "{"}},
    "handlers": {"log": {"class": "logging.StreamHandler", "formatter": "line"}},
    "loggers": {"repairhub.signin": {"handlers": ["log"], "level": "INFO", "propagate": False}},
}
