-- Одна и та же установка в пробном и новом постоянном кластере.
\getenv app_password DOCSYS_DB_PASSWORD
\getenv migrator_password DOCSYS_MIGRATOR_PASSWORD

-- Не включать запросы с паролями в сообщения об ошибках.
SET log_min_error_statement = 'panic';
-- После перезапуска локальный администратор входит от системного postgres:
-- случайный пароль суперпользователя доступен только при инициализации.
\! sed -i '1ilocal all postgres peer' "$PGDATA/pg_hba.conf"
\if :SHELL_ERROR
DO $$ BEGIN RAISE EXCEPTION 'Cannot configure local postgres access'; END $$;
\endif

BEGIN;
CREATE ROLE docsys LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'app_password';
REVOKE TEMPORARY ON DATABASE docsys FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE docsys TO docsys;
GRANT USAGE ON SCHEMA public TO docsys;

-- Для одной диагностики не открываем вход мигратору.
\if :{?migrator_password}
-- Потеря роли вместе с переменной не превращает установку в диагностику.
\! touch "$PGDATA/docsys-migrator"
\if :SHELL_ERROR
DO $$ BEGIN RAISE EXCEPTION 'Cannot record installation mode'; END $$;
\endif
CREATE ROLE docsys_migrator LOGIN PASSWORD :'migrator_password';
GRANT CONNECT ON DATABASE docsys TO docsys_migrator;
GRANT USAGE, CREATE ON SCHEMA public TO docsys_migrator;
\endif
COMMIT;
