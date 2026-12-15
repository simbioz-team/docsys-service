import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from docsys.api import main


def test_postgres_requires_success_for_this_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    checked = tmp_path / "checked"
    monkeypatch.setattr(main, "CHECKED", checked)
    with patch("psycopg.connect") as connect:
        db = connect.return_value.__enter__.return_value
        db.execute.return_value.fetchone.return_value = ("123.456789",)
        assert not main.probe().postgres
        checked.write_text("123.456789")
        assert main.probe().postgres
        db.execute.return_value.fetchone.return_value = ("124.000000",)
        assert not main.probe().postgres


def test_monitor_logs_only_initial_state_and_changes(capsys: pytest.CaptureFixture[str]) -> None:
    down = main.Health(False, False)
    ready = main.Health(True, True)
    degraded = main.Health(False, True)
    with (
        patch.object(main, "probe", side_effect=[down, ready, ready, degraded, ready]),
        patch.object(asyncio, "sleep", side_effect=[None] * 4 + [asyncio.CancelledError]),
        pytest.raises(asyncio.CancelledError),
    ):
        asyncio.run(main.Monitor().run())

    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [
        {"event": "installation.snapshot", "postgres": state.postgres, "git": state.git}
        for state in (down, ready, degraded, ready)
    ]


@pytest.mark.parametrize(
    ("postgres", "git", "status", "code"),
    [
        (True, True, 200, "installation.ready"),
        (True, False, 503, "installation.unavailable"),
        (False, True, 503, "installation.unavailable"),
        (False, False, 503, "installation.unavailable"),
    ],
)
def test_readiness_requires_both_components(
    postgres: bool,
    git: bool,
    status: int,
    code: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    checked = tmp_path / "checked"
    checked.write_text("123.456789")
    monkeypatch.setattr(main, "CHECKED", checked)
    monkeypatch.setattr(main.monitor, "current", main.Health(postgres, git))

    async def request() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get("/api/health")

    response = asyncio.run(request())
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"postgres": postgres, "git": git, "code": code}
    if status == 200:
        # При рестарте БД прошлый снимок монитора ещё может быть зелёным.
        checked.unlink()
        response = asyncio.run(request())
        assert response.status_code == 503
        assert response.json() == {
            "postgres": False,
            "git": True,
            "code": "installation.unavailable",
        }


def test_new_subscription_and_change_notify_every_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "probe", lambda: main.Health(True, True))

    async def scenario() -> None:
        monitor = main.Monitor()
        clients = [monitor.events(), monitor.events()]
        expected = 'data: {"code":"installation.snapshot"}\n\n'
        for client in clients:
            assert await anext(client) == expected

        task = asyncio.create_task(monitor.run())
        try:
            async with asyncio.timeout(2):
                for client in clients:
                    assert await anext(client) == expected
            assert all(monitor.current)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            for client in clients:
                await client.aclose()

    asyncio.run(scenario())
