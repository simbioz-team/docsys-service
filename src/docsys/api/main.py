import asyncio
import json
import subprocess
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import NamedTuple

import psycopg
from fastapi import FastAPI, Response
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles

from docsys.api.auth import router as auth_router
from docsys.api.documents import router as documents_router

CHECKED = Path("/run/docsys/checked")


class Health(NamedTuple):
    postgres: bool
    git: bool


def probe() -> Health:
    try:
        with psycopg.connect(connect_timeout=2, options="-c statement_timeout=2000") as db:
            row = db.execute(
                "SELECT extract(epoch FROM pg_catalog.pg_postmaster_start_time())::text"
            ).fetchone()
            postgres = row == (CHECKED.read_text(encoding="ascii"),)
    except psycopg.Error, OSError, UnicodeError:
        postgres = False

    try:
        subprocess.run(["git", "--version"], check=True, capture_output=True, timeout=2)
        git = True
    except OSError, subprocess.SubprocessError:
        git = False
    return Health(postgres, git)


class Monitor:
    """Share one probe across all subscribers, keeping only the latest state."""

    def __init__(self) -> None:
        self.current = Health(False, False)
        self.changed = asyncio.Event()

    async def run(self) -> None:
        first_probe = True
        while True:
            result = await asyncio.to_thread(probe)
            if first_probe or self.current != result:
                event = {
                    "event": "installation.snapshot",
                    "postgres": result.postgres,
                    "git": result.git,
                }
                print(json.dumps(event), flush=True)
                first_probe = False
            if self.current != result:
                self.current = result
                self.changed.set()
                self.changed = asyncio.Event()
            await asyncio.sleep(3)

    async def events(self) -> AsyncGenerator[str]:
        while True:
            changed = self.changed
            yield 'data: {"code":"installation.snapshot"}\n\n'
            while not changed.is_set():
                try:
                    await asyncio.wait_for(changed.wait(), timeout=15)
                except TimeoutError:
                    yield ": keepalive\n\n"


monitor = Monitor()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    task = asyncio.create_task(monitor.run())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="Docsys", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(documents_router)


@app.get("/api/health", responses={503: {"description": "Dependency unavailable"}})
def health(response: Response) -> dict[str, bool | str]:
    state = monitor.current
    # db снимает подтверждение при старте, не дожидаясь следующего опроса.
    if state.postgres and not CHECKED.is_file():
        state = Health(False, state.git)
    response.headers["Cache-Control"] = "no-store"
    if all(state):
        code = "installation.ready"
    else:
        code = "installation.unavailable"
        response.status_code = 503
    return {"code": code, "postgres": state.postgres, "git": state.git}


@app.get("/api/events")
async def events() -> StreamingResponse:
    return StreamingResponse(
        monitor.events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


assets = Path(__file__).resolve().parents[3] / "frontend" / "dist"
app.mount("/", StaticFiles(directory=assets, html=True, check_dir=False))
