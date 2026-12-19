"""Check revision 0038 and its non-destructive rollback in an isolated schema."""

import uuid
from unittest.mock import patch

from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from scripts.verify_m2_upgrade import (
    RELAYPAY_CONFIG_PATH,
    _base_url,
    _configuration,
    _create_schema,
    _drop_schema,
    _schema_url,
)

BEFORE = "0037_inbound_signed_bytes_index"
AFTER = "0038_request_log_id_not_unique"
INSERT = text(
    """INSERT INTO request_logs
       (id, created_at, request_id, method, route, status_code, duration_ms)
       VALUES (gen_random_uuid(), now(), 'shared', 'GET', '/test', 200, 1)"""
)


def main() -> None:
    key = "RELAYPAY_MIGRATION_DATABASE_URL"
    base = _base_url(RELAYPAY_CONFIG_PATH, key)
    schema = f"request_log_{uuid.uuid4().hex}"
    url = _schema_url(base, schema)
    config = _configuration(RELAYPAY_CONFIG_PATH, url)
    engine = create_engine(url)
    _create_schema(base, schema)
    try:
        with patch.dict("os.environ", {key: url}):
            command.upgrade(config, BEFORE)
            with engine.begin() as conn:
                conn.execute(INSERT)
            command.upgrade(config, AFTER)
            command.downgrade(config, BEFORE)
            command.upgrade(config, AFTER)
            with engine.begin() as conn:
                conn.execute(INSERT)
                ids = set(conn.scalars(text("SELECT id FROM request_logs")))
                assert len(ids) == 2
            try:
                command.downgrade(config, BEFORE)
            except IntegrityError as error:
                assert getattr(error.orig, "sqlstate", None) == "23505"
            else:
                raise AssertionError("Downgrade accepted duplicate request IDs")
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT version_num FROM alembic_version")) == AFTER
                assert set(conn.scalars(text("SELECT id FROM request_logs"))) == ids
                assert conn.scalar(text("SELECT to_regclass('ix_request_logs_request_id')"))
    finally:
        engine.dispose()
        _drop_schema(base, schema)


if __name__ == "__main__":
    main()
