"""Идентификация под ролью приложения, без прямого доступа к таблицам T012."""

import secrets
from hashlib import pbkdf2_hmac, sha256
from uuid import UUID

import psycopg

from docsys.domain.access import Account

_SALT_SIZE = 16


def _password_hash(password: str, salt: bytes) -> bytes:
    # Формат для установщика и входа: соль || PBKDF2-HMAC-SHA256 (32 байта).
    return salt + pbkdf2_hmac("sha256", password.encode(), salt, 600_000)


def hash_password(password: str) -> bytes:
    if not password:
        raise ValueError("Пустой пароль")
    return _password_hash(password, secrets.token_bytes(_SALT_SIZE))


def hash_agent_token(agent_token: str) -> bytes:
    """Для случайных токенов агента, не для паролей пользователей."""
    return sha256(agent_token.encode()).digest()


def create_auth_session(
    db: psycopg.Connection, company_id: UUID, login: str, password: str
) -> str | None:
    """company_id задаёт сервер. БД не отдаёт хеш и не получает сам пароль."""
    row = db.execute("SELECT public.password_salt(%s, %s)", (company_id, login)).fetchone()
    # Для неизвестного логина выполняем ту же дорогую операцию.
    salt = row[0] if row and row[0] is not None else secrets.token_bytes(_SALT_SIZE)
    candidate = _password_hash(password, salt)
    session = secrets.token_urlsafe(32)
    # Сравнение с актуальным хешем и вставка сессии — один INSERT ... SELECT.
    row = db.execute(
        "SELECT public.create_auth_session(%s, %s, %s, %s)",
        (company_id, login, candidate, sha256(session.encode()).digest()),
    ).fetchone()
    return session if row and row[0] is not None else None


def find_auth_session(db: psycopg.Connection, auth_session: str) -> Account | None:
    row = db.execute(
        "SELECT company_id, account_id FROM public.find_auth_session(%s) WHERE revoked_at IS NULL",
        (sha256(auth_session.encode()).digest(),),
    ).fetchone()
    return Account(row[0], row[1], "user") if row else None


def find_agent_token(db: psycopg.Connection, agent_token: str) -> Account | None:
    row = db.execute(
        "SELECT company_id, account_id FROM public.find_agent_token(%s) WHERE revoked_at IS NULL",
        (hash_agent_token(agent_token),),
    ).fetchone()
    return Account(row[0], row[1], "agent") if row else None
