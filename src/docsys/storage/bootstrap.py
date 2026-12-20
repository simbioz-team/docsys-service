"""Однократная установка первого владельца после применения миграций."""

import os
import stat
import sys
from uuid import uuid4

import psycopg

from docsys.storage.identity import hash_password


def _owner_password_hash() -> bytes:
    path = os.environ.get("DOCSYS_OWNER_PASSWORD_FILE", "/run/secrets/owner_password")
    # Проверяем открытый дескриптор, а не путь до открытия. Не ждём писателя FIFO.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise SystemExit("Нужен закрытый файл пароля владельца (0400 или 0600).")
        # Один перевод строки текстового файла не входит в пароль. Пробелы значимы.
        password = file.read().decode("utf-8").removesuffix("\n").removesuffix("\r")
    if not password or "\n" in password or "\r" in password:
        raise SystemExit("Файл должен содержать одну непустую строку пароля.")
    return hash_password(password)


def _installed(db: psycopg.Connection) -> bool:
    # На пустой таблице FOR UPDATE не блокирует вторую установку. Сериализуем
    # писателей до чтения, не мешая обычным SELECT. Блокировка живёт до commit.
    db.execute("LOCK TABLE public.company IN SHARE ROW EXCLUSIVE MODE")
    companies = db.execute("SELECT company_id FROM public.company LIMIT 2").fetchall()
    if not companies:
        return False
    owners = db.execute(
        "SELECT x.scope_company_id, a.kind, octet_length(a.password_hash) "
        "FROM public.role_assignment x JOIN public.role r USING (company_id, role_id) "
        "JOIN public.account a USING (company_id, account_id) "
        "WHERE r.kind = 'company_owner' LIMIT 2"
    ).fetchall()
    # T013 принимает только одну компанию и хеш формата соль (16) + ключ (32).
    if len(companies) != 1 or owners != [(companies[0][0], "user", 48)]:
        raise SystemExit("Установка неполна или неоднозначна. Проверьте компанию и владельца.")
    return True


def _install(db: psycopg.Connection) -> None:
    if _installed(db):
        return
    login = os.environ.get("DOCSYS_OWNER_LOGIN", "")
    if not login.strip():
        raise SystemExit("Задайте DOCSYS_OWNER_LOGIN.")
    password_hash = _owner_password_hash()
    company, account, role = uuid4(), uuid4(), uuid4()
    db.execute("INSERT INTO public.company (company_id) VALUES (%s)", (company,))
    db.execute(
        "INSERT INTO public.account (company_id, account_id, kind, login, password_hash) "
        "VALUES (%s, %s, 'user', %s, %s)",
        (company, account, login, password_hash),
    )
    db.execute(
        "INSERT INTO public.role (company_id, role_id, kind) VALUES (%s, %s, 'company_owner')",
        (company, role),
    )
    db.execute(
        "INSERT INTO public.role_assignment "
        "(company_id, account_id, kind, role_id, scope_company_id) "
        "VALUES (%s, %s, 'user', %s, %s)",
        (company, account, role, company),
    )


def main() -> None:
    if os.environ.get("DOCSYS_MIGRATOR_USER") != "docsys_migrator":
        raise SystemExit("Установка требует роли docsys_migrator.")
    try:
        with psycopg.connect(
            host=os.environ["DOCSYS_MIGRATOR_HOST"],
            port=os.environ["DOCSYS_MIGRATOR_PORT"],
            dbname=os.environ["DOCSYS_MIGRATOR_DATABASE"],
            user="docsys_migrator",
            password=os.environ["DOCSYS_MIGRATOR_PASSWORD"],
        ) as db:
            db.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
            _install(db)
    except KeyError, OSError, ValueError, psycopg.Error:
        # Не печатать параметры подключения, данные файла или подробности SQL.
        sys.exit("Установка не выполнена. Проверьте файл пароля, подключение и миграции.")


if __name__ == "__main__":
    main()
