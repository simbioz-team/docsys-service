"""Идентификация до появления субъекта для RLS."""

from alembic import op

revision = "0002_identity"
down_revision = "0001_access"

# Установка MVP обслуживает одну компанию. Внешние ключи T012 гарантируют
# принадлежность ей; проверяем число компаний и при самой вставке, не только
# при получении соли. Ни одну из функций нельзя адресовать по ID из запроса.
_ONE_COMPANY = "(SELECT count(*) FROM public.company) = 1"
_FUNCTIONS = {
    "password_salt(text)": (
        "bytea",
        f"""
        SELECT substr(password_hash, 1, 16) FROM public.account
        WHERE kind = 'user' AND login = $1 AND octet_length(password_hash) = 48
          AND {_ONE_COMPANY}
        """,
    ),
    "create_auth_session(text, bytea, bytea)": (
        "boolean",
        f"""
        INSERT INTO public.auth_session (company_id, account_id, auth_session_hash)
        SELECT company_id, account_id, $3 FROM public.account
        WHERE kind = 'user' AND login = $1 AND password_hash = $2
          AND octet_length($2) = 48 AND {_ONE_COMPANY}
        RETURNING true
        """,
    ),
    "find_auth_session(bytea)": (
        "TABLE(company_id uuid, account_id uuid)",
        f"""
        SELECT company_id, account_id FROM public.auth_session
        WHERE auth_session_hash = $1 AND revoked_at IS NULL AND {_ONE_COMPANY}
        """,
    ),
    "find_agent_token(bytea)": (
        "TABLE(company_id uuid, account_id uuid)",
        f"""
        SELECT company_id, account_id FROM public.agent_token
        WHERE agent_token_hash = $1 AND revoked_at IS NULL AND {_ONE_COMPANY}
        """,
    ),
}


def upgrade() -> None:
    # SECURITY DEFINER действует от владельца таблиц только внутри этих запросов.
    # Политики T002 для docsys не должны требовать уже установленного субъекта
    # здесь: при FORCE RLS владельцу понадобится отдельная политика идентификации.
    for signature, (result, body) in _FUNCTIONS.items():
        op.execute(
            f"CREATE FUNCTION public.{signature} RETURNS {result} "
            "LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp "
            f"AS $${body}$$"
        )
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{signature} TO docsys")


def downgrade() -> None:
    for signature in _FUNCTIONS:
        op.execute(f"DROP FUNCTION public.{signature}")
