"""Граница доступа к документу. Одно соединение и одна транзакция на запрос."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from typing import Literal
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from docsys.domain import access as policy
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


def _allows(db: psycopg.Connection, document_id: UUID, action: Action) -> bool:
    # Функция выдаёт факты только при положительном document_allowed в том же
    # запросе. Не переносим ни факты, ни решение между вызовами операции.
    with db.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            "SELECT * FROM public.document_access_facts(%s, %s)", (document_id, action)
        ).fetchall()
    if not rows:
        return False

    context = rows[0]
    company = context["company_id"]
    account = Account(company, context["account_id"], context["kind"])
    user = Account(company, context["user_id"], "user") if context["user_id"] else None
    branch: policy.Branch = (
        ("project", context["project_id"])
        if context["project_id"] is not None
        else ("shared_knowledge", context["shared_knowledge_id"])
    )
    document = policy.Document(company, document_id, branch, context["primary_category_id"])
    assignments = []
    for row in rows:
        subject = account if row["assigned_to"] == account.account_id else user
        if subject is None or subject.account_id != row["assigned_to"]:
            return False
        scope: policy.Scope = (row["scope_kind"], row["scope_id"])
        permissions: set[policy.Permission] = set()
        if row["decision"] is not None:
            permissions.add((action, row["decision"]))
        if row["read_decision"] is not None:
            permissions.add(("read", row["read_decision"]))
        assignments.append(
            policy.RoleAssignment(
                subject, scope, row["role_kind"] or row["custom_role_id"], frozenset(permissions)
            )
        )

    if user is None:
        return policy.allows(account, document, action, tuple(assignments))
    delegated = context["delegated_action"]
    delegation = (
        policy.Delegation(account, user, document_id, frozenset({delegated}))
        if delegated is not None
        else None
    )
    return policy.allows_delegated(account, user, document, action, tuple(assignments), delegation)


def run_authorized[T](
    db: psycopg.Connection, document_id: UUID, action: Action, operation: Callable[[], T]
) -> T:
    """Вызывать внутри document_access. Даже чтение кеша — только в operation."""
    if not _allows(db, document_id, action):
        raise PermissionError
    return operation()
