-- =============================================================================
-- MIT License
-- Copyright (c) 2026 Aparavi Software AG
--
-- Permission is hereby granted, free of charge, to any person obtaining a copy
-- of this software and associated documentation files (the "Software"), to deal
-- in the Software without restriction, including without limitation the rights
-- to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
-- copies of the Software, and to permit persons to whom the Software is
-- furnished to do so, subject to the following conditions:
--
-- The above copyright notice and this permission notice shall be included in
-- all copies or substantial portions of the Software.
--
-- THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
-- IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
-- FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
-- AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
-- LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
-- OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
-- SOFTWARE.
-- =============================================================================
--
-- Two tenants on a test PostgreSQL server, as the hosted database provisioner makes them: each its own login role
-- (no superuser, no CREATEROLE, no CREATEDB) on its own database, which it does not own and which refuses every other
-- role's CONNECT, with the provisioner's hardening applied in each database. The hardening is the one
-- docs/development/doors/tenant-isolation-postgres.md describes; the provisioner itself is part of the hosted service.
--
-- The doors' tenant tests connect as doors_audit_t1_rw on doors_audit_t1 (RR_TEST_PG_TENANT_DSN); doors_audit_t3_rw
-- is the other tenant they name. Run once, as the server's superuser, on a server that has neither yet:
--
--   psql -v ON_ERROR_STOP=1 -U <superuser> -d <any database> -f tenant_provision.sql
--
-- The passwords are a test server's own, never a hosted one's.

CREATE ROLE doors_audit_t1_rw LOGIN PASSWORD 'rrtenant1';
CREATE ROLE doors_audit_t3_rw LOGIN PASSWORD 'rrtenant3';

CREATE DATABASE doors_audit_t1;
CREATE DATABASE doors_audit_t3;
REVOKE ALL ON DATABASE doors_audit_t1 FROM PUBLIC;
REVOKE ALL ON DATABASE doors_audit_t3 FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE doors_audit_t1 TO doors_audit_t1_rw;
GRANT CONNECT, TEMPORARY ON DATABASE doors_audit_t3 TO doors_audit_t3_rw;

-- In each tenant database: the tenant's own schema rights, then the provisioner's hardening as one DO block with
-- search_path pinned. What lists databases, roles, sessions, locks, prepared transactions, replication and
-- subscriptions is revoked from PUBLIC and granted to pg_monitor, which no tenant role holds. pg_stat_statements is
-- not installed here, so that part of the hardening has nothing to act on. The two blocks are the same.

\connect doors_audit_t1
GRANT USAGE, CREATE ON SCHEMA public TO doors_audit_t1_rw;
DO $harden$
DECLARE
    r record;
BEGIN
    PERFORM pg_catalog.set_config('search_path', 'pg_catalog, pg_temp', true);
    FOR r IN
        SELECT c.oid::pg_catalog.regclass AS rel
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'pg_catalog' AND (
            c.relname = ANY (ARRAY[
                'pg_database', 'pg_roles', 'pg_user', 'pg_group', 'pg_auth_members',
                'pg_stat_activity', 'pg_stat_database', 'pg_stat_database_conflicts',
                'pg_locks', 'pg_prepared_xacts', 'pg_replication_slots',
                'pg_shdepend', 'pg_db_role_setting', 'pg_shdescription', 'pg_shseclabel', 'pg_seclabels',
                'pg_tablespace', 'pg_parameter_acl', 'pg_replication_origin',
                'pg_subscription', 'pg_stat_subscription', 'pg_stat_subscription_stats'])
            OR c.relname LIKE 'pg\_stat\_progress\_%')
    LOOP
        EXECUTE pg_catalog.format('REVOKE SELECT ON %s FROM PUBLIC', r.rel);
        EXECUTE pg_catalog.format('GRANT SELECT ON %s TO pg_monitor', r.rel);
    END LOOP;
    FOR r IN
        SELECT p.oid::pg_catalog.regprocedure AS fn
        FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'pg_catalog' AND (
            p.proname = ANY (ARRAY[
                'inet_server_addr', 'inet_server_port', 'inet_client_addr', 'inet_client_port',
                'pg_stat_get_activity', 'pg_lock_status', 'pg_prepared_xact', 'pg_get_replication_slots',
                'pg_stat_get_subscription', 'pg_stat_get_subscription_stats',
                'pg_tablespace_databases', 'pg_stat_get_progress_info',
                'pg_describe_object', 'pg_identify_object', 'pg_identify_object_as_address',
                'pg_tablespace_size', 'pg_blocking_pids', 'pg_database_size'])
            OR p.proname LIKE 'pg\_stat\_get\_db\_%'
            OR p.proname LIKE 'pg\_stat\_get\_backend\_%')
    LOOP
        EXECUTE pg_catalog.format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', r.fn);
        EXECUTE pg_catalog.format('GRANT EXECUTE ON FUNCTION %s TO pg_monitor', r.fn);
    END LOOP;
END
$harden$;

\connect doors_audit_t3
GRANT USAGE, CREATE ON SCHEMA public TO doors_audit_t3_rw;
DO $harden$
DECLARE
    r record;
BEGIN
    PERFORM pg_catalog.set_config('search_path', 'pg_catalog, pg_temp', true);
    FOR r IN
        SELECT c.oid::pg_catalog.regclass AS rel
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'pg_catalog' AND (
            c.relname = ANY (ARRAY[
                'pg_database', 'pg_roles', 'pg_user', 'pg_group', 'pg_auth_members',
                'pg_stat_activity', 'pg_stat_database', 'pg_stat_database_conflicts',
                'pg_locks', 'pg_prepared_xacts', 'pg_replication_slots',
                'pg_shdepend', 'pg_db_role_setting', 'pg_shdescription', 'pg_shseclabel', 'pg_seclabels',
                'pg_tablespace', 'pg_parameter_acl', 'pg_replication_origin',
                'pg_subscription', 'pg_stat_subscription', 'pg_stat_subscription_stats'])
            OR c.relname LIKE 'pg\_stat\_progress\_%')
    LOOP
        EXECUTE pg_catalog.format('REVOKE SELECT ON %s FROM PUBLIC', r.rel);
        EXECUTE pg_catalog.format('GRANT SELECT ON %s TO pg_monitor', r.rel);
    END LOOP;
    FOR r IN
        SELECT p.oid::pg_catalog.regprocedure AS fn
        FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'pg_catalog' AND (
            p.proname = ANY (ARRAY[
                'inet_server_addr', 'inet_server_port', 'inet_client_addr', 'inet_client_port',
                'pg_stat_get_activity', 'pg_lock_status', 'pg_prepared_xact', 'pg_get_replication_slots',
                'pg_stat_get_subscription', 'pg_stat_get_subscription_stats',
                'pg_tablespace_databases', 'pg_stat_get_progress_info',
                'pg_describe_object', 'pg_identify_object', 'pg_identify_object_as_address',
                'pg_tablespace_size', 'pg_blocking_pids', 'pg_database_size'])
            OR p.proname LIKE 'pg\_stat\_get\_db\_%'
            OR p.proname LIKE 'pg\_stat\_get\_backend\_%')
    LOOP
        EXECUTE pg_catalog.format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', r.fn);
        EXECUTE pg_catalog.format('GRANT EXECUTE ON FUNCTION %s TO pg_monitor', r.fn);
    END LOOP;
END
$harden$;
