import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import psycopg
import pytest
from test_publication import (
    AGENT,
    APPROVE,
    APPROVER,
    COMPANY,
    DOC,
    EDIT,
    PROJECT,
    READ,
    TOKEN,
    A,
    B,
    connect,
    prepared,
)

from docsys.storage.access import document_access
from docsys.storage.git import GitStorage
from docsys.storage.publication import Publication


def test_restore_publications(
    app_db: psycopg.Connection,
    migrator: psycopg.Connection,
    tmp_path: Path,
    db_service: Callable[..., str],
    postgres_port: int,
) -> None:
    git = GitStorage(tmp_path / "original")
    with prepared(migrator):
        editor = Publication(app_db, git, auth_session=EDIT)
        approver = Publication(app_db, git, auth_session=APPROVE)
        a = editor.save_draft(DOC, A)
        approver.approve(DOC, a)
        b = editor.replace(DOC, a, B)
        approver.approve(DOC, b)
        assert Publication(app_db, git, agent_token=TOKEN).read(DOC).revision_id == b
        migrator.execute("UPDATE agent_token SET revoked_at=now() WHERE account_id=%s", (AGENT,))
        expected = [git.read(COMPANY, PROJECT, DOC, key) for key in (a, b)]
        assert [
            re.sub(rb"<!-- section: [0-9a-f]{32} -->\r?\n", b"", data) for data in expected
        ] == [A, B]
        repo = git.root / str(COMPANY) / f"{PROJECT}.git"
        subprocess.run(["git", f"--git-dir={repo}", "gc", "--prune=now"], check=True)
        # На время совместной копии записи остановлены. Инструменты той же версии, что и БД.
        admin = ("exec", "-T", "-u", "postgres", "db")
        db_service(*admin, "pg_dump", "-Fc", "-f", "/tmp/publication.dump", "docsys")
        restored = GitStorage(shutil.copytree(git.root, tmp_path / "restored"))

    db_service(*admin, "createdb", "-T", "template0", "restored")
    db_service(*admin, "pg_restore", "--exit-on-error", "-d", "restored", "/tmp/publication.dump")
    with connect(postgres_port, "restored") as db:
        reader = Publication(db, restored, auth_session=READ)
        assert reader.read(DOC).revision_id == b
        assert [reader.read(DOC, key).source for key in (a, b)] == expected
        with document_access(db, auth_session=READ):
            assert set(db.execute("SELECT revision_id,account_id FROM approval")) == {
                (a, APPROVER),
                (b, APPROVER),
            }
        spy = Mock(wraps=restored)
        with pytest.raises(PermissionError):
            Publication(db, spy, agent_token=TOKEN).read(DOC)
        with pytest.raises(PermissionError):
            Publication(db, spy, auth_session=READ).replace(DOC, b, A)
        assert not spy.mock_calls
