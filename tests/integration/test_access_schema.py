"""Контракт первой схемы доступа на одноразовой PostgreSQL 17."""

from collections.abc import Iterator
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg import errors, sql

TABLES = (
    "company",
    "account",
    "role",
    "permission",
    "project",
    "shared_knowledge",
    "category",
    "document",
    "role_assignment",
    "auth_session",
    "agent_token",
    "delegation",
)


@pytest.fixture(scope="session")
def access_schema(migrator: psycopg.Connection) -> psycopg.Connection:
    config = Config("alembic.ini")
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    command.upgrade(config, "head")
    assert migrator.execute("SELECT version_num FROM alembic_version").fetchall() == [(head,)]
    return migrator


@pytest.mark.parametrize("table", TABLES)
def test_application_cannot_read_or_change_access_data(
    access_schema: psycopg.Connection, app_db: psycopg.Connection, table: str
) -> None:
    assert access_schema.execute(
        "SELECT tableowner, rowsecurity FROM pg_tables "
        "WHERE schemaname = 'public' AND tablename = %s",
        (table,),
    ).fetchone() == ("docsys_migrator", True)
    assert app_db.execute(
        "SELECT has_table_privilege(%s, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')",
        (table,),
    ).fetchone() == (False,)
    for query in ("SELECT * FROM {}", "DELETE FROM {}"):
        with pytest.raises(errors.InsufficientPrivilege):
            app_db.execute(sql.SQL(query).format(sql.Identifier(table)))


COMPANY, OTHER = uuid4(), uuid4()
USER, AGENT, ROLE = uuid4(), uuid4(), uuid4()
PROJECT, SHARED = uuid4(), uuid4()
CATEGORY, DOCUMENT = uuid4(), uuid4()


@pytest.fixture
def db(access_schema: psycopg.Connection) -> Iterator[psycopg.Connection]:
    db = access_schema
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO company (company_id) VALUES (%s), (%s)", (COMPANY, OTHER))
        db.execute(
            "INSERT INTO account (company_id, account_id, kind, login, password_hash) "
            "VALUES (%s, %s, 'user', 'local', %s), (%s, %s, 'agent', NULL, NULL)",
            (COMPANY, USER, bytes(64), COMPANY, AGENT),
        )
        db.execute(
            "INSERT INTO role (company_id, role_id, kind) VALUES (%s,%s,'editor')", (COMPANY, ROLE)
        )
        db.execute(
            "INSERT INTO project (company_id, project_id) VALUES (%s,%s)", (COMPANY, PROJECT)
        )
        db.execute(
            "INSERT INTO shared_knowledge (company_id, shared_knowledge_id) VALUES (%s,%s)",
            (COMPANY, SHARED),
        )
        db.execute(
            "INSERT INTO category (company_id, category_id, project_id) VALUES (%s,%s,%s)",
            (COMPANY, CATEGORY, PROJECT),
        )
        db.execute(
            "INSERT INTO document (company_id, document_id, project_id, primary_category_id) "
            "VALUES (%s,%s,%s,%s)",
            (COMPANY, DOCUMENT, PROJECT, CATEGORY),
        )
        yield db


def test_permissions_and_assignments_on_each_level(db: psycopg.Connection) -> None:
    custom = uuid4()
    db.execute(
        "INSERT INTO role (company_id, role_id, name) VALUES (%s,%s,'editor')", (COMPANY, custom)
    )
    for role, decision in ((ROLE, "allow"), (custom, "deny")):
        db.execute(
            "INSERT INTO permission (company_id, role_id, action, decision) "
            "VALUES (%s,%s,'read_draft',%s)",
            (COMPANY, role, decision),
        )
        for column, target in (
            ("scope_company_id", COMPANY),
            ("project_id", PROJECT),
            ("shared_knowledge_id", SHARED),
            ("category_id", CATEGORY),
            ("document_id", DOCUMENT),
        ):
            db.execute(
                sql.SQL(
                    "INSERT INTO role_assignment (company_id, account_id, kind, role_id, {}) "
                    "VALUES (%s,%s,'agent',%s,%s)"
                ).format(sql.Identifier(column)),
                (COMPANY, AGENT, role, target),
            )
    assert db.execute(
        "SELECT role.kind, decision, count(*) FROM role_assignment "
        "JOIN permission USING (company_id, role_id) JOIN role USING (company_id, role_id) "
        "WHERE account_id = %s AND action = 'read_draft' GROUP BY role.kind, decision ORDER BY decision",
        (AGENT,),
    ).fetchall() == [("editor", "allow", 5), (None, "deny", 5)]


def test_document_can_move_to_shared_knowledge_without_changing_id(db: psycopg.Connection) -> None:
    db.execute(
        "UPDATE document SET project_id = NULL, primary_category_id = NULL, shared_knowledge_id = %s",
        (SHARED,),
    )
    db.execute("UPDATE category SET project_id = NULL, shared_knowledge_id = %s", (SHARED,))
    assert db.execute(
        "UPDATE document SET primary_category_id = %s RETURNING document_id", (CATEGORY,)
    ).fetchall() == [(DOCUMENT,)]


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE document SET project_id = NULL",
        "UPDATE document SET shared_knowledge_id = %s",
        "UPDATE category SET project_id = NULL",
        "UPDATE category SET shared_knowledge_id = %s",
        "UPDATE role_assignment SET project_id = NULL",
        "UPDATE role_assignment SET shared_knowledge_id = %s",
    ],
)
def test_exactly_one_scope(db: psycopg.Connection, statement: str) -> None:
    db.execute(
        "INSERT INTO role_assignment (company_id, account_id, kind, role_id, project_id) "
        "VALUES (%s,%s,'user',%s,%s)",
        (COMPANY, USER, ROLE, PROJECT),
    )
    with pytest.raises(errors.CheckViolation):
        db.execute(statement, (SHARED,) if "%s" in statement else ())


def test_primary_category_must_stay_on_document_branch(db: psycopg.Connection) -> None:
    second = uuid4()
    db.execute("INSERT INTO project (company_id, project_id) VALUES (%s,%s)", (COMPANY, second))
    with pytest.raises(errors.ForeignKeyViolation), db.transaction():
        db.execute("UPDATE document SET project_id = %s", (second,))
    with pytest.raises(errors.ForeignKeyViolation), db.transaction():
        db.execute("UPDATE category SET project_id = NULL, shared_knowledge_id = %s", (SHARED,))
    with pytest.raises(errors.ForeignKeyViolation):
        db.execute("UPDATE document SET project_id = NULL, shared_knowledge_id = %s", (SHARED,))


def test_revoking_one_token_keeps_other_token_and_user_session(db: psycopg.Connection) -> None:
    db.execute(
        "INSERT INTO auth_session (company_id, account_id, auth_session_hash) VALUES (%s,%s,%s)",
        (COMPANY, USER, bytes(32)),
    )
    for digest in (b"a" * 32, b"b" * 32):
        db.execute(
            "INSERT INTO agent_token (company_id, account_id, agent_token_hash) VALUES (%s,%s,%s)",
            (COMPANY, AGENT, digest),
        )
    db.execute(
        "UPDATE agent_token SET revoked_at = now() WHERE agent_token_hash = %s", (b"a" * 32,)
    )
    assert db.execute(
        "SELECT agent_token_hash FROM agent_token WHERE revoked_at IS NULL"
    ).fetchall() == [(b"b" * 32,)]
    assert db.execute("SELECT account_id FROM auth_session").fetchall() == [(USER,)]


@pytest.mark.parametrize(
    "statement",
    [
        (
            "INSERT INTO auth_session (auth_session_hash, company_id, account_id) "
            "SELECT auth_session_hash, company_id, account_id FROM auth_session"
        ),
        (
            "INSERT INTO agent_token (agent_token_hash, company_id, account_id) "
            "SELECT agent_token_hash, company_id, account_id FROM agent_token"
        ),
        (
            "INSERT INTO shared_knowledge (company_id, shared_knowledge_id) "
            "SELECT company_id, gen_random_uuid() FROM shared_knowledge"
        ),
        (
            "INSERT INTO account (company_id, account_id, kind, login, password_hash) "
            "SELECT company_id, gen_random_uuid(), kind, login, password_hash "
            "FROM account WHERE kind = 'user'"
        ),
    ],
)
def test_ambiguous_identity_is_rejected(db: psycopg.Connection, statement: str) -> None:
    add_access(db)
    with pytest.raises(errors.UniqueViolation):
        db.execute(statement)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE auth_session SET account_id = (SELECT account_id FROM account WHERE kind = 'agent')",
        "UPDATE agent_token SET account_id = (SELECT account_id FROM account WHERE kind = 'user')",
        "UPDATE delegation SET agent_id = user_id",
        "UPDATE delegation SET user_id = agent_id",
        "UPDATE role_assignment SET kind = 'agent'",
        "UPDATE account SET kind = 'agent', login = NULL, password_hash = NULL WHERE kind = 'user'",
    ],
)
def test_cannot_substitute_account_kind(db: psycopg.Connection, statement: str) -> None:
    add_access(db)
    with pytest.raises(errors.ForeignKeyViolation):
        db.execute(statement)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE account SET password_hash = NULL WHERE kind = 'user'",
        "UPDATE account SET password_hash = 'short' WHERE kind = 'user'",
        "UPDATE account SET login = 'other' WHERE kind = 'agent'",
        "UPDATE account SET kind = 'other' WHERE kind = 'agent'",
        "UPDATE role SET kind = 'other'",
        "UPDATE permission SET action = 'other'",
        "UPDATE permission SET decision = 'other'",
        "UPDATE delegation SET action = 'other'",
        "UPDATE agent_token SET agent_token_hash = 'short'",
        "UPDATE auth_session SET auth_session_hash = 'short'",
    ],
)
def test_invalid_access_data_is_rejected(db: psycopg.Connection, statement: str) -> None:
    add_access(db)
    with pytest.raises(errors.CheckViolation):
        db.execute(statement)


def add_access(db: psycopg.Connection) -> None:
    db.execute(
        "INSERT INTO permission (company_id, role_id, action, decision) VALUES (%s,%s,'read','allow')",
        (COMPANY, ROLE),
    )
    db.execute(
        "INSERT INTO role_assignment (company_id, account_id, kind, role_id, document_id) "
        "VALUES (%s,%s,'user',%s,%s)",
        (COMPANY, USER, ROLE, DOCUMENT),
    )
    db.execute(
        "INSERT INTO delegation (company_id, agent_id, user_id, document_id, action) "
        "VALUES (%s,%s,%s,%s,'read')",
        (COMPANY, AGENT, USER, DOCUMENT),
    )
    db.execute(
        "INSERT INTO auth_session (company_id, account_id, auth_session_hash) VALUES (%s,%s,%s)",
        (COMPANY, USER, bytes(32)),
    )
    db.execute(
        "INSERT INTO agent_token (company_id, account_id, agent_token_hash) VALUES (%s,%s,%s)",
        (COMPANY, AGENT, bytes(32)),
    )


OTHER_USER, OTHER_AGENT = uuid4(), uuid4()
OTHER_ROLE, OTHER_PROJECT, OTHER_SHARED = uuid4(), uuid4(), uuid4()
OTHER_CATEGORY, OTHER_DOCUMENT = uuid4(), uuid4()


@pytest.mark.parametrize(
    ("statement", "foreign_id"),
    [
        ("UPDATE permission SET role_id = %s", OTHER_ROLE),
        ("UPDATE role_assignment SET account_id = %s", OTHER_USER),
        ("UPDATE role_assignment SET role_id = %s", OTHER_ROLE),
        ("UPDATE role_assignment SET document_id = %s", OTHER_DOCUMENT),
        ("UPDATE role_assignment SET document_id = NULL, category_id = %s", OTHER_CATEGORY),
        ("UPDATE role_assignment SET document_id = NULL, project_id = %s", OTHER_PROJECT),
        ("UPDATE role_assignment SET document_id = NULL, shared_knowledge_id = %s", OTHER_SHARED),
        ("UPDATE auth_session SET account_id = %s", OTHER_USER),
        ("UPDATE agent_token SET account_id = %s", OTHER_AGENT),
        ("UPDATE delegation SET agent_id = %s", OTHER_AGENT),
        ("UPDATE delegation SET user_id = %s", OTHER_USER),
        ("UPDATE delegation SET document_id = %s", OTHER_DOCUMENT),
    ],
)
def test_links_cannot_cross_companies(
    db: psycopg.Connection, statement: str, foreign_id: UUID
) -> None:
    add_access(db)
    db.execute(
        "INSERT INTO account (company_id, account_id, kind, login, password_hash) "
        "VALUES (%s,%s,'user','local',%s), (%s,%s,'agent',NULL,NULL)",
        (OTHER, OTHER_USER, bytes(64), OTHER, OTHER_AGENT),
    )
    db.execute("INSERT INTO role (company_id, role_id) VALUES (%s,%s)", (OTHER, OTHER_ROLE))
    db.execute(
        "INSERT INTO project (company_id, project_id) VALUES (%s,%s)", (OTHER, OTHER_PROJECT)
    )
    db.execute(
        "INSERT INTO shared_knowledge (company_id, shared_knowledge_id) VALUES (%s,%s)",
        (OTHER, OTHER_SHARED),
    )
    db.execute(
        "INSERT INTO category (company_id, category_id, project_id) VALUES (%s,%s,%s)",
        (OTHER, OTHER_CATEGORY, OTHER_PROJECT),
    )
    db.execute(
        "INSERT INTO document (company_id, document_id, project_id) VALUES (%s,%s,%s)",
        (OTHER, OTHER_DOCUMENT, OTHER_PROJECT),
    )
    with pytest.raises(errors.ForeignKeyViolation):
        db.execute(statement, (foreign_id,))


@pytest.mark.parametrize("table", ["category", "document"])
@pytest.mark.parametrize(
    ("branch", "key"), [("project_id", PROJECT), ("shared_knowledge_id", SHARED)]
)
def test_branch_cannot_cross_companies(
    db: psycopg.Connection, table: str, branch: str, key: UUID
) -> None:
    with pytest.raises(errors.ForeignKeyViolation):
        db.execute(
            sql.SQL("INSERT INTO {} (company_id, {}, {}) VALUES (%s,%s,%s)").format(
                sql.Identifier(table), sql.Identifier(branch), sql.Identifier(f"{table}_id")
            ),
            (OTHER, key, uuid4()),
        )


def test_company_assignment_cannot_target_another_company(db: psycopg.Connection) -> None:
    with pytest.raises(errors.CheckViolation):
        db.execute(
            "INSERT INTO role_assignment (company_id, account_id, kind, role_id, scope_company_id) "
            "VALUES (%s,%s,'user',%s,%s)",
            (COMPANY, USER, ROLE, OTHER),
        )
