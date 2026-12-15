import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest

from docsys.storage.git import GitStorage, StorageError


def test_pinned_bytes_survive_gc(tmp_path: Path) -> None:
    storage = GitStorage(tmp_path)
    company, project, document, first, second = (uuid4() for _ in range(5))
    a = "# Ёж 🦔\r\n\r\nе\u0308  \r\n".encode()
    storage.pin(company, project, document, first, a)
    storage.pin(company, project, document, second, b"no newline")
    repo = tmp_path / str(company) / f"{project}.git"
    subprocess.run(["git", "-C", repo, "gc", "--prune=now"], check=True, env={})
    with pytest.raises(StorageError):
        storage.pin(company, project, document, first, b"replacement")
    assert storage.read(company, project, document, first) == a
    assert storage.read(company, project, document, second) == b"no newline"


def test_substituted_object_is_not_returned(tmp_path: Path) -> None:
    storage = GitStorage(tmp_path)
    key = uuid4(), uuid4(), uuid4(), uuid4()
    storage.pin(*key, b"original")
    (original,) = tmp_path.glob("*/*.git/objects/??/*")
    storage.pin(*key[:3], uuid4(), b"other")
    (other,) = set(tmp_path.glob("*/*.git/objects/??/*")) - {original}
    other.replace(original)
    with pytest.raises(StorageError):
        storage.read(*key)


def test_only_one_writer_can_pin(tmp_path: Path) -> None:
    key = uuid4(), uuid4(), uuid4(), uuid4()
    barrier = Barrier(2)

    def write(data: bytes) -> bytes | None:
        barrier.wait(timeout=5)
        try:
            GitStorage(tmp_path).pin(*key, data)
        except StorageError:
            return None
        return data

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(write, [b"A", b"B"]))
    assert results.count(None) == 1
    assert GitStorage(tmp_path).read(*key) in results


def test_each_key_component_is_required(tmp_path: Path) -> None:
    storage = GitStorage(tmp_path)
    c, p, d, r = (uuid4() for _ in range(4))
    storage.pin(c, p, d, r, b"private")
    for key in [(uuid4(), p, d, r), (c, uuid4(), d, r), (c, p, uuid4(), r), (c, p, d, uuid4())]:
        with pytest.raises(StorageError):
            storage.read(*key)
        storage.pin(*key, b"other")
        assert storage.read(*key) == b"other"
    assert storage.read(c, p, d, r) == b"private"


def test_git_environment_cannot_redirect_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = GitStorage(tmp_path)
    key = uuid4(), uuid4(), uuid4(), uuid4()
    with monkeypatch.context() as env:
        for name in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_WORK_TREE"):
            env.setenv(name, str(tmp_path / "outside"))
        storage.pin(*key, b"local")
    assert not (tmp_path / "outside").exists()
    assert storage.read(*key) == b"local"


def test_no_client_paths(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        GitStorage(tmp_path).pin("../other", uuid4(), uuid4(), uuid4(), b"x")  # type: ignore[arg-type]
    assert not list(tmp_path.iterdir())
