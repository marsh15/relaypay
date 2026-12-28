"""Give every pytest run its own migrated and seeded copies of the Compose databases.

Tests never clean up, so a shared database grows with each run and every run is slower than the
one before. At the start of a session this keeps one template set on the server (rebuilt when its
sources change), copies it with ``CREATE DATABASE ... TEMPLATE``, points the ``*_DATABASE_URL``
variables at the copies and drops them at the end. ``relaypay``, ``provider``, ``bank`` and
``commerce`` are never opened. Under pytest-xdist every worker gets its own copies.

The shared databases are used as before when any ``*_DATABASE_URL`` variable is set, with
``RELAYPAY_TEST_FRESH_DB=0``, or (with a warning) when this server cannot give a run its own. Under
CI they are used unless ``RELAYPAY_TEST_FRESH_DB=1``.
Superuser access comes from ``RELAYPAY_TEST_SUPERUSER_URL``, by default the Compose ``postgres``
role with ``POSTGRES_PASSWORD``.
"""

import hashlib
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest
from dotenv import dotenv_values
from psycopg import sql
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[2]
INIT_DIRECTORY = ROOT / "infra" / "postgres" / "init"
INIT_SCRIPT = INIT_DIRECTORY / "00-roles-and-databases.sh"

DATABASES = ("relaypay", "provider", "bank", "commerce")
# variable -> (role, database)
URL_VARIABLES = {
    "RELAYPAY_DATABASE_URL": ("relaypay_app", "relaypay"),
    "RELAYPAY_MIGRATION_DATABASE_URL": ("relaypay_migrator", "relaypay"),
    "PROVIDER_DATABASE_URL": ("provider_app", "provider"),
    "PROVIDER_MIGRATION_DATABASE_URL": ("provider_migrator", "provider"),
    "BANK_DATABASE_URL": ("bank_app", "bank"),
    "BANK_MIGRATION_DATABASE_URL": ("bank_migrator", "bank"),
    "COMMERCE_DATABASE_URL": ("commerce_app", "commerce"),
    "COMMERCE_MIGRATION_DATABASE_URL": ("commerce_migrator", "commerce"),
    "RECEIVER_DATABASE_URL": ("receiver_app", "relaypay"),
}
MIGRATIONS = ("relaypay", "provider", "receiver", "bank", "commerce")
# What decides the content of a template.
TEMPLATE_SOURCES = ("migrations", "infra/postgres/init", "packages", "scripts/seed.py", "uv.lock")

# Only databases matching these names are ever dropped.
TEMPLATE_NAME = re.compile(r"rp_(tpl|new)_[0-9a-f]{12}_(relaypay|provider|bank|commerce)")
COPY_NAME = re.compile(r"rp_run_([0-9a-f]{8})_[a-z0-9]+_(relaypay|provider|bank|commerce)")

_LOCKS = 0x52507453  # advisory lock namespace
_BUILD_LOCK = "build"
# Files that open many connections at once; under xdist one worker runs them, one after another.
_CONNECTION_HEAVY = {
    "test_api_rate_limit.py",
    "test_chaos_ci.py",
    "test_payout_500_way.py",
    "test_property_refunds.py",
}


class Unavailable(Exception):
    """This server cannot give the run its own databases."""


@dataclass(frozen=True)
class InitScript:
    """What ``infra/postgres/init`` does to each database, apart from creating the roles."""

    owners: dict[str, str]
    database_statements: dict[str, list[str]]  # CONNECT grants; TEMPLATE does not copy these
    schema_sql: dict[str, str]  # run inside the database; TEMPLATE copies the result


def parse_init_script(script: str) -> InitScript:
    """Read the init script, refusing anything it would be unsafe to skip."""
    owners: dict[str, str] = {}
    database_statements: dict[str, list[str]] = {name: [] for name in DATABASES}
    schema_sql: dict[str, str] = {}
    blocks = re.findall(r"--dbname (\S+).*?<<'SQL'\n(.*?)^SQL$", script, re.DOTALL | re.MULTILINE)
    if len(blocks) != script.count("<<") or script.count("psql ") != len(blocks):
        raise Unavailable(f"cannot read every psql call in {INIT_SCRIPT.name}")
    for target, body in blocks:
        if target in DATABASES:
            if re.search(r"\b(ON|ALTER|CREATE|DROP)\s+DATABASE\b", body, re.IGNORECASE):
                raise Unavailable(f"{INIT_SCRIPT.name} has a database statement in {target}")
            schema_sql[target] = body
            continue
        if target != '"$POSTGRES_DB"':
            raise Unavailable(f"{INIT_SCRIPT.name} writes to an unknown database {target}")
        for statement in filter(None, (part.strip() for part in body.split(";"))):
            created = re.fullmatch(r"CREATE DATABASE (\w+) OWNER (\w+)", statement)
            grant = re.fullmatch(r"(?:GRANT|REVOKE) CONNECT ON DATABASE (\w+) [\w\s,]+", statement)
            if created and created[1] in DATABASES:
                owners[created[1]] = created[2]
            elif grant and grant[1] in DATABASES:
                database_statements[grant[1]].append(statement)
            elif not statement.startswith("CREATE ROLE "):
                raise Unavailable(f"{INIT_SCRIPT.name} has a statement this does not reproduce")
    if set(owners) != set(DATABASES):
        raise Unavailable(f"{INIT_SCRIPT.name} does not create exactly {', '.join(DATABASES)}")
    return InitScript(owners, database_statements, schema_sql)


def database_urls(port: str, names: Mapping[str, str]) -> dict[str, str]:
    return {
        variable: f"postgresql+psycopg://{role}:{role}_dev@localhost:{port}/{names[database]}"
        for variable, (role, database) in URL_VARIABLES.items()
    }


def _seed_environment() -> dict[str, str]:
    """The settings ``make seed`` would see here, with the example values filling any gap."""
    merged: dict[str, str] = {}
    for name in (".env.example", ".env"):
        merged.update({k: v for k, v in dotenv_values(ROOT / name).items() if v is not None})
    merged.update({k: os.environ[k] for k in merged if k in os.environ})
    return {k: v for k, v in merged.items() if k not in URL_VARIABLES}


def _template_digest(seed_environment: Mapping[str, str]) -> str:
    digest = hashlib.sha256(Path(__file__).read_bytes())
    for source in TEMPLATE_SOURCES:
        root = ROOT / source
        for path in [root] if root.is_file() else sorted(root.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                digest.update(f"\0{path.relative_to(ROOT).as_posix()}\0".encode())
                digest.update(path.read_bytes())
    digest.update(repr(sorted(seed_environment.items())).encode())
    return digest.hexdigest()[:12]


class FreshDatabases:
    """One session's copies. Holds a superuser connection, and a lock that marks them as in use."""

    def __init__(self, superuser_url: str, port: str) -> None:
        self.superuser_url = superuser_url
        self.port = port
        self.run = secrets.token_hex(4)
        self.environments: dict[str, dict[str, str]] = {}
        self._copies: list[str] = []
        if sorted(INIT_DIRECTORY.iterdir()) != [INIT_SCRIPT]:
            raise Unavailable(f"{INIT_DIRECTORY.name} has files this does not reproduce")
        self.init = parse_init_script(INIT_SCRIPT.read_text())
        try:
            self.server = psycopg.connect(superuser_url, autocommit=True, connect_timeout=5)
        except psycopg.Error as error:
            reason = str(error).strip().splitlines()[-1]
            raise Unavailable(f"no superuser connection ({reason})") from None
        row = self.server.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        if row is None or not row[0]:
            self.server.close()
            raise Unavailable("RELAYPAY_TEST_SUPERUSER_URL is not a superuser")
        self._lock(self.run)

    def provision(self, worker: str) -> dict[str, str]:
        """Copy the template for one worker and return the variables that point at the copies."""
        if worker not in self.environments:
            names = {name: f"rp_run_{self.run}_{worker}_{name}" for name in DATABASES}
            with self._build_lock():
                template = self._template()
                self._drop_abandoned_copies()
                for database, name in names.items():
                    self._create(name, database, template[database])
                    self._copies.append(name)
            self.environments[worker] = database_urls(self.port, names)
        return self.environments[worker]

    def close(self) -> None:
        if self.server.closed:
            return
        try:
            for name in self._copies:
                self._drop(name, force=True)
        finally:
            self.server.close()  # releases the locks

    def _lock(self, key: str) -> None:
        self.server.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", (_LOCKS, key))

    def _unlock(self, key: str) -> None:
        self.server.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", (_LOCKS, key))

    @contextmanager
    def _build_lock(self) -> Iterator[None]:
        self._lock(_BUILD_LOCK)
        try:
            yield
        finally:
            self._unlock(_BUILD_LOCK)

    def _databases(self) -> list[str]:
        return [row[0] for row in self.server.execute("SELECT datname FROM pg_database")]

    def _drop(self, name: str, *, force: bool = False) -> None:
        if not (TEMPLATE_NAME.fullmatch(name) or COPY_NAME.fullmatch(name)):
            raise AssertionError(f"refusing to drop {name}")
        statement = "DROP DATABASE IF EXISTS {} WITH (FORCE)" if force else "DROP DATABASE {}"
        self.server.execute(sql.SQL(statement).format(sql.Identifier(name)))

    def _create(self, name: str, database: str, template: str | None = None) -> None:
        """Create ``name`` with the owner and CONNECT rights the init script gives ``database``."""
        statement = sql.SQL("CREATE DATABASE {} OWNER {}").format(
            sql.Identifier(name), sql.Identifier(self.init.owners[database])
        )
        if template is not None:
            statement += sql.SQL(" TEMPLATE {}").format(sql.Identifier(template))
        try:
            self.server.execute(statement)
            for grant in self.init.database_statements[database]:
                renamed = re.sub(rf"ON DATABASE {database}\b", f"ON DATABASE {name}", grant)
                self.server.execute(renamed.encode())
        except psycopg.Error as error:
            reason = str(error).strip().splitlines()[0]
            raise Unavailable(f"the server refused CREATE DATABASE ({reason})") from None

    def _drop_abandoned_copies(self) -> None:
        """Drop copies left by killed runs: their run lock is free and nothing is connected."""
        for name in self._databases():
            match = COPY_NAME.fullmatch(name)
            if match is None or match[1] == self.run:
                continue
            row = self.server.execute(
                "SELECT pg_try_advisory_lock(%s, hashtext(%s))", (_LOCKS, match[1])
            ).fetchone()
            if row is None or not row[0]:
                continue  # that run is alive
            try:
                connected = self.server.execute(
                    "SELECT 1 FROM pg_stat_activity WHERE datname = %s", (name,)
                ).fetchone()
                if connected is None:
                    self._drop(name)
            except psycopg.errors.ObjectInUse:
                pass
            finally:
                self._unlock(match[1])

    def _template(self) -> dict[str, str]:
        """The template set for the current sources, built if the server does not have it."""
        environment = _seed_environment()
        digest = _template_digest(environment)
        template = {name: f"rp_tpl_{digest}_{name}" for name in DATABASES}
        present = set(self._databases())
        if present.issuperset(template.values()):
            return template
        for name in present:
            if TEMPLATE_NAME.fullmatch(name):
                self._drop(name, force=True)
        self._build(digest, template, environment)
        return template

    def _build(self, digest: str, template: dict[str, str], environment: dict[str, str]) -> None:
        building = {name: f"rp_new_{digest}_{name}" for name in DATABASES}
        for database, name in building.items():
            self._create(name, database)
            conninfo = make_conninfo(self.superuser_url, dbname=name)
            with psycopg.connect(conninfo, autocommit=True) as connection:
                connection.execute(self.init.schema_sql[database].encode())
        environment = {
            **os.environ,
            **environment,
            **database_urls(self.port, building),
            "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "packages")]),
        }
        for tree in MIGRATIONS:
            self._run(
                environment,
                *("alembic", "-c", f"migrations/{tree}/alembic.ini", "upgrade", "head"),
            )
        self._run(environment, "scripts.seed")
        for database, name in building.items():
            identifier = sql.Identifier(name)
            self.server.execute(
                sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(identifier)
            )
            self.server.execute(
                sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
                    identifier, sql.Identifier(template[database])
                )
            )

    def _run(self, environment: dict[str, str], *module: str) -> None:
        completed = subprocess.run(  # noqa: S603 - this interpreter and repository-owned modules
            [sys.executable, "-m", *module],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            raise pytest.UsageError(
                f"building the test database template failed: {' '.join(module)}\n"
                f"{completed.stderr[-4000:]}\n"
                "RELAYPAY_TEST_FRESH_DB=0 runs the tests against the shared databases instead."
            )


# ---------------------------------------------------------------------------------- pytest hooks

_PROVISIONER = pytest.StashKey[FreshDatabases]()


def _wanted(config: pytest.Config) -> bool:
    choice = os.environ.get("RELAYPAY_TEST_FRESH_DB")
    if choice == "0" or (os.environ.get("CI") and choice != "1"):
        return False
    if any(variable in os.environ for variable in URL_VARIABLES):
        return False
    listing = ("collectonly", "help", "version", "markers", "showfixtures", "setupplan")
    return not any(getattr(config.option, option, False) for option in listing)


def pytest_configure(config: pytest.Config) -> None:
    # Before collection: test modules read their database URL when they are imported.
    worker: dict[str, Any] | None = getattr(config, "workerinput", None)
    if worker is not None:
        os.environ.update(worker.get("relaypay_database_environment", {}))
        return
    if not _wanted(config):
        return
    port = os.environ.get("POSTGRES_HOST_PORT", "55432")
    password = os.environ.get("POSTGRES_PASSWORD", "postgres_dev_only")
    superuser_url = os.environ.get(
        "RELAYPAY_TEST_SUPERUSER_URL",
        f"postgresql://postgres:{password}@localhost:{port}/postgres",
    )
    provisioner = None
    try:
        provisioner = FreshDatabases(superuser_url, port)
        config.add_cleanup(provisioner.close)
        workers = getattr(config.option, "numprocesses", None)
        if workers:
            for index in range(workers):
                provisioner.provision(f"gw{index}")
        else:
            os.environ.update(provisioner.provision("main"))
    except Unavailable as error:
        if provisioner is not None:
            provisioner.close()
        config.issue_config_time_warning(
            pytest.PytestConfigWarning(f"no fresh test databases, using the shared ones: {error}"),
            stacklevel=2,
        )
        return
    config.stash[_PROVISIONER] = provisioner


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    provisioner = node.config.stash.get(_PROVISIONER, None)
    if provisioner is not None:
        environment = provisioner.provision(node.workerinput["workerid"])
        node.workerinput["relaypay_database_environment"] = environment


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """With ``--dist loadgroup``, keep each file in one worker and the heavy files in one."""
    if not hasattr(config, "workerinput"):
        return
    for item in items:
        heavy = item.path.name in _CONNECTION_HEAVY
        item.add_marker(pytest.mark.xdist_group("connection-heavy" if heavy else item.path.stem))
