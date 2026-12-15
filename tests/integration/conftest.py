import os
import re
import secrets
import subprocess
from collections.abc import Iterator
from pathlib import Path
from time import monotonic

import psycopg
import pytest
from psycopg import sql


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True).strip()


@pytest.fixture(scope="session")
def postgres_port() -> Iterator[int]:
    compose = Path("compose.yaml").read_text()
    (image,) = re.findall(r"^\s*image: (postgres:17@sha256:[0-9a-f]{64})$", compose, re.MULTILINE)
    with pytest.MonkeyPatch.context() as env:
        # Даже PGHOSTADDR и PGSERVICE могут перенаправить libpq мимо localhost.
        for name in list(os.environ):
            if name.startswith(("PG", "DOCSYS_MIGRATOR_")):
                env.delenv(name)
        env.setenv("POSTGRES_PASSWORD", secrets.token_hex(32))
        container = docker(
            "create",
            "--memory=512m",
            "--tmpfs=/var/lib/postgresql/data",
            "--publish=127.0.0.1::5432",
            "--env=POSTGRES_PASSWORD",
            image,
        )
        try:
            docker("start", container)
            # Временный сервер initdb слушает только Unix-сокет.
            deadline = monotonic() + 60
            while subprocess.call(
                [
                    "docker",
                    "exec",
                    container,
                    "pg_isready",
                    "-q",
                    "-h",
                    "127.0.0.1",
                    "-U",
                    "postgres",
                ],
                timeout=5,
            ):
                if monotonic() >= deadline:
                    raise TimeoutError("PostgreSQL не принимает TCP-подключения")
            yield int(docker("port", container, "5432/tcp").split(":")[1])
        finally:
            docker("rm", "-fv", container)


@pytest.fixture(scope="session")
def migrator(postgres_port: int) -> Iterator[psycopg.Connection]:
    password = secrets.token_hex(32)
    with psycopg.connect(
        host="127.0.0.1",
        port=postgres_port,
        dbname="postgres",
        user="postgres",
        password=os.environ["POSTGRES_PASSWORD"],
        autocommit=True,
    ) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE docsys_migrator LOGIN PASSWORD {}").format(sql.Literal(password))
        )
        admin.execute("CREATE DATABASE docsys OWNER docsys_migrator")

    with pytest.MonkeyPatch.context() as env:
        env.setenv("DOCSYS_MIGRATOR_HOST", "127.0.0.1")
        env.setenv("DOCSYS_MIGRATOR_PORT", str(postgres_port))
        env.setenv("DOCSYS_MIGRATOR_DATABASE", "docsys")
        env.setenv("DOCSYS_MIGRATOR_USER", "docsys_migrator")
        env.setenv("DOCSYS_MIGRATOR_PASSWORD", password)
        with psycopg.connect(
            host="127.0.0.1",
            port=postgres_port,
            dbname="docsys",
            user="docsys_migrator",
            password=password,
            autocommit=True,
        ) as connection:
            yield connection
