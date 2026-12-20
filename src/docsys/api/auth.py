"""HTTP-вход и идентификация. Проверка полномочий следует отдельно для каждого действия."""

import re
from uuid import UUID

import psycopg
from fastapi import Request, Response

from docsys.domain.access import Account
from docsys.storage.identity import create_auth_session, find_agent_token, find_auth_session


def login(
    db: psycopg.Connection, company_id: UUID, request: Request, response: Response, body: object
) -> bool:
    """Принимает только тело JSON. Компания берётся из конфигурации сервера."""
    response.headers["Cache-Control"] = "no-store"
    if not isinstance(body, dict):
        return False
    name, password = body.get("login"), body.get("password")
    if not isinstance(name, str) or not name or "\x00" in name:
        return False
    if not isinstance(password, str) or not password:
        return False
    try:
        session = create_auth_session(db, company_id, name, password)
    except UnicodeEncodeError:
        # JSON допускает одиночный суррогат, UTF-8 в PostgreSQL — нет.
        return False
    if session is None:
        return False
    response.set_cookie(
        "auth_session",
        session,
        httponly=True,
        secure=request.scope["scheme"] == "https",
        samesite="strict",
    )
    return True


def identify(db: psycopg.Connection, request: Request) -> Account | None:
    """Вызывать на каждом запросе. Смешанные учётные данные не дают входа."""
    headers = request.headers.getlist("authorization")
    # request.cookies оставляет только последнее значение при совпадении имён.
    sessions = [
        part.partition("=")[2].strip()
        for header in request.headers.getlist("cookie")
        for part in header.split(";")
        if part.partition("=")[0].strip() == "auth_session"
    ]
    if headers:
        if len(headers) != 1 or sessions:
            return None
        match = re.fullmatch(r"(?i:Bearer) +([A-Za-z0-9._~+/-]+=*)", headers[0])
        return find_agent_token(db, match[1]) if match else None
    if len(sessions) == 1 and sessions[0]:
        return find_auth_session(db, sessions[0])
    return None
