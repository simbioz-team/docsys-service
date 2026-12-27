"""Подготовка первого документа после bootstrap, только от имени мигратора."""

import os
from uuid import UUID, uuid4

import psycopg

from docsys.storage.bootstrap import _installed


def prepare(db: psycopg.Connection) -> tuple[UUID, UUID]:
    # Сериализуем с bootstrap и с созданием проектов другими администраторами.
    with db.transaction():
        if not _installed(db):
            raise SystemExit("Сначала установите владельца компании.")
        db.execute(
            "LOCK TABLE public.project, public.document, public.role_assignment, "
            "public.role IN SHARE ROW EXCLUSIVE MODE"
        )
        if db.execute(
            "SELECT 1 FROM public.project UNION ALL SELECT 1 FROM public.document LIMIT 1"
        ).fetchone():
            raise SystemExit("Проект или документ уже существует. Изменений нет.")
        owners = db.execute(
            "SELECT a.company_id, a.account_id FROM public.role_assignment a "
            "JOIN public.role r USING (company_id, role_id) "
            "WHERE r.kind = 'company_owner' AND a.scope_company_id = a.company_id"
        ).fetchall()
        if len(owners) != 1:
            raise SystemExit("Не найден единственный владелец компании.")
        company, account = owners[0]
        project, document, role = uuid4(), uuid4(), uuid4()
        db.execute(
            "INSERT INTO public.project (company_id, project_id) VALUES (%s,%s)", (company, project)
        )
        db.execute(
            "INSERT INTO public.document (company_id, document_id, project_id) VALUES (%s,%s,%s)",
            (company, document, project),
        )
        # Отдельная роль без изменения прав компании или других документов.
        db.execute("INSERT INTO public.role (company_id, role_id) VALUES (%s,%s)", (company, role))
        for action in ("read", "edit", "read_draft", "approve"):
            db.execute(
                "INSERT INTO public.permission (company_id, role_id, action, decision) "
                "VALUES (%s,%s,%s,'allow')",
                (company, role, action),
            )
        db.execute(
            "INSERT INTO public.role_assignment (company_id, account_id, kind, role_id, document_id) "
            "VALUES (%s,%s,'user',%s,%s)",
            (company, account, role, document),
        )
        return project, document


def main() -> None:
    if os.environ.get("DOCSYS_MIGRATOR_USER") != "docsys_migrator":
        raise SystemExit("Подготовка требует роли docsys_migrator.")
    try:
        with psycopg.connect(
            host=os.environ["DOCSYS_MIGRATOR_HOST"],
            port=os.environ["DOCSYS_MIGRATOR_PORT"],
            dbname=os.environ["DOCSYS_MIGRATOR_DATABASE"],
            user="docsys_migrator",
            password=os.environ["DOCSYS_MIGRATOR_PASSWORD"],
        ) as db:
            # После ожидания LOCK нужен новый снимок с изменениями другого администратора.
            db.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
            project, document = prepare(db)
    except KeyError, psycopg.Error:
        raise SystemExit("Проверьте подключение мигратора и состояние схемы.") from None
    print(f"project_id={project}\ndocument_id={document}")


if __name__ == "__main__":
    main()
