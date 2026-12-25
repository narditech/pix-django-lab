"""
Container entrypoint (Python, not shell -- no CRLF surprises on Windows).

    python entrypoint.py api        migrate + seed + gunicorn on :8000
    python entrypoint.py publisher  migrate + outbox publisher loop

Both refuse to start without a configured database. The SQLite fallback in
settings.py is for local runs; in a container it would accept payments into a
file that disappears with the container.
"""

import os
import sys


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "api"
    if mode not in ("api", "publisher"):
        # Passthrough so `docker compose run --rm api python -m pytest -q`
        # (or a shell) works instead of dying on an unknown mode.
        os.execvp(sys.argv[1], sys.argv[1:])
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

    import django
    from django.conf import settings

    django.setup()
    if settings.DATABASES["default"]["ENGINE"].endswith("sqlite3") and not os.environ.get("SQLITE_PATH"):
        sys.exit("No database configured: set DATABASE_URL (PostgreSQL) or SQL_HOST (Azure SQL).")
    from django.core.management import call_command

    call_command("migrate", interactive=False)
    call_command("seed_demo")

    if mode == "publisher":
        call_command("publish_outbox")
    elif mode == "api":
        # `python -m gunicorn`, not a bare `gunicorn`: works whether or not
        # the venv/container bin directory is on PATH.
        os.execv(
            sys.executable,
            [
                sys.executable,
                "-m",
                "gunicorn",
                "config.wsgi:application",
                "--bind",
                "0.0.0.0:8000",
                "--workers",
                "2",
                "--threads",
                "4",
                "--timeout",
                "60",
            ],
        )
    # mode is api|publisher here; anything else was exec'd above.


if __name__ == "__main__":
    main()
