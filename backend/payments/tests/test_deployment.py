"""The templates (Azure, Oracle Cloud) and the backend must agree on where the payments go.

The rest of the suite passes with any database, so it cannot notice a deployment
that silently falls back to a SQLite file inside the container.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
TEMPLATE = BACKEND.parent / "infra" / "main.bicep"
OCI_TEMPLATE = BACKEND.parent / "infra" / "oci" / "main.tf"


def _run(code_or_script: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
    clean = {
        k: v
        for k, v in os.environ.items()
        if k not in ("DATABASE_URL", "SQLITE_PATH") and not k.startswith(("SQL_", "ORACLE_"))
    }
    return subprocess.run(
        [sys.executable, *code_or_script],
        cwd=BACKEND,
        env={**clean, **env},
        capture_output=True,
        text=True,
        timeout=20,
    )


@pytest.mark.skipif(not TEMPLATE.exists(), reason="infra/ is not copied into the image")
def test_the_environment_the_template_sets_selects_azure_sql():
    shared = re.search(r"var sharedEnv = \[(.*?)\n\]", TEMPLATE.read_text(), re.S)
    assert shared is not None
    env = {name: f"test-{name}" for name in re.findall(r"name: '(\w+)'", shared.group(1))}
    result = _run(
        [
            "-c",
            "import config.settings as s; d = s.DATABASES['default'];"
            "print(d['ENGINE'], d.get('HOST'), d['NAME'], d.get('USER'), d.get('PASSWORD'))",
        ],
        env,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["mssql", "test-SQL_HOST", "test-SQL_NAME", "test-SQL_USER", "test-SQL_PASSWORD"]


@pytest.mark.parametrize("mode", ["api", "publisher"])
def test_the_container_refuses_to_start_without_a_database(mode, tmp_path):
    result = _run(["entrypoint.py", mode], {})
    assert result.returncode != 0
    assert "No database configured" in result.stderr


def test_azure_sql_without_its_password_stops_instead_of_falling_back():
    result = _run(["-c", "import config.settings"], {"SQL_HOST": "db.example", "SQL_NAME": "pix", "SQL_USER": "u"})
    assert result.returncode != 0
    assert "SQL_PASSWORD" in result.stderr


@pytest.mark.skipif(not OCI_TEMPLATE.exists(), reason="infra/ is not copied into the image")
def test_the_environment_the_oci_template_sets_selects_oracle():
    shared = re.search(r"shared_env = \{(.*?)\n  \}", OCI_TEMPLATE.read_text(), re.S)
    assert shared is not None
    env = {name: f"test-{name}" for name in re.findall(r"^\s+(\w+)\s+=", shared.group(1), re.M)}
    result = _run(
        [
            "-c",
            "import config.settings as s; d = s.DATABASES['default'];"
            "print(d['ENGINE'], d['NAME'], d['USER'], d['PASSWORD'], s.OCI_QUEUE_ID, s.OCI_QUEUE_ENDPOINT)",
        ],
        env,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        "django.db.backends.oracle",
        "test-ORACLE_DSN",
        "test-ORACLE_USER",
        "test-ORACLE_PASSWORD",
        "test-OCI_QUEUE_ID",
        "test-OCI_QUEUE_ENDPOINT",
    ]


def test_oracle_without_its_password_stops_instead_of_falling_back():
    result = _run(["-c", "import config.settings"], {"ORACLE_DSN": "db.example/pix", "ORACLE_USER": "u"})
    assert result.returncode != 0
    assert "ORACLE_PASSWORD" in result.stderr


def test_a_container_told_not_to_migrate_waits_for_the_one_that_does(tmp_path):
    env = {"SQLITE_PATH": str(tmp_path / "db.sqlite3"), "RUN_MIGRATIONS": "0"}
    code = "import django; django.setup(); import entrypoint; entrypoint.wait_for_migrations({}, 0.1)"
    env["DJANGO_SETTINGS_MODULE"] = "config.settings"

    too_early = _run(["-c", code.format(0.5)], env)
    assert "Gave up waiting for the migrations" in too_early.stderr

    assert _run(["manage.py", "migrate"], env).returncode == 0
    assert _run(["-c", code.format(5)], env).returncode == 0
