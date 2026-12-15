from pathlib import Path
from unittest.mock import Mock

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from psycopg.conninfo import conninfo_to_dict

INI = Path(__file__).resolve().parents[2] / "alembic.ini"
MIGRATOR = {
    "HOST": "migration.invalid",
    "PORT": "55432",
    "DATABASE": "docs/test",
    "USER": "owner@docs",
    "PASSWORD": "migration-secret%40:@/ ?#'\\",
}


class ConnectionIntercepted(Exception):
    pass


@pytest.fixture
def connect(monkeypatch: pytest.MonkeyPatch) -> Mock:
    for key, value in MIGRATOR.items():
        monkeypatch.setenv(f"DOCSYS_MIGRATOR_{key}", value)
    monkeypatch.setenv("PGHOST", "app.invalid")
    monkeypatch.setenv("PGPORT", "5432")
    monkeypatch.setenv("PGDATABASE", "app")
    monkeypatch.setenv("PGUSER", "app")
    monkeypatch.setenv("PGPASSWORD", "app-secret")
    intercepted = Mock(side_effect=ConnectionIntercepted)
    monkeypatch.setattr(psycopg, "connect", intercepted)
    return intercepted


def test_current_passes_migrator_settings_verbatim_to_psycopg(connect: Mock) -> None:
    with pytest.raises(ConnectionIntercepted):
        command.current(Config(INI))

    connect.assert_called_once()
    params = conninfo_to_dict(*connect.call_args.args, **connect.call_args.kwargs)
    assert params["host"] == MIGRATOR["HOST"]
    assert str(params["port"]) == MIGRATOR["PORT"]
    assert params["dbname"] == MIGRATOR["DATABASE"]
    assert params["user"] == MIGRATOR["USER"]
    assert params["password"] == MIGRATOR["PASSWORD"]


@pytest.mark.parametrize("key", MIGRATOR)
def test_current_rejects_missing_setting_before_connecting(
    key: str,
    connect: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    name = f"DOCSYS_MIGRATOR_{key}"
    monkeypatch.delenv(name)
    with pytest.raises(CommandError, match=name) as error:
        command.current(Config(INI))

    connect.assert_not_called()
    out, err = capsys.readouterr()
    diagnostics = f"{error.value}\n{out}\n{err}\n{caplog.text}"
    assert "migration-secret" not in diagnostics
    assert "app-secret" not in diagnostics
