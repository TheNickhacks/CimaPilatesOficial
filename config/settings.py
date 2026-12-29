"""Django settings for Cima Pilates."""

import os
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _env_bool(name, default=False):
    return os.getenv(name, str(default)).lower() == "true"


def _env_int(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "django-insecure-dev-key")

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = _env_bool("DJANGO_DEBUG", True)

ALLOWED_HOSTS = [host.strip() for host in os.getenv("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",") if host.strip()]
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "DJANGO_CSRF_TRUSTED_ORIGINS",
        "http://127.0.0.1:8000,http://localhost:8000,http://127.0.0.1:3000,http://localhost:3000",
    ).split(",")
    if origin.strip()
]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = _env_bool("DJANGO_SECURE_SSL_REDIRECT", not DEBUG)
SESSION_COOKIE_SECURE = _env_bool("DJANGO_SESSION_COOKIE_SECURE", not DEBUG)
CSRF_COOKIE_SECURE = _env_bool("DJANGO_CSRF_COOKIE_SECURE", not DEBUG)
SECURE_HSTS_SECONDS = _env_int("DJANGO_SECURE_HSTS_SECONDS", 0 if DEBUG else 60 * 60 * 24 * 7)
SECURE_HSTS_INCLUDE_SUBDOMAINS = _env_bool("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", not DEBUG)
SECURE_HSTS_PRELOAD = _env_bool("DJANGO_SECURE_HSTS_PRELOAD", not DEBUG)
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = os.getenv("DJANGO_SECURE_REFERRER_POLICY", "same-origin")


# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'accounts',
    'core',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.middleware.gzip.GZipMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'


# Database
# https://docs.djangoproject.com/en/5.2/ref/settings/#databases

DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'db.sqlite3'}")
DATABASE_SSL_REQUIRE = os.getenv("DATABASE_SSL_REQUIRE", "False").lower() == "true"
DATABASES = {
    "default": dj_database_url.parse(
        DATABASE_URL,
        conn_max_age=600,
        conn_health_checks=True,
        ssl_require=DATABASE_SSL_REQUIRE,
    )
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "cima-pilates-cache",
        "OPTIONS": {
            "MAX_ENTRIES": 1000,
        },
    }
}


# Password validation
# https://docs.djangoproject.com/en/5.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization
# https://docs.djangoproject.com/en/5.2/topics/i18n/

LANGUAGE_CODE = 'es-cl'

TIME_ZONE = 'America/Santiago'

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/5.2/howto/static-files/

STATIC_URL = '/static/'
STATICFILES_DIRS = [
    BASE_DIR / 'static',
]
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'
WHITENOISE_AUTOREFRESH = DEBUG
WHITENOISE_MAX_AGE = 0 if DEBUG else 60 * 60 * 24 * 30
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

EMAIL_BACKEND = os.getenv("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = os.getenv("EMAIL_HOST", "")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").lower() == "true"
EMAIL_USE_SSL = os.getenv("EMAIL_USE_SSL", "False").lower() == "true"
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "Cima Pilates <no-reply@cimapilates.cl>")
REPLY_TO_EMAIL = os.getenv("REPLY_TO_EMAIL", "nnavarrogarrido02@gmail.com")
BOOKING_NOTIFICATION_EMAILS = [
    email.strip()
    for email in os.getenv("BOOKING_NOTIFICATION_EMAILS", "nnavarrogarrido02@gmail.com").split(",")
    if email.strip() and email.strip().lower() != "contacto@cimapilates.cl"
]
SITE_URL = os.getenv("SITE_URL", "http://127.0.0.1:8000")

BENEFITS_EMAIL_HOST = os.getenv("BENEFITS_EMAIL_HOST", EMAIL_HOST or "smtp.hostinger.com")
BENEFITS_EMAIL_PORT = int(os.getenv("BENEFITS_EMAIL_PORT", str(EMAIL_PORT or 587)))
BENEFITS_EMAIL_HOST_USER = os.getenv("BENEFITS_EMAIL_HOST_USER", "beneficios@cimapilates.cl")
BENEFITS_EMAIL_HOST_PASSWORD = os.getenv("BENEFITS_EMAIL_HOST_PASSWORD", "")
BENEFITS_EMAIL_USE_TLS = os.getenv("BENEFITS_EMAIL_USE_TLS", "True").lower() == "true"
BENEFITS_EMAIL_USE_SSL = os.getenv("BENEFITS_EMAIL_USE_SSL", "False").lower() == "true"
BENEFITS_DEFAULT_FROM_EMAIL = os.getenv("BENEFITS_DEFAULT_FROM_EMAIL", "Beneficios Cima Pilates <beneficios@cimapilates.cl>")
BENEFITS_REPLY_TO_EMAIL = os.getenv("BENEFITS_REPLY_TO_EMAIL", "beneficios@cimapilates.cl")
STYLEPLUS_INSTAGRAM_URL = os.getenv("STYLEPLUS_INSTAGRAM_URL", "https://www.instagram.com/style.plus._/")

# Infraestructura dual de correo con límite diario de 99 envíos por cuenta
PRIMARY_EMAIL_ACCOUNT = os.getenv("PRIMARY_EMAIL_ACCOUNT", EMAIL_HOST_USER or "sac@cimapilates.cl").strip().lower()
NOREPLY_EMAIL_HOST = os.getenv("NOREPLY_EMAIL_HOST", EMAIL_HOST or "smtp.hostinger.com")
NOREPLY_EMAIL_PORT = int(os.getenv("NOREPLY_EMAIL_PORT", str(EMAIL_PORT or 587)))
NOREPLY_EMAIL_HOST_USER = os.getenv("NOREPLY_EMAIL_HOST_USER", "no-reply@cimapilates.cl").strip()
NOREPLY_EMAIL_HOST_PASSWORD = os.getenv("NOREPLY_EMAIL_HOST_PASSWORD", "")
NOREPLY_EMAIL_USE_TLS = os.getenv("NOREPLY_EMAIL_USE_TLS", "True").lower() == "true"
NOREPLY_EMAIL_USE_SSL = os.getenv("NOREPLY_EMAIL_USE_SSL", "False").lower() == "true"
NOREPLY_DEFAULT_FROM_EMAIL = os.getenv("NOREPLY_DEFAULT_FROM_EMAIL", "Cima Pilates <no-reply@cimapilates.cl>")
EMAIL_DAILY_LIMIT_PER_ACCOUNT = int(os.getenv("EMAIL_DAILY_LIMIT_PER_ACCOUNT", "99"))
CRON_SECRET_TOKEN = os.getenv("CRON_SECRET_TOKEN", "")

LOGIN_REDIRECT_URL = 'core:dashboard_redirect'
LOGOUT_REDIRECT_URL = 'core:home'
AUTH_USER_MODEL = 'accounts.User'
AUTHENTICATION_BACKENDS = [
    'accounts.backends.EmailBackend',
]

# Default primary key field type
# https://docs.djangoproject.com/en/5.2/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
