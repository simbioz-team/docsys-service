"""Политика доступа по актуальным данным одного запроса (ADR-032, 033, 044, 046).

Учётные записи уже удостоверены сервером. Назначения, основную категорию
и делегирование передаёт сервер, а не предъявитель ID документа.
"""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

type Action = Literal["read", "edit", "approve", "review", "read_draft"]
type Permission = tuple[Action, Literal["allow", "deny"]]
type Branch = tuple[Literal["project", "shared_knowledge"], UUID]
type Scope = Branch | tuple[Literal["company", "category", "document"], UUID]
# Собственные роли различаются по ID, не по совпадению имени с базовой ролью.
type Role = (
    UUID
    | Literal[
        "company_owner",
        "administrator",
        "project_owner",
        "approver",
        "editor",
        "reviewer",
        "reader",
    ]
)

_DRAFT_ROLES = frozenset({"company_owner", "project_owner", "approver", "editor", "reviewer"})


@dataclass(frozen=True)
class Account:
    company_id: UUID
    account_id: UUID
    kind: Literal["user", "agent"]


@dataclass(frozen=True)
class Document:
    company_id: UUID
    document_id: UUID
    branch: Branch
    primary_category_id: UUID | None

    def scopes(self) -> tuple[Scope, ...]:
        levels: list[Scope] = [("document", self.document_id)]
        if self.primary_category_id is not None:
            levels.append(("category", self.primary_category_id))
        levels.extend((self.branch, ("company", self.company_id)))
        return tuple(levels)


@dataclass(frozen=True)
class RoleAssignment:
    account: Account
    scope: Scope
    role: Role
    permissions: frozenset[Permission]


@dataclass(frozen=True)
class Delegation:
    """Действующие разрешения делегирования для запрошенного документа."""

    agent: Account
    user: Account
    document_id: UUID
    actions: frozenset[Action]


def _permitted(
    action: Action, scopes: tuple[Scope, ...], assignments: tuple[RoleAssignment, ...]
) -> bool:
    for scope in scopes:
        decisions = {
            decision
            for assignment in assignments
            if assignment.scope == scope
            for operation, decision in assignment.permissions
            if operation == action
        }
        if decisions:
            return decisions == {"allow"}
    return False


def allows(
    account: Account, document: Document, action: Action, assignments: tuple[RoleAssignment, ...]
) -> bool:
    """Собственные права человека или агента. Роль сама по себе не даёт разрешения."""
    if account.company_id != document.company_id:
        return False
    scopes = document.scopes()
    applicable = tuple(a for a in assignments if a.account == account and a.scope in scopes)
    if not _permitted(action, scopes, applicable):
        return False
    if action == "read_draft":
        return any(a.role in _DRAFT_ROLES for a in applicable) and _permitted(
            "read", scopes, applicable
        )
    return True


def allows_delegated(
    agent: Account,
    user: Account,
    document: Document,
    action: Action,
    assignments: tuple[RoleAssignment, ...],
    delegation: Delegation | None,
) -> bool:
    """Отсутствие делегирования не переключает запрос на собственные права агента."""
    return (
        agent.kind == "agent"
        and user.kind == "user"
        and delegation is not None
        and delegation.agent == agent
        and delegation.user == user
        and delegation.document_id == document.document_id
        and action in delegation.actions
        and allows(agent, document, action, assignments)
        and allows(user, document, action, assignments)
    )
