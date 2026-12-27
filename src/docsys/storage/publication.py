"""Операции с редакциями существующего документа. На вызов — одна транзакция T002."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import KW_ONLY, asdict, dataclass
from hashlib import sha256
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from docsys.domain.access import Action
from docsys.domain.documents import Revision, RevisionConflict, check_base
from docsys.markdown.importer import import_markdown
from docsys.search.lexical import index
from docsys.storage.access import document_access, run_authorized
from docsys.storage.git import GitStorage, StorageError


@dataclass(frozen=True, repr=False)
class Publication:
    db: psycopg.Connection
    git: GitStorage
    _: KW_ONLY
    auth_session: str | None = None
    agent_token: str | None = None
    user_id: UUID | None = None

    @contextmanager
    def _access(self) -> Iterator[None]:
        with document_access(
            self.db,
            auth_session=self.auth_session,
            agent_token=self.agent_token,
            user_id=self.user_id,
        ):
            yield

    def _repository(self, project: UUID | None, shared: UUID | None) -> tuple[GitStorage, UUID]:
        if shared is not None:
            # UUID двух ветвей независимы, даже при совпадении нужны разные репозитории.
            return GitStorage(self.git.root / "shared_knowledge"), shared
        assert project is not None
        return self.git, project

    def read(self, document_id: UUID, revision_id: UUID | None = None) -> Revision:
        with self._access():
            return self._read(document_id, revision_id)

    def _read(self, document_id: UUID, revision_id: UUID | None) -> Revision:
        if revision_id is None:
            row = run_authorized(
                self.db,
                document_id,
                "read",
                lambda: self.db.execute(
                    "SELECT revision_id FROM public.active_revision WHERE document_id=%s",
                    (document_id,),
                ).fetchone(),
            )
            if row is None:
                raise PermissionError
            revision_id = row[0]
        # RLS скрывает и наличие недоступной редакции. Утверждение проверяется
        # для конкретного ID: ранее утверждённая редакция не стала черновиком.
        row = self.db.execute(
            """SELECT company_id, project_id, shared_knowledge_id, digest,
                      a.revision_id IS NOT NULL
               FROM public.revision r LEFT JOIN public.approval a USING (document_id, revision_id)
               WHERE document_id=%s AND revision_id=%s""",
            (document_id, revision_id),
        ).fetchone()
        if row is None:
            raise PermissionError
        company, project, shared, digest, approved = row
        action: Action = "read" if approved else "read_draft"
        assert isinstance(revision_id, UUID)

        def load() -> Revision:
            storage, branch = self._repository(project, shared)
            source = storage.read(company, branch, document_id, revision_id)
            if sha256(source).digest() != digest:
                raise StorageError
            return Revision(document_id, revision_id, source)

        return run_authorized(self.db, document_id, action, load)

    def save_draft(self, document_id: UUID, source: bytes) -> UUID:
        """Первый импорт. Повторный импорт не означает команду на замену."""
        return self._save(document_id, None, source)

    def replace(self, document_id: UUID, base_revision_id: UUID, source: bytes) -> UUID:
        if not isinstance(base_revision_id, UUID):
            raise TypeError("Нужна базовая редакция")
        return self._save(document_id, base_revision_id, source)

    def _save(self, document_id: UUID, base: UUID | None, source: bytes) -> UUID:
        with self._access():
            markdown = run_authorized(self.db, document_id, "edit", lambda: import_markdown(source))
            company, project, shared = self._lock(document_id, "edit", base)
            revision_id = uuid4()
            storage, branch = self._repository(project, shared)
            keys = (company, branch, document_id, revision_id)
            run_authorized(
                self.db, document_id, "edit", lambda: storage.pin(*keys, markdown.source)
            )
            pinned = run_authorized(self.db, document_id, "edit", lambda: storage.read(*keys))
            if pinned != markdown.source:
                raise StorageError
            result = self.db.execute(
                "SELECT public.save_revision(%s,%s,%s,%s,%s)",
                (document_id, base, revision_id, markdown.declared_status, sha256(pinned).digest()),
            ).fetchone()
            run_authorized(self.db, document_id, "edit", lambda: self._check_write(result))
            return revision_id

    def _lock(
        self, document_id: UUID, action: Action, base: UUID | None
    ) -> tuple[UUID, UUID | None, UUID | None]:
        row = self.db.execute(
            "SELECT * FROM public.check_revision_base(%s,%s,%s)", (document_id, action, base)
        ).fetchone()
        if row is None:
            raise PermissionError
        company, project, shared, matches, current = row
        check_base(matches, current, lambda key: self._read(document_id, key))
        return company, project, shared

    def approve(self, document_id: UUID, revision_id: UUID) -> None:
        with self._access():
            revision = run_authorized(
                self.db, document_id, "approve", lambda: self._read(document_id, revision_id)
            )
            markdown = import_markdown(revision.source)
            if markdown.source != revision.source:
                raise StorageError
            chunks, relations = index(markdown)
            # Не держим блокировку при разборе. После ожидания сверяем базу,
            # права и точные байты, из которых получили разделы, связи и индекс.
            self._lock(document_id, "approve", revision_id)
            locked = run_authorized(
                self.db, document_id, "approve", lambda: self._read(document_id, revision_id)
            )
            if locked.source != revision.source:
                raise StorageError
            # Повтор после потери ответа: база, права и снимок уже проверены
            # под блокировкой. Не создаём повторно утверждение, индекс и событие.
            if self.db.execute(
                "SELECT 1 FROM public.active_revision WHERE document_id=%s AND revision_id=%s",
                (document_id, revision_id),
            ).fetchone():
                return
            result = run_authorized(
                self.db,
                document_id,
                "approve",
                lambda: self.db.execute(
                    "SELECT public.approve_revision(%s,%s,%s,%s,%s,%s)",
                    (
                        document_id,
                        revision_id,
                        sha256(revision.source).digest(),
                        Jsonb([asdict(s) for s in markdown.sections]),
                        Jsonb([asdict(r) for r in relations]),
                        Jsonb([asdict(c) for c in chunks]),
                    ),
                ).fetchone(),
            )
            # На записи индекса тоже можно было ждать блокировку. Отказ здесь
            # откатит всю транзакцию, включая задание и ещё не доставленный NOTIFY.
            run_authorized(self.db, document_id, "approve", lambda: self._check_write(result))

    @staticmethod
    def _check_write(result: tuple[object, ...] | None) -> None:
        if not result or result[0] is None:
            raise PermissionError
        if not result[0]:
            raise RevisionConflict
