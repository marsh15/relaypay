"""The fresh test databases must match what the Compose init script creates, or not be used."""

import pytest

from tests.support.fresh_databases import (
    COPY_NAME,
    DATABASES,
    INIT_SCRIPT,
    TEMPLATE_NAME,
    Unavailable,
    parse_init_script,
)

SCRIPT = INIT_SCRIPT.read_text()


def test_the_init_script_is_read_completely() -> None:
    init = parse_init_script(SCRIPT)

    assert init.owners == {name: f"{name}_migrator" for name in DATABASES}
    assert set(init.schema_sql) == set(DATABASES)
    for name in DATABASES:
        assert f"REVOKE CONNECT ON DATABASE {name} FROM PUBLIC" in init.database_statements[name]
        assert len(init.database_statements[name]) == SCRIPT.count(f" CONNECT ON DATABASE {name} ")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(
            "CREATE DATABASE bank OWNER",
            "ALTER ROLE bank_app SET work_mem = '1MB';\nCREATE DATABASE bank OWNER",
            id="new-server-statement",
        ),
        pytest.param(
            "GRANT USAGE ON SCHEMA public TO bank_app;",
            "ALTER DATABASE bank SET timezone = 'UTC';",
            id="database-setting-inside-a-database",
        ),
        pytest.param("CREATE DATABASE bank OWNER bank_migrator;", "", id="missing-database"),
        pytest.param("--dbname bank", "--dbname ledger", id="unknown-database"),
        pytest.param("set -eu", "set -eu\npsql -c 'SELECT 1'", id="psql-call-without-heredoc"),
    ],
)
def test_an_init_script_that_cannot_be_reproduced_is_refused(old: str, new: str) -> None:
    changed = SCRIPT.replace(old, new, 1)
    assert changed != SCRIPT

    with pytest.raises(Unavailable):
        parse_init_script(changed)


@pytest.mark.parametrize("name", [*DATABASES, "postgres", "rp_run_relaypay", "rp_tpl_x_bank"])
def test_only_generated_names_can_be_dropped(name: str) -> None:
    assert not COPY_NAME.fullmatch(name)
    assert not TEMPLATE_NAME.fullmatch(name)
