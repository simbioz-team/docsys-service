"""Закрепление редакций после проверки прав. Ссылка не означает утверждение."""

import errno
import subprocess
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID


class StorageError(Exception):
    """Редакцию нельзя закрепить или прочитать."""


def _git(repo: Path, *args: str, data: bytes = b"") -> bytes:
    try:
        return subprocess.run(
            ["git", "--no-replace-objects", f"--git-dir={repo}", *args],
            env={"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
            input=data,
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        raise StorageError from error


def _initialize(repo: Path) -> None:
    if repo.exists():
        return
    try:
        repo.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=repo.parent) as temp:
            staging = Path(temp) / "repo"
            _git(staging, "init", "--bare", "--template=", "--object-format=sha256")
            try:
                staging.rename(repo)
            except OSError as error:
                # Другой процесс уже установил целый непустой репозиторий.
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
    except OSError as error:
        raise StorageError from error


@dataclass(frozen=True)
class GitStorage:
    root: Path

    def _address(
        self, company: UUID, project: UUID, document: UUID, revision: UUID
    ) -> tuple[Path, str]:
        if not all(isinstance(key, UUID) for key in (company, project, document, revision)):
            raise TypeError("Ожидались UUID")
        repo = self.root / str(company) / f"{project}.git"
        return repo, f"refs/docsys/{document}/{revision}"

    def pin(
        self, company: UUID, project: UUID, document: UUID, revision: UUID, data: bytes
    ) -> None:
        repo, ref = self._address(company, project, document, revision)
        if not isinstance(data, bytes):
            raise TypeError("Ожидались байты редакции")
        _initialize(repo)
        oid = _git(repo, "hash-object", "-w", "--stdin", data=data).strip().decode("ascii")
        # Пустой old-oid: Git под блокировкой проверяет отсутствие ссылки.
        _git(repo, "update-ref", "--no-deref", ref, oid, "")

    def read(self, company: UUID, project: UUID, document: UUID, revision: UUID) -> bytes:
        repo, ref = self._address(company, project, document, revision)
        oid = _git(repo, "show-ref", "--verify", "--hash", ref).strip().decode("ascii")
        data = _git(repo, "cat-file", "blob", oid)
        digest = sha256(f"blob {len(data)}\0".encode())
        digest.update(data)
        if digest.hexdigest() != oid:
            raise StorageError
        return data
