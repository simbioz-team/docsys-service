"""Контракт браузера и агента с работающим контейнером, PostgreSQL и Git."""

import json
import os
import secrets
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from test_migrations import start_app
from test_publication import (
    AGENT,
    APPROVE,
    COMPANY,
    DOC,
    EDIT,
    EDITOR,
    READ,
    READER,
    TOKEN,
    prepared,
)

from docsys.api import documents
from docsys.api.main import app
from docsys.storage.git import GitStorage
from docsys.storage.identity import hash_agent_token, hash_password

URL = f"/api/documents/{DOC}"
EVENTS = f"{URL}/events"
AGENT_HEADERS = {"Authorization": f"Bearer {TOKEN}"}
SECTION = "<!-- section: part -->\r\n# Alpha\r\n<!-- section: sub -->\r\n## Sub\r\ntext\r\n"
A = "---\r\nstatus: active\r\n---\r\n" + SECTION + "<!-- section: end -->\r\n# End"
B = "# Bravo\n"
MISSING = {"code": "auth.document_missing"}


def cookie(session: str) -> dict[str, str]:
    return {"Cookie": f"auth_session={session}"}


@pytest.fixture(scope="module")
def server(db_service: Callable[..., str]) -> str:
    return start_app(db_service)


@pytest.fixture
def api(server: str, migrator: psycopg.Connection) -> Iterator[httpx.Client]:
    with prepared(migrator), httpx.Client(base_url=server, trust_env=False) as client:
        yield client


def missing(response: httpx.Response) -> None:
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == MISSING


def draft(api: httpx.Client) -> str:
    response = api.post(f"{URL}/draft", headers=cookie(EDIT), json={"source": A})
    assert response.status_code == 201, response.text
    revision = str(UUID(response.json()["revision_id"]))
    assert response.json() == {
        "code": "auth.document_saved",
        "document_id": str(DOC),
        "revision_id": revision,
        "link": f"/?document_id={DOC}",
    }
    return revision


def approve(api: httpx.Client, revision: str) -> None:
    response = api.post(f"{URL}/approve", headers=cookie(APPROVE), json={"revision_id": revision})
    assert response.status_code == 200
    assert response.json()["code"] == "auth.document_approved"
    assert response.json()["revision_id"] == revision


def replace(api: httpx.Client, base: str, source: str = B) -> str:
    response = api.put(URL, headers=cookie(EDIT), json={"base_revision_id": base, "source": source})
    assert response.status_code == 201
    return str(UUID(response.json()["revision_id"]))


def test_retry_approval_of_latest_revision(api: httpx.Client, migrator: psycopg.Connection) -> None:
    revision = draft(api)
    approve(api, revision)
    approve(api, revision)
    for table in ("approval", "publication_job"):
        assert migrator.execute(f"SELECT count(*) FROM {table}").fetchone() == (1,)
    replace(api, revision)
    stale = api.post(f"{URL}/approve", headers=cookie(APPROVE), json={"revision_id": revision})
    assert stale.status_code == 409
    assert stale.json()["code"] == "auth.document_conflict"


def test_link_revision_section_and_draft(api: httpx.Client, migrator: psycopg.Connection) -> None:
    a = draft(api)
    missing(api.get(URL, headers=cookie(EDIT)))
    missing(api.post(f"{URL}/approve", headers=cookie(EDIT), json={"revision_id": a}))
    missing(api.get(URL, headers=cookie(READ)))
    approve(api, a)
    first = api.get(URL, headers=cookie(READ))
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    assert first.json()["code"] == "auth.document_read"
    assert api.get(first.json()["link"]).headers["content-type"].startswith("text/html")
    assert first.json()["source"] == A
    assert first.json()["revision_id"] == a
    assert [s["section_id"] for s in first.json()["sections"]] == ["part", "sub", "end"]
    b = replace(api, a)
    for headers in (cookie(READ), AGENT_HEADERS):
        missing(api.get(URL, headers=headers, params={"revision_id": b}))
    for headers in (cookie(EDIT), cookie(READ), AGENT_HEADERS):
        assert api.get(URL, headers=headers).json() == first.json()
    bravo = api.get(URL, headers=cookie(APPROVE), params={"revision_id": b}).json()
    assert bravo["source"] == f"<!-- section: {bravo['sections'][0]['section_id']} -->\n{B}"
    migrator.execute("REVOKE SELECT ON chunk FROM docsys")
    try:
        part = api.get(URL, headers=AGENT_HEADERS, params={"section_id": "part"}).json()
        assert part["source"] == SECTION
        assert part["revision_id"] == a
        assert [s["section_id"] for s in part["sections"]] == ["part", "sub"]
        missing(api.get(URL, headers=cookie(READ), params={"section_id": "absent"}))
        assert api.get(URL, headers=cookie(READ)).json() == first.json()
    finally:
        migrator.execute("GRANT SELECT ON chunk TO docsys")
    approve(api, b)
    assert api.get(URL, headers=cookie(READ)).json() == bravo
    assert api.get(URL, headers=AGENT_HEADERS, params={"revision_id": a}).json() == first.json()


def test_invalid_import_and_stale_writes(api: httpx.Client, migrator: psycopg.Connection) -> None:
    duplicate = api.post(f"{URL}/draft", headers=cookie(EDIT), json={"source": SECTION * 2})
    assert duplicate.status_code == 422
    assert duplicate.json() == {
        "code": "auth.document_duplicate_sections",
        "lines": {"part": [1, 6], "sub": [3, 8]},
    }
    a = draft(api)
    approve(api, a)
    assert api.put(URL, headers=cookie(EDIT), json={"source": B}).status_code == 422
    b = replace(api, a)
    c = replace(api, b, "secret")
    conflict = api.post(f"{URL}/approve", headers=cookie(APPROVE), json={"revision_id": b})
    assert conflict.status_code == 409
    assert conflict.json() == {"code": "auth.document_conflict"}
    assert api.get(URL, headers=cookie(READ)).json()["revision_id"] == a
    stale = {"base_revision_id": a, "source": "overwrite"}
    response = api.put(URL, headers=cookie(EDIT), json=stale)
    assert response.status_code == 409
    assert response.json()["current"] == {"source": "secret", "revision_id": c}
    migrator.execute(
        "DELETE FROM permission WHERE action='read_draft' AND role_id IN "
        "(SELECT role_id FROM role_assignment WHERE account_id=%s)",
        (EDITOR,),
    )
    response = api.put(URL, headers=cookie(EDIT), json=stale)
    assert response.status_code == 409
    assert response.json() == {"code": "auth.document_conflict"}


def test_parallel_replacements_keep_one_base_and_section_id(api: httpx.Client) -> None:
    a = draft(api)
    approve(api, a)
    ready = Barrier(2, timeout=5)

    def write(title: str) -> httpx.Response:
        source = f"<!-- section: end -->\n# End\n<!-- section: part -->\n# {title}"
        ready.wait()
        return api.put(URL, headers=cookie(EDIT), json={"base_revision_id": a, "source": source})

    with ThreadPoolExecutor(max_workers=2) as pool:
        saved, conflict = sorted(pool.map(write, ("One", "Two")), key=lambda r: r.status_code)
    assert (saved.status_code, conflict.status_code) == (201, 409)
    b = saved.json()["revision_id"]
    assert conflict.json()["current"]["revision_id"] == b
    approve(api, b)
    part = api.get(URL, headers=cookie(READ), params={"section_id": "part"}).json()
    assert part["revision_id"] == b
    assert part["source"] in ("<!-- section: part -->\n# One", "<!-- section: part -->\n# Two")
    assert conflict.json()["current"]["source"].endswith(part["source"])


def test_identity_and_delegation(api: httpx.Client, migrator: psycopg.Connection) -> None:
    approve(api, draft(api))
    missing(api.get(URL, params={"session_id": READ, "agent_token": TOKEN, "user_id": str(READER)}))
    missing(api.get(URL, headers={**cookie(READ), **AGENT_HEADERS}))
    missing(api.get(URL, headers={"Cookie": f"auth_session={READ}; auth_session={EDIT}"}))
    delegated = {"user_id": str(READER)}
    missing(api.get(URL, headers=AGENT_HEADERS, params=delegated))
    migrator.execute(
        "INSERT INTO delegation(company_id,agent_id,user_id,document_id,action) "
        "VALUES (%s,%s,%s,%s,'read')",
        (COMPANY, AGENT, READER, DOC),
    )
    assert api.get(URL, headers=AGENT_HEADERS, params=delegated).json()["source"] == A
    migrator.execute("DELETE FROM role_assignment WHERE account_id=%s", (READER,))
    missing(api.get(URL, headers=AGENT_HEADERS, params=delegated))
    assert api.get(URL, headers=AGENT_HEADERS).json()["source"] == A


def test_reconnect_after_session_revoked_while_offline(
    api: httpx.Client, migrator: psycopg.Connection
) -> None:
    approve(api, draft(api))
    with api.stream("GET", EVENTS, headers=cookie(READ)) as stream:
        assert stream.status_code == 200
        event = next(stream.iter_lines())
        assert event.startswith("data:")
        assert json.loads(event[5:]) == {"code": "auth.document_snapshot"}
    migrator.execute("UPDATE auth_session SET revoked_at=now() WHERE account_id=%s", (READER,))
    missing(api.get(EVENTS, headers=cookie(READ)))
    missing(api.get(URL, headers=cookie(READ)))
    missing(api.get(EVENTS, params={"auth_session": EDIT}))
    assert api.get(URL, headers=cookie(EDIT)).json()["source"] == A


def test_rollback_and_agent_revocation_on_open_stream(
    api: httpx.Client, migrator: psycopg.Connection
) -> None:
    a = draft(api)
    approve(api, a)
    b = replace(api, a)
    other, token = uuid4(), secrets.token_urlsafe()
    migrator.execute("INSERT INTO account VALUES (%s,%s,'agent',NULL,NULL)", (COMPANY, other))
    migrator.execute(
        "INSERT INTO agent_token(company_id,account_id,agent_token_hash) VALUES (%s,%s,%s)",
        (COMPANY, other, hash_agent_token(token)),
    )
    migrator.execute(
        "INSERT INTO role_assignment(company_id,account_id,kind,role_id,document_id) "
        "SELECT company_id,%s,kind,role_id,document_id FROM role_assignment WHERE account_id=%s",
        (other, AGENT),
    )
    migrator.execute("""
        CREATE FUNCTION fail_index() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'index failure'; END $$;
        CREATE CONSTRAINT TRIGGER fail_index AFTER INSERT ON chunk
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail_index()
    """)
    with api.stream("GET", EVENTS, headers=AGENT_HEADERS) as stream:
        events = (json.loads(s[5:]) for s in stream.iter_lines() if s.startswith("data:"))
        assert next(events) == {"code": "auth.document_snapshot"}
        failed = api.post(f"{URL}/approve", headers=cookie(APPROVE), json={"revision_id": b})
        assert failed.status_code == 503
        assert failed.json() == {"code": "auth.document_unavailable"}
        assert api.get(URL, headers=AGENT_HEADERS).json()["revision_id"] == a
        migrator.execute(
            "UPDATE agent_token SET revoked_at=now() WHERE agent_token_hash=%s",
            (hash_agent_token(TOKEN),),
        )
        assert list(events) == [{"code": "auth.document_reset"}]
    missing(api.get(URL, headers=AGENT_HEADERS))
    missing(api.get(EVENTS, headers=AGENT_HEADERS))
    assert api.get(URL, headers={"Authorization": f"Bearer {token}"}).json()["source"] == A


@pytest.fixture
def local(postgres_port: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TestClient:
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", str(postgres_port))
    monkeypatch.setenv("PGDATABASE", "docsys")
    monkeypatch.setenv("PGPASSWORD", os.environ["POSTGRES_PASSWORD"])
    monkeypatch.setattr(documents, "GIT", GitStorage(tmp_path))
    return TestClient(app)


def test_missing_snapshot_cannot_be_approved(api: httpx.Client, local: TestClient) -> None:
    a = draft(api)
    approve(api, a)
    b = replace(api, a)
    # Обе точки входа видят одну БД, но у второй нет снимков из тома контейнера.
    failed = local.post(f"{URL}/approve", headers=cookie(APPROVE), json={"revision_id": b})
    assert failed.status_code == 503
    assert failed.json() == {"code": "auth.document_unavailable"}
    assert api.get(URL, headers=cookie(READ)).json()["revision_id"] == a


def test_denial_before_git(
    api: httpx.Client,
    migrator: psycopg.Connection,
    local: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = draft(api)
    approve(api, a)
    b = replace(api, a)
    read = Mock(side_effect=AssertionError("Git до проверки доступа"))
    monkeypatch.setattr(GitStorage, "read", read)
    local.headers.update(cookie(READ))
    missing(local.get(URL, params={"revision_id": b}))
    migrator.execute("DELETE FROM role_assignment WHERE account_id=%s", (READER,))
    for path in (URL, EVENTS, f"/api/documents/{uuid4()}"):
        missing(local.get(path))
    missing(local.get(URL, params={"section_id": "part", "revision_id": a}))
    read.assert_not_called()


def test_cookie_stream_commit_revocation_and_reconnect(
    api: httpx.Client, migrator: psycopg.Connection, server: str
) -> None:
    a = draft(api)
    approve(api, a)
    b = replace(api, a)
    password = secrets.token_urlsafe()
    migrator.execute(
        "UPDATE account SET password_hash=%s WHERE account_id=%s", (hash_password(password), READER)
    )
    with httpx.Client(base_url=server, trust_env=False) as browser:
        login = browser.post("/api/login", json={"login": "reader", "password": password})
        assert "httponly" in login.headers["set-cookie"].lower()
        assert browser.get(URL).json()["revision_id"] == a
        with browser.stream("GET", EVENTS, timeout=6) as stream:
            assert stream.status_code == 200
            assert stream.headers["content-type"].startswith("text/event-stream")
            assert stream.headers["cache-control"] == "no-store"
            events = (json.loads(s[5:]) for s in stream.iter_lines() if s.startswith("data:"))
            assert next(events) == {"code": "auth.document_snapshot"}
            approve(api, b)
            assert next(events) == {"code": "auth.document_snapshot"}
            assert browser.get(URL).json()["revision_id"] == b
            migrator.execute("DELETE FROM role_assignment WHERE account_id=%s", (READER,))
            assert next(events) == {"code": "auth.document_reset"}
            assert next(events, None) is None
        missing(browser.get(EVENTS, headers={"Last-Event-ID": b}))
        missing(browser.get(URL))
        missing(browser.get(f"/api/documents/{uuid4()}/events"))
    assert api.get(URL, headers=AGENT_HEADERS).json()["revision_id"] == b
