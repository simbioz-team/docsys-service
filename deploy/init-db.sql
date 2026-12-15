-- docker-entrypoint выполняет этот файл только при создании пустого тома.
\getenv app_password DOCSYS_DB_PASSWORD
BEGIN;
CREATE ROLE docsys LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'app_password';
REVOKE TEMPORARY ON DATABASE docsys FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE docsys TO docsys;
GRANT USAGE ON SCHEMA public TO docsys;

-- Для одной диагностики не открываем вход мигратору.
\getenv migrator_password DOCSYS_MIGRATOR_PASSWORD
\if :{?migrator_password}
CREATE ROLE docsys_migrator LOGIN PASSWORD :'migrator_password';
GRANT CONNECT ON DATABASE docsys TO docsys_migrator;
GRANT USAGE, CREATE ON SCHEMA public TO docsys_migrator;
\endif
COMMIT;
