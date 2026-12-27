"""HTTP-вход и идентификация. Проверка полномочий следует отдельно для каждого действия."""

import re

import psycopg
from fastapi import APIRouter, Body, Request, Response

from docsys.domain.access import Account
from docsys.storage.identity import create_auth_session, find_agent_token, find_auth_session

router = APIRouter()


def _sign_in(body: object) -> str | None:
    if not isinstance(body, dict):
        return None
    name, password = body.get("login"), body.get("password")
    if not isinstance(name, str) or not name or "\x00" in name:
        return None
    if not isinstance(password, str) or not password:
        return None
    with psycopg.connect(user="docsys", connect_timeout=2) as db, db.transaction():
        return create_auth_session(db, name, password)


@router.post(
    "/api/login",
    responses={401: {"description": "Вход отклонён"}, 503: {"description": "Вход недоступен"}},
)
def login(request: Request, response: Response, body: object = Body(None)) -> dict[str, str]:
    """Локальный вход по login и password в теле JSON."""
    response.headers["Cache-Control"] = "no-store"
    try:
        session = _sign_in(body)
    except UnicodeEncodeError:
        # JSON допускает одиночный суррогат, UTF-8 в PostgreSQL — нет.
        session = None
    except psycopg.Error:
        response.status_code = 503
        return {"code": "auth.unavailable"}
    if session is None:
        response.status_code = 401
        return {"code": "auth.denied"}
    # Выход из db.transaction() уже подтвердил фиксацию сессии.
    response.set_cookie(
        "auth_session",
        session,
        httponly=True,
        secure=request.scope["scheme"] == "https",
        samesite="strict",
    )
    return {"code": "auth.signed_in"}


def credentials(request: Request) -> tuple[str | None, str | None]:
    """Сессия или токен для проверки в БД. Смешанные данные не дают входа."""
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
            return None, None
        match = re.fullmatch(r"(?i:Bearer) +([A-Za-z0-9._~+/-]+=*)", headers[0])
        return None, match[1] if match else None
    if len(sessions) == 1 and sessions[0]:
        return sessions[0], None
    return None, None


def identify(db: psycopg.Connection, request: Request) -> Account | None:
    """Вызывать на каждом запросе."""
    session, token = credentials(request)
    if token:
        return find_agent_token(db, token)
    if session:
        return find_auth_session(db, session)
    return None
