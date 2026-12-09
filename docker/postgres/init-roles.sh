#!/bin/bash
# Runs once, as the Postgres superuser, when the data volume is first created.
# Creates the two roles from docs/SECURITY:
#   owner : owns the schema, runs Alembic migrations. Not used at runtime.
#   app   : runtime role for the API. Cannot create or alter objects.
# Passwords come from the environment (see .env.example); never hard-code them.
set -euo pipefail

: "${OWNER_DB_PASSWORD:?OWNER_DB_PASSWORD must be set}"
: "${APP_DB_PASSWORD:?APP_DB_PASSWORD must be set}"
DB="${POSTGRES_DB:?POSTGRES_DB must be set}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$DB" \
  -v owner_pw="$OWNER_DB_PASSWORD" -v app_pw="$APP_DB_PASSWORD" -v db="$DB" <<'SQL'
CREATE ROLE owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD :'owner_pw';
CREATE ROLE app   LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD :'app_pw';

-- Lock down the database: only our two roles may connect.
REVOKE ALL ON DATABASE :"db" FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE :"db" TO owner;
GRANT CONNECT ON DATABASE :"db" TO app;

-- Nobody creates objects in public.
REVOKE ALL ON SCHEMA public FROM PUBLIC;

-- Extensions need superuser, so they are created here, not in migrations.
CREATE EXTENSION IF NOT EXISTS timescaledb;

-- All application objects live in schema "trading", owned by owner.
CREATE SCHEMA trading AUTHORIZATION owner;
GRANT USAGE ON SCHEMA trading TO app;   -- USAGE only: no CREATE.
ALTER ROLE owner SET search_path = trading;
ALTER ROLE app   SET search_path = trading;

-- Default runtime privileges: read and append only. Fails closed.
-- A migration that needs app to UPDATE or DELETE a table must GRANT it
-- explicitly for that table. The audit table never gets UPDATE or DELETE.
ALTER DEFAULT PRIVILEGES FOR ROLE owner IN SCHEMA trading
  GRANT SELECT, INSERT ON TABLES TO app;
ALTER DEFAULT PRIVILEGES FOR ROLE owner IN SCHEMA trading
  GRANT USAGE, SELECT ON SEQUENCES TO app;
SQL
