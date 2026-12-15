"""Первая схема доступа. Политики и выдача прав приложению — отдельно."""

import sqlalchemy as sa
from alembic import op

revision = "0001_access"
down_revision = None
branch_labels = None
depends_on = None

_TABLES = (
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


def _company() -> sa.Column[object]:
    return sa.Column("company_id", sa.UUID, sa.ForeignKey("company.company_id"), nullable=False)


def _reference(table: str) -> sa.ForeignKeyConstraint:
    key = f"{table}_id"
    return sa.ForeignKeyConstraint(["company_id", key], [f"{table}.company_id", f"{table}.{key}"])


def _account(key: str, kind: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["company_id", key, kind], ["account.company_id", "account.account_id", "account.kind"]
    )


def _action() -> sa.Column[object]:
    return sa.Column(
        "action",
        sa.Text,
        sa.CheckConstraint("action IN ('read', 'edit', 'approve', 'review', 'read_draft')"),
        nullable=False,
    )


def _branch() -> tuple[sa.Column[object] | sa.Constraint, ...]:
    return (
        sa.Column("project_id", sa.UUID),
        sa.Column("shared_knowledge_id", sa.UUID),
        sa.CheckConstraint("num_nonnulls(project_id, shared_knowledge_id) = 1"),
        _reference("project"),
        _reference("shared_knowledge"),
    )


def upgrade() -> None:
    op.create_table("company", sa.Column("company_id", sa.UUID, primary_key=True))
    op.create_table(
        "account",
        _company(),
        sa.Column("account_id", sa.UUID, primary_key=True),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("login", sa.Text),
        sa.Column("password_hash", sa.LargeBinary),
        sa.UniqueConstraint("company_id", "account_id", "kind"),
        sa.UniqueConstraint("company_id", "login"),
        sa.CheckConstraint(
            "(kind = 'user' AND login IS NOT NULL AND btrim(login) <> '' "
            "AND password_hash IS NOT NULL AND octet_length(password_hash) >= 32) "
            "OR (kind = 'agent' AND login IS NULL AND password_hash IS NULL)"
        ),
    )
    op.create_table(
        "role",
        _company(),
        sa.Column("role_id", sa.UUID, primary_key=True),
        # У собственной роли нет вида базовой роли, даже при совпадении имени.
        sa.Column("kind", sa.Text),
        sa.Column("name", sa.Text),
        sa.CheckConstraint(
            "kind IN ('company_owner', 'administrator', 'project_owner', "
            "'approver', 'editor', 'reviewer', 'reader')"
        ),
        sa.UniqueConstraint("company_id", "role_id"),
        sa.UniqueConstraint("company_id", "kind"),
    )
    op.create_table(
        "permission",
        sa.Column("company_id", sa.UUID, nullable=False),
        sa.Column("role_id", sa.UUID, nullable=False),
        _action(),
        sa.Column("decision", sa.Text, nullable=False),
        sa.CheckConstraint("decision IN ('allow', 'deny')"),
        sa.PrimaryKeyConstraint("role_id", "action"),
        _reference("role"),
    )
    for table in ("project", "shared_knowledge"):
        key = f"{table}_id"
        op.create_table(
            table,
            _company(),
            sa.Column(key, sa.UUID, primary_key=True),
            sa.UniqueConstraint("company_id", key),
        )
    op.create_unique_constraint("one_shared_knowledge", "shared_knowledge", ["company_id"])
    op.create_table(
        "category",
        _company(),
        sa.Column("category_id", sa.UUID, primary_key=True),
        *_branch(),
        sa.UniqueConstraint("company_id", "category_id"),
        sa.UniqueConstraint("company_id", "category_id", "project_id"),
        sa.UniqueConstraint("company_id", "category_id", "shared_knowledge_id"),
    )
    # MATCH SIMPLE пропускает внешнюю ссылку с NULL. При заданной категории
    # ровно одна из двух ссылок обязательно проверяет всю тройку, включая ветвь.
    op.create_table(
        "document",
        _company(),
        sa.Column("document_id", sa.UUID, primary_key=True),
        *_branch(),
        sa.Column("primary_category_id", sa.UUID),
        sa.UniqueConstraint("company_id", "document_id"),
        sa.ForeignKeyConstraint(
            ["company_id", "primary_category_id", "project_id"],
            ["category.company_id", "category.category_id", "category.project_id"],
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "primary_category_id", "shared_knowledge_id"],
            ["category.company_id", "category.category_id", "category.shared_knowledge_id"],
        ),
    )
    op.create_table(
        "role_assignment",
        sa.Column(
            "role_assignment_id",
            sa.UUID,
            primary_key=True,
            server_default=sa.func.gen_random_uuid(),
        ),
        sa.Column("company_id", sa.UUID, nullable=False),
        sa.Column("account_id", sa.UUID, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("role_id", sa.UUID, nullable=False),
        sa.Column("scope_company_id", sa.UUID),
        sa.Column("project_id", sa.UUID),
        sa.Column("shared_knowledge_id", sa.UUID),
        sa.Column("category_id", sa.UUID),
        sa.Column("document_id", sa.UUID),
        sa.CheckConstraint(
            "num_nonnulls(scope_company_id, project_id, shared_knowledge_id, "
            "category_id, document_id) = 1"
        ),
        sa.CheckConstraint("scope_company_id = company_id"),
        _account("account_id", "kind"),
        _reference("role"),
        _reference("project"),
        _reference("shared_knowledge"),
        _reference("category"),
        _reference("document"),
        sa.UniqueConstraint(
            "account_id",
            "role_id",
            "scope_company_id",
            "project_id",
            "shared_knowledge_id",
            "category_id",
            "document_id",
            postgresql_nulls_not_distinct=True,
        ),
    )
    for table, kind in (("auth_session", "user"), ("agent_token", "agent")):
        digest = f"{table}_hash"
        op.create_table(
            table,
            sa.Column(digest, sa.LargeBinary, primary_key=True),
            sa.CheckConstraint(f"octet_length({digest}) = 32"),
            sa.Column("company_id", sa.UUID, nullable=False),
            sa.Column("account_id", sa.UUID, nullable=False),
            sa.Column("kind", sa.Text, sa.Computed(f"'{kind}'", persisted=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True)),
            _account("account_id", "kind"),
        )
    op.create_table(
        "delegation",
        sa.Column("company_id", sa.UUID, nullable=False),
        sa.Column("agent_id", sa.UUID, nullable=False),
        sa.Column("agent_kind", sa.Text, sa.Computed("'agent'", persisted=True), nullable=False),
        sa.Column("user_id", sa.UUID, nullable=False),
        sa.Column("user_kind", sa.Text, sa.Computed("'user'", persisted=True), nullable=False),
        sa.Column("document_id", sa.UUID, nullable=False),
        _action(),
        sa.PrimaryKeyConstraint("agent_id", "user_id", "document_id", "action"),
        _account("agent_id", "agent_kind"),
        _account("user_id", "user_kind"),
        _reference("document"),
    )
    for table in _TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, docsys")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table)
