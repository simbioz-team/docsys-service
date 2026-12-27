"""Прямое чтение, полная замена и уведомления о действующей редакции."""

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from dataclasses import asdict
from io import StringIO
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel

from docsys.api.auth import credentials
from docsys.domain.documents import Revision, RevisionConflict
from docsys.markdown.importer import DuplicateSectionIds, import_markdown
from docsys.storage.access import document_access, run_authorized
from docsys.storage.git import GitStorage, StorageError
from docsys.storage.publication import Publication

GIT = GitStorage(Path("/var/lib/docsys/git"))


class DocumentRoute(APIRoute):
    """Одинаковый отказ для отсутствующих и закрытых данных, без эха запроса."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def serve(request: Request) -> Response:
            try:
                response = await handle(request)
            except PermissionError:
                response = JSONResponse({"code": "auth.document_missing"}, 404)
            except RevisionConflict as conflict:
                body: dict[str, object] = {"code": "auth.document_conflict"}
                if conflict.current is not None:
                    body["current"] = {
                        "revision_id": str(conflict.current.revision_id),
                        "source": conflict.current.source.decode(),
                    }
                response = JSONResponse(body, 409)
            except DuplicateSectionIds as duplicate:
                response = JSONResponse(
                    {"code": "auth.document_duplicate_sections", "lines": duplicate.lines}, 422
                )
            except RequestValidationError, ValueError:
                response = JSONResponse({"code": "auth.document_invalid"}, 422)
            except psycopg.Error, StorageError:
                response = JSONResponse({"code": "auth.document_unavailable"}, 503)
            response.headers["Cache-Control"] = "no-store"
            return response

        return serve


router = APIRouter(prefix="/api/documents/{document_id}", route_class=DocumentRoute)


class Draft(BaseModel, extra="forbid"):
    source: str


class Replacement(Draft):
    base_revision_id: UUID


class Approval(BaseModel, extra="forbid"):
    revision_id: UUID


def _connect() -> psycopg.Connection:
    return psycopg.connect(user="docsys", connect_timeout=2, autocommit=True)


def _publication(request: Request, user_id: UUID | None = None) -> Iterator[Publication]:
    session, token = credentials(request)
    with _connect() as db:
        yield Publication(db, GIT, auth_session=session, agent_token=token, user_id=user_id)


Service = Annotated[Publication, Depends(_publication, scope="function")]


def _reference(document_id: UUID, revision_id: UUID) -> dict[str, str]:
    return {
        "document_id": str(document_id),
        "revision_id": str(revision_id),
        "link": f"/?document_id={document_id}",
    }


def _content(revision: Revision, section_id: str | None) -> dict[str, object]:
    markdown = import_markdown(revision.source)
    if markdown.source != revision.source:
        raise StorageError
    sections = markdown.sections
    source = revision.source.decode()
    if section_id is not None:
        for start, section in enumerate(sections):
            if section.section_id == section_id:
                break
        else:
            raise PermissionError
        end = start + 1
        while end < len(sections) and sections[end].level > section.level:
            end += 1
        # Комментарий с ID занимает строку перед заголовком. Номера с единицы,
        # как в импортёре; не превращаем CRLF в LF даже в отдельном разделе.
        lines = StringIO(source, newline="").readlines()
        stop = sections[end].heading_line - 2 if end < len(sections) else len(lines)
        source = "".join(lines[section.heading_line - 2 : stop])
        sections = sections[start:end]
    return {
        "code": "auth.document_read",
        **_reference(revision.document_id, revision.revision_id),
        "source": source,
        "sections": [asdict(item) for item in sections],
    }


@router.get("")
def read(
    document_id: UUID,
    service: Service,
    revision_id: UUID | None = None,
    section_id: str | None = None,
) -> dict[str, object]:
    return _content(service.read(document_id, revision_id), section_id)


@router.post("/draft", status_code=201)
def save_draft(document_id: UUID, body: Draft, service: Service) -> dict[str, str]:
    revision = service.save_draft(document_id, body.source.encode())
    return {"code": "auth.document_saved", **_reference(document_id, revision)}


@router.put("", status_code=201)
def replace(document_id: UUID, body: Replacement, service: Service) -> dict[str, str]:
    revision = service.replace(document_id, body.base_revision_id, body.source.encode())
    return {"code": "auth.document_saved", **_reference(document_id, revision)}


@router.post("/approve")
def approve(document_id: UUID, body: Approval, service: Service) -> dict[str, str]:
    service.approve(document_id, body.revision_id)
    return {"code": "auth.document_approved", **_reference(document_id, body.revision_id)}


def _active(request: Request, document_id: UUID, user_id: UUID | None) -> UUID:
    session, token = credentials(request)
    with (
        _connect() as db,
        document_access(db, auth_session=session, agent_token=token, user_id=user_id),
    ):
        row = run_authorized(
            db,
            document_id,
            "read",
            lambda: db.execute(
                "SELECT revision_id FROM public.active_revision WHERE document_id=%s",
                (document_id,),
            ).fetchone(),
        )
        if row is None:
            raise PermissionError
        revision_id: UUID = row[0]
        return revision_id


@router.get("/events", response_class=StreamingResponse)
async def events(
    request: Request, document_id: UUID, user_id: UUID | None = None
) -> StreamingResponse:
    async def check() -> UUID:
        return await asyncio.to_thread(_active, request, document_id, user_id)

    # До заголовков SSE отказ должен совпасть с обычным чтением, в том числе
    # на переподключении. Не воспроизводим старые события по Last-Event-ID.
    initial = await check()

    async def updates() -> AsyncIterator[str]:
        previous = initial
        snapshot = 'data: {"code":"auth.document_snapshot"}\n\n'
        yield snapshot
        # Отзыв прав и токенов не вызывает NOTIFY публикации. Каждый опрос
        # проверяет их заново и видит только зафиксированный указатель БД.
        idle = 0
        while True:
            await asyncio.sleep(1)
            try:
                current = await check()
            except PermissionError, psycopg.Error:
                yield 'data: {"code":"auth.document_reset"}\n\n'
                return
            idle += 1
            if current != previous:
                previous = current
                idle = 0
                yield snapshot
            elif idle == 15:
                idle = 0
                yield ": keepalive\n\n"

    return StreamingResponse(
        updates(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )
