"""Штатный HTTP-вход и идентификация на одноразовой PostgreSQL 17."""

import os
import secrets
from collections.abc import Iterator
from hashlib import sha256
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi import Request
from fastapi.testclient import TestClient

from docsys.api.auth import identify
from docsys.api.main import app
from docsys.domain.access import Account
from docsys.storage.identity import hash_agent_token, hash_password

COMPANY, OTHER = uuid4(), uuid4()
USER, AGENT, SECOND_AGENT = uuid4(), uuid4(), uuid4()
# Ищем в журналах и при экранировании кириллицы.
PASSWORD_MARKER = secrets.token_urlsafe(24)
PASSWORD = PASSWORD_MARKER + "ж"
TOKEN, SECOND_TOKEN = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
LOGIN = {"login": "reader", "password": PASSWORD}


@pytest.fixture(scope="module", autouse=True)
def identity_schema(migrator: psycopg.Connection) -> None:
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture
def client(postgres_port: int, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", str(postgres_port))
    monkeypatch.setenv("PGDATABASE", "docsys")
    monkeypatch.setenv("PGUSER", "docsys")
    monkeypatch.setenv("PGPASSWORD", os.environ["POSTGRES_PASSWORD"])
    for key in list(os.environ):
        if key.startswith("DOCSYS_MIGRATOR_"):
            monkeypatch.delenv(key)
    with TestClient(app, base_url="https://testserver") as http:
        yield http


@pytest.fixture
def accounts(migrator: psycopg.Connection) -> Iterator[None]:
    with migrator.transaction():
        migrator.execute("INSERT INTO company VALUES (%s)", (COMPANY,))
        migrator.execute(
            "INSERT INTO account (company_id, account_id, kind, login, password_hash) VALUES "
            "(%s, %s, 'user', 'reader', %s), (%s, %s, 'agent', NULL, NULL), "
            "(%s, %s, 'agent', NULL, NULL)",
            (COMPANY, USER, hash_password(PASSWORD), COMPANY, AGENT, COMPANY, SECOND_AGENT),
        )
        migrator.execute(
            "INSERT INTO agent_token (company_id, account_id, agent_token_hash) "
            "VALUES (%s, %s, %s), (%s, %s, %s)",
            (
                COMPANY,
                AGENT,
                hash_agent_token(TOKEN),
                COMPANY,
                SECOND_AGENT,
                hash_agent_token(SECOND_TOKEN),
            ),
        )
    try:
        yield
    finally:
        with migrator.transaction():
            for table in ("auth_session", "agent_token", "account", "company"):
                migrator.execute(
                    f"DELETE FROM {table} WHERE company_id IN (%s, %s)", (COMPANY, OTHER)
                )


def request(*headers: tuple[str, str], query: str = "") -> Request:
    raw = [(name.lower().encode(), value.encode()) for name, value in headers]
    return Request({"type": "http", "headers": raw, "query_string": query.encode()})


def test_identity_functions_are_not_public(app_db: psycopg.Connection) -> None:
    assert app_db.execute("SELECT current_user").fetchone() == ("docsys",)
    functions = app_db.execute(
        "SELECT proname, has_function_privilege('public', oid, 'EXECUTE'), "
        "has_function_privilege(oid, 'EXECUTE'), proconfig FROM pg_proc "
        "WHERE pronamespace = 'public'::regnamespace AND proname IN "
        "('password_salt', 'create_auth_session', 'find_agent_token', 'find_auth_session') "
        "ORDER BY proname"
    ).fetchall()
    assert [row[0] for row in functions] == [
        "create_auth_session",
        "find_agent_token",
        "find_auth_session",
        "password_salt",
    ]
    for _, public_access, app_access, config in functions:
        assert not public_access and app_access
        assert "search_path=pg_catalog, pg_temp" in config


@pytest.mark.parametrize("table", ["company", "account", "agent_token", "auth_session"])
def test_http_role_still_has_no_table_access(app_db: psycopg.Connection, table: str) -> None:
    assert app_db.execute(
        "SELECT has_table_privilege(%s, 'SELECT, INSERT, UPDATE, DELETE')", (table,)
    ).fetchone() == (False,)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_db.execute(f"SELECT * FROM {table}")


def test_password_hash_is_salted_and_not_plaintext() -> None:
    first = hash_password(PASSWORD)
    assert PASSWORD.encode() not in first
    assert first != hash_password(PASSWORD)


def test_login_without_company_fails(client: TestClient) -> None:
    response = client.post("/api/login", json={**LOGIN, "company_id": str(COMPANY)})
    assert response.status_code == 401
    assert "set-cookie" not in response.headers


@pytest.mark.usefixtures("accounts")
class TestIdentity:
    def test_login_issues_only_an_opaque_server_session(
        self,
        client: TestClient,
        migrator: psycopg.Connection,
        app_db: psycopg.Connection,
        caplog: pytest.LogCaptureFixture,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        caplog.set_level("DEBUG")
        response = client.post(
            "/api/login",
            json={**LOGIN, "account_id": str(AGENT), "company_id": str(OTHER)},
        )
        assert response.status_code == 200
        assert response.json() == {"code": "auth.signed_in"}
        assert response.headers["cache-control"] == "no-store"
        cookie = response.headers["set-cookie"].lower()
        assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
        session = response.cookies["auth_session"]
        assert str(USER) not in session and PASSWORD not in session
        assert session not in response.text and PASSWORD not in response.text
        assert migrator.execute(
            "SELECT account_id, auth_session_hash FROM auth_session WHERE company_id = %s",
            (COMPANY,),
        ).fetchall() == [(USER, sha256(session.encode()).digest())]
        req = request(("Cookie", f"auth_session={session}"), query=f"account_id={AGENT}")
        assert identify(app_db, req) == Account(COMPANY, USER, "user")
        logs = caplog.text + "".join(capsys.readouterr())
        assert PASSWORD_MARKER not in logs and session not in logs

    def test_bad_password_or_unknown_login_creates_no_session(
        self, client: TestClient, migrator: psycopg.Connection, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level("DEBUG")
        for name, password in (("reader", SECOND_TOKEN), ("unknown", PASSWORD), ("reader", "")):
            response = client.post("/api/login", json={"login": name, "password": password})
            assert response.status_code == 401
            assert response.json() == {"code": "auth.denied"}
            assert "set-cookie" not in response.headers
        invalid = client.post(
            "/api/login",
            content=b'{"login":"reader","password":"\\ud800"}',
            headers={"Content-Type": "application/json"},
        )
        assert invalid.status_code == 401
        assert PASSWORD_MARKER not in caplog.text and SECOND_TOKEN not in caplog.text
        assert not migrator.execute("SELECT 1 FROM auth_session").fetchall()

    def test_ambiguous_company_fails_even_for_unique_login(
        self, client: TestClient, migrator: psycopg.Connection, app_db: psycopg.Connection
    ) -> None:
        session = client.post("/api/login", json=LOGIN).cookies["auth_session"]
        migrator.execute("INSERT INTO company VALUES (%s)", (OTHER,))
        response = client.post("/api/login", json={**LOGIN, "company_id": str(COMPANY)})
        assert response.status_code == 401
        assert "set-cookie" not in response.headers
        assert migrator.execute("SELECT count(*) FROM auth_session").fetchone() == (1,)
        assert identify(app_db, request(("Cookie", f"auth_session={session}"))) is None
        assert identify(app_db, request(("Authorization", f"Bearer {TOKEN}"))) is None

    def test_failed_commit_never_issues_cookie(
        self, client: TestClient, migrator: psycopg.Connection, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Вставка проходит, но отложенный внешний ключ отклоняет COMMIT.
        migrator.execute(
            "ALTER TABLE auth_session ADD CONSTRAINT fail_commit FOREIGN KEY (auth_session_hash) "
            "REFERENCES agent_token(agent_token_hash) DEFERRABLE INITIALLY DEFERRED"
        )
        try:
            response = client.post("/api/login", json=LOGIN)
            assert response.status_code == 503
            assert response.json() == {"code": "auth.unavailable"}
            assert "set-cookie" not in response.headers
            assert PASSWORD_MARKER not in caplog.text
            assert not migrator.execute("SELECT 1 FROM auth_session").fetchall()
        finally:
            migrator.execute("ALTER TABLE auth_session DROP CONSTRAINT fail_commit")

    def test_revoking_one_session_preserves_another(
        self, client: TestClient, migrator: psycopg.Connection, app_db: psycopg.Connection
    ) -> None:
        first = client.post("/api/login", json=LOGIN).cookies["auth_session"]
        second = client.post("/api/login", json=LOGIN).cookies["auth_session"]
        req = request(("Cookie", f"auth_session={first}"))
        user = Account(COMPANY, USER, "user")
        assert identify(app_db, req) == user
        assert identify(app_db, request(("Authorization", f"Bearer {first}"))) is None
        migrator.execute(
            "UPDATE auth_session SET revoked_at = now() WHERE auth_session_hash = %s",
            (sha256(first.encode()).digest(),),
        )
        assert identify(app_db, req) is None
        assert identify(app_db, request(("Cookie", f"auth_session={second}"))) == user

    def test_revoking_one_agent_does_not_affect_another(
        self,
        migrator: psycopg.Connection,
        app_db: psycopg.Connection,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level("DEBUG")
        first = request(
            ("Authorization", f"Bearer {TOKEN}"),
            ("X-User-ID", str(USER)),
            query=f"agent_id={SECOND_AGENT}&company_id={OTHER}",
        )
        second = request(("Authorization", f"Bearer {SECOND_TOKEN}"))
        assert identify(app_db, first) == Account(COMPANY, AGENT, "agent")
        assert identify(app_db, second) == Account(COMPANY, SECOND_AGENT, "agent")
        migrator.execute(
            "UPDATE agent_token SET revoked_at = now() WHERE agent_token_hash = %s",
            (hash_agent_token(TOKEN),),
        )
        assert identify(app_db, first) is None
        assert identify(app_db, second) == Account(COMPANY, SECOND_AGENT, "agent")
        assert TOKEN not in caplog.text and SECOND_TOKEN not in caplog.text

    def test_ids_session_id_and_url_do_not_authenticate(
        self, client: TestClient, app_db: psycopg.Connection
    ) -> None:
        session = client.post("/api/login", json=LOGIN).cookies["auth_session"]
        req = request(
            ("Cookie", f"session_id={session}"),
            ("X-User-ID", str(USER)),
            query=f"account_id={USER}&agent_id={AGENT}&session_id={session}"
            f"&auth_session={session}&agent_token={TOKEN}&access_token={TOKEN}",
        )
        assert identify(app_db, req) is None
        assert identify(app_db, request(("Cookie", f"auth_session={TOKEN}"))) is None

    def test_ambiguous_credentials_do_not_fall_back_to_user(
        self, client: TestClient, app_db: psycopg.Connection
    ) -> None:
        session = client.post("/api/login", json=LOGIN).cookies["auth_session"]
        for value in ("Bearer invalid", f"Bearer {TOKEN}", f"Basic {TOKEN}"):
            req = request(("Cookie", f"auth_session={session}"), ("Authorization", value))
            assert identify(app_db, req) is None
        cookie = f"auth_session=invalid; auth_session={session}"
        assert identify(app_db, request(("Cookie", cookie))) is None
        headers = [("Authorization", f"Bearer {t}") for t in (TOKEN, SECOND_TOKEN)]
        assert identify(app_db, request(*headers)) is None
