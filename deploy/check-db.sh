#!/usr/bin/env bash
set -euo pipefail

checked=/run/docsys/checked

login() {
    psql -XwAtq -h "$host" -U "$1" -d docsys -c 'SELECT current_user'
}

# Отказ из-за сети, прав или лимита подключений не доказывает различие паролей.
reject_password() {
    local error
    if error=$(login "$1" 2>&1); then return 1; fi
    [[ $error == *"password authentication failed for user \"$1\""* ]]
}

check_logins() {
    local host=$1
    [[ $(PGPASSWORD="$DOCSYS_DB_PASSWORD" login docsys) == docsys ]]
    if [[ -n ${DOCSYS_MIGRATOR_PASSWORD:-} ]]; then
        [[ $(PGPASSWORD="$DOCSYS_MIGRATOR_PASSWORD" login docsys_migrator) == docsys_migrator ]]
        PGPASSWORD="$DOCSYS_DB_PASSWORD" reject_password docsys_migrator
        PGPASSWORD="$DOCSYS_MIGRATOR_PASSWORD" reject_password docsys
    fi
}

preflight() {
    # SASLprep исполняет тот же PostgreSQL, но без TCP и вне постоянного тома.
    scratch=$(mktemp -d /tmp/docsys.XXXXXXXXXX)
    export PGDATA="$scratch" PGHOST="$scratch"
    trap 'pg_ctl -D "$scratch" -m fast -w stop || :; rm -rf -- "$scratch"' EXIT
    initdb --no-sync --lc-messages=C --auth-local=peer --auth-host=scram-sha-256
    printf 'local all postgres peer\nlocal all all scram-sha-256\n' > "$PGDATA/pg_hba.conf"
    pg_ctl -w -o "-c listen_addresses='' -c unix_socket_directories=$PGDATA" start
    psql -Xw -v ON_ERROR_STOP=1 -d postgres -c 'CREATE DATABASE docsys'
    psql -Xw -v ON_ERROR_STOP=1 -d docsys -f /docker-entrypoint-initdb.d/init-db.sql
    check_logins "$PGDATA"
}

check_roles() {
    local required=false
    if [[ -n $DOCSYS_MIGRATOR_PASSWORD ]]; then
        required=true
    elif [[ -e $PGDATA/docsys-migrator ]]; then
        return 1
    fi
    psql -XwAtq -v ON_ERROR_STOP=1 -v required="$required" -d docsys <<'SQL'
WITH safe AS (
    SELECT oid, rolname FROM pg_roles r
    WHERE rolcanlogin AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)
      AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member = r.oid)
      AND has_database_privilege(oid, current_database(), 'CONNECT')
      AND has_schema_privilege(oid, 'public', 'USAGE')
)
SELECT EXISTS (
    SELECT FROM safe a WHERE rolname = 'docsys'
      AND NOT has_database_privilege(oid, current_database(), 'CREATE,TEMP')
      AND NOT EXISTS (SELECT FROM pg_namespace n WHERE has_schema_privilege(a.oid, n.oid, 'CREATE'))
      AND NOT EXISTS (SELECT FROM pg_class WHERE relowner = a.oid)
) AND CASE WHEN :required THEN EXISTS (
    SELECT FROM safe WHERE rolname = 'docsys_migrator' AND has_schema_privilege(oid, 'public', 'CREATE')
) ELSE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'docsys_migrator') END;
SQL
}

case "$1" in
    start)
        rm -f "$checked"
        install -d -o postgres -g postgres -m 0755 /run/docsys
        if [[ -z $DOCSYS_MIGRATOR_PASSWORD ]]; then unset DOCSYS_MIGRATOR_PASSWORD; fi
        if [[ ! -s $PGDATA/PG_VERSION ]]; then
            if ! gosu postgres bash /check-db.sh preflight >/dev/null 2>&1; then
                echo 'Database preflight failed. Use separate passwords for the application and migrator' >&2
                exit 1
            fi
        fi
        export POSTGRES_INITDB_ARGS='--auth-local=scram-sha-256 --auth-host=scram-sha-256 --lc-messages=C'
        POSTGRES_PASSWORD=$(cat /proc/sys/kernel/random/uuid)
        export POSTGRES_PASSWORD
        exec docker-entrypoint.sh postgres
        ;;
    preflight) preflight ;;
    ready)
        # Временный сервер инициализации не слушает TCP. Не засоряем журнал
        # отказами SCRAM каждые три секунды: успех действует до рестарта db.
        pg_isready -q -h 127.0.0.1 -U postgres -d docsys
        export PGOPTIONS='-c search_path=pg_catalog -c default_transaction_read_only=on'
        started=$(psql -XwAtq -v ON_ERROR_STOP=1 -d docsys \
            -c 'SELECT extract(epoch FROM pg_postmaster_start_time())::text')
        [[ -n $started ]]
        if [[ -f $checked && $(<"$checked") == "$started" ]]; then exit 0; fi
        rm -f "$checked"
        [[ $(check_roles 2>/dev/null) == t ]]
        check_logins 127.0.0.1 2>/dev/null
        # Приложение видит только результат полной проверки этого запуска.
        umask 022
        printf '%s' "$started" > "$checked.tmp"
        mv -f "$checked.tmp" "$checked"
        ;;
    *) exit 1 ;;
esac
