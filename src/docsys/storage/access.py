"""Граница доступа к документу. Одно соединение и одна транзакция на запрос."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from typing import Literal
from uuid import UUID

import psycopg

from docsys.domain.access import Account, Action
from docsys.storage.identity import hash_agent_token


@contextmanager
def document_access(
    db: psycopg.Connection,
    *,
    auth_session: str | None = None,
    agent_token: str | None = None,
    user_id: UUID | None = None,
) -> Iterator[Account]:
    """Привязать удостоверение, а не переданный ID. user_id — только делегирование."""
    kind: Literal["user", "agent"]
    if auth_session and agent_token is None and user_id is None:
        digest = sha256(auth_session.encode()).digest()
        kind = "user"
    elif agent_token and auth_session is None:
        digest = hash_agent_token(agent_token)
        kind = "agent"
    else:
        raise PermissionError

    with db.transaction() as transaction:
        # Выход из SAVEPOINT не завершил бы действие контекста.
        if transaction.savepoint_name:
            raise RuntimeError("Для запроса нужна отдельная транзакция")
        row = db.execute(
            "SELECT company_id, account_id FROM public.bind_document_access(%s, %s, %s)",
            (kind, digest, user_id),
        ).fetchone()
        if row is None:
            raise PermissionError
        yield Account(row[0], row[1], kind)


def run_authorized[T](
    db: psycopg.Connection, document_id: UUID, action: Action, operation: Callable[[], T]
) -> T:
    """Вызывать внутри document_access. Даже чтение кеша — только в operation."""
    row = db.execute("SELECT public.document_allowed(%s, %s)", (document_id, action)).fetchone()
    if row != (True,):
        raise PermissionError
    return operation()
