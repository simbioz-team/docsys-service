import os
import secrets
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ipaddress import IPv4Network
from itertools import count

import psycopg
import pytest

_subnets = count(secrets.randbits(32))

TEST_DB = """
services:
  db:
    healthcheck:
      interval: 1s
      retries: 8
    ports:
      - "127.0.0.1::5432"
"""


@contextmanager
def _isolated_db() -> Iterator[Callable[..., str]]:
    project = f"docsys-integration-{secrets.token_hex(8)}"
    override = TEST_DB
    # На общей машине стандартный пул Docker может закончиться. Каждому
    # стенду нужна своя сеть, даже внутри одного запуска pytest.
    if pool := os.environ.get("DOCSYS_TEST_NETWORK_POOL"):
        network = IPv4Network(pool)
        if not network.is_private or network.prefixlen > 24:
            raise ValueError("DOCSYS_TEST_NETWORK_POOL: нужна частная сеть /24 или крупнее")
        offset = next(_subnets) % (network.num_addresses // 16) * 16
        subnet = IPv4Network((network.network_address + offset, 28))
        override += (
            f"\nnetworks:\n  default:\n    ipam:\n      config:\n        - subnet: {subnet}\n"
        )

    def compose(*args: str) -> str:
        return subprocess.check_output(
            [
                "docker",
                "compose",
                "--env-file",
                "/dev/null",
                "-p",
                project,
                "-f",
                "compose.yaml",
                "-f",
                "-",
                *args,
            ],
            input=override,
            text=True,
        ).strip()

    with pytest.MonkeyPatch.context() as env:
        # Даже PGHOSTADDR и PGSERVICE могут перенаправить libpq мимо localhost.
        for name in list(os.environ):
            if name.startswith(("PG", "DOCSYS_MIGRATOR_")):
                env.delenv(name)
        prefix = secrets.token_hex(32)
        env.setenv("DOCSYS_PORT", "0")
        env.setenv("POSTGRES_PASSWORD", prefix + "é")
        env.setenv("DOCSYS_MIGRATOR_PASSWORD", prefix + "e\u0301!")
        try:
            yield compose
        finally:
            # Удаляем тома и собранный для этого проекта образ app, не образ postgres.
            compose("down", "--volumes", "--rmi", "local")


@pytest.fixture
def fresh_db() -> Iterator[Callable[..., str]]:
    with _isolated_db() as compose:
        yield compose


@pytest.fixture(scope="session")
def db_service() -> Iterator[Callable[..., str]]:
    with _isolated_db() as compose:
        compose("up", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "60", "db")
        yield compose


@pytest.fixture(scope="session")
def postgres_port(db_service: Callable[..., str]) -> int:
    return int(db_service("port", "db", "5432").split(":")[1])


@pytest.fixture(scope="session")
def app_db(postgres_port: int) -> Iterator[psycopg.Connection]:
    with psycopg.connect(
        host="127.0.0.1",
        port=postgres_port,
        dbname="docsys",
        user="docsys",
        password=os.environ["POSTGRES_PASSWORD"],
        autocommit=True,
    ) as connection:
        yield connection


@pytest.fixture(scope="session")
def migrator(postgres_port: int) -> Iterator[psycopg.Connection]:
    with pytest.MonkeyPatch.context() as env:
        env.setenv("DOCSYS_MIGRATOR_HOST", "127.0.0.1")
        env.setenv("DOCSYS_MIGRATOR_PORT", str(postgres_port))
        env.setenv("DOCSYS_MIGRATOR_DATABASE", "docsys")
        env.setenv("DOCSYS_MIGRATOR_USER", "docsys_migrator")
        with psycopg.connect(
            host="127.0.0.1",
            port=postgres_port,
            dbname="docsys",
            user="docsys_migrator",
            password=os.environ["DOCSYS_MIGRATOR_PASSWORD"],
            autocommit=True,
        ) as connection:
            yield connection
