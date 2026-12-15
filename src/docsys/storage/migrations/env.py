"""Подключение отдельной роли мигратора без настроек приложения."""

import os

from alembic import context
from alembic.util import CommandError
from sqlalchemy import URL, create_engine
from sqlalchemy.pool import NullPool


def required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise CommandError(f"Не задана переменная {name}")
    return value


def run_migrations() -> None:
    url = URL.create(
        "postgresql+psycopg",
        host=required("DOCSYS_MIGRATOR_HOST"),
        port=int(required("DOCSYS_MIGRATOR_PORT")),
        database=required("DOCSYS_MIGRATOR_DATABASE"),
        username=required("DOCSYS_MIGRATOR_USER"),
        password=required("DOCSYS_MIGRATOR_PASSWORD"),
    )
    engine = create_engine(url, poolclass=NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    context.configure(dialect_name="postgresql", literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    run_migrations()
