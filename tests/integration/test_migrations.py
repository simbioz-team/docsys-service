import json
import os
import secrets
import subprocess
from collections.abc import Callable

import httpx
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

START_DB = ("up", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "60", "db")


def admin(compose: Callable[..., str], sql: str) -> str:
    return compose(
        "exec",
        "-T",
        "-u",
        "postgres",
        "db",
        "psql",
        "-XwAt",
        "-v",
        "ON_ERROR_STOP=1",
        "-d",
        "docsys",
        "-c",
        sql,
    )


def snapshot(compose: Callable[..., str]) -> str:
    # Сравниваем и пароли, не выгружая их и проверочные строки из кластера.
    return admin(
        compose,
        """
        SELECT id FROM public.saved;
        SELECT md5(r::text) FROM pg_authid r WHERE rolname LIKE 'docsys%' ORDER BY rolname;
        SELECT nspacl FROM pg_namespace WHERE nspname = 'public';
        SELECT relowner FROM pg_class WHERE oid = 'public.saved'::regclass;
        SELECT roleid, member FROM pg_auth_members ORDER BY roleid, member;
    """,
    )


def start_app(compose: Callable[..., str]) -> str:
    compose("up", "--build", "--pull", "never", "--wait", "--wait-timeout", "60", "app")
    url = f"http://{compose('port', 'app', '8000')}"
    assert_health(url, ready=True)
    return url


def assert_health(url: str, *, ready: bool) -> None:
    with httpx.Client(base_url=url, trust_env=False) as client:
        response = client.get("/api/health")
        if ready and response.status_code == 503:
            # После восстановления ждём обновления снимка, а не рестарта app.
            with client.stream("GET", "/api/events", timeout=10) as events:
                for line in events.iter_lines():
                    if line.startswith("data:"):
                        response = client.get("/api/health")
                        if response.status_code != 503:
                            break
    assert response.status_code == (200 if ready else 503), response.text
    assert response.json() == {
        "code": "installation.ready" if ready else "installation.unavailable",
        "postgres": ready,
        "git": True,
    }


def test_retry_after_rejected_secrets_on_same_volume(
    fresh_db: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    good = os.environ["DOCSYS_MIGRATOR_PASSWORD"]
    monkeypatch.setenv("DOCSYS_MIGRATOR_PASSWORD", good[:-1])
    with pytest.raises(subprocess.CalledProcessError):
        fresh_db(*START_DB)
    fresh_db(
        "run",
        "--rm",
        "--no-deps",
        "--entrypoint",
        "sh",
        "db",
        "-ec",
        'test ! -e "$PGDATA/PG_VERSION"',
    )
    monkeypatch.setenv("DOCSYS_MIGRATOR_PASSWORD", good)
    fresh_db(*START_DB)
    assert (
        admin(
            fresh_db, "SELECT count(*) FROM pg_roles WHERE rolname IN ('docsys', 'docsys_migrator')"
        )
        == "2"
    )


def test_restart_preserves_separate_logins_and_data(fresh_db: Callable[..., str]) -> None:
    fresh_db(*START_DB)
    admin(fresh_db, "CREATE TABLE saved AS SELECT 42 AS id")
    before = snapshot(fresh_db)
    fresh_db("stop", "db")
    fresh_db(*START_DB)
    assert snapshot(fresh_db) == before
    for role, key in (
        ("docsys", "POSTGRES_PASSWORD"),
        ("docsys_migrator", "DOCSYS_MIGRATOR_PASSWORD"),
    ):
        with psycopg.connect(
            host="127.0.0.1",
            port=int(fresh_db("port", "db", "5432").split(":")[1]),
            dbname="docsys",
            user=role,
            password=os.environ[key],
        ) as connection:
            assert connection.execute("SELECT current_user").fetchone() == (role,)


@pytest.mark.parametrize(
    "damage",
    [
        "equivalent",
        "equivalent-changed-env",
        "missing",
        "missing-without-env",
        "ALTER ROLE docsys BYPASSRLS",
        "GRANT docsys_migrator TO docsys",
        "ALTER TABLE saved OWNER TO docsys",
        "REVOKE CREATE ON SCHEMA public FROM docsys_migrator",
        "wrong-app-secret",
    ],
)
def test_restart_refuses_unsafe_database_without_repair(
    fresh_db: Callable[..., str], monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    url = None
    if damage in ("ALTER ROLE docsys BYPASSRLS", "equivalent-changed-env"):
        url = start_app(fresh_db)
    else:
        fresh_db(*START_DB)
    admin(fresh_db, "CREATE TABLE saved AS SELECT 42 AS id")
    prefix = os.environ["POSTGRES_PASSWORD"][:-1]
    if damage.startswith("equivalent"):
        # Убираем «!» у NFD-пароля: на диске оба входа теперь эквивалентны.
        # Проверяем и верные пароли, и мнимое исправление только в окружении.
        fresh_db(
            "exec",
            "-T",
            "-u",
            "postgres",
            "db",
            "bash",
            "-ec",
            """export probe="${DOCSYS_MIGRATOR_PASSWORD%!}"
psql -Xw -v ON_ERROR_STOP=1 -d docsys <<'SQL'
\\getenv password probe
ALTER ROLE docsys_migrator PASSWORD :'password';
SQL""",
        )
        suffix = "e\u0301" if damage == "equivalent" else "-new"
        monkeypatch.setenv("DOCSYS_MIGRATOR_PASSWORD", prefix + suffix)
    elif damage.startswith("missing"):
        admin(fresh_db, "DROP OWNED BY docsys_migrator; DROP ROLE docsys_migrator")
        if damage == "missing-without-env":
            monkeypatch.delenv("DOCSYS_MIGRATOR_PASSWORD")
    elif damage == "wrong-app-secret":
        monkeypatch.setenv("POSTGRES_PASSWORD", prefix + "-new")
    else:
        admin(fresh_db, damage)
    before = snapshot(fresh_db)
    fresh_db("stop", "db")
    with pytest.raises(subprocess.CalledProcessError):
        fresh_db(*START_DB)
    status = subprocess.check_output(
        ["docker", "inspect", "-f", "{{.State.Health.Status}}", fresh_db("ps", "-q", "db")],
        text=True,
    )
    assert status.strip() == "unhealthy"
    fresh_db("exec", "-T", "db", "pg_isready", "-h", "127.0.0.1", "-d", "docsys")
    assert snapshot(fresh_db) == before
    if prefix in fresh_db("logs", "--no-color", "db"):
        pytest.fail("Database restart logged a password")
    if url is not None:
        assert_health(url, ready=False)
    if url is not None and damage == "ALTER ROLE docsys BYPASSRLS":
        admin(fresh_db, "ALTER ROLE docsys NOBYPASSRLS")
        fresh_db("stop", "db")
        fresh_db(*START_DB)
        assert_health(url, ready=True)


@pytest.mark.parametrize(
    "suffix", ["e\u0301", "\u00adé", "\uff45\u0301"], ids=["nfd", "soft-hyphen", "nfkc"]
)
def test_init_rejects_equivalent_scram_passwords(
    fresh_db: Callable[..., str], monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    prefix = secrets.token_hex(32)
    monkeypatch.setenv("POSTGRES_PASSWORD", prefix + "é")
    monkeypatch.setenv("DOCSYS_MIGRATOR_PASSWORD", prefix + suffix)
    with pytest.raises(subprocess.CalledProcessError):
        fresh_db(*START_DB)
    logs = fresh_db("logs", "--no-color", "db")
    if prefix in logs:
        pytest.fail("Database initialization logged a password")
    assert "Use separate passwords for the application and migrator" in logs


def test_init_accepts_distinct_passwords_when_scram_skips_normalization(
    fresh_db: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Табуляция запрещена в SASLprep: PostgreSQL использует исходные байты.
    prefix = secrets.token_hex(32) + "\t"
    monkeypatch.setenv("POSTGRES_PASSWORD", prefix + "é")
    monkeypatch.setenv("DOCSYS_MIGRATOR_PASSWORD", prefix + "e\u0301")
    fresh_db(*START_DB)
    if prefix in fresh_db("logs", "--no-color", "db"):
        pytest.fail("Database initialization logged a password")


def test_local_postgres_keeps_admin_access(db_service: Callable[..., str]) -> None:
    user = db_service("exec", "-T", "-u", "postgres", "db", "psql", "-XwAtc", "SELECT current_user")
    assert user == "postgres"


def test_diagnostics_without_migrator(
    fresh_db: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DOCSYS_MIGRATOR_PASSWORD")
    start_app(fresh_db)
    with psycopg.connect(
        host="127.0.0.1",
        port=int(fresh_db("port", "db", "5432").split(":")[1]),
        dbname="docsys",
        user="docsys",
        password=os.environ["POSTGRES_PASSWORD"],
    ) as connection:
        assert connection.execute(
            "SELECT current_user, to_regrole('docsys_migrator')"
        ).fetchone() == ("docsys", None)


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
