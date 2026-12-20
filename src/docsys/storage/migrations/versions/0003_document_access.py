"""Полномочия на документ и RLS для роли приложения."""

from alembic import op

revision = "0003_document_access"
down_revision = "0002_identity"


def upgrade() -> None:
    # Не GUC и не состояние соединения. Только владелец функций может записать
    # контекст. Ключ — полный ID транзакции PostgreSQL, не PID и не ID запроса.
    op.execute("""
        CREATE TABLE public.document_context (
            transaction_id xid8 PRIMARY KEY,
            company_id uuid NOT NULL,
            account_id uuid NOT NULL,
            kind text NOT NULL,
            credential_hash bytea NOT NULL,
            user_id uuid
        )
    """)
    op.execute("REVOKE ALL ON public.document_context FROM PUBLIC, docsys")
    op.execute("ALTER TABLE public.document_context ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE FUNCTION public.clear_document_context() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            DELETE FROM public.document_context WHERE transaction_id = NEW.transaction_id;
            RETURN NULL;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.clear_document_context() FROM PUBLIC")
    op.execute("""
        CREATE CONSTRAINT TRIGGER clear_document_context AFTER INSERT ON public.document_context
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION public.clear_document_context()
    """)

    # И привязка, и каждое решение используют идентификацию T013, включая
    # проверку единственной компании. Тип удостоверения выбирает ровно один путь.
    op.execute("""
        CREATE FUNCTION public.resolve_document_credential(text, bytea)
        RETURNS TABLE(company_id uuid, account_id uuid)
        LANGUAGE sql STABLE STRICT SET search_path = pg_catalog, pg_temp AS $$
            SELECT * FROM public.find_auth_session($2) WHERE $1 = 'user'
            UNION ALL
            SELECT * FROM public.find_agent_token($2) WHERE $1 = 'agent'
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.resolve_document_credential(text, bytea) FROM PUBLIC")
    op.execute("""
        CREATE VIEW public.document_credential AS
        SELECT c.company_id, c.account_id, c.user_id
        FROM public.document_context c
        JOIN public.resolve_document_credential(c.kind, c.credential_hash)
            USING (company_id, account_id)
        WHERE c.transaction_id = pg_current_xact_id_if_assigned()
    """)
    op.execute("REVOKE ALL ON public.document_credential FROM PUBLIC, docsys")
    op.execute("""
        CREATE FUNCTION public.bind_document_access(text, bytea, uuid)
        RETURNS TABLE(company_id uuid, account_id uuid)
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
            INSERT INTO public.document_context AS c
            SELECT pg_current_xact_id(), company_id, account_id, $1, $2, $3
            FROM public.resolve_document_credential($1, $2)
            WHERE $3 IS NULL OR $1 = 'agent'
            RETURNING c.company_id, c.account_id
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.bind_document_access(text, bytea, uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.bind_document_access(text, bytea, uuid) TO docsys")

    # Эквивалент allows из T010. Ранг выбираем отдельно для каждого действия.
    # Для черновика нужна также подходящая роль (не обязательно давшая право).
    op.execute("""
        CREATE FUNCTION public.account_allows(uuid, uuid, uuid, text) RETURNS boolean
        LANGUAGE sql STABLE STRICT SET search_path = pg_catalog, pg_temp AS $$
            WITH applicable AS (
                SELECT a.role_id, r.kind,
                       CASE WHEN a.document_id IS NOT NULL THEN 1
                            WHEN a.category_id IS NOT NULL THEN 2
                            WHEN a.scope_company_id IS NOT NULL THEN 4
                            ELSE 3 END AS priority
                FROM public.document d
                JOIN public.role_assignment a ON a.company_id = d.company_id
                JOIN public.role r ON r.role_id = a.role_id
                WHERE d.company_id = $1 AND a.account_id = $2 AND d.document_id = $3
                  AND (a.document_id = d.document_id OR a.category_id = d.primary_category_id
                       OR a.project_id = d.project_id OR a.shared_knowledge_id = d.shared_knowledge_id
                       OR a.scope_company_id = d.company_id)
            ), nearest AS (
                SELECT DISTINCT ON (p.action) p.action, bool_and(p.decision = 'allow') AS allowed
                FROM applicable a JOIN public.permission p USING (role_id)
                GROUP BY p.action, a.priority
                ORDER BY p.action, a.priority
            )
            SELECT EXISTS (SELECT FROM nearest WHERE action = $4 AND allowed)
               AND ($4 <> 'read_draft' OR (
                   EXISTS (SELECT FROM nearest WHERE action = 'read' AND allowed)
                   AND EXISTS (SELECT FROM applicable WHERE kind IN
                       ('company_owner','project_owner','approver','editor','reviewer'))
               ))
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.account_allows(uuid, uuid, uuid, text) FROM PUBLIC")
    op.execute("""
        CREATE FUNCTION public.document_allowed(uuid, text) RETURNS boolean
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
            SELECT EXISTS (
                SELECT FROM public.document_credential c
                WHERE public.account_allows(c.company_id, c.account_id, $1, $2)
                  AND (c.user_id IS NULL OR (
                      EXISTS (SELECT FROM public.delegation d
                              WHERE d.company_id = c.company_id AND d.agent_id = c.account_id
                                AND d.user_id = c.user_id AND d.document_id = $1 AND d.action = $2)
                      AND public.account_allows(c.company_id, c.user_id, $1, $2)
                  ))
            )
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.document_allowed(uuid, text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.document_allowed(uuid, text) TO docsys")
    op.execute("""
        CREATE POLICY read_document ON public.document FOR SELECT TO docsys
        USING (public.document_allowed(document_id, 'read'))
    """)
    op.execute("GRANT SELECT (document_id) ON public.document TO docsys")

    # Не открываем назначения даже для проверки в Python, пока независимая
    # проверка RLS не разрешила именно это действие. Один снимок с фактами.
    op.execute("""
        CREATE FUNCTION public.document_access_facts(uuid, text)
        RETURNS TABLE (
            company_id uuid, account_id uuid, kind text, user_id uuid, delegated_action text,
            project_id uuid, shared_knowledge_id uuid, primary_category_id uuid,
            assigned_to uuid, scope_kind text, scope_id uuid,
            role_kind text, custom_role_id uuid, decision text, read_decision text
        )
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
            SELECT c.company_id, c.account_id, c.kind, c.user_id, g.action,
                   d.project_id, d.shared_knowledge_id, d.primary_category_id,
                   a.account_id,
                   CASE WHEN a.document_id IS NOT NULL THEN 'document'
                        WHEN a.category_id IS NOT NULL THEN 'category'
                        WHEN a.project_id IS NOT NULL THEN 'project'
                        WHEN a.shared_knowledge_id IS NOT NULL THEN 'shared_knowledge'
                        ELSE 'company' END,
                   coalesce(a.document_id, a.category_id, a.project_id,
                            a.shared_knowledge_id, a.scope_company_id),
                   r.kind, CASE WHEN r.kind IS NULL THEN r.role_id END, p.decision, rd.decision
            FROM public.document_context c
            JOIN public.document d ON d.company_id = c.company_id AND d.document_id = $1
            LEFT JOIN public.delegation g ON g.company_id = c.company_id
                AND g.agent_id = c.account_id AND g.user_id = c.user_id
                AND g.document_id = d.document_id AND g.action = $2
            JOIN public.role_assignment a ON a.company_id = c.company_id
                AND a.account_id IN (c.account_id, g.user_id)
                AND (a.document_id = d.document_id OR a.category_id = d.primary_category_id
                     OR a.project_id = d.project_id OR a.shared_knowledge_id = d.shared_knowledge_id
                     OR a.scope_company_id = d.company_id)
            JOIN public.role r ON r.role_id = a.role_id
            LEFT JOIN public.permission p ON p.role_id = a.role_id AND p.action = $2
            LEFT JOIN public.permission rd ON rd.role_id = a.role_id
                AND $2 = 'read_draft' AND rd.action = 'read'
            WHERE c.transaction_id = pg_current_xact_id_if_assigned()
              AND public.document_allowed($1, $2)
              AND (p.action IS NOT NULL OR rd.action IS NOT NULL
                   OR ($2 = 'read_draft' AND r.kind IS NOT NULL))
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.document_access_facts(uuid, text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.document_access_facts(uuid, text) TO docsys")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.document_access_facts(uuid, text)")
    op.execute("REVOKE SELECT (document_id) ON public.document FROM docsys")
    op.execute("DROP POLICY read_document ON public.document")
    op.execute("DROP FUNCTION public.document_allowed(uuid, text)")
    op.execute("DROP FUNCTION public.account_allows(uuid, uuid, uuid, text)")
    op.execute("DROP FUNCTION public.bind_document_access(text, bytea, uuid)")
    op.execute("DROP VIEW public.document_credential")
    op.execute("DROP FUNCTION public.resolve_document_credential(text, bytea)")
    op.execute("DROP TABLE public.document_context")
    op.execute("DROP FUNCTION public.clear_document_context()")
