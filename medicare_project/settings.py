import os
import sys
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
TEMP_DIR = BASE_DIR / '.tmp'
TEMP_DIR.mkdir(parents=True, exist_ok=True)
load_dotenv(BASE_DIR / '.env.local')
load_dotenv(BASE_DIR / '.env')

SECRET_KEY = os.environ.get('SECRET_KEY', '').strip()
if not SECRET_KEY:
    raise ImproperlyConfigured('Set SECRET_KEY in the environment before starting Django.')

DEBUG = os.environ.get('DEBUG', 'False').strip().lower() in ('true', '1', 'yes')
OCR_ENGINE = os.environ.get(
    'OCR_ENGINE',
    'hybrid' if DEBUG else 'tesseract',
).strip().lower()
if OCR_ENGINE not in {'hybrid', 'tesseract'}:
    raise ImproperlyConfigured('OCR_ENGINE must be set to "hybrid" or "tesseract".')
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get('ALLOWED_HOSTS', '127.0.0.1,localhost').split(',')
    if host.strip()
]
render_hostname = os.environ.get('RENDER_EXTERNAL_HOSTNAME', '').strip().lower().rstrip('.')
if render_hostname and render_hostname not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(render_hostname)
CSRF_TRUSTED_ORIGINS = [
    origin.strip().rstrip('/')
    for origin in os.environ.get('CSRF_TRUSTED_ORIGINS', '').split(',')
    if origin.strip()
]
if render_hostname:
    render_origin = f'https://{render_hostname}'
    if render_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(render_origin)

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'core',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'medicare_project.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.inject_globals',
            ],
        },
    },
]

WSGI_APPLICATION = 'medicare_project.wsgi.application'

use_postgres = os.environ.get(
    'USE_NEON_DATABASE', 'false' if DEBUG else 'true'
).strip().lower() in ('true', '1', 'yes')
is_migrate_command = sys.argv[1:2] == ['migrate']
unpooled_database_url = os.environ.get('DATABASE_URL_UNPOOLED', '').strip()
pooled_database_url = os.environ.get('DATABASE_URL', '').strip()
database_url = (
    unpooled_database_url
    if is_migrate_command and unpooled_database_url
    else pooled_database_url or unpooled_database_url
)
if use_postgres and database_url:
    database_config = dj_database_url.parse(
            database_url,
            conn_max_age=300,
            conn_health_checks=True,
            disable_server_side_cursors=True,
    )
    if (
        is_migrate_command
        and database_config['ENGINE'] == 'django.db.backends.postgresql'
        and '-pooler.' in database_config['HOST']
    ):
        raise ImproperlyConfigured(
            'Set DATABASE_URL_UNPOOLED to Neons direct connection URL for migrations.'
        )
    DATABASES = {'default': database_config}
    if DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql':
        DATABASES['default'].setdefault('OPTIONS', {}).setdefault('sslmode', 'require')
elif use_postgres and os.environ.get('POSTGRES_DB'):
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': os.environ.get('POSTGRES_DB'),
            'USER': os.environ.get('POSTGRES_USER', 'postgres'),
            'PASSWORD': os.environ.get('POSTGRES_PASSWORD', ''),
            'HOST': os.environ.get('POSTGRES_HOST', 'localhost'),
            'PORT': os.environ.get('POSTGRES_PORT', '5432'),
        }
    }
elif use_postgres:
    raise ImproperlyConfigured(
        'Set DATABASE_URL or DATABASE_URL_UNPOOLED for PostgreSQL, '
        'or set DEBUG=True to use local SQLite.'
    )
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }

AUTH_USER_MODEL = 'core.User'

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 6}},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = False

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
use_neon_object_storage = os.environ.get(
    'USE_NEON_OBJECT_STORAGE', 'false'
).strip().lower() in ('true', '1', 'yes')
default_storage = {
    'BACKEND': 'django.core.files.storage.FileSystemStorage',
}
if use_neon_object_storage:
    storage_env = {
        'AWS_ENDPOINT_URL_S3': os.environ.get('AWS_ENDPOINT_URL_S3', '').strip(),
        'AWS_ACCESS_KEY_ID': os.environ.get('AWS_ACCESS_KEY_ID', '').strip(),
        'AWS_SECRET_ACCESS_KEY': os.environ.get('AWS_SECRET_ACCESS_KEY', '').strip(),
        'AWS_REGION': os.environ.get('AWS_REGION', '').strip(),
        'AWS_STORAGE_BUCKET_NAME': os.environ.get('AWS_STORAGE_BUCKET_NAME', '').strip(),
    }
    missing_storage_env = [key for key, value in storage_env.items() if not value]
    if missing_storage_env:
        raise ImproperlyConfigured(
            'Set the following environment variables to enable Neon Object Storage: '
            + ', '.join(missing_storage_env)
        )
    default_storage = {
        'BACKEND': 'storages.backends.s3.S3Storage',
        'OPTIONS': {
            'bucket_name': storage_env['AWS_STORAGE_BUCKET_NAME'],
            'access_key': storage_env['AWS_ACCESS_KEY_ID'],
            'secret_key': storage_env['AWS_SECRET_ACCESS_KEY'],
            'endpoint_url': storage_env['AWS_ENDPOINT_URL_S3'],
            'region_name': storage_env['AWS_REGION'],
            'addressing_style': 'path',
            'default_acl': None,
            'querystring_auth': True,
            'file_overwrite': False,
        },
    }
STORAGES = {
    'default': default_storage,
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage',
    },
}
STATICFILES_DIRS = [BASE_DIR / 'static']

if not DEBUG:
    SECURE_SSL_REDIRECT = os.environ.get('SECURE_SSL_REDIRECT', 'True').lower() == 'true'
    SESSION_COOKIE_SECURE = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    CSRF_COOKIE_SECURE = True
    CSRF_COOKIE_SAMESITE = 'Lax'
    SECURE_HSTS_SECONDS = 31536000
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'dashboard'
LOGOUT_REDIRECT_URL = 'landing'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

TESSERACT_CMD = os.environ.get('TESSERACT_CMD', 'tesseract')
ALLOWED_IMAGE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp', 'bmp', 'tiff'}
MAX_PRESCRIPTION_UPLOAD_SIZE = 10 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

TWILIO_ACCOUNT_SID = os.environ.get('TWILIO_ACCOUNT_SID', '').strip()
TWILIO_AUTH_TOKEN = os.environ.get('TWILIO_AUTH_TOKEN', '').strip()
TWILIO_MESSAGING_SERVICE_SID = os.environ.get(
    'TWILIO_MESSAGING_SERVICE_SID', ''
).strip()
TWILIO_PHONE_NUMBER = os.environ.get('TWILIO_PHONE_NUMBER', '').strip()
TWILIO_WHATSAPP_NUMBER = os.environ.get('TWILIO_WHATSAPP_NUMBER', '').strip()
TWILIO_WHATSAPP_CONTENT_SID = os.environ.get('TWILIO_WHATSAPP_CONTENT_SID', '').strip()
TWILIO_VERIFY_SERVICE_SID = os.environ.get('TWILIO_VERIFY_SERVICE_SID', '').strip()
TWILIO_TEST_MODE = os.environ.get(
    'TWILIO_TEST_MODE', 'false'
).strip().lower() in ('true', '1', 'yes')
TWILIO_STATUS_CALLBACK_URL = os.environ.get('TWILIO_STATUS_CALLBACK_URL', '').strip()
if not TWILIO_STATUS_CALLBACK_URL and render_hostname:
    TWILIO_STATUS_CALLBACK_URL = f'https://{render_hostname}/twilio/status/'

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "ERROR",
    },
}
