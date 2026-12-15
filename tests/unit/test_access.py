from dataclasses import replace
from uuid import uuid4

import pytest

from docsys.domain.access import (
    Account,
    Branch,
    Delegation,
    Document,
    Permission,
    Role,
    RoleAssignment,
    Scope,
    allows,
    allows_delegated,
)

COMPANY = uuid4()
USER = Account(COMPANY, uuid4(), "user")
AGENT = Account(COMPANY, uuid4(), "agent")
PROJECT: Branch = ("project", uuid4())
SHARED: Branch = ("shared_knowledge", uuid4())
DOCUMENT = Document(COMPANY, uuid4(), PROJECT, uuid4())
COMPANY_SCOPE: Scope = ("company", COMPANY)
DOCUMENT_SCOPE: Scope = ("document", DOCUMENT.document_id)
READ: Permission = ("read", "allow")
DENY_READ: Permission = ("read", "deny")
DRAFT: Permission = ("read_draft", "allow")
EDIT: Permission = ("edit", "allow")
APPROVE: Permission = ("approve", "allow")


def assignment(
    scope: Scope, *permissions: Permission, account: Account = USER, role: Role = "reader"
) -> RoleAssignment:
    return RoleAssignment(account, scope, role, frozenset(permissions))


def test_no_assignment_or_no_decision_denies_even_for_owner() -> None:
    assert not allows(USER, DOCUMENT, "read", ())
    owner = assignment(COMPANY_SCOPE, EDIT, role="company_owner")
    assert not allows(USER, DOCUMENT, "read", (owner,))


@pytest.mark.parametrize("branch", [PROJECT, SHARED])
def test_nearest_decision_overrides_only_for_this_document(branch: Branch) -> None:
    document = replace(DOCUMENT, branch=branch)
    sibling = replace(document, document_id=uuid4())
    company = assignment(COMPANY_SCOPE, READ)
    denied = (company, assignment(branch, DENY_READ))
    assert allows(USER, document, "read", (company,))
    assert not allows(USER, document, "read", denied)
    exception = (*denied, assignment(DOCUMENT_SCOPE, READ))
    assert allows(USER, document, "read", exception)
    assert not allows(USER, sibling, "read", exception)


@pytest.mark.parametrize("branch, other", [(PROJECT, SHARED), (SHARED, PROJECT)])
def test_other_branch_cannot_grant_or_deny_access(branch: Branch, other: Branch) -> None:
    document = replace(DOCUMENT, branch=branch, primary_category_id=None)
    same_id: Branch = (other[0], branch[1])
    sibling: Branch = (branch[0], uuid4())
    for outside in (same_id, sibling):
        assert not allows(USER, document, "read", (assignment(outside, READ),))
        denied = assignment(outside, DENY_READ)
        assert allows(USER, document, "read", (denied, assignment(branch, READ)))


def test_only_primary_category_changes_inherited_access() -> None:
    first, second = uuid4(), uuid4()
    assignments = (
        assignment(PROJECT, DENY_READ),
        assignment(("category", first), READ),
        assignment(("category", second), DENY_READ),
    )
    assert allows(USER, replace(DOCUMENT, primary_category_id=first), "read", assignments)
    assert not allows(USER, replace(DOCUMENT, primary_category_id=second), "read", assignments)
    assert not allows(USER, replace(DOCUMENT, primary_category_id=uuid4()), "read", assignments)


def test_category_deny_beats_allow_in_both_orders_but_not_document_allow() -> None:
    category_id = uuid4()
    document = replace(DOCUMENT, primary_category_id=category_id)
    category: Scope = ("category", category_id)
    grant = assignment(category, READ)
    deny = assignment(category, DENY_READ, role=uuid4())
    for pair in ((grant, deny), (deny, grant)):
        assert not allows(USER, document, "read", pair)
        assert allows(USER, document, "read", (*pair, assignment(DOCUMENT_SCOPE, READ)))


def test_edit_does_not_override_approval_or_imply_other_permissions() -> None:
    approver = assignment(COMPANY_SCOPE, APPROVE, role="approver")
    deny = assignment(PROJECT, ("approve", "deny"), role=uuid4())
    editor = assignment(DOCUMENT_SCOPE, EDIT, role="editor")
    assert allows(USER, DOCUMENT, "approve", (approver, editor))
    assert not allows(USER, DOCUMENT, "approve", (approver, deny, editor))
    assert allows(USER, DOCUMENT, "edit", (approver, deny, editor))
    assert not allows(USER, DOCUMENT, "approve", (editor,))
    assert not allows(USER, DOCUMENT, "review", (editor,))


def test_document_permission_is_bound_to_account_and_company() -> None:
    foreign = replace(USER, company_id=uuid4())
    grant = assignment(DOCUMENT_SCOPE, READ, account=foreign)
    assert not allows(foreign, DOCUMENT, "read", (grant,))
    assert not allows(USER, DOCUMENT, "read", (grant,))
    assert not allows(AGENT, DOCUMENT, "read", (assignment(DOCUMENT_SCOPE, READ),))


@pytest.mark.parametrize("account", [USER, AGENT])
@pytest.mark.parametrize(
    "role", ["company_owner", "project_owner", "editor", "reviewer", "approver"]
)
def test_draft_needs_both_permissions_even_for_preparation_roles(
    account: Account, role: Role
) -> None:
    draft = assignment(COMPANY_SCOPE, DRAFT, account=account, role=role)
    read = assignment(PROJECT, READ, account=account)
    assert allows(account, DOCUMENT, "read_draft", (draft, read))
    assert not allows(account, DOCUMENT, "read_draft", (draft,))
    without_draft = replace(draft, permissions=frozenset())
    assert not allows(account, DOCUMENT, "read_draft", (read, without_draft))
    for deny in (DENY_READ, ("read_draft", "deny")):
        rejected = assignment(DOCUMENT_SCOPE, deny, account=account)
        assert not allows(account, DOCUMENT, "read_draft", (draft, read, rejected))


@pytest.mark.parametrize("account", [USER, AGENT])
@pytest.mark.parametrize("role", ["reader", "administrator", uuid4()])
def test_draft_role_must_apply_to_this_account_and_document(account: Account, role: Role) -> None:
    other = AGENT if account == USER else USER
    assignments = (
        assignment(DOCUMENT_SCOPE, READ, DRAFT, account=account, role=role),
        assignment(SHARED, DRAFT, account=account, role="editor"),
        assignment(PROJECT, DRAFT, account=other, role="reviewer"),
    )
    assert allows(account, DOCUMENT, "read", assignments)
    assert not allows(account, DOCUMENT, "read_draft", assignments)


def test_delegation_rechecks_all_three_permissions_without_falling_back_to_agent() -> None:
    grant = Delegation(AGENT, USER, DOCUMENT.document_id, frozenset({"read"}))
    agent = assignment(PROJECT, READ, EDIT, account=AGENT, role="editor")
    user = assignment(DOCUMENT_SCOPE, READ, EDIT, role="editor")
    both = (agent, user)
    assert allows_delegated(AGENT, USER, DOCUMENT, "read", both, grant)
    assert not allows_delegated(AGENT, USER, DOCUMENT, "edit", both, grant)
    for remaining in ((user,), (agent,)):
        assert not allows_delegated(AGENT, USER, DOCUMENT, "read", remaining, grant)
    revoked = replace(grant, actions=frozenset())
    assert not allows_delegated(AGENT, USER, DOCUMENT, "read", both, revoked)
    assert not allows_delegated(AGENT, USER, DOCUMENT, "read", both, None)
    assert allows(AGENT, DOCUMENT, "read", both)


def test_delegation_cannot_be_reused_for_another_account_or_document() -> None:
    grant = Delegation(AGENT, USER, DOCUMENT.document_id, frozenset({"read"}))
    both = (assignment(PROJECT, READ, account=AGENT), assignment(PROJECT, READ))
    for other in (
        replace(grant, agent=replace(AGENT, account_id=uuid4())),
        replace(grant, user=replace(USER, account_id=uuid4())),
        replace(grant, document_id=uuid4()),
    ):
        assert not allows_delegated(AGENT, USER, DOCUMENT, "read", both, other)


@pytest.mark.parametrize(
    "agent, user",
    [
        (replace(AGENT, company_id=uuid4()), USER),
        (AGENT, replace(USER, company_id=uuid4())),
        (replace(AGENT, kind="user"), USER),
        (AGENT, replace(USER, kind="agent")),
    ],
)
def test_delegation_requires_agent_and_user_of_document_company(
    agent: Account, user: Account
) -> None:
    grant = Delegation(agent, user, DOCUMENT.document_id, frozenset({"read"}))
    both = (assignment(PROJECT, READ, account=agent), assignment(PROJECT, READ, account=user))
    assert not allows_delegated(agent, user, DOCUMENT, "read", both, grant)


def test_delegated_draft_requires_preparation_role_for_both_accounts() -> None:
    grant = Delegation(AGENT, USER, DOCUMENT.document_id, frozenset({"read", "read_draft"}))
    agent = assignment(PROJECT, READ, DRAFT, account=AGENT, role="editor")
    user = assignment(PROJECT, READ, DRAFT, role="reviewer")
    assert allows_delegated(AGENT, USER, DOCUMENT, "read_draft", (agent, user), grant)
    for pair in ((replace(agent, role="reader"), user), (agent, replace(user, role="reader"))):
        assert not allows_delegated(AGENT, USER, DOCUMENT, "read_draft", pair, grant)
