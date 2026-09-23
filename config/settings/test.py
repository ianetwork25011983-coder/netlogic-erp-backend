"""
Settings para `pytest` / `manage.py test`.

Corre contra PostgreSQL, igual que desarrollo y producción. Antes usaba
SQLite en memoria por velocidad, y eso ocultaba diferencias reales del
motor:

- `select_for_update()` es un NO-OP en SQLite. Toda la protección contra
  cobros duplicados, sobreventa de stock y numeración repetida pasaba los
  tests sin ejercitarse nunca.
- Los índices parciales (`condition=Q(...)`) y `UniqueConstraint(
  nulls_distinct=False)` tienen semántica distinta o directamente no
  existen fuera de PostgreSQL 15+.
- Los índices GIN/trigram y BRIN del buscador y del Kardex no se pueden
  ni crear en SQLite.

El costo es una suite más lenta en el primer arranque; `--reuse-db` (ya
configurado en pytest.ini) mantiene la base entre corridas, así que en el
día a día la diferencia es de segundos. Para recrear el esquema tras
cambiar migraciones: `pytest --create-db`.

Requisito: el rol de base de datos necesita permiso CREATEDB para que
Django pueda crear `test_<DB_NAME>`:

    ALTER ROLE erp_stock_user CREATEDB;

Los `os.environ.setdefault(...)` van ANTES de importar `base.py` (que es
quien lee estas variables vía `python-decouple`) para no depender de un
archivo `.env` real solo para correr la suite.
"""
import os

os.environ.setdefault("DJANGO_SECRET_KEY", "clave-secreta-solo-para-tests-no-usar-en-produccion")
os.environ.setdefault("DJANGO_DEBUG", "False")
os.environ.setdefault("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("CORS_ALLOWED_ORIGINS", "")

from decouple import config  # noqa: E402

from .base import *  # noqa: F401,F403,E402

DEBUG = False

# Las credenciales salen del mismo .env que desarrollo: los tests corren
# contra `test_erp_stock`, una base aparte que Django crea y destruye.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": config("DB_NAME", default="erp_stock"),
        "USER": config("DB_USER", default="erp_stock_user"),
        "PASSWORD": config("DB_PASSWORD", default=""),
        "HOST": config("DB_HOST", default="localhost"),
        "PORT": config("DB_PORT", default="5432"),
        # Sin reutilización de conexión: pytest-django abre y cierra
        # conexiones por test, y los tests de concurrencia usan hilos con
        # conexión propia.
        "CONN_MAX_AGE": 0,
        "TEST": {
            "NAME": config("TEST_DB_NAME", default="test_erp_stock"),
        },
    }
}

CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
}

CHANNEL_LAYERS = {
    "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"},
}

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # mucho más rápido solo para tests

CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

LOGGING["loggers"]["django"]["level"] = "WARNING"  # noqa: F405
