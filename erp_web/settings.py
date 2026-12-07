"""Django settings for the Cosmetics ERP web app.

The ERP data (catalog, batches, purchase orders...) lives in the business SQLite file, which is
the same file the app used before the move from Streamlit. Django keeps its own small database
for users, groups and sessions.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [h.strip() for h in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",") if h.strip()]
# GitHub Codespaces opens the app through its own HTTPS address and sets these variables itself.
# The forwarded request may name either that address or localhost, so both are trusted there.
if os.environ.get("CODESPACES") == "true":
    _domain = os.environ.get("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")
    _host = f"{os.environ.get('CODESPACE_NAME', '')}-8000.{_domain}"
    ALLOWED_HOSTS += [_host, "localhost", "127.0.0.1"]
    CSRF_TRUSTED_ORIGINS += [f"https://{_host}", "https://localhost:8000", "http://localhost:8000"]
if not DEBUG and SECRET_KEY == "dev-only-change-me":
    raise RuntimeError("Set DJANGO_SECRET_KEY before running with DJANGO_DEBUG=0.")
if DEBUG and os.environ.get("DJANGO_ALLOWED_HOSTS") and not os.environ.get("CODESPACES"):
    raise RuntimeError("DJANGO_ALLOWED_HOSTS is set but DJANGO_DEBUG is not 0. Set DJANGO_DEBUG=0 when hosting.")
# Behind the hosting proxy (HTTPS). Only when debug is off.
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "erp",
]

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

ROOT_URLCONF = "erp_web.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "erp.context.language",
                "erp.context.look",
            ],
        },
    },
]

WSGI_APPLICATION = "erp_web.wsgi.application"

# Django's own database: users, groups, permissions, sessions.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "django.sqlite3",
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "he"
TIME_ZONE = "Asia/Jerusalem"
USE_I18N = True
USE_TZ = False

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# The business SQLite file. Defaults to the repository root.
ERP_DB_PATH = os.environ.get("ERP_DB_PATH", str(BASE_DIR / "cosmetics_3sim_erp.db"))

# How the app looks: "rose" (the standard: Rubik, pink accent, menu across the top), "teal" (Heebo,
# teal side menu) or "" (the earlier IBM style). The ERP_LOOK environment variable overrides it.
ERP_LOOK = os.environ.get("ERP_LOOK", "rose")
