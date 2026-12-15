import psycopg
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory


def test_upgrade_from_empty_database_as_migrator(migrator: psycopg.Connection) -> None:
    config = Config("alembic.ini")
    head = ScriptDirectory.from_config(config).get_current_head()
    command.upgrade(config, "head")

    assert 170000 <= migrator.info.server_version < 180000
    assert migrator.execute(
        "SELECT tableowner FROM pg_tables "
        "WHERE schemaname = 'public' AND tablename = 'alembic_version'"
    ).fetchone() == ("docsys_migrator",)
    assert migrator.execute("SELECT version_num FROM alembic_version").fetchall() == (
        [(head,)] if head else []
    )
