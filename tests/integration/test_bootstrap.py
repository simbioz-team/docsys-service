"""Одноразовая установка на PostgreSQL 17 и вход под ролью приложения."""

import json
import os
import secrets
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from docsys.api.main import app
from docsys.storage.git import GitStorage
from docsys.storage.publication import Publication


@pytest.fixture(scope="module", autouse=True)
def schema(migrator: psycopg.Connection) -> None:
    command.upgrade(Config("alembic.ini"), "head")
    assert 170000 <= migrator.info.server_version < 180000


@pytest.fixture(autouse=True)
def empty_company(migrator: psycopg.Connection) -> Iterator[None]:
    assert not migrator.execute("SELECT * FROM company").fetchall()
    try:
        yield
    finally:
        with migrator.transaction():
            for table in (
                "auth_session",
                "role_assignment",
                "permission",
                "role",
                "account",
                "document",
                "project",
                "company",
            ):
                migrator.execute(f"DELETE FROM {table}")


def protected_file(path: Path) -> str:
    password = secrets.token_urlsafe(24) + "ж "
    path.touch(mode=0o600)
    path.write_text(password + "\n")
    return password


def install(login: str, path: Path) -> int:
    env = {k: v for k, v in os.environ.items() if k.startswith("DOCSYS_MIGRATOR_")}
    result = subprocess.run(
        [sys.executable, "-m", "docsys.storage.bootstrap"],
        env=dict(
            env, PYTHONPATH="src", DOCSYS_OWNER_LOGIN=login, DOCSYS_OWNER_PASSWORD_FILE=str(path)
        ),
        capture_output=True,
        check=False,
        timeout=30,
    )
    output = result.stdout + result.stderr
    assert b"Traceback" not in output
    assert path.read_bytes().strip() not in output
    return result.returncode


def snapshot(db: psycopg.Connection) -> list[list[tuple[object, ...]]]:
    return [
        db.execute(f"SELECT * FROM {table} ORDER BY {table}_id").fetchall()
        for table in ("company", "account", "role", "role_assignment")
    ]


def wait_for_installers(db: psycopg.Connection, count: int, future: Future[int]) -> None:
    deadline = monotonic() + 10
    while monotonic() < deadline:
        if future.done():
            pytest.fail(f"Установщик завершился до освобождения блокировки: {future.result()}")
        if db.execute(
            "SELECT count(DISTINCT pid) FROM pg_locks WHERE NOT granted "
            "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
        ).fetchone() == (count,):
            return
        sleep(0.02)
    pytest.fail("Установщики не встретились на записи в БД")


def test_concurrent_install_and_repeat_preserve_first_http_login(
    tmp_path: Path,
    migrator: psycopg.Connection,
    postgres_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    original, other = protected_file(first), protected_file(second)
    # SHARE пропускает чтение пустой таблицы, но удерживает обоих писателей до commit.
    with ThreadPoolExecutor(2) as pool:
        with migrator.transaction():
            migrator.execute("LOCK TABLE company IN SHARE MODE")
            one = pool.submit(install, "first", first)
            wait_for_installers(migrator, 1, one)
            two = pool.submit(install, "second", second)
            wait_for_installers(migrator, 2, two)
        assert one.result() == two.result() == 0

    before = snapshot(migrator)
    assert [len(rows) for rows in before] == [1, 1, 1, 1]
    assert migrator.execute(
        "SELECT a.login, a.kind, r.kind, octet_length(a.password_hash) FROM role_assignment x "
        "JOIN account a USING (company_id, account_id) JOIN role r USING (company_id, role_id) "
        "WHERE x.scope_company_id = x.company_id"
    ).fetchall() == [("first", "user", "company_owner", 48)]
    assert install("first", second) == 0
    assert snapshot(migrator) == before

    for key in list(os.environ):
        if key.startswith(("DOCSYS_MIGRATOR_", "DOCSYS_OWNER_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", str(postgres_port))
    monkeypatch.setenv("PGDATABASE", "docsys")
    monkeypatch.setenv("PGPASSWORD", os.environ["POSTGRES_PASSWORD"])
    with TestClient(app, base_url="https://testserver") as client:
        for login, password in (("second", other), ("first", other)):
            response = client.post("/api/login", json={"login": login, "password": password})
            assert response.status_code == 401
        response = client.post("/api/login", json={"login": "first", "password": original})
        assert response.status_code == 200 and response.cookies["auth_session"]


def test_assignment_failure_rolls_back_installation(
    tmp_path: Path, migrator: psycopg.Connection
) -> None:
    path = tmp_path / "password"
    protected_file(path)
    migrator.execute("ALTER TABLE role_assignment ADD CONSTRAINT refuse CHECK (false)")
    try:
        assert install("owner", path) != 0
        assert not any(snapshot(migrator))
    finally:
        migrator.execute("ALTER TABLE role_assignment DROP CONSTRAINT refuse")
    assert install("owner", path) == 0


def test_concurrent_project_prevents_first_document(
    tmp_path: Path, migrator: psycopg.Connection
) -> None:
    path = tmp_path / "password"
    protected_file(path)
    assert install("owner", path) == 0
    with ThreadPoolExecutor(1) as pool:
        with migrator.transaction():
            migrator.execute(
                "INSERT INTO project SELECT company_id, gen_random_uuid() FROM company"
            )
            future = pool.submit(
                subprocess.call,
                [sys.executable, "-m", "docsys.storage.first_document"],
                env={
                    "PYTHONPATH": "src",
                    "PGOPTIONS": r"-c default_transaction_isolation=repeatable\ read",
                    **{k: v for k, v in os.environ.items() if k.startswith("DOCSYS_MIGRATOR_")},
                },
                timeout=30,
            )
            wait_for_installers(migrator, 1, future)
        assert future.result() != 0
    assert migrator.execute("SELECT count(*) FROM project").fetchone() == (1,)
    assert not migrator.execute("SELECT * FROM document").fetchall()


def test_prepare_first_document_once(
    tmp_path: Path,
    migrator: psycopg.Connection,
    app_db: psycopg.Connection,
    postgres_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def prepare() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "docsys.storage.first_document"],
            check=False,
            env={
                "PYTHONPATH": "src",
                **{k: v for k, v in os.environ.items() if k.startswith("DOCSYS_MIGRATOR_")},
            },
            capture_output=True,
            text=True,
            timeout=30,
        )

    assert prepare().returncode != 0
    path = tmp_path / "password"
    password = protected_file(path)
    assert install("owner", path) == 0
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: prepare(), range(2)))
    assert sorted(result.returncode for result in results) == [0, 1]
    output = next(result.stdout for result in results if result.returncode == 0)
    ids = dict(line.split("=") for line in output.splitlines())
    document = UUID(ids["document_id"])
    assert migrator.execute("SELECT project_id,document_id FROM document").fetchall() == [
        (UUID(ids["project_id"]), document)
    ]
    assert install("owner", path) == 0
    assert migrator.execute(
        "SELECT DISTINCT document_id FROM role_assignment JOIN permission USING (company_id,role_id)"
    ).fetchall() == [(document,)]
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", str(postgres_port))
    monkeypatch.setenv("PGDATABASE", "docsys")
    monkeypatch.setenv("PGPASSWORD", os.environ["POSTGRES_PASSWORD"])
    with TestClient(app, base_url="https://testserver") as client:
        session = client.post("/api/login", json={"login": "owner", "password": password}).cookies[
            "auth_session"
        ]
    publication = Publication(app_db, GitStorage(tmp_path / "git"), auth_session=session)
    try:
        revision = publication.save_draft(document, b"First")
        publication.approve(document, revision)
        assert publication.read(document).source == b"First"
    finally:
        migrator.execute("TRUNCATE revision CASCADE")


@pytest.mark.parametrize(
    "damage",
    [
        "DELETE FROM role_assignment",
        "INSERT INTO company VALUES (gen_random_uuid())",
        (
            "WITH another AS ("
            " INSERT INTO account (company_id, account_id, kind, login, password_hash) "
            " SELECT company_id, gen_random_uuid(), 'user', 'other', password_hash FROM account"
            " RETURNING company_id, account_id"
            ") INSERT INTO role_assignment (company_id, account_id, kind, role_id, scope_company_id)"
            " SELECT company_id, account_id, 'user', role_id, company_id "
            " FROM another JOIN role USING (company_id)"
        ),
    ],
    ids=["missing-assignment", "two-companies", "two-owners"],
)
def test_no_repair_of_incomplete_or_ambiguous_installation(
    tmp_path: Path, migrator: psycopg.Connection, damage: str
) -> None:
    path = tmp_path / "password"
    protected_file(path)
    assert install("owner", path) == 0
    migrator.execute(damage)
    before = snapshot(migrator)
    assert install("another", path) != 0
    assert snapshot(migrator) == before


def test_reject_exposed_password_file(tmp_path: Path, migrator: psycopg.Connection) -> None:
    path = tmp_path / "password"
    protected_file(path)
    path.chmod(0o644)
    assert install("owner", path) != 0
    assert not any(snapshot(migrator))


def test_reject_app_role(
    tmp_path: Path, migrator: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "password"
    protected_file(path)
    monkeypatch.setenv("DOCSYS_MIGRATOR_USER", "docsys")
    monkeypatch.setenv("DOCSYS_MIGRATOR_PASSWORD", os.environ["POSTGRES_PASSWORD"])
    assert install("owner", path) != 0
    assert not any(snapshot(migrator))


def test_compose_separates_bootstrap_from_migrations_and_app(
    db_service: Callable[..., str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    migrator: psycopg.Connection,
) -> None:
    path = tmp_path / "password"
    password = protected_file(path)
    monkeypatch.setenv("DOCSYS_OWNER_PASSWORD_FILE", str(path))
    monkeypatch.setenv("DOCSYS_OWNER_LOGIN", "owner")
    config = db_service("--profile", "*", "config", "--format", "json")
    assert password not in config
    services = json.loads(config)["services"]
    for service in ("app", "db", "migrator"):
        assert not services[service].get("secrets")
        assert str(path) not in json.dumps(services[service])
    assert os.environ["DOCSYS_MIGRATOR_PASSWORD"] not in json.dumps(
        services["app"], ensure_ascii=False
    )
    args = ("run", "--build", "--no-deps", "--rm", "-T")
    db_service(*args, "migrator")
    assert not any(snapshot(migrator))
    output = db_service(*args, "--user", str(os.getuid()), "bootstrap")
    assert password not in output
    assert password not in db_service("logs", "db")
    assert migrator.execute("SELECT login FROM account").fetchall() == [("owner",)]
