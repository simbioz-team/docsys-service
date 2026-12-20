"""HTTP-вход на одноразовой PostgreSQL 17. Приложение работает только как docsys."""

import secrets
from collections.abc import Iterator
from hashlib import sha256
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi import Body, FastAPI, Request, Response
from fastapi.testclient import TestClient

from docsys.api.auth import identify, login
from docsys.domain.access import Account
from docsys.storage.identity import hash_agent_token, hash_password

COMPANY, OTHER = uuid4(), uuid4()
USER, OTHER_USER, AGENT, SECOND_AGENT = uuid4(), uuid4(), uuid4(), uuid4()
PASSWORD = secrets.token_urlsafe(24) + "ж"
TOKEN, SECOND_TOKEN = secrets.token_urlsafe(32), secrets.token_urlsafe(32)

# Контракт для будущей миграции: T012 закрывает даже чтение таблиц.
# Только в одноразовой БД, без GRANT на таблицы и без изменения политик.
FUNCTIONS = {
    "password_salt(uuid, text)": """
        RETURNS bytea LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT substr(password_hash, 1, 16) FROM public.account
            WHERE company_id = $1 AND login = $2 AND kind = 'user'
        $$""",
    "create_auth_session(uuid, text, bytea, bytea)": """
        RETURNS uuid LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
            INSERT INTO public.auth_session (company_id, account_id, auth_session_hash)
            SELECT company_id, account_id, $4 FROM public.account
            WHERE company_id = $1 AND login = $2 AND kind = 'user' AND password_hash = $3
            RETURNING account_id
        $$""",
    "find_auth_session(bytea)": """
        RETURNS TABLE(company_id uuid, account_id uuid, revoked_at timestamptz)
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT company_id, account_id, revoked_at FROM public.auth_session
            WHERE auth_session_hash = $1
        $$""",
    "find_agent_token(bytea)": """
        RETURNS TABLE(company_id uuid, account_id uuid, revoked_at timestamptz)
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT company_id, account_id, revoked_at FROM public.agent_token
            WHERE agent_token_hash = $1
        $$""",
}


@pytest.fixture(scope="module", autouse=True)
def identity_schema(migrator: psycopg.Connection) -> Iterator[None]:
    command.upgrade(Config("alembic.ini"), "head")
    with migrator.transaction():
        for signature, definition in FUNCTIONS.items():
            migrator.execute(f"CREATE FUNCTION public.{signature} {definition}")
            migrator.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC")
            migrator.execute(f"GRANT EXECUTE ON FUNCTION public.{signature} TO docsys")
    yield
    with migrator.transaction():
        for signature in FUNCTIONS:
            migrator.execute(f"DROP FUNCTION public.{signature}")


@pytest.fixture
def client(migrator: psycopg.Connection, app_db: psycopg.Connection) -> Iterator[TestClient]:
    with migrator.transaction():
        migrator.execute("INSERT INTO company VALUES (%s), (%s)", (COMPANY, OTHER))
        migrator.execute(
            "INSERT INTO account (company_id, account_id, kind, login, password_hash) VALUES "
            "(%s, %s, 'user', 'reader', %s), (%s, %s, 'user', 'reader', %s), "
            "(%s, %s, 'agent', NULL, NULL), (%s, %s, 'agent', NULL, NULL)",
            (
                COMPANY,
                USER,
                hash_password(PASSWORD),
                OTHER,
                OTHER_USER,
                hash_password("other"),
                COMPANY,
                AGENT,
                COMPANY,
                SECOND_AGENT,
            ),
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

    app = FastAPI()

    @app.post("/login")
    def sign_in(request: Request, response: Response, body: object = Body()) -> None:
        if not login(app_db, COMPANY, request, response, body):
            response.status_code = 401

    @app.get("/me")
    def me(request: Request, response: Response) -> Account | None:
        account = identify(app_db, request)
        if account is None:
            response.status_code = 401
        return account

    try:
        with TestClient(app, base_url="https://testserver") as http:
            yield http
    finally:
        with migrator.transaction():
            for table in ("auth_session", "agent_token", "account", "company"):
                migrator.execute(
                    f"DELETE FROM {table} WHERE company_id IN (%s, %s)", (COMPANY, OTHER)
                )


def test_http_role_still_has_no_table_access(app_db: psycopg.Connection) -> None:
    assert app_db.execute("SELECT current_user").fetchone() == ("docsys",)
    for table in ("account", "agent_token", "auth_session"):
        assert app_db.execute(
            "SELECT has_table_privilege(%s, 'SELECT, INSERT, UPDATE, DELETE')", (table,)
        ).fetchone() == (False,)


def test_login_issues_only_an_opaque_server_session(
    client: TestClient, migrator: psycopg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    response = client.post(
        "/login", json={"login": "reader", "password": PASSWORD, "account_id": str(OTHER_USER)}
    )
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
    session = response.cookies["auth_session"]
    assert str(USER) not in session and PASSWORD not in session
    assert session not in response.text
    assert migrator.execute(
        "SELECT account_id, auth_session_hash FROM auth_session WHERE company_id = %s", (COMPANY,)
    ).fetchall() == [(USER, sha256(session.encode()).digest())]
    assert client.get("/me", params={"account_id": str(AGENT)}).json() == {
        "company_id": str(COMPANY),
        "account_id": str(USER),
        "kind": "user",
    }
    assert PASSWORD not in caplog.text and session not in caplog.text


def test_bad_password_or_unknown_login_creates_no_session(
    client: TestClient, migrator: psycopg.Connection
) -> None:
    for login_name, password in (("reader", "other"), ("unknown", PASSWORD), ("reader", "")):
        response = client.post("/login", json={"login": login_name, "password": password})
        assert response.status_code == 401
        assert "set-cookie" not in response.headers
        if password:
            assert password not in response.text
    invalid = client.post(
        "/login",
        content=b'{"login":"reader","password":"\\ud800"}',
        headers={"Content-Type": "application/json"},
    )
    assert invalid.status_code == 401
    assert (
        migrator.execute(
            "SELECT 1 FROM auth_session WHERE company_id IN (%s, %s)", (COMPANY, OTHER)
        ).fetchall()
        == []
    )


def test_password_hash_is_salted_and_not_plaintext() -> None:
    first = hash_password(PASSWORD)
    assert PASSWORD.encode() not in first
    assert first != hash_password(PASSWORD)


def test_auth_session_is_rechecked_and_not_an_agent_token(
    client: TestClient, migrator: psycopg.Connection
) -> None:
    client.post("/login", json={"login": "reader", "password": PASSWORD})
    session = client.cookies["auth_session"]
    assert client.get("/me").status_code == 200
    client.cookies.clear()
    assert client.get("/me", headers={"Authorization": f"Bearer {session}"}).status_code == 401
    client.cookies.set("auth_session", session)
    migrator.execute("UPDATE auth_session SET revoked_at = now() WHERE account_id = %s", (USER,))
    assert client.get("/me").status_code == 401


def test_revoking_one_agent_does_not_affect_another(
    client: TestClient, migrator: psycopg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    first = {"Authorization": f"Bearer {TOKEN}", "X-User-ID": str(USER)}
    second = {"Authorization": f"Bearer {SECOND_TOKEN}"}
    assert client.get("/me", headers=first, params={"agent_id": str(SECOND_AGENT)}).json() == {
        "company_id": str(COMPANY),
        "account_id": str(AGENT),
        "kind": "agent",
    }
    assert client.get("/me", headers=second).json()["account_id"] == str(SECOND_AGENT)
    migrator.execute(
        "UPDATE agent_token SET revoked_at = now() WHERE agent_token_hash = %s",
        (hash_agent_token(TOKEN),),
    )
    assert client.get("/me", headers=first).status_code == 401
    assert client.get("/me", headers=second).json()["account_id"] == str(SECOND_AGENT)
    assert TOKEN not in caplog.text and SECOND_TOKEN not in caplog.text


def test_ids_session_id_and_url_do_not_authenticate(client: TestClient) -> None:
    client.post("/login", json={"login": "reader", "password": PASSWORD})
    session = client.cookies["auth_session"]
    client.cookies.clear()
    client.cookies.set("session_id", session)
    params = {
        "account_id": str(USER),
        "agent_id": str(AGENT),
        "session_id": session,
        "auth_session": session,
        "agent_token": TOKEN,
        "access_token": TOKEN,
    }
    assert client.get("/me", params=params, headers={"X-User-ID": str(USER)}).status_code == 401
    client.cookies.set("auth_session", TOKEN)
    assert client.get("/me").status_code == 401


def test_ambiguous_credentials_do_not_fall_back_to_user(client: TestClient) -> None:
    client.post("/login", json={"login": "reader", "password": PASSWORD})
    session = client.cookies["auth_session"]
    for value in ("Bearer invalid", f"Bearer {TOKEN}", f"Basic {TOKEN}"):
        assert client.get("/me", headers={"Authorization": value}).status_code == 401
    client.cookies.clear()
    cookie = f"auth_session=invalid; auth_session={session}"
    ambiguous = client.get("/me", headers={"Cookie": cookie})
    assert ambiguous.status_code == 401
    headers = [("Authorization", f"Bearer {t}") for t in (TOKEN, SECOND_TOKEN)]
    assert client.get("/me", headers=headers).status_code == 401
