-- docker-entrypoint выполняет этот файл только при создании пустого тома.
\getenv app_password DOCSYS_DB_PASSWORD
\getenv migrator_password DOCSYS_MIGRATOR_PASSWORD

-- Не включать запросы с паролями в сообщения об ошибках.
SET log_min_error_statement = 'panic';
\if :{?migrator_password}
-- После перезапуска локальный администратор входит от системного postgres:
-- случайный пароль суперпользователя доступен только при инициализации.
\! sed -i '1ilocal all postgres peer' "$PGDATA/pg_hba.conf"
\if :SHELL_ERROR
DO $$ BEGIN RAISE EXCEPTION 'Cannot configure local postgres access'; END $$;
\endif

-- SASLprep (включая откат к исходной строке) выполняет сам PostgreSQL.
-- Отдельному подключению нужна видимая роль. Лимит запрещает открыть сессию
-- даже при совпадении паролей. Любая ошибка, кроме отказа в пароле, блокирует старт.
CREATE ROLE docsys_password_probe LOGIN CONNECTION LIMIT 0 PASSWORD :'migrator_password';
\set probe `PGPASSWORD="$DOCSYS_DB_PASSWORD" psql -Xw -U docsys_password_probe -d docsys -c 'SELECT 1' 2>&1`
DROP ROLE docsys_password_probe;
SELECT position('password authentication failed for user "docsys_password_probe"' IN :'probe') = 0
    AS unsafe \gset
\if :unsafe
DO $$ BEGIN RAISE EXCEPTION 'Use separate passwords for the application and migrator'; END $$;
\endif
\endif

BEGIN;
CREATE ROLE docsys LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'app_password';
REVOKE TEMPORARY ON DATABASE docsys FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE docsys TO docsys;
GRANT USAGE ON SCHEMA public TO docsys;

-- Для одной диагностики не открываем вход мигратору.
\if :{?migrator_password}
CREATE ROLE docsys_migrator LOGIN PASSWORD :'migrator_password';
GRANT CONNECT ON DATABASE docsys TO docsys_migrator;
GRANT USAGE, CREATE ON SCHEMA public TO docsys_migrator;
\endif
COMMIT;
