"""Публикация через роль приложения; контроль результата — другим соединением."""

import os
import re
import secrets
import subprocess
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from time import monotonic
from unittest.mock import Mock
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql

from docsys.domain.documents import Revision, RevisionConflict
from docsys.storage.access import document_access
from docsys.storage.git import GitStorage, StorageError
from docsys.storage.identity import hash_agent_token
from docsys.storage.publication import Publication

COMPANY, PROJECT, DOC, OTHER = (uuid4() for _ in range(4))
EDITOR, APPROVER, READER, AGENT = (uuid4() for _ in range(4))
EDIT, APPROVE, READ, TOKEN = (secrets.token_urlsafe(32) for _ in range(4))
A = b"---\r\nstatus: active\r\n---\r\n# Alpha\r\n[Alpha](a.md)\r\n"
B = b"---\nstatus: active\n---\n# Bravo\n[Bravo](b.md)\n## Sub\n`[no](code.md)`"


def connect(port: int, database: str = "docsys") -> psycopg.Connection:
    return psycopg.connect(
        host="127.0.0.1",
        port=port,
        dbname=database,
        user="docsys",
        password=os.environ["POSTGRES_PASSWORD"],
        autocommit=True,
    )


@contextmanager
def prepared(db: psycopg.Connection) -> Iterator[None]:
    assert 170000 <= db.info.server_version < 180000
    command.upgrade(Config("alembic.ini"), "head")
    with db.transaction():
        db.execute("INSERT INTO company VALUES (%s)", (COMPANY,))
        db.execute("INSERT INTO project VALUES (%s,%s)", (COMPANY, PROJECT))
        db.execute(
            "INSERT INTO document (company_id,document_id,project_id) VALUES (%s,%s,%s),(%s,%s,%s)",
            (COMPANY, DOC, PROJECT, COMPANY, OTHER, PROJECT),
        )
        for account, credential, role, actions in (
            (EDITOR, EDIT, "editor", ["read", "edit", "read_draft"]),
            (APPROVER, APPROVE, "approver", ["read", "approve", "read_draft"]),
            (READER, READ, "reader", ["read"]),
            (AGENT, TOKEN, None, ["read"]),
        ):
            kind = "agent" if account == AGENT else "user"
            db.execute(
                "INSERT INTO account VALUES (%s,%s,%s,%s,%s)",
                (COMPANY, account, kind, role, bytes(48) if role else None),
            )
            if kind == "agent":
                db.execute(
                    "INSERT INTO agent_token(company_id,account_id,agent_token_hash) VALUES (%s,%s,%s)",
                    (COMPANY, account, hash_agent_token(credential)),
                )
            else:
                db.execute(
                    "INSERT INTO auth_session(company_id,account_id,auth_session_hash) VALUES (%s,%s,%s)",
                    (COMPANY, account, sha256(credential.encode()).digest()),
                )
            role_id = uuid4()
            db.execute("INSERT INTO role VALUES (%s,%s,%s)", (COMPANY, role_id, role))
            for action in actions:
                db.execute(
                    "INSERT INTO permission VALUES (%s,%s,%s,'allow')", (COMPANY, role_id, action)
                )
            db.execute(
                "INSERT INTO role_assignment(company_id,account_id,kind,role_id,document_id) "
                "VALUES (%s,%s,%s,%s,%s)",
                (COMPANY, account, kind, role_id, DOC),
            )
    try:
        yield
    finally:
        with db.transaction():
            db.execute("DROP TRIGGER IF EXISTS fail_index ON chunk")
            db.execute("DROP FUNCTION IF EXISTS fail_index()")
            for table in (
                "publication_job",
                "active_revision",
                "approval",
                "latest_revision",
                "revision",
            ):
                db.execute(
                    sql.SQL("DELETE FROM {} WHERE document_id=%s").format(sql.Identifier(table)),
                    (DOC,),
                )
            for table in (
                "delegation",
                "role_assignment",
                "permission",
                "role",
                "document",
                "project",
                "shared_knowledge",
                "agent_token",
                "auth_session",
                "account",
                "company",
            ):
                db.execute(
                    sql.SQL("DELETE FROM {} WHERE company_id=%s").format(sql.Identifier(table)),
                    (COMPANY,),
                )


@pytest.fixture
def git(migrator: psycopg.Connection, tmp_path: Path) -> Iterator[GitStorage]:
    with prepared(migrator):
        yield GitStorage(tmp_path)


def test_import_and_draft_visibility(
    app_db: psycopg.Connection, migrator: psycopg.Connection, git: GitStorage
) -> None:
    editor = Publication(app_db, git, auth_session=EDIT)
    approver = Publication(app_db, git, auth_session=APPROVE)
    reader = Publication(app_db, git, auth_session=READ)
    agent = Publication(app_db, git, agent_token=TOKEN)
    a = editor.save_draft(DOC, A)
    source = git.read(COMPANY, PROJECT, DOC, a)
    assert re.fullmatch(
        rb"---\r\nstatus: active\r\n---\r\n<!-- section: [0-9a-f]{32} -->\r\n"
        rb"# Alpha\r\n\[Alpha\]\(a\.md\)\r\n",
        source,
    )
    assert migrator.execute("SELECT declared_status,account_id FROM revision").fetchall() == [
        ("active", EDITOR)
    ]
    assert migrator.execute("SELECT * FROM approval").fetchall() == []
    with pytest.raises(PermissionError):
        reader.read(DOC)
    with pytest.raises(RevisionConflict):
        editor.save_draft(DOC, B)
    approver.approve(DOC, a)
    b = editor.replace(DOC, a, B)
    for who in (reader, agent, editor, approver):
        assert who.read(DOC) == Revision(DOC, a, source)
    for who in (editor, approver):
        assert who.read(DOC, b).source == git.read(COMPANY, PROJECT, DOC, b)
    spy = Mock(wraps=git)
    for denied in (
        Publication(app_db, spy, auth_session=READ),
        Publication(app_db, spy, agent_token=TOKEN),
    ):
        with pytest.raises(PermissionError):
            denied.read(DOC, b)
        with pytest.raises(PermissionError):
            denied.save_draft(DOC, A)
        for key in (OTHER, uuid4()):
            with pytest.raises(PermissionError):
                denied.read(key)
    with pytest.raises(PermissionError):
        Publication(app_db, spy, auth_session=EDIT).approve(DOC, b)
    migrator.execute("UPDATE agent_token SET revoked_at=now() WHERE account_id=%s", (AGENT,))
    with pytest.raises(PermissionError):
        Publication(app_db, spy, agent_token=TOKEN).read(DOC)
    assert not spy.mock_calls
    with document_access(app_db, auth_session=READ):
        assert app_db.execute("SELECT revision_id FROM revision").fetchall() == [(a,)]
    for table in ("revision", "section", "relation", "chunk", "approval", "active_revision"):
        assert (
            app_db.execute(
                sql.SQL("SELECT revision_id FROM {}").format(sql.Identifier(table))
            ).fetchall()
            == []
        )


def test_delegated_draft_is_not_delegated_read(
    app_db: psycopg.Connection, migrator: psycopg.Connection, git: GitStorage
) -> None:
    editor = Publication(app_db, git, auth_session=EDIT)
    a = editor.save_draft(DOC, A)
    Publication(app_db, git, auth_session=APPROVE).approve(DOC, a)
    b = editor.replace(DOC, a, B)
    migrator.execute(
        "INSERT INTO role_assignment(company_id,account_id,kind,role_id,document_id) "
        "SELECT company_id,%s,'agent',role_id,%s FROM role WHERE kind='editor'",
        (AGENT, DOC),
    )
    migrator.execute(
        "INSERT INTO delegation(company_id,agent_id,user_id,document_id,action)"
        " VALUES (%s,%s,%s,%s,'read_draft')",
        (COMPANY, AGENT, EDITOR, DOC),
    )
    delegated = Publication(app_db, git, agent_token=TOKEN, user_id=EDITOR)
    assert delegated.read(DOC, b) == editor.read(DOC, b)
    with pytest.raises(PermissionError):
        delegated.read(DOC, a)
    with document_access(app_db, agent_token=TOKEN, user_id=EDITOR):
        assert app_db.execute("SELECT revision_id FROM revision").fetchall() == [(b,)]


@pytest.mark.parametrize("delegated", [False, True])
def test_edit_lock_does_not_disclose_revisions(
    app_db: psycopg.Connection, migrator: psycopg.Connection, git: GitStorage, delegated: bool
) -> None:
    editor = Publication(app_db, git, auth_session=EDIT)
    spy = Mock(wraps=git)
    if delegated:
        migrator.execute(
            "INSERT INTO role_assignment(company_id,account_id,kind,role_id,document_id) "
            "SELECT company_id,%s,'agent',role_id,%s FROM role WHERE kind='editor'",
            (AGENT, DOC),
        )
        migrator.execute(
            "INSERT INTO delegation(company_id,agent_id,user_id,document_id,action)"
            " VALUES (%s,%s,%s,%s,'edit')",
            (COMPANY, AGENT, EDITOR, DOC),
        )
        writer = Publication(app_db, spy, agent_token=TOKEN, user_id=EDITOR)
    else:
        migrator.execute(
            "DELETE FROM permission WHERE action IN ('read','read_draft') "
            "AND role_id IN (SELECT role_id FROM role WHERE kind='editor')"
        )
        writer = Publication(app_db, spy, auth_session=EDIT)

    def lock_result() -> list[tuple[object, ...]]:
        with document_access(
            app_db,
            auth_session=writer.auth_session,
            agent_token=writer.agent_token,
            user_id=writer.user_id,
        ):
            return app_db.execute("SELECT * FROM lock_revision(%s,'edit')", (DOC,)).fetchall()

    empty = lock_result()
    assert len(empty) == 1
    a = editor.save_draft(DOC, A)
    assert lock_result() == empty
    Publication(app_db, git, auth_session=APPROVE).approve(DOC, a)
    assert lock_result() == empty
    b = editor.replace(DOC, a, B)
    assert lock_result() == empty
    with document_access(
        app_db,
        auth_session=writer.auth_session,
        agent_token=writer.agent_token,
        user_id=writer.user_id,
    ):
        for base, matches in ((None, True), (a, False), (b, True)):
            assert app_db.execute(
                "SELECT matches,current_revision FROM check_revision_base(%s,'edit',%s)",
                (DOC, base),
            ).fetchone() == (matches, None)
    with pytest.raises(RevisionConflict) as conflict:
        writer.replace(DOC, a, A)
    assert conflict.value.current is None
    assert not spy.mock_calls
    with pytest.raises(RevisionConflict) as duplicate:
        writer.save_draft(DOC, A)
    assert duplicate.value.current is None
    c = writer.replace(DOC, b, b"# C")
    with pytest.raises(PermissionError):
        writer.read(DOC, c)
    assert migrator.execute(
        "SELECT base_revision_id FROM revision WHERE revision_id=%s", (c,)
    ).fetchone() == (b,)


@pytest.mark.parametrize("action", [None, "", "read", "unknown", "approve"])
def test_refused_lock_has_no_side_effects(
    app_db: psycopg.Connection, migrator: psycopg.Connection, git: GitStorage, action: str | None
) -> None:
    with document_access(app_db, auth_session=EDIT):
        rows = app_db.execute("SELECT * FROM lock_revision(%s,%s)", (DOC, action)).fetchall()
        with migrator.transaction():
            migrator.execute("SELECT FROM document WHERE document_id=%s FOR UPDATE NOWAIT", (DOC,))
        assert not rows


def test_approval_lock_requires_draft_access(
    app_db: psycopg.Connection, migrator: psycopg.Connection, git: GitStorage
) -> None:
    migrator.execute("DELETE FROM permission WHERE action='read_draft'")
    with document_access(app_db, auth_session=APPROVE):
        assert not app_db.execute("SELECT * FROM lock_revision(%s,'approve')", (DOC,)).fetchall()
        with migrator.transaction():
            migrator.execute("SELECT FROM document WHERE document_id=%s FOR UPDATE NOWAIT", (DOC,))


def test_pin_without_commit_is_not_a_revision(
    app_db: psycopg.Connection, migrator: psycopg.Connection, git: GitStorage
) -> None:
    spy = Mock(wraps=git)

    def pin(company: UUID, project: UUID, document: UUID, revision: UUID, source: bytes) -> None:
        git.pin(company, project, document, revision, source)
        migrator.execute("UPDATE auth_session SET revoked_at=now() WHERE account_id=%s", (EDITOR,))

    spy.pin.side_effect = pin
    with pytest.raises(PermissionError):
        Publication(app_db, spy, auth_session=EDIT).save_draft(DOC, A)
    spy.read.assert_not_called()
    company, project, document, revision, source = spy.pin.call_args.args
    assert git.read(company, project, document, revision) == source
    assert migrator.execute("SELECT * FROM revision").fetchall() == []
    with pytest.raises(PermissionError):
        Publication(app_db, spy, auth_session=APPROVE).read(DOC, revision)
    spy.read.assert_not_called()


def test_two_replacements_and_conflict_visibility(
    app_db: psycopg.Connection, migrator: psycopg.Connection, git: GitStorage, postgres_port: int
) -> None:
    editor = Publication(app_db, git, auth_session=EDIT)
    a = editor.save_draft(DOC, A)
    Publication(app_db, git, auth_session=APPROVE).approve(DOC, a)
    barrier = Barrier(2, timeout=10)

    def replace(data: bytes) -> UUID | RevisionConflict:
        with connect(postgres_port) as db:
            barrier.wait()
            try:
                return Publication(db, git, auth_session=EDIT).replace(DOC, a, data)
            except RevisionConflict as conflict:
                return conflict

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(replace, [B, b"# Second"]))
    (winner,) = [x for x in results if isinstance(x, UUID)]
    (loser,) = [x for x in results if isinstance(x, RevisionConflict)]
    assert loser.current == editor.read(DOC, winner)
    assert editor.read(DOC).revision_id == a
    assert migrator.execute(
        "SELECT revision_id FROM revision WHERE base_revision_id=%s", (a,)
    ).fetchall() == [(winner,)]
    migrator.execute(
        "DELETE FROM permission WHERE action='read_draft' AND role_id IN (SELECT role_id FROM role WHERE kind='editor')"
    )
    spy = Mock(wraps=git)
    with pytest.raises(RevisionConflict) as error:
        Publication(app_db, spy, auth_session=EDIT).replace(DOC, a, B)
    assert error.value.current is None
    assert not spy.mock_calls


def test_newer_draft_during_approval(
    app_db: psycopg.Connection, git: GitStorage, postgres_port: int
) -> None:
    editor = Publication(app_db, git, auth_session=EDIT)
    a = editor.save_draft(DOC, A)
    Publication(app_db, git, auth_session=APPROVE).approve(DOC, a)
    b = editor.replace(DOC, a, B)
    spy = Mock(wraps=git)

    def save_c(*keys: UUID) -> bytes:
        data = git.read(*keys)
        with connect(postgres_port) as db:
            db.execute("SET lock_timeout='3s'")
            Publication(db, git, auth_session=EDIT).replace(DOC, b, b"# C")
        return data

    spy.read.side_effect = save_c
    with pytest.raises(RevisionConflict):
        Publication(app_db, spy, auth_session=APPROVE).approve(DOC, b)
    spy.read.assert_called_once()
    assert editor.read(DOC).revision_id == a


@pytest.mark.parametrize("failure", ["missing", "mismatch", "permission", "credential"])
def test_recheck_before_approval(
    app_db: psycopg.Connection, migrator: psycopg.Connection, git: GitStorage, failure: str
) -> None:
    a = Publication(app_db, git, auth_session=EDIT).save_draft(DOC, A)
    spy = Mock(wraps=git)

    def read(*keys: UUID) -> bytes:
        if failure == "missing":
            return git.read(COMPANY, PROJECT, DOC, uuid4())
        if failure == "mismatch":
            return A
        if failure == "permission":
            migrator.execute("DELETE FROM permission WHERE action='approve'")
        else:
            migrator.execute(
                "UPDATE auth_session SET revoked_at=now() WHERE account_id=%s", (APPROVER,)
            )
        return git.read(*keys)

    spy.read.side_effect = read
    with pytest.raises(StorageError if failure in ("missing", "mismatch") else PermissionError):
        Publication(app_db, spy, auth_session=APPROVE).approve(DOC, a)
    spy.read.assert_called_once()
    assert migrator.execute("SELECT * FROM approval").fetchall() == []
    assert migrator.execute("SELECT * FROM active_revision").fetchall() == []


@pytest.mark.parametrize("failure", ["missing", "mismatch", "permission"])
def test_approval_rechecks_snapshot_after_wait(
    app_db: psycopg.Connection,
    migrator: psycopg.Connection,
    git: GitStorage,
    postgres_port: int,
    failure: str,
) -> None:
    editor = Publication(app_db, git, auth_session=EDIT)
    a = editor.save_draft(DOC, A)
    Publication(app_db, git, auth_session=APPROVE).approve(DOC, a)
    b = editor.replace(DOC, a, B)
    spy = Mock(wraps=git)
    approver = Publication(app_db, spy, auth_session=APPROVE)
    with connect(postgres_port) as observer, ThreadPoolExecutor(max_workers=1) as pool:
        observer.execute("LISTEN active_revision")
        with migrator.transaction():
            migrator.execute("SELECT FROM document WHERE document_id=%s FOR UPDATE", (DOC,))
            pending = pool.submit(approver.approve, DOC, b)
            deadline = monotonic() + 5
            while not observer.execute(
                "SELECT 1 WHERE %s = ANY(pg_blocking_pids(%s))",
                (migrator.info.backend_pid, app_db.info.backend_pid),
            ).fetchone():
                assert not pending.done() and monotonic() < deadline
            if failure == "permission":
                migrator.execute("DELETE FROM permission WHERE action='approve'")
            else:
                # В одноразовом Git снимаем ссылку B либо переводим её на байты A.
                repo = git.root / str(COMPANY) / f"{PROJECT}.git"
                ref = f"refs/docsys/{DOC}/{b}"
                args = ["-d", ref] if failure == "missing" else [ref, f"refs/docsys/{DOC}/{a}"]
                subprocess.run(["git", "-C", repo, "update-ref", *args], check=True)
        with pytest.raises(PermissionError if failure == "permission" else StorageError):
            pending.result(timeout=5)
        if failure == "permission":
            spy.read.assert_called_once()
        assert not list(observer.notifies(timeout=0.1))
    assert editor.read(DOC).revision_id == a
    for table in ("approval", "active_revision", "publication_job", "section", "relation", "chunk"):
        assert migrator.execute(
            sql.SQL("SELECT DISTINCT revision_id FROM {}").format(sql.Identifier(table))
        ).fetchall() == [(a,)]


def test_approval_sql_checks_latest_and_digest(
    app_db: psycopg.Connection, migrator: psycopg.Connection, git: GitStorage
) -> None:
    editor = Publication(app_db, git, auth_session=EDIT)
    a = editor.save_draft(DOC, A)
    b = editor.replace(DOC, a, B)
    digest_a = sha256(editor.read(DOC, a).source).digest()
    with document_access(app_db, auth_session=APPROVE):
        for key in (a, b):
            assert app_db.execute(
                "SELECT approve_revision(%s,%s,%s,'[]','[]','[]')", (DOC, key, digest_a)
            ).fetchone() == (False,)
    assert not migrator.execute("SELECT FROM approval").fetchall()
    assert not migrator.execute("SELECT FROM active_revision").fetchall()


def test_direct_read_after_move_is_independent_of_index(
    app_db: psycopg.Connection, migrator: psycopg.Connection, git: GitStorage, postgres_port: int
) -> None:
    editor = Publication(app_db, git, auth_session=EDIT)
    approver = Publication(app_db, git, auth_session=APPROVE)
    a = editor.save_draft(DOC, A)
    approver.approve(DOC, a)
    # UUID проекта и общей базы независимы. У старой редакции прежний адрес Git.
    migrator.execute("INSERT INTO shared_knowledge VALUES (%s,%s)", (COMPANY, PROJECT))
    migrator.execute(
        "UPDATE document SET project_id=NULL, shared_knowledge_id=%s WHERE document_id=%s",
        (PROJECT, DOC),
    )
    b = editor.replace(DOC, a, B)
    approver.approve(DOC, b)
    with pytest.raises(StorageError):
        git.read(COMPANY, PROJECT, DOC, b)
    with migrator.transaction(), connect(postgres_port) as db:
        migrator.execute("LOCK TABLE chunk IN ACCESS EXCLUSIVE MODE")
        db.execute("SET lock_timeout='1s'")
        reader = Publication(db, git, auth_session=READ)
        assert reader.read(DOC).revision_id == b
        assert reader.read(DOC, a).source == git.read(COMPANY, PROJECT, DOC, a)


def test_atomic_index_and_retry(
    app_db: psycopg.Connection, migrator: psycopg.Connection, git: GitStorage, postgres_port: int
) -> None:
    editor = Publication(app_db, git, auth_session=EDIT)
    approver = Publication(app_db, git, auth_session=APPROVE)
    reader = Publication(app_db, git, auth_session=READ)
    a = editor.save_draft(DOC, A)
    approver.approve(DOC, a)
    b = editor.replace(DOC, a, B)

    def verify(expected: UUID, word: str, link: str, levels: list[int]) -> None:
        assert reader.read(DOC) == Revision(
            DOC, expected, git.read(COMPANY, PROJECT, DOC, expected)
        )
        assert migrator.execute("SELECT revision_id FROM active_revision").fetchall() == [
            (expected,)
        ]
        assert migrator.execute(
            "SELECT revision_id,level FROM section ORDER BY heading_line"
        ).fetchall() == [(expected, x) for x in levels]
        assert migrator.execute("SELECT revision_id,href FROM relation").fetchall() == [
            (expected, link)
        ]
        chunks = migrator.execute("SELECT revision_id,length,frequencies FROM chunk").fetchall()
        assert {row[0] for row in chunks} == {expected}
        assert all(length == sum(freq.values()) for _, length, freq in chunks)
        assert sum(freq.get(word, 0) for _, _, freq in chunks) == 2
        assert not any(({"alpha", "bravo"} - {word}) & freq.keys() for _, _, freq in chunks)
        for table in ("approval", "publication_job"):
            ids = migrator.execute(
                sql.SQL("SELECT revision_id FROM {}").format(sql.Identifier(table))
            )
            assert {row[0] for row in ids} == {a, expected}

    migrator.execute("""
        CREATE FUNCTION fail_index() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'index failure'; END $$;
        CREATE CONSTRAINT TRIGGER fail_index AFTER INSERT ON chunk
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail_index()
    """)
    with connect(postgres_port) as observer:
        observer.execute("LISTEN active_revision")
        with pytest.raises(psycopg.errors.RaiseException, match="index failure"):
            approver.approve(DOC, b)
        verify(a, "alpha", "a.md", [1])
        assert not list(observer.notifies(timeout=0.1))
        migrator.execute("DROP TRIGGER fail_index ON chunk")
        approver.approve(DOC, b)
        assert [n.payload for n in observer.notifies(timeout=2, stop_after=1)] == [""]
        verify(b, "bravo", "b.md", [1, 2])
