"""T002: проверки под ролью приложения, на отдельной PostgreSQL 17."""

import os
import secrets
from collections.abc import Iterator
from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg import sql

from docsys.api.main import app
from docsys.domain import access as policy
from docsys.domain.access import Account, Action, Delegation, Document, Role, RoleAssignment, allows
from docsys.storage.access import document_access, run_authorized
from docsys.storage.identity import (
    find_agent_token,
    find_auth_session,
    hash_agent_token,
    hash_password,
)

COMPANY, OTHER = uuid4(), uuid4()
USER, AGENT, SECOND = uuid4(), uuid4(), uuid4()
PROJECT, CATEGORY, SHARED, SHARED_OTHER = uuid4(), uuid4(), uuid4(), uuid4()
DOC, NEIGHBOUR, COMMON, FOREIGN = uuid4(), uuid4(), uuid4(), uuid4()
SESSION, TOKEN, SECOND_TOKEN = (secrets.token_urlsafe(32) for _ in range(3))


@pytest.fixture(scope="module", autouse=True)
def schema(migrator: psycopg.Connection) -> None:
    assert 170000 <= migrator.info.server_version < 180000
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture
def data(migrator: psycopg.Connection) -> Iterator[psycopg.Connection]:
    db = migrator
    with db.transaction():
        db.execute("INSERT INTO company VALUES (%s)", (COMPANY,))
        db.execute(
            "INSERT INTO account VALUES (%s,%s,'user','reader',%s), (%s,%s,'agent',NULL,NULL)",
            (COMPANY, USER, bytes(48), COMPANY, AGENT),
        )
        db.execute(
            "INSERT INTO auth_session (company_id,account_id,auth_session_hash) VALUES (%s,%s,%s)",
            (COMPANY, USER, sha256(SESSION.encode()).digest()),
        )
        db.execute(
            "INSERT INTO agent_token (company_id,account_id,agent_token_hash) VALUES (%s,%s,%s)",
            (COMPANY, AGENT, hash_agent_token(TOKEN)),
        )
        db.execute("INSERT INTO project VALUES (%s,%s)", (COMPANY, PROJECT))
        db.execute("INSERT INTO shared_knowledge VALUES (%s,%s)", (COMPANY, SHARED))
        db.execute(
            "INSERT INTO category (company_id,category_id,project_id) VALUES (%s,%s,%s)",
            (COMPANY, CATEGORY, PROJECT),
        )
        db.execute(
            "INSERT INTO document (company_id,document_id,project_id,primary_category_id) "
            "VALUES (%s,%s,%s,%s), (%s,%s,%s,%s)",
            (COMPANY, DOC, PROJECT, CATEGORY, COMPANY, NEIGHBOUR, PROJECT, CATEGORY),
        )
        db.execute(
            "INSERT INTO document (company_id,document_id,shared_knowledge_id) VALUES (%s,%s,%s)",
            (COMPANY, COMMON, SHARED),
        )
    try:
        yield db
    finally:
        clear_data(db)


def clear_data(db: psycopg.Connection) -> None:
    with db.transaction():
        for table in (
            "delegation",
            "role_assignment",
            "permission",
            "role",
            "document",
            "category",
            "shared_knowledge",
            "project",
            "agent_token",
            "auth_session",
            "account",
            "company",
        ):
            db.execute(
                sql.SQL("DELETE FROM {} WHERE company_id IN (%s,%s)").format(sql.Identifier(table)),
                (COMPANY, OTHER),
            )


def add_other_company(company: psycopg.Connection) -> None:
    with company.transaction():
        company.execute("INSERT INTO company VALUES (%s)", (OTHER,))
        company.execute("INSERT INTO account VALUES (%s,%s,'agent',NULL,NULL)", (OTHER, SECOND))
        company.execute(
            "INSERT INTO agent_token (company_id,account_id,agent_token_hash) VALUES (%s,%s,%s)",
            (OTHER, SECOND, hash_agent_token(SECOND_TOKEN)),
        )
        company.execute("INSERT INTO shared_knowledge VALUES (%s,%s)", (OTHER, SHARED_OTHER))
        company.execute(
            "INSERT INTO document (company_id,document_id,shared_knowledge_id) VALUES (%s,%s,%s)",
            (OTHER, FOREIGN, SHARED_OTHER),
        )
        assign(company, SECOND, OTHER, "read")


def assign(
    db: psycopg.Connection,
    account: UUID,
    scope: UUID,
    *actions: Action,
    decision: str = "allow",
    role: Role | None = None,
) -> None:
    company = OTHER if account == SECOND else COMPANY
    column = {
        company: "scope_company_id",
        PROJECT: "project_id",
        SHARED: "shared_knowledge_id",
        CATEGORY: "category_id",
        DOC: "document_id",
    }[scope]
    role_id = role if isinstance(role, UUID) else uuid4()
    with db.transaction():
        db.execute(
            "INSERT INTO role (company_id,role_id,kind) VALUES (%s,%s,%s)",
            (company, role_id, role if isinstance(role, str) else None),
        )
        for action in actions:
            db.execute(
                "INSERT INTO permission VALUES (%s,%s,%s,%s)", (company, role_id, action, decision)
            )
        db.execute(
            sql.SQL(
                "INSERT INTO role_assignment (company_id,account_id,kind,role_id,{}) "
                "VALUES (%s,%s,%s,%s,%s)"
            ).format(sql.Identifier(column)),
            (company, account, "user" if account == USER else "agent", role_id, scope),
        )


def visible(db: psycopg.Connection) -> set[UUID]:
    return {row[0] for row in db.execute("SELECT document_id FROM public.document")}


def check(db: psycopg.Connection, doc: UUID, action: Action, expected: bool) -> None:
    cache, git = Mock(return_value=None), Mock(return_value=b"text")

    def load() -> bytes:
        text = cache(doc) or git(doc)
        assert isinstance(text, bytes)
        return text

    if expected:
        assert run_authorized(db, doc, action, load) == b"text"
        cache.assert_called_once_with(doc)
        git.assert_called_once_with(doc)
    else:
        with pytest.raises(PermissionError):
            run_authorized(db, doc, action, load)
        cache.assert_not_called()
        git.assert_not_called()
        facts = db.execute(
            "SELECT * FROM public.document_access_facts(%s, %s)", (doc, action)
        ).fetchall()
        assert facts == []


def test_http_session_opens_only_assigned_document(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
    postgres_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    password = secrets.token_urlsafe(32)
    data.execute(
        "UPDATE account SET password_hash=%s WHERE account_id=%s", (hash_password(password), USER)
    )
    assign(data, USER, DOC, "read")
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", str(postgres_port))
    monkeypatch.setenv("PGDATABASE", "docsys")
    monkeypatch.setenv("PGPASSWORD", os.environ["POSTGRES_PASSWORD"])
    for key in list(os.environ):
        if key.startswith("DOCSYS_MIGRATOR_"):
            monkeypatch.delenv(key)
    with TestClient(app, base_url="https://testserver") as client:
        response = client.post("/api/login", json={"login": "reader", "password": password})
        assert response.status_code == 200
        with document_access(app_db, auth_session=response.cookies["auth_session"]):
            assert visible(app_db) == {DOC}
            check(app_db, DOC, "read", True)
            check(app_db, NEIGHBOUR, "read", False)


def test_only_policy_inputs_are_accessible_to_app(app_db: psycopg.Connection) -> None:
    for relation in (
        "document_context",
        "document_credential",
        "role_assignment",
        "permission",
        "delegation",
        "agent_token",
        "auth_session",
    ):
        assert app_db.execute(
            "SELECT has_any_column_privilege(%s, 'SELECT, INSERT, UPDATE, REFERENCES')",
            (relation,),
        ).fetchone() == (False,)
    assert app_db.execute(
        "SELECT column_name, privilege_type FROM information_schema.column_privileges "
        "WHERE table_schema='public' AND table_name='document' AND grantee='docsys'"
    ).fetchall() == [("document_id", "SELECT")]
    assert app_db.execute(
        "SELECT proname, has_function_privilege('public', oid, 'EXECUTE'), "
        "has_function_privilege(oid, 'EXECUTE') FROM pg_proc "
        "WHERE pronamespace='public'::regnamespace AND proname IN "
        "('account_allows','bind_document_access','clear_document_context','document_allowed',"
        "'document_access_facts','resolve_document_credential') "
        "ORDER BY proname"
    ).fetchall() == [
        ("account_allows", False, False),
        ("bind_document_access", False, True),
        ("clear_document_context", False, False),
        ("document_access_facts", False, True),
        ("document_allowed", False, True),
        ("resolve_document_credential", False, False),
    ]


def test_direct_read_without_context_returns_no_document_ids(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
) -> None:
    assert app_db.execute("SELECT current_user").fetchone() == ("docsys",)
    with app_db.transaction():
        app_db.execute("SELECT set_config('docsys.account_id',%s,true)", (str(SECOND),))
        app_db.execute("SELECT set_config('docsys.company_id',%s,true)", (str(OTHER),))
        assert visible(app_db) == set()
        check(app_db, FOREIGN, "read", False)
    with document_access(app_db, auth_session=SESSION):
        assert visible(app_db) == set()
        check(app_db, DOC, "read", False)
        check(app_db, FOREIGN, "read", False)
        check(app_db, uuid4(), "read", False)


def test_nearest_decision_is_per_action_and_branch(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
) -> None:
    assign(data, USER, COMPANY, "read", "approve")
    assign(data, USER, PROJECT, "read", "approve", decision="deny")
    assign(data, USER, DOC, "edit", role="editor")
    with document_access(app_db, auth_session=SESSION) as account:
        assert account == Account(COMPANY, USER, "user")
        assert visible(app_db) == {COMMON}
        check(app_db, DOC, "edit", True)
        check(app_db, DOC, "approve", False)
        check(app_db, DOC, "read", False)
        check(app_db, COMMON, "approve", True)
        check(app_db, FOREIGN, "approve", False)
    assign(data, USER, DOC, "read", "review")
    assign(data, USER, SHARED, "read", decision="deny")
    with document_access(app_db, auth_session=SESSION):
        assert visible(app_db) == {DOC}
        check(app_db, DOC, "review", True)
        check(app_db, DOC, "read", True)
        check(app_db, DOC, "approve", False)
        check(app_db, NEIGHBOUR, "read", False)
        check(app_db, COMMON, "read", False)


@pytest.mark.parametrize("order", [("deny", "allow"), ("allow", "deny")])
def test_primary_category_deny_wins(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
    order: tuple[str, str],
) -> None:
    assign(data, USER, PROJECT, "read")
    for decision in order:
        assign(data, USER, CATEGORY, "read", decision=decision)
    data.execute(
        "UPDATE document SET primary_category_id = NULL WHERE document_id = %s", (NEIGHBOUR,)
    )
    with document_access(app_db, auth_session=SESSION):
        assert visible(app_db) == {NEIGHBOUR}
        check(app_db, DOC, "read", False)


@pytest.mark.parametrize("agent", [False, True])
@pytest.mark.parametrize(
    "role",
    [
        "reader",
        "administrator",
        uuid4(),
        "editor",
        "company_owner",
        "project_owner",
        "reviewer",
        "approver",
    ],
)
def test_draft_matches_domain_policy(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
    agent: bool,
    role: Role,
) -> None:
    account = Account(COMPANY, AGENT if agent else USER, "agent" if agent else "user")
    document = Document(COMPANY, DOC, ("project", PROJECT), CATEGORY)
    assignment = RoleAssignment(
        account, ("company", COMPANY), role, frozenset({("read", "allow"), ("read_draft", "allow")})
    )
    assign(data, account.account_id, COMPANY, "read", "read_draft", role=role)
    with document_access(
        app_db, auth_session=None if agent else SESSION, agent_token=TOKEN if agent else None
    ):
        check(app_db, DOC, "read", True)
        check(app_db, DOC, "read_draft", allows(account, document, "read_draft", (assignment,)))
        assign(data, account.account_id, DOC, "read", decision="deny")
        check(app_db, DOC, "read_draft", False)


def test_draft_role_and_permissions_can_come_from_different_assignments(
    data: psycopg.Connection, app_db: psycopg.Connection
) -> None:
    assign(data, USER, COMPANY, "read")
    assign(data, USER, PROJECT, "read_draft")
    with document_access(app_db, auth_session=SESSION):
        check(app_db, DOC, "read_draft", False)
        assign(data, USER, DOC, role="editor")
        check(app_db, DOC, "read_draft", True)
        check(app_db, NEIGHBOUR, "read_draft", False)


@pytest.mark.parametrize("remove", ["agent", "user", "delegation"])
def test_delegation_rechecks_the_intersection(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
    remove: str,
) -> None:
    for account in (AGENT, USER):
        assign(data, account, COMPANY, "read", "edit")
    data.execute(
        "INSERT INTO delegation (company_id,agent_id,user_id,document_id,action) "
        "VALUES (%s,%s,%s,%s,'read')",
        (COMPANY, AGENT, USER, DOC),
    )
    with document_access(app_db, agent_token=TOKEN, user_id=USER):
        assert visible(app_db) == {DOC}
        check(app_db, DOC, "read", True)
        check(app_db, DOC, "edit", False)
        check(app_db, NEIGHBOUR, "read", False)
        if remove == "delegation":
            data.execute("DELETE FROM delegation WHERE agent_id = %s", (AGENT,))
        else:
            data.execute(
                "DELETE FROM role_assignment WHERE account_id = %s",
                (AGENT if remove == "agent" else USER,),
            )
        assert visible(app_db) == set()
        check(app_db, DOC, "read", False)
    with document_access(app_db, agent_token=TOKEN, user_id=USER):
        check(app_db, DOC, "read", False)
    with document_access(app_db, agent_token=TOKEN):
        check(app_db, DOC, "read", remove != "agent")


@pytest.mark.parametrize("delegated", [False, True])
def test_domain_decides_on_current_scoped_facts_before_operation(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    delegated: bool,
) -> None:
    agent = Account(COMPANY, AGENT, "agent")
    user = Account(COMPANY, USER, "user")
    document = Document(COMPANY, DOC, ("project", PROJECT), CATEGORY)
    role = uuid4()
    assign(data, AGENT, CATEGORY, "read", "edit", role=role)
    assign(data, AGENT, SHARED, "read")
    assign(data, USER, PROJECT, "read", role="reader")
    data.execute(
        "INSERT INTO delegation (company_id,agent_id,user_id,document_id,action) "
        "VALUES (%s,%s,%s,%s,'read')",
        (COMPANY, AGENT, USER, DOC),
    )
    name = "allows_delegated" if delegated else "allows"
    decision = Mock(wraps=getattr(policy, name))
    monkeypatch.setattr(policy, name, decision)
    expected = {RoleAssignment(agent, ("category", CATEGORY), role, frozenset({("read", "allow")}))}

    def operation() -> None:
        decision.assert_called_once()
        if delegated:
            expected.add(
                RoleAssignment(user, ("project", PROJECT), "reader", frozenset({("read", "allow")}))
            )
            a, u, doc, action, assignments, delegation = decision.call_args.args
            assert (a, u, doc, action) == (agent, user, document, "read")
            assert delegation == Delegation(agent, user, DOC, frozenset({"read"}))
        else:
            a, doc, action, assignments = decision.call_args.args
            assert (a, doc, action) == (agent, document, "read")
        assert set(assignments) == expected

    with document_access(app_db, agent_token=TOKEN, user_id=USER if delegated else None):
        run_authorized(app_db, DOC, "read", operation)


@pytest.mark.parametrize("agent", [True, False])
@pytest.mark.parametrize("path", ["rls", "operation"])
def test_second_company_invalidates_bound_credential(
    data: psycopg.Connection, app_db: psycopg.Connection, agent: bool, path: str
) -> None:
    assign(data, AGENT if agent else USER, DOC, "read")
    session, token = (None, TOKEN) if agent else (SESSION, None)
    with document_access(app_db, auth_session=session, agent_token=token):
        assert visible(app_db) == {DOC}
        check(app_db, DOC, "read", True)
        add_other_company(data)
        assert find_auth_session(app_db, SESSION) is None
        assert find_agent_token(app_db, TOKEN) is None
        if path == "rls":
            assert visible(app_db) == set()
        else:
            check(app_db, DOC, "read", False)
            check(app_db, FOREIGN, "read", False)


@pytest.mark.parametrize("companies", [0, 2])
@pytest.mark.parametrize(
    ("session", "token"),
    [(SESSION, None), (None, TOKEN), (None, SECOND_TOKEN)],
    ids=["session", "token", "other_token"],
)
def test_bind_requires_exactly_one_company(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
    companies: int,
    session: str | None,
    token: str | None,
) -> None:
    if companies:
        add_other_company(data)
    else:
        clear_data(data)
    if token:
        assert find_agent_token(app_db, token) is None
    else:
        assert find_auth_session(app_db, SESSION) is None
    with (
        pytest.raises(PermissionError),
        document_access(app_db, auth_session=session, agent_token=token),
    ):
        pytest.fail("При неоднозначной установке удостоверение недействительно")
    assert visible(app_db) == set()
    assert data.execute("SELECT FROM document_context").fetchall() == []


def test_company_assignments_do_not_cross_company_boundaries(
    data: psycopg.Connection, app_db: psycopg.Connection
) -> None:
    assign(data, USER, COMPANY, "read")
    add_other_company(data)
    # У приложения при двух компаниях вход закрыт. Отдельно проверяем
    # настоящую внутреннюю SQL-политику без предоставления её роли docsys.
    for company, account, own, other in (
        (COMPANY, USER, DOC, FOREIGN),
        (OTHER, SECOND, FOREIGN, DOC),
    ):
        assert data.execute(
            "SELECT account_allows(%s,%s,%s,'read'), account_allows(%s,%s,%s,'read')",
            (company, account, own, company, account, other),
        ).fetchone() == (True, False)
    assert visible(app_db) == set()
    check(app_db, FOREIGN, "read", False)


@pytest.mark.parametrize("rollback", [True, False])
def test_connection_reuse_does_not_inherit_the_previous_subject(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
    rollback: bool,
) -> None:
    assign(data, USER, COMPANY, "read")
    with document_access(app_db, auth_session=SESSION):
        assert visible(app_db) == {DOC, NEIGHBOUR, COMMON}
        if rollback:
            raise psycopg.Rollback()
    assert visible(app_db) == set()
    check(app_db, DOC, "read", False)
    assert data.execute("SELECT FROM document_context").fetchall() == []
    assign(data, AGENT, SHARED, "read")
    with document_access(app_db, agent_token=TOKEN) as account:
        assert account == Account(COMPANY, AGENT, "agent")
        assert visible(app_db) == {COMMON}
        check(app_db, DOC, "read", False)
        check(app_db, COMMON, "read", True)
    # Меняем одноразовые данные, не соединение и не правило одной компании.
    clear_data(data)
    add_other_company(data)
    with document_access(app_db, agent_token=SECOND_TOKEN) as account:
        assert account == Account(OTHER, SECOND, "agent")
        assert visible(app_db) == {FOREIGN}
        check(app_db, DOC, "read", False)
        check(app_db, FOREIGN, "read", True)
    assert visible(app_db) == set()
    assert data.execute("SELECT FROM document_context").fetchall() == []


def test_savepoint_cannot_bind_a_request_to_an_outer_transaction(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
) -> None:
    with app_db.transaction():
        with pytest.raises(RuntimeError), document_access(app_db, agent_token=TOKEN):
            pytest.fail("Контекст не должен жить дольше запроса")
        assert visible(app_db) == set()


@pytest.mark.parametrize("agent", [True, False])
def test_credential_is_required_and_revocation_takes_effect(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
    agent: bool,
) -> None:
    assign(data, AGENT if agent else USER, COMPANY, "read")
    data.execute(
        "INSERT INTO agent_token (company_id,account_id,agent_token_hash) VALUES (%s,%s,%s)",
        (COMPANY, AGENT, hash_agent_token(SECOND_TOKEN)),
    )
    if not agent:
        assign(data, AGENT, COMPANY, "read")
    session, token = (None, TOKEN) if agent else (SESSION, None)
    with document_access(app_db, auth_session=session, agent_token=token):
        check(app_db, DOC, "read", True)
        if agent:
            data.execute(
                "UPDATE agent_token SET revoked_at=now() WHERE agent_token_hash=%s",
                (hash_agent_token(TOKEN),),
            )
        else:
            data.execute("UPDATE auth_session SET revoked_at=now() WHERE account_id=%s", (USER,))
        assert visible(app_db) == set()
        check(app_db, DOC, "read", False)
    with (
        pytest.raises(PermissionError),
        document_access(app_db, auth_session=session, agent_token=token),
    ):
        pytest.fail("Отозванное удостоверение")
    with document_access(app_db, agent_token=SECOND_TOKEN):
        assert visible(app_db) == {DOC, NEIGHBOUR, COMMON}
        check(app_db, DOC, "read", True)


@pytest.mark.parametrize(
    ("session", "token", "user"),
    [
        (None, None, None),
        (str(USER), None, None),
        (None, str(SECOND), None),
        (TOKEN, None, None),
        (SESSION, TOKEN, None),
        (SESSION, None, USER),
    ],
)
def test_missing_invalid_or_mixed_credentials(
    data: psycopg.Connection,
    app_db: psycopg.Connection,
    session: str | None,
    token: str | None,
    user: UUID | None,
) -> None:
    with (
        pytest.raises(PermissionError),
        document_access(app_db, auth_session=session, agent_token=token, user_id=user),
    ):
        pytest.fail("Вход без однозначного удостоверения")
