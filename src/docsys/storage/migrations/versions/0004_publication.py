"""Неизменяемые редакции и атомарная смена действующей редакции."""

from alembic import op

revision = "0004_publication"
down_revision = "0003_document_access"

_TABLES = (
    "revision",
    "latest_revision",
    "approval",
    "active_revision",
    "section",
    "relation",
    "chunk",
    "publication_job",
)


def _function(signature: str, result: str, body: str) -> None:
    op.execute(f"""
        CREATE FUNCTION public.{signature} RETURNS {result}
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $${body}$$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION public.{signature} TO docsys")


def upgrade() -> None:
    # Адрес Git сохраняем при записи: перенос документа не переносит его историю.
    op.execute("""
        CREATE TABLE public.revision (
            company_id uuid NOT NULL,
            document_id uuid NOT NULL,
            revision_id uuid NOT NULL,
            base_revision_id uuid,
            project_id uuid,
            shared_knowledge_id uuid,
            account_id uuid NOT NULL REFERENCES public.account,
            declared_status text,
            digest bytea NOT NULL CHECK (octet_length(digest) = 32),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (document_id, revision_id),
            UNIQUE NULLS NOT DISTINCT (document_id, base_revision_id),
            CHECK (num_nonnulls(project_id, shared_knowledge_id) = 1),
            FOREIGN KEY (company_id, document_id) REFERENCES public.document(company_id, document_id),
            FOREIGN KEY (company_id, project_id) REFERENCES public.project(company_id, project_id),
            FOREIGN KEY (company_id, shared_knowledge_id)
                REFERENCES public.shared_knowledge(company_id, shared_knowledge_id),
            FOREIGN KEY (document_id, base_revision_id) REFERENCES public.revision
        )
    """)
    op.execute("""
        CREATE TABLE public.latest_revision (
            document_id uuid PRIMARY KEY,
            revision_id uuid NOT NULL,
            FOREIGN KEY (document_id, revision_id) REFERENCES public.revision
        )
    """)
    op.execute("""
        CREATE TABLE public.approval (
            document_id uuid NOT NULL,
            revision_id uuid NOT NULL,
            account_id uuid NOT NULL REFERENCES public.account,
            approved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (document_id, revision_id),
            FOREIGN KEY (document_id, revision_id) REFERENCES public.revision
        )
    """)
    op.execute("""
        CREATE TABLE public.active_revision (
            document_id uuid PRIMARY KEY,
            revision_id uuid NOT NULL,
            UNIQUE (document_id, revision_id),
            FOREIGN KEY (document_id, revision_id) REFERENCES public.approval
        )
    """)
    op.execute("""
        CREATE TABLE public.publication_job (
            document_id uuid NOT NULL,
            revision_id uuid NOT NULL,
            PRIMARY KEY (document_id, revision_id),
            FOREIGN KEY (document_id, revision_id) REFERENCES public.approval
        )
    """)
    for table, columns in (
        (
            "section",
            """section_id text NOT NULL, level integer NOT NULL CHECK (level BETWEEN 1 AND 6),
            heading_line integer NOT NULL, PRIMARY KEY (document_id, heading_line)""",
        ),
        (
            "relation",
            """section_id text, href text NOT NULL,
            relation text NOT NULL DEFAULT 'references' CHECK (relation = 'references')""",
        ),
        (
            "chunk",
            """section_id text, start_line integer NOT NULL,
            length integer NOT NULL CHECK (length > 0), frequencies jsonb NOT NULL,
            PRIMARY KEY (document_id, start_line)""",
        ),
    ):
        op.execute(f"""
            CREATE TABLE public.{table} (
                document_id uuid NOT NULL,
                revision_id uuid NOT NULL,
                {columns},
                FOREIGN KEY (document_id, revision_id)
                    REFERENCES public.active_revision(document_id, revision_id) ON DELETE CASCADE
            )
        """)
    op.execute("CREATE INDEX chunk_terms ON public.chunk USING gin (frequencies)")
    op.execute("CREATE INDEX relation_document ON public.relation (document_id)")
    # Сначала определяем действие по факту утверждения, затем проверяем доступ.
    # Иначе RLS на approval скроет утверждение при делегировании только read_draft.
    op.execute("""
        CREATE FUNCTION public.revision_allowed(uuid,uuid) RETURNS boolean
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
            SELECT EXISTS (
                SELECT FROM public.revision r
                LEFT JOIN public.approval a USING (document_id, revision_id)
                WHERE r.document_id = $1 AND r.revision_id = $2
                    AND public.document_allowed($1,
                        CASE WHEN a.revision_id IS NULL THEN 'read_draft' ELSE 'read' END)
            )
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.revision_allowed(uuid,uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.revision_allowed(uuid,uuid) TO docsys")
    for table in _TABLES:
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC, docsys")
        if table in ("latest_revision", "publication_job"):
            continue
        condition = "public.document_allowed(document_id, 'read')"
        columns = ""
        if table == "revision":
            condition = "public.revision_allowed(document_id, revision_id)"
            # Базой утверждённой редакции мог быть недоступный читателю черновик.
            columns = (
                "(company_id, document_id, revision_id, project_id, shared_knowledge_id, digest)"
            )
        op.execute(
            f"CREATE POLICY read_{table} ON public.{table} FOR SELECT TO docsys USING ({condition})"
        )
        op.execute(f"GRANT SELECT {columns} ON public.{table} TO docsys")

    # Общая точка сериализации даже при первом импорте. Блокировка документа
    # не даёт прав на сведения о его редакциях.
    _function(
        "lock_revision(uuid,text)",
        "TABLE(company_id uuid, project_id uuid, shared_knowledge_id uuid)",
        """
        BEGIN
            IF ($2 IN ('edit','approve') AND public.document_allowed($1,$2)
                AND ($2 <> 'approve' OR public.document_allowed($1,'read_draft'))) IS NOT TRUE THEN
                RETURN;
            END IF;
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'Publication requires READ COMMITTED';
            END IF;
            PERFORM FROM public.document WHERE document_id = $1 FOR UPDATE;
            -- Новый снимок READ COMMITTED после ожидания.
            RETURN QUERY
                SELECT d.company_id, d.project_id, d.shared_knowledge_id FROM public.document d
                WHERE d.document_id = $1 AND public.document_allowed($1,$2)
                    AND ($2 <> 'approve' OR public.document_allowed($1,'read_draft'));
        END
        """,
    )
    # Предварительная сверка до обращения к Git. Для известной базы достаточно
    # совпадения; ID при конфликте выдаём только при праве чтения этой редакции.
    # Без базы скрытая редакция неотличима от отсутствующей. Окончательная
    # проверка, в том числе первого импорта, всегда внутри операции записи.
    _function(
        "check_revision_base(uuid,text,uuid)",
        "TABLE(company_id uuid, project_id uuid, shared_knowledge_id uuid, "
        "matches boolean, current_revision uuid)",
        """
        DECLARE d record; latest uuid; visible uuid;
        BEGIN
            IF $2 = 'approve' AND public.revision_allowed($1,$3) IS NOT TRUE THEN
                RETURN;
            END IF;
            SELECT * INTO d FROM public.lock_revision($1,$2);
            IF NOT FOUND THEN RETURN; END IF;
            IF $2 = 'approve' AND public.revision_allowed($1,$3) IS NOT TRUE THEN
                RETURN;
            END IF;
            SELECT revision_id INTO latest FROM public.latest_revision WHERE document_id = $1;
            IF $2 = 'edit' AND latest IS DISTINCT FROM $3
                AND ($3 IS NOT NULL OR (public.document_allowed($1,'read')
                                        AND public.document_allowed($1,'read_draft')))
                AND public.revision_allowed($1,latest) THEN
                visible := latest;
            END IF;
            RETURN QUERY SELECT d.company_id, d.project_id, d.shared_knowledge_id,
                CASE WHEN $3 IS NULL THEN visible IS NULL ELSE latest IS NOT DISTINCT FROM $3 END,
                visible;
        END
        """,
    )
    _function(
        "save_revision(uuid,uuid,uuid,text,bytea)",
        "boolean",
        """
        DECLARE d record;
        BEGIN
            SELECT * INTO d FROM public.lock_revision($1,'edit');
            IF NOT FOUND THEN RETURN NULL; END IF;
            IF (SELECT revision_id FROM public.latest_revision WHERE document_id = $1)
                IS DISTINCT FROM $2 THEN RETURN false; END IF;
            INSERT INTO public.revision
                (company_id, document_id, revision_id, base_revision_id, project_id,
                 shared_knowledge_id, account_id, declared_status, digest)
                SELECT d.company_id, $1, $3, $2, d.project_id, d.shared_knowledge_id,
                       c.account_id, $4, $5 FROM public.document_credential c;
            IF NOT FOUND THEN RETURN NULL; END IF;
            INSERT INTO public.latest_revision VALUES ($1,$3)
                ON CONFLICT (document_id) DO UPDATE SET revision_id = excluded.revision_id;
            RETURN true;
        END
        """,
    )
    _function(
        "approve_revision(uuid,uuid,bytea,jsonb,jsonb,jsonb)",
        "boolean",
        """
        BEGIN
            PERFORM FROM public.lock_revision($1,'approve');
            IF NOT FOUND THEN RETURN NULL; END IF;
            IF NOT EXISTS (
                SELECT FROM public.latest_revision JOIN public.revision USING (document_id, revision_id)
                WHERE document_id = $1 AND revision_id = $2 AND digest = $3
            ) THEN RETURN false; END IF;
            INSERT INTO public.approval (document_id, revision_id, account_id)
                SELECT $1, $2, account_id FROM public.document_credential
                ON CONFLICT DO NOTHING;
            IF NOT FOUND THEN RETURN false; END IF;
            -- Ключ видимости кеша — пара (document_id, revision_id) из active_revision.
            -- CASCADE удаляет только производные данные предыдущей публикации.
            DELETE FROM public.active_revision WHERE document_id = $1;
            INSERT INTO public.active_revision VALUES ($1,$2);
            INSERT INTO public.section
                SELECT $1, $2, s.* FROM jsonb_to_recordset($4)
                    AS s(section_id text, level integer, heading_line integer);
            INSERT INTO public.relation (document_id, revision_id, section_id, href)
                SELECT $1, $2, r.* FROM jsonb_to_recordset($5) AS r(section_id text, href text);
            INSERT INTO public.publication_job VALUES ($1,$2);
            INSERT INTO public.chunk
                SELECT $1, $2, c.* FROM jsonb_to_recordset($6)
                    AS c(section_id text, start_line integer, length integer, frequencies jsonb);
            -- Только сигнал перечитать; NOTIFY доступен всем слушателям, без ID и текста.
            PERFORM pg_notify('active_revision', '');
            RETURN true;
        END
        """,
    )


def downgrade() -> None:
    for function in ("approve_revision", "save_revision", "check_revision_base", "lock_revision"):
        op.execute(f"DROP FUNCTION public.{function}")
    op.execute("DROP POLICY read_revision ON public.revision")
    op.execute("DROP FUNCTION public.revision_allowed")
    for table in reversed(_TABLES):
        op.execute(f"DROP TABLE public.{table}")
