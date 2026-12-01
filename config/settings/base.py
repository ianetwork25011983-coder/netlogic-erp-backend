"""
Settings base — compartido por development.py y production.py.
No se usa Docker: la configuración asume PostgreSQL y Redis corriendo
como servicios del sistema (o accesibles por red), según variables de entorno.
"""
from datetime import timedelta
from pathlib import Path

from decouple import Csv, config

BASE_DIR = Path(__file__).resolve().parent.parent.parent

SECRET_KEY = config("DJANGO_SECRET_KEY")
DEBUG = config("DJANGO_DEBUG", default=False, cast=bool)
ALLOWED_HOSTS = config("DJANGO_ALLOWED_HOSTS", default="localhost,127.0.0.1", cast=Csv())

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    # Índices GIN/BRIN y lookups propios de PostgreSQL (trigram, unaccent).
    # El ERP corre exclusivamente sobre PostgreSQL 15+.
    "django.contrib.postgres",
    # Terceros
    "rest_framework",
    "rest_framework_simplejwt",
    "drf_spectacular",
    "django_filters",
    "corsheaders",
    "channels",
    "django_celery_beat",
    "django_celery_results",
    # Apps del ERP (Fase 0)
    "apps.accounts",
    "apps.companies",
    "apps.currencies",
    # Apps del ERP (Fase 1)
    "apps.suppliers",
    "apps.products",
    "apps.inventory",
    # Apps del ERP (Fase 2)
    "apps.customers",
    "apps.purchases",
    "apps.billing",
    # Apps del ERP (Fase 3)
    "apps.pricing",
    "apps.crm",
    "apps.orders",
    "apps.customer_portal",
    # Apps del ERP (Fase 4)
    "apps.treasury",
    "apps.logistics",
    # Apps del ERP (Fase 5)
    "apps.analytics",
    "apps.reports",
    # Apps del ERP (Fase 6)
    "apps.ai_engine",
    "apps.bi",
    "apps.copilot",
    # Apps del ERP (Fase 7)
    "apps.automation",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.accounts.middleware.EmpresaSucursalContextMiddleware",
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
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

AUTH_USER_MODEL = "accounts.User"

# --- Base de datos (PostgreSQL) ---
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": config("DB_NAME", default="erp_stock"),
        "USER": config("DB_USER", default="erp_stock_user"),
        "PASSWORD": config("DB_PASSWORD", default=""),
        "HOST": config("DB_HOST", default="localhost"),
        "PORT": config("DB_PORT", default="5432"),
        "CONN_MAX_AGE": 60,
        # Con CONN_MAX_AGE > 0 Django reutiliza la conexión entre requests.
        # Sin el health check, una conexión que el servidor cerró de su lado
        # (timeout, failover, reinicio de PgBouncer) se reutiliza igual y el
        # primer request que la toma falla con InterfaceError.
        "CONN_HEALTH_CHECKS": True,
    }
}

# --- Password validation ---
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
]

LANGUAGE_CODE = "es-py"
TIME_ZONE = "America/Asuncion"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# Publicación bajo un prefijo de URL (ej. URL_PREFIX=/erp detrás de nginx, que
# quita el prefijo antes de pasar la petición). Sin la variable no cambia nada.
_URL_PREFIX = config("URL_PREFIX", default="").rstrip("/")
if _URL_PREFIX:
    FORCE_SCRIPT_NAME = _URL_PREFIX
    STATIC_URL = f"{_URL_PREFIX}/static/"
    MEDIA_URL = f"{_URL_PREFIX}/media/"
    SESSION_COOKIE_PATH = f"{_URL_PREFIX}/"
    # Nombre propio: varias apps comparten dominio y una cookie 'sessionid' de otra app
    # (con Path=/) pisaría a esta y la sesión se perdería justo después del login.
    SESSION_COOKIE_NAME = f"{_URL_PREFIX.strip('/').replace('/', '_')}_sessionid"
    CSRF_COOKIE_PATH = f"{_URL_PREFIX}/"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- DRF + JWT ---
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 25,
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "20/minute",
        "user": "120/minute",
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=30),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=1),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

CORS_ALLOWED_ORIGINS = config("CORS_ALLOWED_ORIGINS", default="", cast=Csv())

# --- Seguridad / bloqueo de cuenta (Módulo 1) ---
MAX_LOGIN_ATTEMPTS = config("MAX_LOGIN_ATTEMPTS", default=5, cast=int)
LOGIN_LOCKOUT_MINUTES = config("LOGIN_LOCKOUT_MINUTES", default=15, cast=int)

# --- Cache / Redis ---
REDIS_URL = config("REDIS_URL", default="redis://localhost:6379/0")
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
    }
}

# --- Channels (Django Channels para tiempo real) ---
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [REDIS_URL]},
    }
}

# --- Celery ---
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = "django-db"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"

SPECTACULAR_SETTINGS = {
    "TITLE": "ERP Stock API",
    "DESCRIPTION": (
        "API REST del ERP de stock, facturación e inteligencia de inventario. "
        "Cubre seguridad, empresas, monedas, productos, inventario, compras, "
        "facturación, CRM, portal de clientes, pedidos web, tesorería, "
        "logística, dashboard, reportes, IA de inventario, BI, copiloto y "
        "el motor de reglas de automatización."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {"format": "[{asctime}] {levelname} {name}: {message}", "style": "{"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "verbose"},
        "file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": BASE_DIR / "logs" / "erp_stock.log",
            "maxBytes": 10 * 1024 * 1024,
            "backupCount": 5,
            "formatter": "verbose",
        },
    },
    "root": {"handlers": ["console", "file"], "level": "INFO"},
    "loggers": {
        "django": {"handlers": ["console", "file"], "level": "INFO", "propagate": False},
        "weasyprint": {"handlers": ["console", "file"], "level": "WARNING", "propagate": False},
        "fontTools": {"handlers": ["console", "file"], "level": "WARNING", "propagate": False},
    },
}
