-- Idempotent least-privilege PostgreSQL role and database bootstrap.
-- Expected psql variables: :owner_password, :app_password
\set ON_ERROR_STOP on

SELECT format(
    'CREATE ROLE app_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT PASSWORD %L',
    :'owner_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_owner') \gexec

SELECT format(
    'CREATE ROLE app_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT PASSWORD %L',
    :'app_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') \gexec

ALTER ROLE app_runtime SET statement_timeout = '10s';
ALTER ROLE app_runtime SET idle_in_transaction_session_timeout = '30s';

SELECT 'CREATE DATABASE governed_app OWNER app_owner'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'governed_app') \gexec

REVOKE ALL ON DATABASE governed_app FROM PUBLIC;
GRANT CONNECT ON DATABASE governed_app TO app_runtime;
