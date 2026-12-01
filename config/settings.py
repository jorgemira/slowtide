"""Settings. Everything deployment-specific comes from environment variables (see .env.example)."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("SLOWTIDE_DATA_DIR", BASE_DIR / "data"))
if not DATA_DIR.exists():
    DATA_DIR.mkdir(parents=True, mode=0o700)

DEBUG = os.environ.get("SLOWTIDE_DEBUG", "0") == "1"
SECRET_KEY = os.environ.get("SLOWTIDE_SECRET_KEY", "")
if not SECRET_KEY:
    if not (DEBUG or os.environ.get("PYTEST_VERSION") or os.environ.get("SLOWTIDE_BUILD")):
        raise ImproperlyConfigured("Set SLOWTIDE_SECRET_KEY")
    SECRET_KEY = "insecure-development-key-never-used-in-production"  # noqa: S105


def _list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


ALLOWED_HOSTS = _list("SLOWTIDE_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = _list("SLOWTIDE_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "accounts",
    "tracker",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "accounts.middleware.Guard",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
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

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATA_DIR / "slowtide.sqlite3",
        "OPTIONS": {
            # IMMEDIATE avoids "database is locked" when a read transaction upgrades to a write.
            "transaction_mode": "IMMEDIATE",
            "timeout": 10,
            "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;",
        },
    },
}

AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{name}"}
    for name in ("UserAttributeSimilarityValidator", "CommonPasswordValidator", "NumericPasswordValidator")
] + [
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    }
]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "today"
LOGOUT_REDIRECT_URL = "login"
SESSION_COOKIE_AGE = 60 * 60 * 24 * 90
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = False  # the offline queue re-reads the token when it replays
DATA_UPLOAD_MAX_MEMORY_SIZE = 256 * 1024
MAX_IMPORT_SIZE = 20 * 1024 * 1024

LANGUAGE_CODE = "en-gb"
TIME_ZONE = os.environ.get("SLOWTIDE_TZ", "Europe/Madrid")
USE_I18N = True
USE_TZ = True
FIRST_DAY_OF_WEEK = 1

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        if not (DEBUG or os.environ.get("PYTEST_VERSION"))
        else "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}

PUBLIC_URL = CSRF_TRUSTED_ORIGINS[0] if CSRF_TRUSTED_ORIGINS else ""
SMTP_USER = os.environ.get("SLOWTIDE_SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SLOWTIDE_SMTP_PASSWORD", "").replace(" ", "")
# The public web process has no mail password, so it is told separately whether mail works.
EMAIL_READY = bool(SMTP_USER and SMTP_PASSWORD) or os.environ.get("SLOWTIDE_EMAIL_READY") == "1"
DEFAULT_FROM_EMAIL = f"Slowtide <{SMTP_USER or 'slowtide@localhost'}>"
MAILERS = {
    "default": {
        "BACKEND": "django.core.mail.backends.smtp.EmailBackend",
        "OPTIONS": {
            "host": os.environ.get("SLOWTIDE_SMTP_HOST", "smtp.gmail.com"),
            "port": 465,
            "use_ssl": True,
            "username": SMTP_USER,
            "password": SMTP_PASSWORD,
            "timeout": 30,
        },
    }
}

STRICT_SIGN_IN = not DEBUG and not os.environ.get("PYTEST_VERSION")
BEHIND_PROXY = STRICT_SIGN_IN
# Tailscale proxies to the socket with "Host: localhost" and replaces any X-Forwarded-* header a client sends.
# Nothing else can reach the socket, and the value must still be in ALLOWED_HOSTS.
USE_X_FORWARDED_HOST = BEHIND_PROXY
DEVICE_COOKIE = "__Host-device" if STRICT_SIGN_IN else "device"
ADMIN_ENABLED = DEBUG or os.environ.get("SLOWTIDE_ADMIN") == "1"

SECURE_CSP = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF],
    "style-src": [CSP.SELF],
    "img-src": [CSP.SELF, "data:"],
    "object-src": [CSP.NONE],
    "base-uri": [CSP.NONE],
    "form-action": [CSP.SELF],
    "frame-ancestors": [CSP.NONE],
}
X_FRAME_OPTIONS = "DENY"

if not DEBUG and not os.environ.get("PYTEST_VERSION"):
    # `tailscale serve` terminates TLS and gunicorn only listens on loopback.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    SESSION_COOKIE_NAME = "__Host-session"
    CSRF_COOKIE_SECURE = True
    # Sites on sibling names of the same tailnet count as the same site; the prefix stops them planting this cookie.
    CSRF_COOKIE_NAME = "__Host-csrftoken"
    # No HSTS on purpose: it applies to the whole hostname, including other services on other ports.

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.LimitOffsetPagination",
    "PAGE_SIZE": 100,
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}
SPECTACULAR_SETTINGS = {
    "TITLE": "Slowtide API",
    "VERSION": "1",
    "SERVE_INCLUDE_SCHEMA": False,
    "ENUM_NAME_OVERRIDES": {"ActivityKindEnum": "tracker.models.Activity.Kind"},
}
