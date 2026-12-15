import json
import os
import subprocess

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory


def test_upgrade_from_empty_database_as_migrator(
    migrator: psycopg.Connection, app_db: psycopg.Connection
) -> None:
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
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_db.execute("DELETE FROM public.alembic_version WHERE false")


def test_compose_separates_migration_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "app-test-password")
    monkeypatch.setenv("DOCSYS_MIGRATOR_PASSWORD", "migration-test-password")
    config = subprocess.check_output(
        [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-f",
            "compose.yaml",
            "--profile",
            "migrations",
            "config",
            "--format",
            "json",
        ],
        text=True,
    )
    services = json.loads(config)["services"]
    app = services["app"]
    migration = services["migrator"]["environment"]
    assert app["environment"]["PGUSER"] == "docsys"
    assert app["environment"]["PGPASSWORD"] == "app-test-password"
    assert migration["DOCSYS_MIGRATOR_USER"] == "docsys_migrator"
    assert migration["DOCSYS_MIGRATOR_PASSWORD"] == "migration-test-password"
    assert "migration-test-password" not in json.dumps(app)
    assert not any(key.startswith("DOCSYS_MIGRATOR_") for key in app["environment"])


def test_app_password_does_not_authenticate_migrator(postgres_port: int) -> None:
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        psycopg.connect(
            host="127.0.0.1",
            port=postgres_port,
            dbname="docsys",
            user="docsys_migrator",
            password=os.environ["POSTGRES_PASSWORD"],
        )


def test_app_cannot_administer_database(app_db: psycopg.Connection) -> None:
    assert app_db.execute(
        "SELECT session_user, current_user, rolsuper, rolbypassrls, rolcreaterole, "
        "rolcreatedb, rolreplication, pg_has_role('docsys_migrator', 'MEMBER') "
        "FROM pg_roles WHERE rolname = current_user"
    ).fetchone() == ("docsys", "docsys", False, False, False, False, False, False)
    assert (
        app_db.execute("SELECT tablename FROM pg_tables WHERE tableowner = current_user").fetchall()
        == []
    )
    for statement in (
        "SET ROLE docsys_migrator",
        "CREATE SCHEMA forbidden",
        "CREATE TABLE public.forbidden (id integer)",
        "CREATE TEMP TABLE forbidden (id integer)",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_db.execute(statement)


def test_app_obeys_rls_on_migrator_table(
    migrator: psycopg.Connection, app_db: psycopg.Connection
) -> None:
    with migrator.transaction():
        migrator.execute("CREATE TABLE public.rls_probe (id integer)")
        migrator.execute("INSERT INTO public.rls_probe VALUES (1), (2)")
        migrator.execute("ALTER TABLE public.rls_probe ENABLE ROW LEVEL SECURITY")
        migrator.execute("CREATE POLICY visible ON public.rls_probe FOR SELECT USING (id = 1)")
        migrator.execute("GRANT SELECT ON public.rls_probe TO docsys")
    try:
        assert migrator.execute("SELECT id FROM public.rls_probe ORDER BY id").fetchall() == [
            (1,),
            (2,),
        ]
        assert app_db.execute("SELECT id FROM public.rls_probe").fetchall() == [(1,)]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_db.execute("ALTER TABLE public.rls_probe DISABLE ROW LEVEL SECURITY")
    finally:
        migrator.execute("DROP TABLE public.rls_probe")
