"""
Settings for the Pix Django lab.

Local/demo: PostgreSQL via docker compose (DATABASE_URL), or SQLite when no
database is configured (tests and the no-Docker quickstart).

Azure: SQL_HOST selects Azure SQL (SQL Server) through `mssql-django`, with the
password coming from Key Vault. The models deliberately use only portable
features (unique constraints, Decimal, select_for_update), so there are no model
or service-layer changes. See README "Mapping to Azure production".

Oracle Cloud: ORACLE_DSN selects Oracle Database through the backend that ships
with Django. See infra/oci/README.md.
"""

import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "*").split(",")

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "corsheaders",
    "rest_framework",
    "payments",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

# The React front-end runs on a different origin (localhost:5173 in compose).
CORS_ALLOWED_ORIGINS = os.environ.get(
    "CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
).split(",")
# The browser must be able to read the replay signal.
CORS_EXPOSE_HEADERS = ["Idempotent-Replayed"]
# The browser must be allowed to SEND the idempotency header, or the CORS
# preflight fails and fetch() reports only "Failed to fetch".
from corsheaders.defaults import default_headers  # noqa: E402

CORS_ALLOW_HEADERS = [*default_headers, "idempotency-key"]

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "EXCEPTION_HANDLER": "payments.views.exception_handler",
}


def _database_from_url(url: str) -> dict:
    parsed = urlparse(url)
    if parsed.scheme in ("postgres", "postgresql"):
        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": parsed.path.lstrip("/"),
            "USER": unquote(parsed.username or ""),
            "PASSWORD": unquote(parsed.password or ""),
            "HOST": parsed.hostname or "localhost",
            "PORT": str(parsed.port or 5432),
            # Keep connections warm; harmless for the demo, right in prod.
            "CONN_MAX_AGE": 60,
        }
    raise ValueError(f"Unsupported DATABASE_URL scheme: {parsed.scheme!r}")


def _azure_sql_from_env() -> dict:
    # Separate values, not one connection string: a password may contain ";".
    # A missing one raises KeyError here rather than falling back to SQLite.
    return {
        "ENGINE": "mssql",
        "HOST": os.environ["SQL_HOST"],
        "PORT": "1433",
        "NAME": os.environ["SQL_NAME"],
        "USER": os.environ["SQL_USER"],
        "PASSWORD": os.environ["SQL_PASSWORD"],
        "CONN_MAX_AGE": 60,
        "OPTIONS": {
            # This driver ships as a wheel, so the image needs no separate ODBC setup.
            "python_driver": "mssql_python",
            "extra_params": "Encrypt=yes;TrustServerCertificate=no",
        },
    }


def _oracle_from_env() -> dict:
    # ORACLE_DSN is a full connect descriptor or "host:port/service". Thin mode
    # needs no Oracle client and, over one-way TLS, no wallet.
    return {
        "ENGINE": "django.db.backends.oracle",
        "NAME": os.environ["ORACLE_DSN"],
        "USER": os.environ["ORACLE_USER"],
        "PASSWORD": os.environ["ORACLE_PASSWORD"],
        "CONN_MAX_AGE": 60,
        # Autonomous Database has no CREATE TABLESPACE, so the test suite gets
        # a user of its own in the tablespaces that already exist.
        "TEST": {
            "CREATE_DB": False,
            "USER": "PIX_TEST",
            "PASSWORD": os.environ.get("ORACLE_TEST_PASSWORD") or os.environ["ORACLE_PASSWORD"],
            "TBLSPACE": os.environ.get("ORACLE_TEST_TABLESPACE", "DATA"),
            "TBLSPACE_TMP": "TEMP",
        },
    }


_database_url = os.environ.get("DATABASE_URL", "").strip()
if _database_url:
    DATABASES = {"default": _database_from_url(_database_url)}
elif os.environ.get("SQL_HOST"):
    DATABASES = {"default": _azure_sql_from_env()}
elif os.environ.get("ORACLE_DSN"):
    DATABASES = {"default": _oracle_from_env()}
else:
    # SQLite fallback: local runs and the test suite. A file (not :memory:)
    # so the threaded concurrency test shares one database across connections.
    # The container refuses it (entrypoint.py): that file dies with the container.
    _sqlite_path = os.environ.get("SQLITE_PATH", str(BASE_DIR / "db.sqlite3"))
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": _sqlite_path,
            # IMMEDIATE takes the write lock when the transaction starts, so
            # concurrent payments wait their turn (up to the timeout). By
            # default SQLite fails a read that becomes a write at once.
            "OPTIONS": {"timeout": 20, "transaction_mode": "IMMEDIATE"},
            "TEST": {"NAME": str(BASE_DIR / "test_db.sqlite3")},
        }
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "America/Sao_Paulo"

# --- Outbox publisher -------------------------------------------------------
# "console" (fake/local transport, logs JSON) | "memory" | "azure_service_bus" | "oci_queue"
OUTBOX_TRANSPORT = os.environ.get("OUTBOX_TRANSPORT", "console")
AZURE_SERVICEBUS_CONNECTION_STRING = os.environ.get(
    "AZURE_SERVICEBUS_CONNECTION_STRING", ""
)
AZURE_SERVICEBUS_QUEUE_NAME = os.environ.get(
    "AZURE_SERVICEBUS_QUEUE_NAME", "pix-payment-events"
)
OCI_QUEUE_ID = os.environ.get("OCI_QUEUE_ID", "")
OCI_QUEUE_ENDPOINT = os.environ.get("OCI_QUEUE_ENDPOINT", "")

# Demo-only helpers (reset/drain endpoints). Disable outside the lab.
DEMO_ENDPOINTS_ENABLED = os.environ.get("DEMO_ENDPOINTS_ENABLED", "1") == "1"

if "pytest" in sys.modules:  # keep test output readable
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
